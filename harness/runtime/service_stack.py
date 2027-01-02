# harness/runtime/service_stack.py
# Purpose: A run's service stack: several long-running programs of pinned container images
#   (a self-hosted server and its database, cache and workers: Penpot's) started for one run
#   as Haskap's own container sandboxes on a private network only they share, then torn down.
#   * every image is pinned (pulled by digest, every layer checked: harness.runtime.container)
#     and each step runs as the root of its own bubblewrap jail over its image (a writable
#     overlay of its own, thrown away after), with an empty environment but its image's and
#     its manifest's, as the image's own user;
#   * the stack's network is a namespace of its own with loopback alone
#     (harness.runtime.stack_holder): its steps reach one another on 127.0.0.1 and nothing
#     else at all; Haskap's own side reaches a port of it only through a relay socket it
#     names (the MCP gate, harness.entries.stack_gate), never the host's jail directly;
#   * with ``egress`` (a gate's socket: manifest sandbox.stack.egress), its steps reach the
#     hosts the manifest names, and only those, on port 443 through that gate (the run's way
#     out, harness.entries.way_out.HostsGate, which records every connection), as a jail
#     with a transparent way out does; nothing else leaves;
#   * the steps see nothing of this computer but their images, the read-only folders of the
#     adapter their manifest names, the run's state folder (what one step hands the next) and,
#     for a job at the stack's end, the run's outputs folder;
#   * the whole stack is held to one memory limit in a systemd user scope of its own
#     (harness.runtime.memory_limit), going over which ends it;
#   * it is torn down when the run ends, whatever its steps did: every container dies with
#     the holder, and the scope is stopped after.
#   On a machine (harness.entries.remote) the same stack runs there, started by the machine's
#   agent (harness.entries.remote_agent) before the run's jail, with its MCP gate beside it:
#   its pinned images pulled there by digest into the pack's own image store (kept between its
#   runs), its egress the run's gate here through the tunnel home, its scope the machine's.
# Used by: harness.entries.broker (a skill pack whose manifest needs "service-stack"),
#   tests/entries/test_service_stack.py.

from __future__ import annotations

import contextlib
import json
import os
import queue
import secrets
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import container, memory_limit
from harness.runtime.run_env import subprocess_env

HOLDER = Path(__file__).resolve().parent / "stack_holder.py"
# How long the holder may take to stop once asked, beyond its end jobs.
STOP_GRACE = 30.0
# Every step's /etc/hosts: localhost alone, on both of the stack's loopback addresses.
HOSTS = "127.0.0.1\tlocalhost\n::1\tlocalhost ip6-localhost ip6-loopback\n"
# A stack with egress: the loopback port its relay also serves as a plain proxy (a client that
# honours a proxy setting), clear of its services' ports.
EGRESS_PROXY_PORT = 18079


class StackError(RuntimeError):
    pass


# One step of a stack as Haskap runs it: its image's unpacked root and configuration, the
# program, the user it runs as, its working folder and settings, when it is ready (a
# service) or that it is a job, and what is bound into it, as (host path, path inside,
# read-only).
@dataclass(frozen=True)
class Step:
    name: str
    rootfs: Path
    image_env: dict
    argv: tuple[str, ...]
    user: int = 0
    workdir: str = "/"
    env: dict = field(default_factory=dict)
    port: int = 0
    ready_file: str = ""
    job: bool = False
    timeout_s: int = 120
    binds: tuple[tuple[Path, str, bool], ...] = ()


# Returns: The bwrap command running ``step`` in its own container of the stack, its
#   writable layer in ``work``: its image as the root (a persistent overlay for the run, so
#   its own /tmp and /run are its image's), as its image's user, with an empty environment
#   but its image's and its own, only its binds, and no network of its own (it shares the
#   holder's namespace, whose loopback is the stack's whole network). Checked as a jail
#   (confine_check.jailed).
# Errors: StackError when bubblewrap is not installed.
def step_argv(step: Step, work: Path, hosts: Path | None = None) -> list[str]:
    from harness.runtime import jail
    from harness.runtime.confine_check import jailed

    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise StackError("bubblewrap (bwrap) is not installed")
    upper, ow = work / "upper", work / "overlay-work"
    upper.mkdir(parents=True, exist_ok=True)
    ow.mkdir(parents=True, exist_ok=True)
    uid = str(int(step.user))
    cmd = [bwrap, "--clearenv", "--unshare-user", "--uid", uid, "--gid", uid,
           "--overlay-src", str(step.rootfs), "--overlay", str(upper), str(ow), "/",
           "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
           "--unshare-uts", "--proc", "/proc", "--dev", "/dev",
           *jail.tmpfs(Path(os.path.expanduser("~")))]
    for k, v in container.image_env(step.image_env).items():
        cmd += [*jail.setenv(k, v)]
    for k, v in step.env.items():
        cmd += [*jail.setenv(k, v)]
    if hosts is not None:
        # The names every container is given, as a container engine gives them: localhost,
        # the stack's own loopback (its images have no /etc/hosts of their own).
        cmd += ["--ro-bind", str(hosts), "/etc/hosts"]
    for src, tgt, ro in step.binds:
        cmd += [("--ro-bind" if ro else "--bind"), str(src), tgt]
    return jailed([*cmd, "--chdir", step.workdir or "/", "--", *step.argv])


# One run's stack: ``steps`` started in order, ``end`` jobs run before it is torn down,
# ``relays`` the loopback ports of it Haskap's side may reach, each through a Unix socket of
# its own in ``socket_dir``; ``work`` its folder for the containers' layers, its logs and the
# state folder; ``memory_mb`` the limit of the whole stack; ``emit`` records what it did.
class Stack:

    def __init__(self, steps: list[Step], end: list[Step], *, work: Path, memory_mb: int,
                 relays: tuple[int, ...] = (), socket_dir: Path | None = None, emit=None,
                 name: str = "stack", egress: Path | None = None, scope_argv=None) -> None:
        import tempfile

        self.steps, self.end = list(steps), list(end)
        self.work = Path(work)
        self.memory_mb = int(memory_mb)
        # On a machine (harness.entries.remote_agent): the command prefix that holds the stack
        # to its memory limit in a systemd user scope there ((memory_mb, unit) -> argv); a
        # ``memory_mb`` of 0 sets no scope (the limit is held by the Incus instance the run is
        # in). None here: harness.runtime.memory_limit.argv.
        self.scope_argv = scope_argv
        # What it did, as run events (adapter_control): kept here unless ``emit`` takes them.
        self.records: list[dict] = []
        self.emit = emit or self.records.append
        self.name = name
        self.state = self.work / "state"
        self._dir = Path(tempfile.mkdtemp(prefix="hss-", dir=socket_dir))
        os.chmod(self._dir, 0o700)
        self.relays = {int(p): self._dir / f"p{int(p)}.sock" for p in relays}
        self.egress = Path(egress) if egress is not None else None
        # What is closed with it (its egress gate), each once, after its holder has stopped.
        self.closers: list = []
        self._proc: subprocess.Popen | None = None
        self._events: queue.Queue = queue.Queue()
        self._watch: memory_limit.Watch | None = None
        self._lock = threading.Lock()
        self._closed = False
        self.exited: list[str] = []

    # Returns: The Unix socket that reaches loopback ``port`` of the stack.
    def socket(self, port: int) -> Path:
        return self.relays[int(port)]

    def _spec(self) -> Path:
        self.work.mkdir(parents=True, exist_ok=True)
        self.state.mkdir(exist_ok=True)
        logs = self.work / "logs"
        logs.mkdir(exist_ok=True)
        hosts = self.work / "hosts"
        hosts.write_text(HOSTS, encoding="utf-8")

        def one(s: Step) -> dict:
            return {"name": s.name,
                    "argv": step_argv(s, self.work / "steps" / s.name, hosts),
                    "job": s.job, "port": s.port, "ready_file": s.ready_file,
                    "timeout_s": s.timeout_s, "log": str(logs / f"{s.name}.log")}

        spec = {"steps": [one(s) for s in self.steps], "end": [one(s) for s in self.end],
                "relays": [{"socket": str(p), "port": port} for port, p in self.relays.items()],
                "state": str(self.state)}
        if self.egress is not None:
            from harness.platform.linux import netjail_forward
            from harness.runtime import jail

            spec["egress"] = {"socket": str(self.egress), "forwarder": netjail_forward.__file__,
                              "port": EGRESS_PROXY_PORT, "tcp": jail.WEB_TCP_PORT,
                              "dns": jail.WEB_DNS_PORT}
        path = self.work / "stack.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return path

    def _read(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        for line in self._proc.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                if ev.get("event") == "exited":
                    self.exited.append(str(ev.get("name") or ""))
                    self.emit({"event": "adapter_control", "control": "stack_service_exited",
                               "stack": self.name, "step": ev.get("name"),
                               "code": ev.get("code")})
                self._events.put(ev)
        self._events.put({"event": "gone"})

    # Returns: The next event of the holder, or {"event": "timeout"} after ``wait`` seconds.
    def _next(self, wait: float) -> dict:
        try:
            return self._events.get(timeout=max(0.1, wait))
        except queue.Empty:
            return {"event": "timeout"}

    # Starts the stack and waits until every step is done or ready.
    # Errors: StackError naming the step that failed and why (the stack is torn down then),
    #   or when a memory limit or a container cannot be had here.
    def start(self) -> Stack:
        why = ((memory_limit.problem() if self.memory_mb and self.scope_argv is None else "")
               or container.problem())
        if why:
            raise StackError(why)
        spec = self._spec()
        python = next((p for p in ("/usr/bin/python3", "/usr/local/bin/python3")
                       if os.access(p, os.X_OK)), "")
        if not python:
            raise StackError("no system python3 to hold the stack's network")
        scope: list[str] = []
        if not self.memory_mb and self.scope_argv is None:
            # (Not on another machine, whose kit has no such file.)
            from harness.runtime import jail_scope

            scope = jail_scope.prefix()
        if self.memory_mb:
            unit = memory_limit.unit_name(self.name)
            self._watch = memory_limit.Watch(unit, self.memory_mb)
            scope = (self.scope_argv or memory_limit.argv)(self.memory_mb, unit)
        cmd = [*scope, python, "-I", str(HOLDER), str(spec)]
        with self._lock:
            if not self._closed:
                self._proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env={**subprocess_env(harness_tools=False), **memory_limit.bus_env()},
                    start_new_session=True)
        if self._proc is None:
            # (Closed while this was made ready: what was made for it since goes too.)
            container._rmtree(self.work)
            raise StackError("it was stopped before it started")
        threading.Thread(target=self._read, daemon=True, name="service-stack").start()
        budget = sum(s.timeout_s for s in self.steps) + 30
        deadline = time.monotonic() + budget
        while True:
            ev = self._next(deadline - time.monotonic())
            kind = ev.get("event")
            if kind == "ready":
                break
            if kind in ("up", "done"):
                self.emit({"event": "adapter_control", "control": "stack_step",
                           "stack": self.name, "step": ev.get("name"), "state": kind})
                continue
            why = (f"its step {ev.get('name')} failed: {ev.get('why')}" if kind == "failed"
                   else "it did not start in time" if kind == "timeout"
                   else "it stopped before it was ready")
            self.close()
            raise StackError(why)
        self.emit({"event": "adapter_control", "control": "stack_started", "stack": self.name,
                   "memory_mb": self.memory_mb, "steps": [s.name for s in self.steps]})
        return self

    # Runs the stack's end jobs (exporting what was made), then tears it down.
    # Returns: A line for each end job that failed.
    def finish(self) -> list[str]:
        problems: list[str] = []
        if self._watch is not None:
            self._watch.sample()
        if self._proc is None or self._proc.poll() is not None:
            self.close()
            return ["the stack had already stopped"] if self.end else []
        with contextlib.suppress(OSError, ValueError):
            assert self._proc.stdin is not None
            self._proc.stdin.write(b'{"op": "end"}\n')
            self._proc.stdin.flush()
        deadline = time.monotonic() + sum(s.timeout_s for s in self.end) + STOP_GRACE
        while True:
            ev = self._next(deadline - time.monotonic())
            kind = ev.get("event")
            if kind == "failed":
                problems.append(f"{ev.get('name')}: {ev.get('why')}")
            elif kind == "done":
                self.emit({"event": "adapter_control", "control": "stack_step",
                           "stack": self.name, "step": ev.get("name"), "state": "done"})
            elif kind in ("ended", "gone", "timeout"):
                if kind == "timeout":
                    problems.append("its end jobs did not finish in time")
                break
        self.close()
        return problems

    # Tears the stack down (idempotent): its holder is asked to stop, then ended, every
    # container with it; its scope is stopped; its layers, logs and sockets are removed.
    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        p = self._proc
        if self._watch is not None:
            # Its peak so far (memory.peak), read while its scope is still there.
            self._watch.sample()
        if p is not None:
            with contextlib.suppress(OSError, ValueError):
                assert p.stdin is not None
                p.stdin.close()
            try:
                p.wait(timeout=STOP_GRACE)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    os.killpg(p.pid, 9)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(timeout=10)
        if self._watch is not None:
            info = self._watch.ended()
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                # Whatever might be left in its scope is ended with it.
                subprocess.run([shutil.which("systemctl") or "systemctl", "--user", "stop",
                                f"{self._watch.unit}.scope"], capture_output=True, timeout=20,
                               check=False, env={**subprocess_env(harness_tools=False),
                                                 **memory_limit.bus_env()})
            self.emit({"event": "adapter_control", "control": "stack_stopped",
                       "stack": self.name, "limit_mb": info.get("limit_mb"),
                       "peak_mb": info.get("peak_mb"), "exceeded": bool(info.get("oom"))})
        for close in self.closers:
            with contextlib.suppress(Exception):
                close()
        for sock in self.relays.values():
            with contextlib.suppress(OSError):
                sock.unlink()
        with contextlib.suppress(OSError):
            os.rmdir(self._dir)
        if self.work.exists():
            with contextlib.suppress(Exception):
                container._rmtree(self.work)


# Returns: A new secret for one stack's "{secret}" settings.
def new_secret() -> str:
    return secrets.token_urlsafe(48)
