# harness/specialists/browser_worker.py
# Purpose: The sandboxed browser worker: starts the application, drives Chrome, answers JSON requests.
# Used by: run as a sandboxed subprocess by harness.specialists.browser (WORKER, argv
#   [sys.executable, -I, browser_worker.py, <config>]).

# Runs inside a browser session's bubblewrap sandbox, which browser.worker_argv makes with
# --unshare-net: the application and Chrome share the sandbox's own loopback and have no
# other network interface. main starts nothing unless contained() confirms that from inside.
# A preparation step the session allows reaches Haskap's npm registry proxy only through a
# loopback relay to its Unix socket (deps.Forwarder), stopped when the step ends. A Playwright
# route also aborts and records each http, https, ws or wss request to any host:port other than
# the launch's services on 127.0.0.1 or localhost; it is a second layer, not the confinement.
#
# The worker starts the application's services, drives the installed Chrome through Playwright
# and answers one JSON request per stdin line with one JSON line on stdout. What a check depends
# on is computed here, not taken from a model: whether an assertion held, what the page said,
# its errors and the screenshots. Each step is recorded (steps.json) so a failure can be
# replayed without the model; the trace, console log and screenshots go to the artifacts.

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

# Started with -I (no script directory on sys.path), so the checkout is put on the path by
# hand: the application's environment is built by subprocess_env, which strips credentials.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from harness.runtime import run_control
from harness.runtime.run_env import subprocess_env
from harness.specialists import deps

# How long an assertion waits for what it expects (Playwright's expect
# semantics, ``Session._expect``), unless the session or the environment
# (HASKAP_BROWSER_ASSERT_SECONDS) says otherwise; at most 30 s.
ASSERT_TIMEOUT_S = 5.0
ACTIONS = ("goto", "click", "fill", "press", "select", "check", "hover", "wait_for",
           "screenshot", "viewport", "read", "assert_visible", "assert_text", "assert_url",
           "assert_count", "assert_value", "back", "page_size")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")
# A selector on the value ATTRIBUTE (input[value='x'], [value^=...]): it is
# the value written in the page's HTML, not what the field holds once typed
# into or set by script, so it is no check of a field's contents.
_VALUE_ATTR = re.compile(r"\[\s*value\s*(?:[~|^$*]?=|\])", re.IGNORECASE)
VALUE_ATTR_NOTE = ("The selector's [value...] matches the value attribute written in the page's "
                   "HTML, not what the field holds now (typed, or set by script), so this failure "
                   "does not show that the application is wrong. assert_value checks what a field "
                   "holds.")
# A passed assertion of that kind, where the field was typed into (or set by
# script: what it holds differs from its attribute): it held, but it shows
# nothing about what the field holds, so it is no evidence for a criterion
# (``not_evidence``; harness.decide.completeness).
VALUE_ATTR_WARNING = ("It passed on the field's value attribute in the page's HTML, but the field "
                      "was typed into or changed by script, and the attribute does not follow "
                      "what it holds: the pass does not show what the field holds, and is not "
                      "counted as evidence. assert_value checks what a field holds.")
# Where the attribute test stands: nothing was typed into the field and its
# attribute and current value agree (or it matches no text field at all).
VALUE_ATTR_KEPT = ("Kept as an attribute check: nothing was typed into the field and its value "
                   "attribute is what it holds, so the attribute (a default in the markup) is "
                   "what this checks.")
VALUE_ATTR_NO_FIELD = ("Kept as an attribute check: the selector matches no text field (input or "
                       "textarea), so the value attribute itself is what it tests.")
# The selector without its [value...] parts: the elements it is about.
_VALUE_PART = re.compile(r"\[\s*value\s*(?:[~|^$*]?=\s*(?:\"[^\"]*\"|'[^']*'|[^\]\s]*)\s*[iIsS]?\s*)?\]")
# Each text field among them: its attribute, what it holds, and whether a
# step typed into it (``fill``/``press``/``select`` mark it, below).
_FIELD_ATTRS = ("els => els.filter(e => (e instanceof HTMLInputElement && !['checkbox', 'radio', "
                "'submit', 'button', 'reset', 'image', 'hidden', 'file'].includes(e.type)) || e "
                "instanceof HTMLTextAreaElement).slice(0, 20).map(e => ({field: e.tagName.toLowerCase()"
                " + (e.id ? '#' + e.id : (e.name ? '[name=' + e.name + ']' : '')), attribute: "
                "e.getAttribute('value'), current: e.value, typed: !!e.__haskapTyped}))")
_MARK_TYPED = "els => els.forEach(e => { e.__haskapTyped = true; })"
# What each element a value assertion looks at holds: the current value of an
# input, textarea or select (Playwright's toHaveValue); null for anything else.
_FIELD_VALUES = ("els => els.map(e => (e instanceof HTMLInputElement || e instanceof "
                 "HTMLTextAreaElement || e instanceof HTMLSelectElement) ? e.value : null)")
# An assertion about an element whose selector matched NO element at all
# (``matches`` 0): the target was not found, which says nothing yet about the
# application's behaviour. The page's accessible names and labels at that
# moment are recorded with it (bounded; page content, untrusted), so the
# assertion's author can correct its selector (harness.specialists.selector_fix).
TARGET_KINDS = ("assert_visible", "assert_text", "assert_value")
NAMES_LISTED = 60
NAMES_CHARS = 120
_PAGE_NAMES = """() => {
  const sq = v => String(v || '').replace(/\\s+/g, ' ').trim().slice(0, NAMES_CHARS);
  const byId = id => document.getElementById(id);
  const out = [];
  const els = document.querySelectorAll(
    'button, a[href], input, select, textarea, label, [role], [aria-label], h1, h2, h3, legend');
  for (const el of els) {
    if (out.length >= NAMES_LISTED) break;
    const tag = el.tagName.toLowerCase();
    let label = '';
    const lb = el.getAttribute('aria-labelledby');
    if (lb) label = lb.split(/\\s+/).map(i => (byId(i) || {}).textContent || '').join(' ');
    if (!label && el.id && tag !== 'label') {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) label = l.textContent;
    }
    if (!label && tag !== 'label' && el.closest('label')) label = el.closest('label').textContent;
    const texty = ['button', 'a', 'label', 'h1', 'h2', 'h3', 'legend'].includes(tag)
      || el.getAttribute('role');
    out.push({tag, id: sq(el.id), role: sq(el.getAttribute('role')),
              type: sq(el.getAttribute('type')), aria_label: sq(el.getAttribute('aria-label')),
              label: sq(label), text: texty ? sq(el.textContent) : '',
              placeholder: sq(el.getAttribute('placeholder')),
              for: tag === 'label' ? sq(el.getAttribute('for')) : '',
              visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)});
  }
  return out;
}""".replace("NAMES_CHARS", str(NAMES_CHARS)).replace("NAMES_LISTED", str(NAMES_LISTED))


# Writes obj to stdout as one JSON line and flushes it: stdout is the worker's answer channel.
def _say(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# Removes the registry's Unix socket at path from the sandbox's view (the folder is bound
# read-write, so its name is gone for the host too; the host's proxy keeps only the
# connections already open, and the preparation steps that had them have ended).
# Returns: "" when nothing is left at path (also when it was gone already); else why.
def _close_registry(path: str) -> str:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return f"{path}: {exc.strerror or exc}"
    return f"{path} is still there" if os.path.lexists(path) else ""


# Time limit of each preparation and build step, in seconds.
PHASE_SECONDS = {"prepare": 300, "build": 300}
# How long every service together has to become ready, unless the session
# says otherwise, and how long a stopped service gets before it is killed.
START_SECONDS = 60
STOP_GRACE = 5.0


# Returns a loopback port the kernel reports free (bind to 127.0.0.1:0, then closed) and not
# in taken. The sandbox has its own network namespace, so only the session's processes compete.
def _free_port(taken: set[int]) -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in taken:
            return port


# Sends one GET of path to 127.0.0.1:port and reads at most 64 KiB of the answer.
# Returns: (status, "HTTP <status>") on an answer; (None, why) when nothing listens or it fails.
def probe(port: int, path: str, timeout: float = 2.0) -> tuple[int | None, str]:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path or "/", headers={"User-Agent": "haskap-readiness"})
        r = conn.getresponse()
        r.read(65536)
        return r.status, f"HTTP {r.status}"
    except ConnectionRefusedError:
        return None, "nothing listening"
    except (OSError, http.client.HTTPException) as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:120]}"
    finally:
        conn.close()


# Fills each {port}, {url}, {port:<service>} and {url:<service>} in arg from the ports
# Haskap gave (the own service when none is named; a URL is http://127.0.0.1:<port>).
# Returns: the filled string; a placeholder whose service has no port is left as written.
def _fill(arg: str, own: dict, ports: dict[str, int]) -> str:
    # Returns the port or URL one placeholder match names, or the match itself.
    def one(m: re.Match) -> str:
        name = m.group(2) or own["name"]
        port = ports.get(name)
        if port is None:
            return m.group(0)
        return str(port) if m.group(1) == "port" else f"http://127.0.0.1:{port}"
    return re.sub(r"\{(port|url)(?::([a-z][a-z0-9-]{0,30}))?\}", one, arg)


# Returns the prefix of a service's <NAME>_PORT and <NAME>_URL: upper case, other characters "_".
def _env_name(service: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", service.upper())


# The variable every process of a session is started with, holding the session's random token
# (Session.token): a process whose environment holds it was started from the session, so _sweep
# may end it after the process that started it ended. One that clears its environment cannot be
# shown to be the session's; it ends with the sandbox's PID namespace when the worker exits.
SESSION_ENV = "HASKAP_BROWSER_SESSION"


# Returns: True when /proc/<pid>/environ holds exactly SESSION_ENV=token; False for an empty
#   token or an unreadable environment.
def _carries(pid: int, token: str) -> bool:
    if not token:
        return False
    try:
        env = Path(f"/proc/{int(pid)}/environ").read_bytes()
    except OSError:
        return False
    return f"{SESSION_ENV}={token}".encode() in env.split(b"\0")


# A process the session started (a step or a service), pinned (run_control.pin_child) from its
# start until reap. While it is pinned and not reaped, its pid and the numbers of the process
# group and session it leads cannot be another process's, so every signal to it goes through
# the pin and _sweep may trust those numbers. Without a pin (none could be taken) it is never
# signalled. tree holds what it started, gathered while it ran (run_control.Tree).
class _Owned:
    # Inputs: proc was just started by this process and is not reaped.
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.pin = run_control.pin_child(proc)
        self.tree = run_control.Tree(self.pin[1]) if self.pin else None

    @property
    def pid(self) -> int:
        return self.proc.pid

    # Returns: its exit code once it ended (negative: the signal that ended it), None while it
    #   runs. While it is pinned this reaps nothing (waitid with WNOWAIT).
    def poll(self) -> int | None:
        if self.pin is None or self.proc.returncode is not None:
            return self.proc.poll()
        try:
            got = os.waitid(os.P_PIDFD, self.pin[0], os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except OSError:
            return self.proc.poll()
        if got is None:
            return None
        return got.si_status if got.si_code == os.CLD_EXITED else -got.si_status

    # Returns: poll(), as Popen.returncode reads.
    @property
    def returncode(self) -> int | None:
        return self.poll()

    # Waits up to timeout seconds for it to end; reaps nothing while it is pinned.
    # Returns: True when it ended.
    def wait(self, timeout: float) -> bool:
        if self.pin is None:
            try:
                self.proc.wait(timeout=timeout)
                return True
            except subprocess.TimeoutExpired:
                return False
        return run_control._ended(self.pin[0], max(0.0, timeout))

    # Sends sig to the process group it leads through the pin (run_control.signal_group), to
    # the members left after it ended too; nothing without a pin.
    def signal(self, sig: int) -> None:
        if self.pin is not None:
            run_control.signal_group(self.pin[0], self.pid, sig)

    # Adds what it started (its descendants and its session, while it runs) to tree.
    def gather(self) -> None:
        if self.tree is not None:
            self.tree.gather()

    # Returns: True while it is pinned and still this process's child, not reaped.
    def held(self) -> bool:
        if self.pin is None or self.proc.returncode is not None:
            return False
        try:
            os.waitid(os.P_PIDFD, self.pin[0], os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except OSError:
            return False
        return True

    # Reaps it, waiting up to wait seconds (None: until it ends), then closes the pin; one still
    # running after that keeps its pin.
    def reap(self, wait: float | None = None) -> None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=wait)
        if self.pin is not None and self.proc.returncode is not None:
            os.close(self.pin[0])
            self.pin = None


# Kills (SIGKILL) every process left in the sandbox that is shown to be the session's, including
# one that left its process group (setsid, a daemon) or whose parent ended. A process is the
# session's when one of these holds, checked after a pidfd to it is opened and before the signal
# goes through that pidfd, so a process that took a pid meanwhile is not signalled:
#   - it is in the process group or session of a process in owned that is pinned and not reaped
#     (_Owned.held: the number cannot be another's then);
#   - it is in the tree of a process in owned with the start time gathered there, or in the tree,
#     gathered now, of a child of this worker not in owned (Playwright's driver and what it
#     started), the child pinned by run_control.pin_child first;
#   - its environment holds the session's token (SESSION_ENV=token).
# PID 1, this worker, zombies and every other process are left alone.
# Inputs: owned are the session's steps and services; token is its SESSION_ENV value.
# Returns: how many processes outside the process groups of owned were signalled. Signals nothing
#   and returns 0 unless /proc/1/comm is "bwrap" and this worker's parent is PID 1, that is
#   inside the sandbox's own PID namespace.
# Side effects: signals processes; waits up to 2 s for them to end.
def _sweep(owned=(), token: str = "") -> int:
    try:
        if Path("/proc/1/comm").read_text().strip() != "bwrap" or os.getppid() != 1:
            return 0
    except OSError:
        return 0
    me = os.getpid()
    groups = {o.pid for o in owned}
    held = {o.pid for o in owned if o.held()}
    trees = [o.tree for o in owned if o.tree is not None]
    fds: list[int] = []
    sent: list[tuple[int, int]] = []
    try:
        for name in os.listdir("/proc"):
            st = run_control.proc_stat(int(name)) if name.isdigit() else None
            if st is not None and st["ppid"] == me and int(name) not in groups:
                pin = run_control.pin_child(SimpleNamespace(pid=int(name)))
                if pin is not None:
                    fds.append(pin[0])
                    trees.append(run_control.Tree(pin[1]))
        members: dict[int, str] = {}
        for tree in trees:
            tree.gather()
            members.update(tree.members)
        for name in os.listdir("/proc"):
            pid = int(name) if name.isdigit() else 0
            if pid in (0, 1, me):
                continue
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                continue
            fds.append(fd)
            st = run_control.proc_stat(pid)
            # Read after the pidfd was opened; it still runs afterwards, so what was read is
            # its own.
            if st is None or st["state"] in ("Z", "X") or not (
                    st["pgrp"] in held or st["session"] in held
                    or members.get(pid) == st["start"] or _carries(pid, token)) \
                    or run_control._ended(fd):
                continue
            with contextlib.suppress(ProcessLookupError, PermissionError):
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                sent.append((fd, st["pgrp"]))
        end = time.monotonic() + 2
        for fd, _ in sent:
            run_control._ended(fd, max(0.0, end - time.monotonic()))
    finally:
        for fd in fds:
            os.close(fd)
    return sum(1 for _, group in sent if group not in groups)


# One browser session inside the sandbox: the services' ports, their prepare, build and start
# steps and readiness, then Chrome, its page, and every action and assertion. main creates it
# from the configuration browser.open_session builds, calls start once, do once per request
# and close at the end. phases records each step; failure holds the first that failed.
class Session:
    # Reads the session's configuration; nothing starts until start.
    # Side effects: creates the artifacts' screenshots directory.
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.services: list[dict] = list(cfg.get("services") or [])
        self.ports: dict[str, int] = {}
        opened = cfg.get("open") or {}
        self.open_service = opened.get("service") or (self.services[0]["name"] if self.services else "")
        self.open_path = opened.get("path") or "/"
        self.port = 0
        self.base = ""
        self.art = Path(cfg["artifacts"])
        (self.art / "screenshots").mkdir(parents=True, exist_ok=True)
        self.steps: list[dict] = []
        self.assertions: list[dict] = []
        self.shots: list[dict] = []
        self.console: list[str] = []
        self.page_errors: list[str] = []
        self.blocked: list[str] = []
        self._seen = {"console": 0, "errors": 0, "blocked": 0}
        self.procs: dict[str, _Owned] = {}
        # The steps run (prepare, build), reaped: what each started while it ran is kept for
        # _sweep.
        self.done: list[_Owned] = []
        # Every process the session starts carries it (SESSION_ENV).
        self.token = run_control.new_token()
        self.logs: dict[str, object] = {}
        self.ready: dict[str, dict] = {}
        self.phases: list[dict] = []
        self.failure: dict | None = None
        self.stopped: dict = {}

    # ------------------------------------------------------------ start / stop

    # Returns a step's log file name: app-<service>.log for the start and <step>-<service>.log
    # for the others.
    def _log_name(self, step: str, service: str) -> str:
        return f"{'app' if step == 'start' else step}-{service}.log"

    # Returns the explicit base environment of the application's steps: PATH (the run's
    # environment first, then this worker's PATH), HOME, TMPDIR, LANG, HOST, pip settings, the
    # session's token (SESSION_ENV), and VIRTUAL_ENV and uv's settings where given. Nothing else
    # of the worker's environment is passed.
    def _base(self) -> dict:
        # The application's own environment: the machine's tools, not the
        # harness's (``harness_tools=False`` where it is used), behind the
        # run's own environment when it has one, so `python` and `python3`
        # are the run's, with what its agents and Haskap installed in it, as
        # its checks had them.
        front = [str(p) for p in self.cfg.get("path_front") or []]
        out = {"PATH": os.pathsep.join([*front, os.environ.get("PATH", "/usr/bin:/bin")]),
               "HOME": os.environ.get("HOME", "/tmp"),
               "TMPDIR": "/tmp", "LANG": "C.UTF-8", "HOST": "127.0.0.1",
               "PIP_NO_CACHE_DIR": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
               SESSION_ENV: self.token}
        if self.cfg.get("virtual_env"):
            out["VIRTUAL_ENV"] = str(self.cfg["virtual_env"])
        if self.cfg.get("uv"):
            # `pip` / `python3 -m pip` in the run's environment are uv's pip
            # (harness.runtime.run_python); the session has no writable cache
            # and no network but the registry's.
            out.update(HASKAP_UV=str(self.cfg["uv"]), UV_NO_CACHE="1",
                       UV_PYTHON_DOWNLOADS="never", UV_NO_PROGRESS="1")
        return out

    # Returns the variables a service is given: <NAME>_PORT and <NAME>_URL of every service with
    # a port, and its own port under its port_env (PORT by default). HOST comes from _base.
    def _service_env(self, svc: dict) -> dict:
        out = {}
        for s in self.services:
            p = self.ports.get(s["name"])
            if p:
                out[f"{_env_name(s['name'])}_PORT"] = str(p)
                out[f"{_env_name(s['name'])}_URL"] = f"http://127.0.0.1:{p}"
        out[svc.get("port_env") or "PORT"] = str(self.ports.get(svc["name"], 0))
        return out

    # Returns a step's environment: _base plus extra, through run_env.subprocess_env with
    # harness_tools=False (credentials stripped, the harness's own tools taken off PATH, the
    # step's <cwd>/.venv/bin first when it exists, cwd first on PYTHONPATH).
    def _subprocess_env(self, extra: dict | None = None, cwd: str | None = None) -> dict:
        return subprocess_env(base={**self._base(), **(extra or {})}, cwd=cwd or self.cfg["app_dir"],
                              harness_tools=False)

    # Returns a service's working directory: its cwd under the application copy.
    def _cwd(self, svc: dict) -> str:
        return str(Path(self.cfg["app_dir"]) / (svc.get("cwd") or "."))

    # Returns a step's argv with its placeholders filled (_fill); a leading python becomes
    # python3 when the step's PATH has no python.
    def _argv(self, svc: dict, argv: list[str]) -> list[str]:
        out = [_fill(a, svc, self.ports) for a in argv]
        if out and out[0] == "python" and not shutil.which("python", path=self._subprocess_env()["PATH"]):
            # A run without an environment of its own has the computer's
            # python3 and no `python` (the launch's environment says so).
            out[0] = "python3"
        return out

    # Returns how a service starts: for a static one, Haskap's interpreter running http.server
    # on its port, bound to 127.0.0.1, over its directory; otherwise its declared argv, filled.
    def _start_argv(self, svc: dict) -> list[str]:
        if svc.get("runtime") == "static":
            return [sys.executable, "-I", "-m", "http.server", str(self.ports[svc["name"]]),
                    "--bind", "127.0.0.1", "--directory", self._cwd(svc)]
        return self._argv(svc, svc["argv"])

    # Returns the command as the record names it: "static files in <cwd>" for a static service
    # (when argv is not given), else the shell-quoted argv.
    def _command(self, svc: dict, argv: list[str] | None = None) -> str:
        if argv is None:
            if svc.get("runtime") == "static":
                return f"static files in {svc.get('cwd') or '.'}"
            argv = svc.get("argv") or []
        return " ".join(shlex.quote(a) for a in argv)

    # Returns the versions of node, npm, pnpm and python3 the steps run with, from each one's
    # --version in the step environment; a tool that is missing, fails or exceeds 20 s is left out.
    # Side effects: runs those commands (pnpm from /).
    def toolchain(self, cwd: str | None = None) -> dict:
        out = {}
        for tool, argv in (("node", ["node", "--version"]), ("npm", ["npm", "--version"]),
                           ("pnpm", ["pnpm", "--version"]), ("python3", ["python3", "--version"])):
            try:
                # pnpm's version outside the project: in it, pnpm would load the
                # project's .pnpmfile.cjs, code of the project's, to say it.
                extra = deps.pnpm_environment() if tool == "pnpm" else None
                r = subprocess.run(argv, env=self._subprocess_env(extra, cwd=cwd), capture_output=True,
                                   text=True, check=False, timeout=20,
                                   cwd="/" if tool == "pnpm" else cwd or self.cfg["app_dir"])
                if r.returncode == 0:
                    out[tool] = (r.stdout or r.stderr).strip().split()[-1].lstrip("v")
            except (OSError, subprocess.TimeoutExpired):
                continue
        return out

    # Runs a service's prepare or build step to its end, in its own process group, output to its log.
    # Inputs: name is "prepare" or "build"; svc is one service of the launch.
    # Returns: None when the service has no such step; otherwise phase, command, exit_code (None
    #   after PHASE_SECONDS, 127 when it could not start, 2 when refused), seconds, the log's head
    #   and tail, kind, missing and needs_network (deps.diagnose, for a non-zero exit), service,
    #   and for a preparation its toolchain, lockfile and network setting.
    # Side effects: writes the log; kills the step's process group when it ends or times out.
    #   A pnpm project gets the pinned pnpm's settings; "pnpm install" gets PNPM_INSTALL_FLAGS; a
    #   preparation that runs pnpm inside another command is refused without running. Only a
    #   preparation with a registry socket gets the registry relay (deps.Forwarder), stopped after it.
    def _phase(self, name: str, svc: dict) -> dict | None:
        argv = list(svc.get(name) or [])
        if not argv:
            return None
        t0 = time.time()
        cwd = self._cwd(svc)
        log = self.art / self._log_name(name, svc["name"])
        extra, relay, record = dict(self._service_env(svc)), None, {}
        refused = ""
        if argv[0] == "pnpm" or deps.pnpm_root(Path(self.cfg["app_dir"]), Path(cwd)):
            # A pnpm project (or a workspace's package): the pinned pnpm,
            # never the one its packageManager names.
            extra.update(deps.pnpm_environment())
        if name == "prepare" and argv[0] == "pnpm" and argv[1:2] in (["install"], ["i"]):
            # On its command line, which pnpm takes over the project's own
            # settings (a pnpm-workspace.yaml takes over the environment's):
            # install scripts off, as npm's are, the project's pnpmfile not
            # run, and never another pnpm.
            argv += list(deps.PNPM_INSTALL_FLAGS)
        elif name == "prepare" and deps.runs_pnpm_inside(argv):
            refused = ("Haskap runs pnpm in a preparation only as the step itself (pnpm install "
                       "--frozen-lockfile), where it turns install scripts and the project's "
                       "pnpmfile off; not inside another command\n")
        if name == "prepare":
            record = {"toolchain": self.toolchain(cwd),
                      "lockfile": deps.lockfile(Path(self.cfg["app_dir"]), Path(cwd)),
                      "network": self.cfg.get("network") or "none"}
            if self.cfg.get("registry_socket"):
                relay = deps.Forwarder(self.cfg["registry_socket"])
                extra.update(deps.npm_environment(relay.port))
            else:
                # No network here: npm fails at once instead of retrying an
                # unreachable registry for a minute or more per request.
                extra["npm_config_fetch_retries"] = "0"
        command = self._command(svc, argv)
        try:
            with open(log, "w", encoding="utf-8") as fh:
                proc = None
                if refused:
                    fh.write(refused)
                else:
                    try:
                        proc = _Owned(subprocess.Popen(
                            self._argv(svc, argv), cwd=cwd, env=self._subprocess_env(extra, cwd),
                            stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            start_new_session=True))
                    except OSError as exc:
                        fh.write(f"{argv[0]}: could not be started: {exc.strerror or exc}\n")
                code = (2 if refused else 127) if proc is None else None
                if proc is not None:
                    # Signalled through its pin only, reaped last: until then its group's
                    # number is its own.
                    if proc.wait(PHASE_SECONDS[name]):
                        code = proc.poll()
                    else:
                        proc.gather()
                        proc.signal(signal.SIGKILL)
                        proc.wait(5)
                    # Whatever the step left running in its group.
                    proc.signal(signal.SIGKILL)
                    proc.reap(5)
                    self.done.append(proc)
        finally:
            if relay is not None:
                relay.stop()
        tail = deps.head_and_tail(log.read_text(errors="replace"))
        found = deps.diagnose(tail) if code != 0 else {"kind": "", "missing": [], "needs_network": False}
        out = {"phase": name, "command": command, "exit_code": code,
               "seconds": round(time.time() - t0, 1), "log": tail, **record,
               "kind": "timed_out" if code is None else found["kind"], "missing": found["missing"],
               "needs_network": found["needs_network"], "service": svc["name"]}
        return out

    # Returns how a service's readiness is judged: "http" (2xx or 3xx on its ready_path) when it
    # declares one, else "http_any" (any HTTP answer on /).
    def _ready_kind(self, svc: dict) -> str:
        return "http" if svc.get("ready_path") else "http_any"

    # Probes svc every 0.25 s (any HTTP answer, or 2xx/3xx on ready_path, as _ready_kind says)
    # until it is ready, its process exits, or deadline (epoch seconds) passes.
    # Returns: ("", the probe's record) when ready; else (why, detail): the last probe answer and,
    #   after an exit, its exit code.
    def _wait_ready(self, svc: dict, deadline: float) -> tuple[str, dict]:
        name, port = svc["name"], self.ports[svc["name"]]
        proc = self.procs[name]
        kind, path = self._ready_kind(svc), svc.get("ready_path") or "/"
        last, t0 = "nothing listening", time.time()
        while True:
            if proc.poll() is not None:
                return (f"service {name!r} exited with code {proc.returncode} before it was ready"
                        f" ({path} on port {port}: {last})"), {"last": last, "exited": proc.returncode}
            status, last = probe(port, path)
            if status is not None and (kind == "http_any" or 200 <= status < 400):
                return "", {"kind": kind, "url": f"http://127.0.0.1:{port}{path}",
                            "status": status, "seconds": round(time.time() - t0, 1)}
            if time.time() >= deadline:
                break
            time.sleep(0.25)
        seconds = float(self.cfg.get("start_seconds") or START_SECONDS)
        if kind == "http" and last.startswith("HTTP "):
            why = (f"service {name!r} answered {path} with {last} instead of a 2xx or 3xx "
                   f"within {seconds:.0f}s")
        else:
            why = (f"service {name!r} did not answer {path} on the port Haskap gave it "
                   f"({svc.get('port_env') or 'PORT'}={port}) within {seconds:.0f}s: {last}")
        return why, {"last": last}

    # Starts the session: gives each service its fixed_port or a free port, runs every service's
    # prepare step, then every service's build step, starts every service, waits until each is
    # ready, then starts headless Chrome unless the configuration says browser False.
    # Returns: "" when everything started; else the reason of the first failure (self.failure).
    # Errors: through Playwright when Chrome cannot start (main catches it).
    # Side effects: records each step in self.phases; services run in their own process groups
    #   with logs in the artifacts; writes launch.json. With a registry socket, after the last
    #   preparation succeeded, removes that socket (_close_registry; the start fails when it
    #   cannot) before any build, then says {"prepared": true} on stdout once when a
    #   preparation ran, so the host stops the registry (a failed preparation is said as the
    #   failure). The browser context
    #   blocks service workers and downloads, sends every request through route, and is traced.
    def start(self) -> str:
        self.phases = []
        self.failure = None
        taken: set[int] = set()
        for svc in self.services:
            port = int(svc.get("fixed_port") or 0) or _free_port(taken)
            taken.add(port)
            self.ports[svc["name"]] = port
        self.port = self.ports.get(self.open_service, 0)
        self.base = f"http://127.0.0.1:{self.port}"
        # Every service's preparation before any build: the registry is there for each of
        # them, and the host is told once that it can stop it.
        for name in ("prepare", "build"):
            if name == "build" and self.cfg.get("registry_socket"):
                # The registry's socket is removed here, inside the sandbox, before any
                # build: from now on the builds and the servers have no way to the
                # registry, however late the host stops it.
                why = _close_registry(self.cfg["registry_socket"])
                if why:
                    self.failure = {"phase": "prepare", "kind": "registry_not_closed", "log": why}
                    return f"The package registry could not be closed before the build: {why}"
                if any(p["phase"] == "prepare" for p in self.phases):
                    # The host stops the registry now.
                    _say({"prepared": True})
            for svc in self.services:
                ran = self._phase(name, svc)
                if ran is None:
                    continue
                self.phases.append({k: v for k, v in ran.items() if k != "log"})
                if ran["exit_code"] != 0:
                    self.failure = ran
                    what = {"prepare": "Dependency preparation", "build": "The build"}[name]
                    what += f" of service {svc['name']!r}"
                    code = ("timed out after " + str(PHASE_SECONDS[name]) + "s" if ran["exit_code"] is None
                            else f"exited with code {ran['exit_code']}")
                    return (f"{what} ({ran['command']}) {code}"
                            + (". Not available: " + ", ".join(ran["missing"]) if ran["missing"] else "")
                            + (". It tried to reach the network, which this sandbox does not have"
                               if ran["needs_network"] else "")
                            + (f". Its output ended with:\n{ran['log'][-1500:]}" if ran["log"].strip() else ""))
        deadline = time.time() + float(self.cfg.get("start_seconds") or START_SECONDS)
        started: dict[str, float] = {}
        for svc in self.services:
            cwd = self._cwd(svc)
            log = open(self.art / self._log_name("start", svc["name"]), "w", encoding="utf-8")  # noqa: SIM115
            self.logs[svc["name"]] = log
            started[svc["name"]] = time.time()
            try:
                self.procs[svc["name"]] = _Owned(subprocess.Popen(
                    self._start_argv(svc), cwd=cwd,
                    env=self._subprocess_env({**self._service_env(svc), **(
                        deps.pnpm_environment()
                        if deps.pnpm_root(Path(self.cfg["app_dir"]), Path(cwd)) else {})}, cwd),
                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    start_new_session=True))
            except OSError as exc:
                log.write(f"{svc['argv'][0] if svc['argv'] else 'the service'}: could not be "
                          f"started: {exc.strerror or exc}\n")
                log.flush()
                return self._start_failed(svc, f"service {svc['name']!r} could not be started: "
                                               f"{exc.strerror or exc}", {}, started, exit_code=127)
        for svc in self.services:
            why, got = self._wait_ready(svc, deadline)
            if why:
                return self._start_failed(svc, why, got, started)
            self.ready[svc["name"]] = got
            rec = {"phase": "start", "command": self._command(svc),
                   "exit_code": None, "seconds": round(time.time() - started[svc["name"]], 1),
                   "ready": True, "service": svc["name"], "port": self.ports[svc["name"]],
                   "probe": got}
            self.phases.append(rec)
        (self.art / "launch.json").write_text(json.dumps({
            "services": [{"name": s["name"], "port": self.ports[s["name"]],
                          "url": f"http://127.0.0.1:{self.ports[s['name']]}",
                          "ready": self.ready.get(s["name"], {})} for s in self.services],
            "open": self.base + self.open_path}, indent=1))
        if not self.cfg.get("browser", True):
            return ""
        from playwright.sync_api import sync_playwright

        # Playwright's driver and Chrome carry the token too (_sweep).
        os.environ[SESSION_ENV] = self.token
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(channel="chrome", headless=True, timeout=30_000)
        w, h = self.cfg.get("viewport") or [1280, 800]
        # A scale above 1 renders more pixels per page pixel: the visual
        # inspector's tiles are captured that way so a closer view of one has
        # detail the tile did not show. Layout is in page pixels either way.
        self.ctx = self.browser.new_context(viewport={"width": int(w), "height": int(h)},
                                            device_scale_factor=float(self.cfg.get("scale") or 1),
                                            service_workers="block", accept_downloads=False)
        self.ctx.set_default_timeout(int(self.cfg.get("action_timeout_ms", 10_000)))
        self.ctx.set_default_navigation_timeout(20_000)
        # Every service of the launch, and nothing else.
        allowed = {f"{host}:{p}" for p in self.ports.values() for host in ("127.0.0.1", "localhost")}

        # Playwright route handler: aborts an http, https, ws or wss request whose host:port is not
        # in allowed (a URL without an explicit port included) and records its URL, cut to 300
        # characters, in self.blocked; continues every other request, other schemes included.
        def route(r):
            from urllib.parse import urlsplit
            u = urlsplit(r.request.url)
            if u.scheme in ("http", "https", "ws", "wss") and f"{u.hostname}:{u.port}" not in allowed:
                self.blocked.append(r.request.url[:300])
                return r.abort("blockedbyclient")
            return r.continue_()
        self.ctx.route("**/*", route)
        self.ctx.tracing.start(screenshots=True, snapshots=True, sources=False)
        self.page = self.ctx.new_page()
        self.page.on("console", lambda m: self.console.append(f"{m.type}: {m.text}"[:2000]))
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)[:2000]))
        return ""

    # Records why a service did not start or become ready as self.failure, and in self.phases:
    # phase "ready" when it answered HTTP but not as required (else "start"), command, exit code,
    # seconds, the start log's last 1500 characters and deps.diagnose's reading of them, service,
    # port, ready_path, probe and reason.
    # Returns: why, followed by the log's tail when there is one.
    def _start_failed(self, svc: dict, why: str, got: dict, started: dict,
                      exit_code: int | None = None) -> str:
        log = self.logs.get(svc["name"])
        if log is not None:
            with contextlib.suppress(OSError, ValueError):
                log.flush()
        tail = ""
        with contextlib.suppress(OSError):
            tail = (self.art / self._log_name("start", svc["name"])).read_text(errors="replace")[-1500:]
        found = deps.diagnose(tail)
        proc = self.procs.get(svc["name"])
        answered = bool(got.get("last", "").startswith("HTTP "))
        self.failure = {"phase": "ready" if answered else "start",
                        "command": self._command(svc),
                        "exit_code": exit_code if exit_code is not None else (proc.poll() if proc else None),
                        "seconds": round(time.time() - started.get(svc["name"], time.time()), 1),
                        "log": tail, "kind": found["kind"], "missing": found["missing"],
                        "needs_network": found["needs_network"], "service": svc["name"],
                        "port": self.ports.get(svc["name"]),
                        "ready_path": svc.get("ready_path") or "", "probe": got, "reason": why}
        self.phases.append({k: v for k, v in self.failure.items() if k != "log"})
        return why + (f". Its output ended with:\n{tail}" if tail.strip() else "")

    # Ends the session: saves the trace (trace.zip), closes the browser, stops every service
    # (_stop_app) and, for a session with a browser, writes steps.json, assertions.json and
    # console.log (console, page errors, blocked requests) to the artifacts.
    # Returns: the session's record: ok, op "close", step count, phases, assertions, screenshots,
    #   console errors, page errors, blocked requests and what _stop_app stopped.
    def close(self) -> dict:
        # Each step is attempted whatever the one before did: the record
        # written below is what matters.
        with contextlib.suppress(Exception):
            self.ctx.tracing.stop(path=str(self.art / "trace.zip"))
        for obj in ("ctx", "browser"):
            with contextlib.suppress(Exception):
                getattr(self, obj).close()
        with contextlib.suppress(Exception):
            self.pw.stop()
        self._stop_app()
        if self.cfg.get("browser", True):
            # A launch check has no page: nothing of a browser to record.
            (self.art / "steps.json").write_text(json.dumps(self.steps, indent=1))
            (self.art / "assertions.json").write_text(json.dumps(self.assertions, indent=1))
            (self.art / "console.log").write_text("\n".join(self.console + [
                f"pageerror: {e}" for e in self.page_errors] + [f"blocked: {u}" for u in self.blocked]))
        return {"ok": True, "op": "close", "steps": len(self.steps), "phases": self.phases,
                "assertions": self.assertions, "screenshots": self.shots,
                "console_errors": [c for c in self.console if c.startswith("error:")],
                "page_errors": list(self.page_errors), "blocked": list(self.blocked),
                "stopped": self.stopped}

    # Stops every service: SIGTERM to each live one's process group, up to STOP_GRACE seconds to
    # end, then SIGKILL to every service's group and _sweep for what is left of the session's
    # processes, a service's that left its group included. Every signal goes through a service's
    # pin (_Owned); the services are reaped only after the sweep.
    # Side effects: sets self.stopped (services, killed_after_grace, left_their_group), closes the
    #   logs and empties self.procs.
    def _stop_app(self) -> None:
        procs = list(self.procs.values())
        for p in procs:
            p.gather()
        live = {n: p for n, p in self.procs.items() if p.poll() is None}
        for p in live.values():
            p.signal(signal.SIGTERM)
        deadline = time.time() + STOP_GRACE
        while time.time() < deadline and any(p.poll() is None for p in live.values()):
            for p in live.values():
                p.gather()        # what it starts while stopping, too
            time.sleep(0.05)
        killed = sorted(n for n, p in live.items() if p.poll() is None)
        for p in procs:
            p.gather()
            # The group too when the leader ended: its children may not have.
            p.signal(signal.SIGKILL)
        for p in procs:
            p.wait(5)
        left = _sweep([*self.done, *procs], self.token)
        for p in procs:
            p.reap(5)
        self.stopped = {"services": sorted(self.procs), "killed_after_grace": killed,
                        "left_their_group": left}
        for log in self.logs.values():
            with contextlib.suppress(Exception):
                log.close()
        self.procs = {}

    # ------------------------------------------------------------ actions

    # Returns the items added to a list (console, errors or blocked) since the last call for key.
    def _new(self, key: str, items: list) -> list:
        n = self._seen[key]
        self._seen[key] = len(items)
        return items[n:]

    # Returns path on the opened service's base URL.
    # Errors: ValueError when path does not start with "/", so goto reaches no other origin.
    def _url(self, path: str) -> str:
        path = str(path or "/")
        if not path.startswith("/"):
            raise ValueError("give a path on the application, starting with /")
        return self.base + path

    # Records an assertion under the next id (A1, A2, ...) and returns it.
    def _assert(self, kind: str, passed: bool, **detail) -> dict:
        a = {"id": f"A{len(self.assertions) + 1}", "kind": kind, "passed": bool(passed), **detail}
        self.assertions.append(a)
        return a

    # Returns how long an assertion waits, in seconds: the session's assert_timeout, else
    # HASKAP_BROWSER_ASSERT_SECONDS, else (or when the value is not a number) ASSERT_TIMEOUT_S,
    # held to 0..30.
    def _timeout(self) -> float:
        raw = self.cfg.get("assert_timeout") or os.environ.get("HASKAP_BROWSER_ASSERT_SECONDS") or ""
        try:
            got = float(raw)
        except (TypeError, ValueError):
            got = ASSERT_TIMEOUT_S
        return min(max(got, 0.0), 30.0)

    # Calls check until it holds or the assertion timeout (_timeout) passes, waiting up to 100 ms
    # between tries as Playwright's expect does: a page still settling after a click is judged once
    # it has settled, and a condition that never holds fails at the timeout.
    # Inputs: check returns (holds, what was found); an exception from it counts as a failed look.
    # Returns: (holds, the last thing found, {attempts, elapsed_ms, timeout_s}).
    def _expect(self, check) -> tuple[bool, object, dict]:
        limit, t0, attempts = self._timeout(), time.monotonic(), 0
        while True:
            attempts += 1
            try:
                ok, actual = check()
            except Exception as exc:  # noqa: BLE001 - a selector that errors is a failed look
                ok, actual = False, f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
            waited = time.monotonic() - t0
            if ok or waited >= limit:
                return bool(ok), actual, {"attempts": attempts, "elapsed_ms": int(waited * 1000),
                                          "timeout_s": limit}
            self.page.wait_for_timeout(min(100, max(1, int((limit - waited) * 1000))))

    # Marks the elements sel matches as typed into, for _value_attr: a property on the element,
    # not an attribute, so the page's markup and styles do not see it. Errors are ignored.
    def _typed(self, sel: str) -> None:
        with contextlib.suppress(Exception):
            self.page.locator(sel).evaluate_all(_MARK_TYPED)

    # Returns a locator of the visible elements sel matches (Playwright's visibility filter), so a
    # hidden first match (an <option> in a closed list) does not hide a visible one.
    def _visible(self, sel: str):
        return self.page.locator(sel).filter(visible=True)

    # Checks what a form field holds now (the current value of an input, textarea or select, as
    # Playwright's toHaveValue reads it) against req's value exactly (every space counts) or its
    # contains as a substring. Any visible match that holds it satisfies it, waited for (_expect).
    # Returns: the recorded assertion: expected, actual, the values seen, matches, a note on a
    #   spacing-only difference or on matches that are not form fields, and _expect's timing.
    # Errors: ValueError when both or neither of value and contains are given, or contains is empty.
    def _assert_value(self, req: dict, sel: str) -> dict:
        exact = req.get("value") is not None
        if exact == (req.get("contains") is not None):
            raise ValueError("assert_value takes value (what the field must hold exactly) or "
                             "contains (text the field must hold), one of them")
        want = str(req["value"] if exact else req["contains"])
        if not exact and not want:
            raise ValueError("assert_value's contains needs some text; to check an empty field, "
                             "give value as an empty string")

        # Returns (whether a visible match holds the wanted value, {hit, the string values,
        # number of visible matches}).
        def value_check():
            vals = self._visible(sel).evaluate_all(_FIELD_VALUES)
            fields = [v for v in vals if isinstance(v, str)]
            hit = next((v for v in fields if (v == want if exact else want in v)), None)
            return hit is not None, {"hit": hit, "fields": fields, "visible": len(vals)}

        ok, seen, how = self._expect(value_check)
        detail: dict = {"match": "exact" if exact else "contains"}
        if isinstance(seen, dict):
            fields = seen["fields"]
            detail["values"] = [v[:500] for v in fields[:20]]
            if ok:
                actual = seen["hit"]
            elif fields:
                actual = fields[0] if len(fields) == 1 else " | ".join(fields)
                squeezed = " ".join(want.split())
                if exact and any(" ".join(v.split()) == squeezed for v in fields):
                    detail["note"] = ("The field holds the same text with different spacing; "
                                      "an exact value compares every space.")
            elif seen["visible"]:
                actual = "no input, textarea or select among the visible matches"
                detail["note"] = ("The visible matches are not form fields, so they hold no "
                                  "value; use assert_text for an element's text.")
            else:
                actual = "no visible match"
        else:   # the look itself failed (a selector that does not parse)
            actual = str(seen or "")
        return self._assert("assert_value", ok, selector=sel, expected=want,
                            actual=str(actual)[:500], matches=self.page.locator(sel).count(),
                            **detail, **how)

    # Judges an assertion whose selector tests the value attribute, passed or failed, and records
    # the verdict in a["value_attr"]: "warning" when a text field it is about was typed into or
    # holds other than its attribute (a pass then gets not_evidence and a note), "kept" when none
    # did or it matches no text field, "unknown" when the fields cannot be read.
    # Side effects: updates a in place; the selector itself is never rewritten.
    def _value_attr(self, a: dict, sel: str) -> None:
        base = _VALUE_PART.sub("", sel).strip()
        if not base or base[-1] in " >+~,":
            base = (base + " *").strip() if base else "input, textarea"
        try:
            fields = self.page.locator(base).evaluate_all(_FIELD_ATTRS)
        except Exception as exc:  # noqa: BLE001 - not judged: said so, the assertion counts as it is
            a["value_attr"] = {"verdict": "unknown", "why": f"the fields could not be read "
                               f"({type(exc).__name__})", "fields": []}
            return
        changed = [f for f in fields if f.get("typed")
                   or (f.get("attribute") or "") != (f.get("current") or "")]
        if not fields:
            verdict, why = "kept", VALUE_ATTR_NO_FIELD
        elif changed:
            verdict, why = "warning", VALUE_ATTR_WARNING
        else:
            verdict, why = "kept", VALUE_ATTR_KEPT
        a["value_attr"] = {"verdict": verdict, "why": why,
                           "fields": [{k: (str(v)[:200] if isinstance(v, str) else v)
                                       for k, v in f.items()} for f in fields[:10]]}
        if verdict == "warning" and a["passed"]:
            a["not_evidence"] = True
            a["note"] = (a["note"] + " " if a.get("note") else "") + VALUE_ATTR_WARNING

    # Returns the page's accessible names and labels now (_PAGE_NAMES): at most NAMES_LISTED
    # elements with only their non-empty fields; [] when the page cannot be read.
    def _page_names(self) -> list[dict]:
        try:
            got = self.page.evaluate(_PAGE_NAMES)
        except Exception:  # noqa: BLE001 - a page that cannot be read: none
            return []
        return [{k: v for k, v in e.items() if v not in ("", None)}
                for e in (got or [])[:NAMES_LISTED] if isinstance(e, dict)]

    # Runs one browser action and records it as a step.
    # Inputs: req["op"] is one of ACTIONS, with that action's arguments; goto takes a path on the
    #   opened service only (_url).
    # Returns: the answer: ok, op, result, the assertion, screenshot or page size where the action
    #   made one, the page's url and title, and the console errors, page errors and blocked requests
    #   since the previous action. An unknown op or a failed action is an answer with ok False, not
    #   an exception; a failed assertion action records a failed assertion.
    # Side effects: drives the page; appends the step with gap_ms (the pause since the previous
    #   step, which replays honour); writes screenshots. A failed target assertion whose selector
    #   matched nothing is marked not_found and gets the page's names; one on the value attribute
    #   gets _value_attr's verdict.
    def do(self, req: dict) -> dict:
        op = str(req.get("op") or "")
        if op not in ACTIONS:
            return {"ok": False, "op": op, "result": f"unknown action {op!r}; one of {', '.join(ACTIONS)}"}
        step = {"n": len(self.steps) + 1, "op": op,
                **{k: req[k] for k in ("path", "selector", "text", "key", "value", "count",
                                       "contains", "name", "full_page", "width", "height", "state")
                   if k in req}}
        # The pause before this step since the last one ended: the session's
        # own pace, which every Haskap replay honours (runners.replay).
        last = getattr(self, "_last_end", None)
        step["gap_ms"] = int((time.monotonic() - last) * 1000) if last is not None else 0
        out: dict = {"ok": True, "op": op, "result": ""}
        p = self.page
        sel = str(req.get("selector") or "")
        try:
            if op == "goto":
                resp = p.goto(self._url(req.get("path", "/")), wait_until="load")
                out["result"] = f"HTTP {resp.status if resp else 'no response'}"
            elif op == "back":
                p.go_back()
            elif op == "click":
                p.click(sel)
            elif op == "fill":
                p.fill(sel, str(req.get("text") or ""))
                self._typed(sel)
            elif op == "press":
                (p.press(sel, str(req["key"])) if sel else p.keyboard.press(str(req["key"])))
                if sel:
                    self._typed(sel)
            elif op == "select":
                p.select_option(sel, str(req.get("value") or ""))
                self._typed(sel)
            elif op == "check":
                p.check(sel)
            elif op == "hover":
                p.hover(sel)
            elif op == "wait_for":
                p.wait_for_selector(sel, state=str(req.get("state") or "visible"))
            elif op == "read":
                out["result"] = (p.text_content(sel) or "")[:4000]
            elif op == "viewport":
                w, h = int(req["width"]), int(req["height"])
                if not (240 <= w <= 3840 and 240 <= h <= 2160):
                    raise ValueError("viewport must be 240-3840 by 240-2160")
                p.set_viewport_size({"width": w, "height": h})
            elif op == "screenshot":
                sid = f"S{len(self.shots) + 1}"
                name = _SAFE_NAME.sub("-", str(req.get("name") or sid))[:40]
                path = self.art / "screenshots" / f"{sid}-{name}.png"
                # `clip` is a part of the page in page pixels (a tile); `scale`
                # "css" is one image pixel per page pixel whatever the device
                # scale, "device" is every rendered pixel.
                clip = req.get("clip")
                extra = ({"clip": {k: float(clip[k]) for k in ("x", "y", "width", "height")}}
                         if isinstance(clip, dict) else {})
                p.screenshot(path=str(path), full_page=bool(req.get("full_page") or extra),
                             animations="disabled",
                             scale="device" if req.get("scale") == "device" else "css", **extra)
                vs = p.viewport_size or {}
                shot = {"id": sid, "name": name, "path": str(path), "url": p.url,
                        "viewport": [vs.get("width"), vs.get("height")]}
                if extra:
                    shot["clip"] = [int(extra["clip"][k]) for k in ("x", "y", "width", "height")]
                shot["scale"] = float(self.cfg.get("scale") or 1) if req.get("scale") == "device" else 1.0
                self.shots.append(shot)
                out["screenshot"] = shot
            elif op == "page_size":
                size = p.evaluate("() => [document.documentElement.scrollWidth,"
                                  " document.documentElement.scrollHeight]")
                out["page"] = {"width": int(size[0]), "height": int(size[1])}
                out["result"] = f"{size[0]} by {size[1]} page pixels"
            elif op == "assert_visible":
                # Any visible match satisfies it, waited for (``_expect``).
                ok, _seen, how = self._expect(lambda: (self._visible(sel).count() > 0, None))
                out["assertion"] = self._assert(op, ok, selector=sel, expected="visible",
                                                actual="visible" if ok else "not visible",
                                                matches=p.locator(sel).count(), **how)
            elif op == "assert_text":
                want = " ".join(str(req.get("text") or "").split())

                # Returns (whether a visible match's text contains the wanted text, that text or
                # every visible match's text joined by " | ").
                def text_check():
                    # Over the visible matches, as a person reads them, and as
                    # Playwright's toContainText compares: runs of whitespace
                    # (the markup's line breaks and indentation) are one space.
                    texts = [" ".join(t.split()) for t in self._visible(sel).all_text_contents()]
                    hit = next((t for t in texts if want in t), None)
                    return hit is not None, (hit if hit is not None else " | ".join(texts))

                ok, seen, how = self._expect(text_check)
                out["assertion"] = self._assert(op, ok, selector=sel, expected=str(req.get("text") or ""),
                                                actual=str(seen or "")[:500],
                                                matches=p.locator(sel).count(), **how)
            elif op == "assert_url":
                want = str(req.get("contains") or "")
                ok, actual, how = self._expect(lambda: (want in p.url, p.url))
                out["assertion"] = self._assert(op, ok, expected=want, actual=actual, **how)
            elif op == "assert_count":
                want = int(req.get("count", 0))

                # Returns (whether the selector matches exactly the wanted number, the count).
                def count_check():
                    got = p.locator(sel).count()
                    return got == want, got

                ok, got, how = self._expect(count_check)
                out["assertion"] = self._assert(op, ok, selector=sel, expected=want, actual=got,
                                                **how)
            elif op == "assert_value":
                out["assertion"] = self._assert_value(req, sel)
        except Exception as exc:  # noqa: BLE001 - a failed action is an answer, not a crash
            out.update(ok=False, result=f"{type(exc).__name__}: {str(exc).splitlines()[0][:400]}")
            if op.startswith("assert_"):
                out["assertion"] = self._assert(op, False, selector=sel,
                                                expected=(req.get("value", req.get("contains"))
                                                          if op == "assert_value" else
                                                          req.get("text") or req.get("contains")
                                                          or req.get("count") or "visible"),
                                                actual=out["result"])
        a = out.get("assertion")
        if a is not None and not a["passed"] and a.get("kind") in TARGET_KINDS \
                and a.get("matches") == 0:
            # Not found: what the page offers instead, for the author.
            a["target"] = "not_found"
            a["page_names"] = self._page_names()
        elif a is not None and not a["passed"] and a.get("kind") in TARGET_KINDS \
                and a.get("matches"):
            a["target"] = "found"
        if a is not None and _VALUE_ATTR.search(sel):
            # Passed or failed, what the fields it is about hold is looked at.
            self._value_attr(a, sel)
        if a is not None and not a["passed"] and _VALUE_ATTR.search(sel) and (
                a.get("value_attr") or {}).get("verdict") != "kept":
            # Said beside the failure, so the builder and the reviewer are not
            # led to think the application is wrong; the selector stays as given.
            a["note"] = (a["note"] + " " if a.get("note") else "") + VALUE_ATTR_NOTE
        step["ok"] = out["ok"]
        if "assertion" in out:
            step["assertion"] = out["assertion"]["id"]
        if "screenshot" in out:
            step["screenshot"] = out["screenshot"]["id"]
        with contextlib.suppress(Exception):   # a page that is gone has no title
            out.update(url=p.url, title=p.title()[:200])
        step["url"] = out.get("url", "")
        self.steps.append(step)
        self._last_end = time.monotonic()
        out["console_errors"] = [c for c in self._new("console", self.console) if c.startswith("error")]
        out["page_errors"] = self._new("errors", self.page_errors)
        out["blocked"] = self._new("blocked", self.blocked)
        return out


# Says why this worker is not in the sandbox browser.worker_argv makes, as seen from inside.
# Returns: the reasons; empty when HASKAP_SANDBOX is "1", /proc/1/exe ends in "bwrap" and
#   /proc/net/dev lists no interface but lo. These checks detect a worker started outside that
#   sandbox (by hand, or from a sandbox without --unshare-net); they confine nothing themselves.
def contained() -> list[str]:
    out = []
    if os.environ.get("HASKAP_SANDBOX") != "1":
        out.append("it was not started in Haskap's sandbox")
    try:
        pid1 = os.readlink("/proc/1/exe")
    except OSError:
        pid1 = ""
    if not pid1.endswith("bwrap"):
        out.append(f"PID 1 is {pid1 or 'unreadable'}, not the sandbox")
    try:
        ifaces = [line.split(":")[0].strip()
                  for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
    except OSError:
        ifaces = ["unknown"]
    if any(i != "lo" for i in ifaces):
        out.append("it has a network besides its own loopback")
    return out


# The worker's entry point.
# Inputs: sys.argv[1] is the session's configuration as JSON (browser._sandboxed_worker).
# Returns: the exit code: 3 when contained() finds a problem or the session does not start
#   (after one JSON line saying why, with the services stopped), 0 after close or end of stdin.
# Errors: ValueError through json.loads when the configuration is not JSON.
# Side effects: says {"ready": true, ...} as one JSON line, then answers each stdin line with one
#   JSON line ({"ok": false, "result": "not JSON"} for a line that is not) until {"op": "close"}
#   or the end of stdin, either of which closes the session.
def main() -> int:
    cfg = json.loads(sys.argv[1])
    # Nothing of the application starts unless this is the sandbox.
    problems = contained()
    if problems:
        why = "the browser worker is not confined: " + "; ".join(problems)
        _say({"ready": False, "error": why, "failure": {"phase": "sandbox", "log": why},
              "phases": [], "stopped": {}})
        return 3
    s = Session(cfg)
    try:
        why = s.start()
    except Exception as exc:  # noqa: BLE001 - a session that cannot start says why, and stops
        why = f"the browser session could not start: {type(exc).__name__}: {str(exc)[:300]}"
        s.failure = {"phase": "sandbox", "log": why}
    if why:
        s._stop_app()
        _say({"ready": False, "error": why, "failure": s.failure, "phases": s.phases,
              "stopped": s.stopped})
        return 3
    _say({"ready": True, "base": s.base, "phases": s.phases,
          "services": [{"name": n, "port": p, "ready": s.ready.get(n, {})} for n, p in s.ports.items()]})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            _say({"ok": False, "result": "not JSON"})
            continue
        if req.get("op") == "close":
            _say(s.close())
            return 0
        _say(s.do(req))
    _say(s.close())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
