# harness/runtime/confined_driver.py
# Purpose: Runs a driver script (and the untrusted input it is given) on its interpreter,
#   confined and bounded, and reads its one-line answer.
# Used by: harness.cad.confined (the CAD tools' driver, which re-exports these names),
#   harness.documents.confined (the documents driver), harness.documents.decks and frames (the
#   slide preview and the video frames), harness.voice.transcribe (the voice engine's driver),
#   harness.haskap_agents.workspace (extracting an archive and running a command in Haskap's
#   workspace).
#
# Moved from harness.cad.confined unchanged; the CAD tools' own driver stays there.
# Each run is one new process tree, started through harness.runtime.confine (as the target's
# tests are, harness.runtime.untrusted):
#   * Landlock: it writes only the given writable folders and its own scratch folder; it
#     reads nothing beneath Haskap's data, settings, state and cache folders, the home folder,
#     /tmp and the run's shared places (sandbox.agent_scope: other agents' copies and candidates,
#     the run's records), except what that scope keeps readable, its working folder, the
#     writable and readable folders, the driver's own folders and the interpreter it runs on,
#     and what confine itself loads (harness/runtime and Haskap's interpreter);
#   * seccomp: no network at all;
#   * limits the driver sets on itself before its input runs, which the input cannot raise:
#     CPU seconds, address space, the largest file, no core files; and here: the wall time, and
#     how much output is kept (a run that prints far more is stopped);
#   * on every return, timeout, cancellation or error, the whole tree is stopped: SIGKILL to
#     its process group through the pidfd taken at start, then every process carrying this
#     run's token (a daemon in another session), as harness.runtime.untrusted stops a check.
#     If this process ends first, confine's supervisor (the tree's subreaper) kills the tree.

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path


# The bounds of one run (DEFAULT_LIMITS when none are given).
@dataclass(frozen=True)
class Limits:
    cpu_seconds: int = 120
    memory_mb: int = 4096
    wall_seconds: float = 180.0
    output_bytes: int = 200_000        # of stdout and of stderr, each kept
    file_mb: int = 512                 # the largest file it may write


DEFAULT_LIMITS = Limits()


# A driver run and request run (the CAD tools', harness.cad.confined.cad_driver; the
# documents'; the voice engine's): its files (the first is the driver, the rest are copied
# beside it under the names given), the interpreter and its flags, the further folders it
# reads, what the answer line starts with, and why it cannot run ("" when it can).
@dataclass(frozen=True)
class Driver:
    files: tuple[tuple[Path, str], ...]
    python: Path
    flags: tuple[str, ...]
    shown: tuple[Path, ...]
    mark: str
    name: str = "driver"
    unavailable: str = ""


# What one run gave. stopped is "" (it ended by itself), "cpu", "memory", "wall", "output" or
# "cancelled".
@dataclass
class Result:
    code: int
    stdout: str
    stderr: str
    stopped: str
    seconds: float

    # Returns: One sentence saying how the run ended, for an agent or a record.
    def said(self) -> str:
        return {"cpu": "it was stopped at its CPU time limit",
                "memory": "it ran out of its memory limit",
                "wall": "it was stopped at its time limit",
                "output": "it was stopped: it printed more than its output limit",
                "cancelled": "it was cancelled"}.get(
            self.stopped, f"it ended with exit code {self.code}")


# The CAD tools are not installed (or cannot be confined here); the message says why.
class Unavailable(RuntimeError):
    pass


# Returns: The temporary folders a CAD run may not read: /tmp and this process's own.
def temp_places() -> list[Path]:
    return [Path("/tmp"), Path(tempfile.gettempdir())]


# Returns: (hidden, readable): the places a CAD run may not read (Haskap's own folders, the
#   home folder, /tmp, each in both spellings, and inside a run's sandbox the agents' scope:
#   other agents' copies and candidates, the run's records, sandbox.agent_scope), and what
#   that scope keeps readable beneath them.
def scope() -> tuple[list[str], list[str]]:
    from harness import paths
    from harness.runtime import sandbox

    places = [paths.data_dir(), paths.config_dir(), paths.state_dir(), paths.cache_dir(),
              Path.home(), *temp_places()]
    home = paths.default_home()
    if home is not None:
        places.append(home)
    out = [str(p) for p in places] + [str(Path(p).resolve()) for p in places]
    hidden, keep = sandbox.agent_scope()
    return list(dict.fromkeys([*out, *hidden])), list(keep)


# Returns: The places a CAD run may not read (scope()'s first part).
def hidden_places() -> list[str]:
    return scope()[0]


# Reads a stream to its end on a thread, keeping at most limit bytes.
# State: data (kept bytes), total (bytes read), over (set once total passes 8 * limit).
class _Capped:
    # Starts the reader thread.
    def __init__(self, stream, limit: int, over: threading.Event):
        self.data, self.total, self.limit, self.over = bytearray(), 0, limit, over
        self.thread = threading.Thread(target=self._read, args=(stream,), daemon=True,
                                       name="haskap-cad-output")
        self.thread.start()

    # Reads 64 KiB chunks until EOF; OSError or ValueError (a closed stream) ends it.
    def _read(self, stream) -> None:
        try:
            for chunk in iter(lambda: stream.read(65536), b""):
                self.total += len(chunk)
                room = self.limit - len(self.data)
                if room > 0:
                    self.data += chunk[:room]
                if self.total > 8 * self.limit:
                    self.over.set()
        except (OSError, ValueError):
            pass

    # Returns: The kept text (with a note when more was printed), after waiting up to 10 s.
    def text(self) -> str:
        self.thread.join(timeout=10)
        out = self.data.decode("utf-8", "replace")
        if self.total > len(self.data):
            out += f"\n[{self.total - len(self.data)} more bytes not kept]"
        return out


# Returns: The CAD run's environment: base (subprocess_env's, so without credentials) with its
#   home and temporary folders in scratch, the run's token, the system PATH, no bytecode files,
#   and no PYTHONPATH or VIRTUAL_ENV of Haskap's. Numerical libraries use one thread: their
#   default pools reserve address space beyond the CAD memory limit and can oversubscribe a host.
def _environment(base: dict[str, str], scratch: Path, token: str) -> dict[str, str]:
    from harness.runtime import confine, untrusted

    env = confine.environment(base, scratch)
    env.update({untrusted.CHECK_ENV: token, "PYTHONDONTWRITEBYTECODE": "1",
                "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
                "PATH": "/usr/bin:/bin"})
    env.pop("PYTHONPATH", None)
    env.pop("VIRTUAL_ENV", None)
    return env


# Runs driver (the CAD tools', the documents', the voice engine's) confined.
# Inputs: args follow the driver's path on its command line; cwd is its working folder
#   (readable, writable only when it is in writable); writable are the only folders it may
#   change (besides its scratch); readable are further folders it may read; stdin is sent to
#   it; cancel, when set, stops it at once; on_start, when given, is called with its scratch
#   folder once the driver is there (a caller reads its progress there; nothing else changes).
# Returns: A Result. The CPU, memory and file limits are the driver's to set (request sends
#   them); the wall time, output and cancellation are enforced here.
# Errors: Unavailable when the driver cannot run (driver.unavailable says why) or confinement
#   is unavailable here (nothing runs); OSError through Popen.
# Side effects: Creates and removes a scratch folder (the driver is copied there); stops the
#   whole process tree before returning.
def run(args: list[str], *, cwd: Path, writable: list[Path], readable: list[Path] = (),
        limits: Limits = DEFAULT_LIMITS, stdin: str = "",
        cancel: threading.Event | None = None, driver: Driver, on_start=None) -> Result:
    from harness.runtime import confine, confine_check, run_control, untrusted
    from harness.runtime.run_env import subprocess_env

    if driver.unavailable:
        raise Unavailable(driver.unavailable)
    try:
        confine_check.require_confined("check")
    except confine_check.ConfinementRefused as exc:
        raise Unavailable(str(exc)) from exc
    token = secrets.token_hex(12)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"haskap-{driver.name}-",
                                     ignore_cleanup_errors=True) as tmp:
        scratch = Path(tmp)
        for src, name in driver.files:
            shutil.copyfile(src, scratch / name)
        script = scratch / driver.files[0][1]
        if on_start is not None:
            # Where the driver works, for a caller that shows its progress (it only reads there).
            with contextlib.suppress(Exception):
                on_start(scratch)
        for p in writable:
            Path(p).mkdir(parents=True, exist_ok=True)
        allowed = [*(Path(p) for p in writable), scratch]
        # confine.py finishes starting it after the restriction (its network supervisor),
        # on Haskap's own interpreter.
        hidden, keep = scope()
        shown = [Path(cwd), *allowed, *(Path(p) for p in readable), *(Path(p) for p in keep),
                 *driver.shown, confine.CONFINE_PY.parent, Path(sys.prefix),
                 Path(sys.base_prefix)]
        argv = confine.command([str(driver.python), *driver.flags, str(script), *args], allowed,
                               net=confine.NONE, hidden=hidden,
                               readable=[str(p) for p in dict.fromkeys(shown) if Path(p).exists()],
                               parent=os.getpid())
        proc = subprocess.Popen(argv, cwd=str(cwd),
                                env=_environment(subprocess_env(harness_tools=False), scratch,
                                                 token),
                                stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
        pinned = run_control.pin_child(proc)
        pin = pinned[0] if pinned is not None else None
        over = threading.Event()
        out = _Capped(proc.stdout, limits.output_bytes, over)
        err = _Capped(proc.stderr, limits.output_bytes, over)
        stopped = ""
        try:
            if stdin:
                try:
                    proc.stdin.write(stdin.encode())
                except OSError:
                    pass
            proc.stdin.close()
            deadline = started + limits.wall_seconds
            while proc.poll() is None:
                if cancel is not None and cancel.is_set():
                    stopped = "cancelled"
                    break
                if over.is_set():
                    stopped = "output"
                    break
                if time.monotonic() > deadline:
                    stopped = "wall"
                    break
                # Blocks until it ends or this long (the cancel and output events are
                # looked at between): 4 wake-ups a second, where 20 cost a core's share.
                try:
                    proc.wait(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            # Whatever it started goes with it: the group, then every process with the token.
            untrusted._stop(proc, token, pin)
            if pin is not None:
                os.close(pin)
        stdout, stderr = out.text(), err.text()
    code = proc.returncode if proc.returncode is not None else -9
    if not stopped:
        stopped = _why(code, stderr)
    return Result(code=code, stdout=stdout, stderr=stderr, stopped=stopped,
                  seconds=round(time.monotonic() - started, 3))


# Returns: How a run that ended by itself was stopped: "cpu" (SIGXCPU or SIGKILL past the
#   CPU limit), "output" (SIGXFSZ: a file past its limit), "memory" (MemoryError or
#   std::bad_alloc), else "".
def _why(code: int, stderr: str) -> str:
    import signal

    if code in (-signal.SIGXCPU, 128 + signal.SIGXCPU):
        return "cpu"
    if code in (-signal.SIGXFSZ, 128 + signal.SIGXFSZ):
        return "output"
    if code != 0 and ("MemoryError" in stderr or "bad_alloc" in stderr
                      or "Cannot allocate memory" in stderr):
        return "memory"
    return ""


# Sends one request to the driver (run) and reads its answer.
# Inputs: req is the driver's request (op, source or steps, out, ...); the rest as for run
#   (driver's answer line starts with its mark).
# Returns: The driver's answer dict with "run": {"stopped", "seconds", "code", "said"}; when it
#   gave none (it was stopped, crashed or the source ended the process), {"ok": False,
#   "error": <how it ended and the last lines of its output>, "run": ...}.
# Errors: Unavailable through run.
def request(req: dict, *, cwd: Path, writable: list[Path], readable: list[Path] = (),
            limits: Limits = DEFAULT_LIMITS, cancel: threading.Event | None = None,
            driver: Driver, on_start=None) -> dict:
    import json

    limits = limits or DEFAULT_LIMITS
    res = run([], cwd=cwd, writable=writable, readable=readable, limits=limits,
              stdin=json.dumps({**req, "limits": [limits.cpu_seconds, limits.memory_mb,
                                                 limits.file_mb]}), cancel=cancel,
              driver=driver, on_start=on_start)
    info = {"stopped": res.stopped, "seconds": res.seconds, "code": res.code, "said": res.said()}
    line = next((ln for ln in reversed(res.stdout.splitlines()) if ln.startswith(driver.mark)), "")
    if line and not res.stopped:
        try:
            got = json.loads(line[len(driver.mark):])
        except ValueError:
            got = None
        if isinstance(got, dict):
            return {**got, "run": info}
    tail = " | ".join((res.stderr or res.stdout).strip().splitlines()[-6:])[-800:]
    what = "The CAD run" if driver.name == "cad" else "It"
    return {"ok": False, "error": f"{what} gave no answer: {res.said()}"
            + (f". Its last output: {tail}" if tail else "."), "run": info}
