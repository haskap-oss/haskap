# harness/specialists/browser.py
# Purpose: Starts browser sessions in a sandbox without network, and brokers them for sandboxed runs.
# Used by: harness.specialists.engine, harness.specialists.runners, harness.loop.engine, harness.cli,
#   harness.agents.browser_tool and 1 other module.

# A browser session is the application under test and a headless Chrome in one bubblewrap
# sandbox with --unshare-net (worker_argv): they share the sandbox's own loopback and have no
# other network (browser_worker). The sandbox gets a fresh copy of the candidate's files, a
# private /tmp and an empty home; Haskap's records and settings and the checkout's dotenv files
# are hidden (worker_binds). The copy is removed when the session ends.
#
# A run already executes inside a sandbox, where Ubuntu does not let a process create another
# namespace, so its sessions are started outside by the Broker its supervisor serves on a socket
# in the run's private /tmp (cli._supervise_in_sandbox). The broker opens a session only for
# directories inside the run's writable roots. The launch the run sends is used as sent, and
# checked against the copy that starts (open_session); without one, nothing is started.
# Whatever a launch starts runs only inside the session's sandbox, so what
# the run sends does not change what the sandbox can reach. Without HASKAP_BROWSER_SOCKET
# (outside a run's sandbox: tests, the supervisor itself) session starts the worker sandbox
# directly (open_session).

from __future__ import annotations

import contextlib
import json
import logging
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from harness.runtime import run_control
from harness.runtime.run_env import subprocess_env

SOCKET_ENV = "HASKAP_BROWSER_SOCKET"
# How long _end waits for a worker it holds no pin for at least (the close path's wait).
UNPINNED_WAIT = 20.0
# Says that a worker sandbox could not be verified and was left to end with its opener.
UNVERIFIED = ("the browser sandbox (pid {pid}) could not be verified, so it was not signalled; "
              "its pipes are closed and it ends when this process ends (--die-with-parent)")
SOCKET_NAME = "haskap-browser.sock"
WORKER = Path(__file__).resolve().with_name("browser_worker.py")
MAX_SECONDS = 1800
# How long the Broker waits for a sealed terminal's shell to come up before it answers ready:
# a failed confinement (confine.py exits 126) or sandbox leaves it dead within this grace.
SEALED_SHELL_START = 4.0
_IGNORE = shutil.ignore_patterns(".git", "node_modules/.cache", "__pycache__", ".venv")


# Raised when a browser session cannot start, with a reason a person can act on. failure, when
# given, holds the phase (launch, sandbox, prepare, build, start or ready) and what was recorded
# about it: problems, or the service, command, exit code, log tail, readiness probe and
# whether the step tried to reach the network.
class BrowserError(RuntimeError):
    # Keeps the message and failure ({} when none is given).
    def __init__(self, message: str, failure: dict | None = None):
        super().__init__(message)
        self.failure = failure or {}


# ------------------------------------------------------------------ a worker

# A browser session with a worker this process started (open_session). request sends one action
# and returns the worker's answer; close ends the session once. A lock serialises requests; the
# first request after deadline closes the session. closed holds the final record once ended.
class Session:

    # Inputs: proc is the worker's bwrap process with text pipes; cleanup is called once after it
    #   has ended; deadline is the session's time limit in epoch seconds, 0 for none.
    def __init__(self, proc: subprocess.Popen, cleanup=None, deadline: float = 0.0):
        self.proc, self._cleanup, self.deadline = proc, cleanup, deadline
        self._lock = threading.Lock()
        self.closed: dict | None = None
        self.phases: list[dict] = []
        self.services: list[dict] = []

    # Returns the worker's next stdout line that starts with "{", parsed; other lines are skipped.
    # Errors: BrowserError when the worker's stdout has ended; ValueError through json.loads.
    def _line(self) -> dict:
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise BrowserError("the browser session ended")
            if line.startswith("{"):
                return json.loads(line)

    # Sends one action to the worker and returns its answer.
    # Returns: the answer; {"ok": False, "result": ...} when the session has ended or the deadline
    #   has passed (which closes it).
    # Errors: BrowserError through _line when the worker has ended; OSError writing to it.
    def request(self, action: dict) -> dict:
        with self._lock:
            if self.closed is not None:
                return {"ok": False, "result": "the browser session has ended"}
            if self.deadline and time.time() > self.deadline:
                self.closed = self._finish()
                return {"ok": False, "result": "the browser session reached its time limit"}
            self.proc.stdin.write(json.dumps(action) + "\n")
            self.proc.stdin.flush()
            return self._line()

    # Asks the worker to close, ends its sandbox (_end, up to 20 s) and runs cleanup.
    # Returns: the worker's close record, or an empty one (ok False) when it could not answer;
    #   with "unverified" (UNVERIFIED's words) when _end left the sandbox running.
    def _finish(self) -> dict:
        try:
            self.proc.stdin.write(json.dumps({"op": "close"}) + "\n")
            self.proc.stdin.flush()
            out = self._line()
        except (BrowserError, OSError, ValueError):
            out = {"ok": False, "op": "close", "assertions": [], "screenshots": []}
        if not _end(self.proc, wait=20):
            out = {**out, "unverified": UNVERIFIED.format(pid=self.proc.pid)}
        if self._cleanup:
            self._cleanup()
        return out

    # Ends the session once and returns what it recorded; later calls return the same record.
    def close(self) -> dict:
        with self._lock:
            if self.closed is None:
                self.closed = self._finish()
            return self.closed


# Builds what a session's sandbox mounts. The application is the candidate's code and Chrome
# renders whatever it serves, so neither is shown Haskap's records or settings or the
# checkout's dotenv files. Read-only: this interpreter, the toolchains (pnpm included) and the
# checkout. Empty directories: Haskap's data, settings, state and cache places, the tickets,
# runs and archive roots, the default home and each existing directory in hide. Empty files:
# the dotenv files of the checkout and the managed clones. Writable, bound back over them: the
# session's app copy and artifacts directory (which lies in its run's records), and registry_dir.
# Returns: the sandbox.Binds.
def worker_binds(app_copy: Path, artifacts: Path, registry_dir: Path | None = None,
                 hide: list[Path] | tuple = ()):
    from harness import paths
    from harness.paths import harness_root
    from harness.runtime import sandbox, toolchains

    b = sandbox.Binds()
    sandbox.add_interpreter(b)
    toolchains.bind(b, pnpm_too=True)
    root = harness_root()
    b.add_ro(root)
    sandbox.hide_haskap_places(b)
    # The record roots where they lie outside those places (a custom archive
    # root), and the checkout's own data folder under another layout.
    # ``hide``: the record roots of the run's own configuration (a custom
    # runs_root, copy_root, ...), which the defaults above do not name.
    for p in (paths.resolve("tickets"), paths.resolve("runs"), paths.resolve("archive"),
              paths.default_home(), *(Path(h) for h in hide)):
        if p is not None and p.is_dir():
            b.hidden += list({Path(os.path.abspath(p)), p.resolve()})
    # The checkout's dotenv files (and managed clones'). The copy's own are
    # the candidate's files, which the application may need to start.
    b.masked += sandbox.masked_secret_files(root, root)
    b.add_rw(app_copy, artifacts)
    if registry_dir is not None:
        # The registry's socket, for the preparation step; the registry
        # itself stops answering when that step ends.
        b.add_rw(registry_dir)
    return b


# Returns the bwrap argv that runs command in the sandbox binds describe, in app_copy:
#   sandbox.bwrap_argv with network=False, plus --unshare-net (a fresh loopback of its own),
#   so the only network is the sandbox's own loopback; argv[0] is bwrap's full path when it is
#   found. With sealed (a sealed_net.SealedNet), the sandbox joins that one sealed network
#   namespace instead of a fresh one (so the testing terminals reach the application on its
#   loopback and nothing else reaches it): the join wrapper runs first and bwrap keeps the
#   joined namespace, which --unshare-net would replace, so it is left off.
# Inputs: tmp_parent is where the sandbox's private /tmp directory is made.
# Errors: BrowserError (phase "sandbox") when confine_check.problems("browser") reports that the
#   sandbox cannot be made here as required.
# Side effects: creates the private /tmp directory.
def worker_argv(command: list[str], binds, app_copy: Path,
                tmp_parent: Path | None = None, sealed=None) -> list[str]:
    from harness.runtime import confine_check, sandbox

    # Never a weaker sandbox than was chosen (no bwrap, or a host whose
    # places cannot be narrowed with no fallback declared): refused.
    found = confine_check.problems("browser")
    if found:
        raise BrowserError(str(confine_check.ConfinementRefused("browser", found)),
                           {"phase": "sandbox", "problems": found})
    # The sandbox's private /tmp lives inside the session's own work directory,
    # which the session removes when it ends, so nothing is left in /tmp.
    private = Path(tempfile.mkdtemp(prefix="haskap-browser-tmp-", dir=tmp_parent))
    argv = sandbox.bwrap_argv(command, binds, private_tmp=private, cwd=app_copy,
                              network=False)
    argv[0] = shutil.which("bwrap") or argv[0]
    if sealed is not None:
        # The run's sealed network namespace: the application shares the one
        # loopback the testing terminals reach, and has no other network.
        return sealed.join(argv)
    # No network but the sandbox's own loopback: the application and the
    # browser can reach each other and nothing else.
    argv.insert(1, "--unshare-net")
    return argv


# Returns the argv of the worker (this interpreter with -I, browser_worker.py and cfg as JSON,
# with app_dir and artifacts added) in a session's sandbox; python's venv, when given, is bound
# read-only.
# Errors: through worker_argv.
def _sandboxed_worker(app_copy: Path, artifacts: Path, cfg: dict,
                      registry_dir: Path | None = None,
                      tmp_parent: Path | None = None, hide=(), python=None,
                      sealed=None) -> list[str]:
    cfg = {**cfg, "app_dir": str(app_copy), "artifacts": str(artifacts)}
    binds = worker_binds(app_copy, artifacts, registry_dir, hide)
    if python is not None:
        # The run's own environment, read-only: what its agents installed
        # for the application is there when the application starts.
        binds.add_ro(python.venv)
    return worker_argv([sys.executable, "-I", str(WORKER), json.dumps(cfg)],
                       binds, app_copy, tmp_parent, sealed=sealed)


# Says whether a session's preparation may reach the npm registry proxy (deps.RegistryProxy):
# when a Node service has a preparation and an npm lockfile (package-lock.json or
# npm-shrinkwrap.json) in its directory, or a pnpm root.
def _registry_allowed(rec: dict, copy: Path) -> bool:
    from harness.specialists import deps

    # A pnpm workspace's package installs from the lockfile at the root.
    return any(s.get("runtime") == "node" and s.get("prepare")
               and (any((copy / s.get("cwd", ".") / lock).is_file()
                        for lock in ("package-lock.json", "npm-shrinkwrap.json"))
                    or deps.pnpm_root(copy, copy / s.get("cwd", ".")) is not None)
               for s in rec["services"])


# Returns the scope of the run's Python environment an application runs on: the scope in the
# launch's environment.python (the candidate it was bound to; "" for the run's own) when it
# has one, else run_python.scope() of this process.
def environment_of(app: dict | None) -> str:
    from harness.runtime import run_python

    py = ((app.get("environment") or {}).get("python")
          if isinstance(app, dict) and isinstance(app.get("environment"), dict) else None)
    if isinstance(py, dict) and "env" in py:
        return str(py.get("scope") or "")
    return run_python.scope()


# Starts a worker sandbox for app_dir from this process and waits until it says ready.
# Inputs: app is a launch (harness.specialists.launch); it must be resolved and pass
#   launch.validate against the copy of app_dir that starts. python (a run_python.RunPython or
#   an environment folder) goes first on every service's PATH; when not given, this process's
#   environment, or the candidate environment the launch was bound to (environment_of) when that
#   one is ready. browser False starts and probes the application without Chrome. seconds is
#   capped at MAX_SECONDS, scale is held to 1..3 and start_seconds to 5..180.
# Returns: the started Session, with the steps' phases and the services' ports and readiness.
# Errors: BrowserError when nothing says how the application starts, the launch is invalid,
#   bwrap is missing, the sandbox cannot be made (worker_argv), the worker ends before it says
#   ready, or the application does not start or become ready (with the worker's failure record).
# Side effects: sweeps old session copies (tmp_sweep); copies app_dir (without .git,
#   node_modules/.cache, __pycache__ and .venv) into a new temporary work directory; starts the
#   registry proxy when _registry_allowed, stopped once the preparation is done (registry.json);
#   starts the worker in its own process group; removes the work directory when the start fails.
def open_session(app_dir: Path, artifacts: Path, app: dict | None, *, viewport=(1280, 800),
                 seconds: int = 900, scale: float = 1, hide=(), python=None,
                 browser: bool = True, start_seconds: int | None = None, sealed=None) -> Session:
    from harness.runtime import run_python
    from harness.specialists import launch as launch_mod

    app_dir, artifacts = Path(app_dir), Path(artifacts)
    rec = app if isinstance(app, dict) and "services" in app else None
    if rec is None:
        raise BrowserError("nothing states how this application starts",
                           {"phase": "launch", "problems": [launch_mod.missing_words(
                               launch_mod.hints(app_dir))]})
    problems = list(rec.get("problems") or []) if rec.get("status") != "resolved" else []
    if problems:
        raise BrowserError("the launch cannot be used: " + "; ".join(problems),
                           {"phase": "launch", "problems": problems})
    if isinstance(python, run_python.RunPython):
        rp = python
    elif python:
        rp = run_python.RunPython(Path(python))
    else:
        rp = run_python.current()
        own = environment_of(app)
        if own and (rp is None or rp.scope != own):
            base = run_python.base()
            cand = base.candidate(own) if base is not None else None
            rp = cand if cand is not None and cand.ready() else rp
    # One interpreter per session, the run's own when it has one: what the
    # application needs is where the run's agents and Haskap installed it, and
    # its checks ran on that interpreter. A preparation step does not change
    # that: `python3 -m pip` there is uv's pip (run_python._PIP_MAIN).
    rp = rp if rp is not None and rp.ready() else None
    if not shutil.which("bwrap"):
        raise BrowserError("bubblewrap is not installed, and a browser session needs it")
    artifacts.mkdir(parents=True, exist_ok=True)
    from harness.runtime import tmp_sweep

    # A killed process's session copies go first; this one's is claimed
    # (harness.runtime.tmp_sweep).
    tmp_sweep.sweep()
    work = Path(tempfile.mkdtemp(prefix="haskap-app-"))
    tmp_sweep.claim(work)
    copy = work / "app"
    shutil.copytree(app_dir, copy, ignore=_IGNORE, symlinks=True)
    # Checked on the copy, which is what starts: app_dir could change after a check made on it.
    problems = launch_mod.validate(rec, copy, require_ready=rec.get("source") == "builder")
    if problems:
        shutil.rmtree(work, ignore_errors=True)
        if not work.exists():
            tmp_sweep.release(work)
        raise BrowserError("the launch cannot be used: " + "; ".join(problems),
                           {"phase": "launch", "problems": problems})
    from harness.runtime import toolchains
    from harness.specialists import deps

    # A sealed target has no route to the host, so the registry proxy (on the host's
    # loopback) is unreachable from inside it: a sealed session prepares nothing from a
    # registry. The application is prepared before it is tested.
    network = "registry" if sealed is None and _registry_allowed(rec, copy) else "none"
    cfg = {"services": rec["services"], "open": rec["open"],
           "viewport": list(viewport), "network": network, "browser": bool(browser),
           "start_seconds": max(5, min(int(start_seconds or 60), 180)),
           "scale": max(1.0, min(float(scale or 1), 3.0)),
           "path_front": [str(rp.bin)] if rp else [], "virtual_env": str(rp.venv) if rp else "",
           "uv": str(toolchains.uv() or "") if rp else "",
           # How long its assertions wait (browser_worker.Session._timeout):
           # the worker's own environment is the explicit one below.
           "assert_timeout": os.environ.get("HASKAP_BROWSER_ASSERT_SECONDS") or ""}
    registry, registry_dir = None, None
    if network == "registry":
        registry_dir = work / "registry"
        registry = deps.RegistryProxy(registry_dir / "npm.sock",
                                      log_path=artifacts / "registry.jsonl")
        cfg["registry_socket"] = str(registry_dir / "npm.sock")
    path = os.pathsep.join([*toolchains.path_entries(pnpm_too=True),
                            os.environ.get("PATH", "/usr/bin:/bin")])
    proc = _start(_sandboxed_worker(copy, artifacts, cfg, registry_dir, work, hide, rp, sealed),
                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                  stderr=subprocess.DEVNULL, text=True,
                  base={"PATH": path, "HOME": str(work), "LANG": "C.UTF-8",
                        "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"})
    ended: dict = {}

    # Stops the session's registry proxy once and writes its summary to registry.json.
    # Returns: the summary ({} when the session has no registry).
    def end_registry() -> dict:
        if registry is not None and not ended:
            registry.stop()
            ended.update(registry.summary())
            (artifacts / "registry.json").write_text(json.dumps(ended, indent=1))
        return ended

    # Stops the registry and removes the session's work directory, releasing its tmp_sweep claim
    # once it is gone.
    def cleanup():
        end_registry()
        shutil.rmtree(work, ignore_errors=True)
        if not work.exists():
            tmp_sweep.release(work)
    s = Session(proc, cleanup, deadline=time.time() + min(seconds, MAX_SECONDS))
    try:
        ready = s._line()
        if ready.get("prepared"):
            end_registry()
            ready = s._line()
    except BrowserError:
        _end(proc)
        cleanup()
        raise BrowserError("the browser sandbox did not start") from None
    except BaseException:
        # Cancelled while it starts (an interrupt, an answer that is not JSON): nothing is left.
        _end(proc)
        cleanup()
        raise
    if not ready.get("ready"):
        _end(proc, wait=30)
        failure = dict(ready.get("failure") or {})
        if registry is not None and failure:
            failure["registry"] = end_registry()
        cleanup()
        raise BrowserError(ready.get("error") or "the application did not start", failure)
    s.phases = list(ready.get("phases") or [])
    s.services = list(ready.get("services") or [])
    return s


# The pin (run_control.pin_child: pidfd and identity) of each worker sandbox started by _start
# and not yet ended by _end, by its Popen. Taken as it starts, kept until it is reaped: until
# then its pid and process group number cannot be another process's.
_PINS: dict[subprocess.Popen, tuple[int, run_control.Identity]] = {}
_PINS_LOCK = threading.Lock()


# Starts a worker sandbox (bwrap) in its own session and process group and pins it at once.
# Inputs: argv; base, the explicit environment (passed through subprocess_env, which strips
#   credentials); the other keyword arguments of subprocess.Popen.
# Returns: the Popen.
# Errors: OSError through subprocess.Popen.
def _start(argv: list[str], *, base: dict, **kw) -> subprocess.Popen:
    proc = subprocess.Popen(argv, env=subprocess_env(base=base), start_new_session=True, **kw)
    pin = run_control.pin_child(proc)
    if pin is not None:
        with _PINS_LOCK:
            _PINS[proc] = pin
    return proc


# Ends a worker's sandbox: waits up to wait seconds for it to exit, else SIGKILLs its process
# group through the pin _start took (everything in its PID namespace dies with bwrap), then reaps
# it and closes the pin. A worker without a pin (another call is ending it, or none could be
# taken) is never signalled: it is waited for up to wait or UNPINNED_WAIT seconds, whichever is
# longer, and when it still runs then, its pipes are closed (the worker ends its session at the
# end of its input) and it is left to end with this process (bwrap's --die-with-parent).
# Returns: True when the worker ended and was reaped; False when it was left running.
# Side effects: logs a warning (UNVERIFIED) when it is left running.
def _end(proc: subprocess.Popen, wait: float = 0) -> bool:
    with _PINS_LOCK:
        pin = _PINS.pop(proc, None)
    if pin is None:
        try:
            proc.wait(timeout=max(wait, UNPINNED_WAIT))
            return True
        except subprocess.TimeoutExpired:
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    with contextlib.suppress(OSError):
                        pipe.close()
            logging.getLogger(__name__).warning(UNVERIFIED.format(pid=proc.pid))
            return False
    try:
        if pin is not None and not run_control._ended(pin[0], wait):
            run_control.signal_group(pin[0], proc.pid, signal.SIGKILL)
        proc.wait()
    finally:
        os.close(pin[0])
    return True


# Starts the application as app says without a browser, waits until every service is ready, and
# stops it; through the run's broker inside a run (session).
# Returns: {"ready": True, "phases", "services", "stopped"}, or {"ready": False, "error",
#   "failure"} when it did not start or the broker could not be reached.
def check_launch(app_dir: Path, artifacts: Path, app: dict, *, seconds: int = 600,
                 start_seconds: int | None = None) -> dict:
    try:
        s = session(app_dir, artifacts, app, seconds=seconds, browser=False,
                    start_seconds=start_seconds)
    except BrowserError as exc:
        return {"ready": False, "error": str(exc), "failure": exc.failure or {"phase": "sandbox"}}
    except OSError as exc:
        return {"ready": False, "error": f"the browser sandbox could not be reached: {exc}",
                "failure": {"phase": "sandbox", "log": str(exc)}}
    out = {"ready": True, "phases": list(s.phases), "services": list(s.services)}
    closed = s.close()
    out["stopped"] = (closed or {}).get("stopped") or {}
    return out


# ------------------------------------------------------------------ a sealed target

# The application Haskap starts for a security-testing run, inside a sealed network namespace
# (harness.runtime.sealed_net): Haskap's proofs re-run (harness.specialists.proofs) runs each
# finding's proof confined and joined to the same namespace, so a proof reaches the application
# on its loopback and nothing else, and the application reaches nothing off this computer. The
# lifecycle is create (the namespace and the started application), the application's loopback
# endpoints (targets), and close (the application and the namespace, with no orphan process or
# namespace left).
class SealedTarget:

    # Starts the sealed namespace and the application in it.
    # Inputs: as open_session, without a browser (a security test drives the application over
    #   its own network, not through Chrome).
    # Errors: SealedNetUnavailable when the namespace cannot be made; BrowserError when the
    #   application does not start (the namespace is torn down first, so nothing is left).
    def __init__(self, app_dir: Path, artifacts: Path, app: dict | None, *, python=None,
                 seconds: int = 900, start_seconds: int | None = None) -> None:
        from harness.runtime import sealed_net

        self.net = sealed_net.SealedNet()
        try:
            self.session = open_session(app_dir, artifacts, app, browser=False, python=python,
                                        seconds=seconds, start_seconds=start_seconds,
                                        sealed=self.net)
        except BaseException:
            self.net.close()
            raise
        # The started services' loopback endpoints, the only addresses a testing terminal may
        # reach (terminal_net.TARGETS). Each service listens on 127.0.0.1 inside the namespace.
        self.targets = tuple(sorted(f"127.0.0.1:{s['port']}" for s in self.session.services
                                    if s.get("port")))

    # Returns: The first started endpoint ("127.0.0.1:port"), or "" when none started.
    @property
    def address(self) -> str:
        return self.targets[0] if self.targets else ""

    # Ends the application and tears the namespace down. The application goes first, so no
    # process is left in the namespace and its inode is freed.
    def close(self) -> dict:
        try:
            return self.session.close()
        finally:
            self.net.close()


# Starts an interactive shell for a testing terminal, confined and sandboxed and joined to a
# sealed target's namespace, on a pseudo-terminal: the shell reaches only the started
# application (confine_net app mode, inside the sealed namespace) and the filesystem the run's
# sandbox exposes (workspace read, scratch written), with Haskap's data and the home folder
# hidden exactly as the application's own sandbox hides them (worker_binds). Because a process
# in the run's own sandbox cannot join a namespace, this runs on the supervisor side.
# Inputs: target is a kept SealedTarget; workspace is the agent's working copy (read-only to the
#   shell: confine's writable is scratch only); scratch is the shell's writable home; hide are
#   the run's record roots to hide; ps1 is the SDK prompt to set.
# Returns: (the pty master fd, the shell's Popen). The caller relays the master and, in a
#   finally, ends the whole tree (switchgate.kill_tree) and closes the master.
# Errors: BrowserError (through worker_argv) when the sandbox cannot be made; OSError when the
#   shell cannot start.
# Side effects: makes a private /tmp under scratch (worker_argv); opens a pseudo-terminal and
#   starts the shell in its own session.
def _sealed_shell(target: SealedTarget, workspace: Path, scratch: Path,
                  hide: list, ps1: str) -> tuple[int, subprocess.Popen]:
    import pty

    from harness.runtime import confine

    binds = worker_binds(workspace, scratch, hide=list(hide))
    # Writable is the scratch only: the agent reads its copy and writes its scratch, and changes
    # no file of the copy, though the sandbox binds it. net=APP with the started endpoints, the
    # only addresses it may reach, inside the sealed namespace.
    cmd = confine.command(["/bin/bash", "--norc", "-i"], writable=[scratch],
                          net=confine.APP, app=list(target.targets))
    argv = worker_argv(cmd, binds, workspace, tmp_parent=scratch, sealed=target.net)
    master, slave = pty.openpty()
    base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(scratch),
            "TERM": "xterm-256color", "PS1": ps1 or "", "PS2": "",
            "HASKAP_APP_URL": "http://" + target.address}
    try:
        proc = subprocess.Popen(argv, env=subprocess_env(base=base), stdin=slave, stdout=slave,
                                stderr=slave, start_new_session=True)
    finally:
        with contextlib.suppress(OSError):
            os.close(slave)
    return master, proc


# Relays bytes both ways between the run's connection (conn) and a shell's pty (master) until the
# shell exits or either side closes, then returns. Raw socket only (conn.recv/sendall), never the
# connection's text makefile: the makefile would buffer PTY bytes. Waits with poll, not select:
# the supervisor's descriptors can be numbered high.
# Side effects: reads and writes conn and master; sets conn non-blocking.
def _relay_pty(conn: socket.socket, master: int, proc: subprocess.Popen) -> None:
    import select

    conn.setblocking(False)
    poller = select.poll()
    poller.register(conn.fileno(), select.POLLIN)
    poller.register(master, select.POLLIN)
    while proc.poll() is None:
        for fd, ev in poller.poll(200):
            if not ev & (select.POLLIN | select.POLLHUP):
                continue
            if fd == conn.fileno():
                try:
                    data = conn.recv(65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    return
                if not data:
                    return
                with contextlib.suppress(OSError):
                    os.write(master, data)
            else:
                try:
                    data = os.read(master, 65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    return
                if not data:
                    return
                try:
                    conn.sendall(data)
                except OSError:
                    return


# Returns: one proof re-run result for the run, with the finding's proof kept so the run can
#   send a reproduced finding to the verify re-run.
def _proof_entry(r) -> dict:
    return {"id": r.finding.id, "weakness": r.finding.weakness, "where": r.finding.where,
            "impact": r.finding.impact, "proof": r.finding.proof, "outcome": r.outcome,
            "detail": r.detail}


# ------------------------------------------------------------------ the broker

# Serves browser sessions to one sandboxed run from outside its sandbox (created by
# cli._supervise_in_sandbox for a run or a resume). Listens on a Unix socket in the run's private /tmp;
# each connection is one session, served on its own daemon thread. It enforces that a session's
# app_dir and artifacts resolve inside the run's writable roots and that a named Python
# environment is one of the run's own; the launch the run sends is passed on as sent.
class Broker:

    # The most connections served at once. A run opens a handful (browser sessions, sealed
    # targets, their terminals); past this the accept loop refuses rather than start a thread
    # per connection without bound, so a misbehaving or looping client can never exhaust the
    # host with threads.
    MAX_CONNECTIONS = 64

    # Binds socket_path, sets it to mode 0600, listens and starts the accept thread.
    # Inputs: roots are the run's writable roots; hide the run's record roots, hidden in each
    #   session's sandbox; python the run's own environment folder, or None.
    # Errors: OSError through socket bind.
    def __init__(self, socket_path: Path, roots: list[Path], run_dir: Path,
                 hide: list[Path] | tuple = (), python: Path | None = None):
        self.path, self.roots, self.run_dir = Path(socket_path), [Path(r) for r in roots], run_dir
        # The run's configured record roots, hidden in each session's sandbox.
        self.hide = [Path(h) for h in hide]
        # The run's own Python environment's folder (harness.runtime.run_python).
        self.python = Path(python) if python else None
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.sock.listen(8)
        self._stop = False
        # The sealed targets this run opened for a security test (id -> SealedTarget), held here
        # on the supervisor side because a process in the run sandbox cannot make or join a
        # namespace. A kept target's namespace holder is a child process whose parent-death
        # signal (sealed_net: PR_SET_PDEATHSIG) is tied to the THREAD that started it, so it must
        # be created from one long-lived thread, not a short-lived connection thread (which would
        # take the holder down with it). _sealed_manager is that thread; _sealed_jobs feeds it.
        self._sealed: dict[str, SealedTarget] = {}
        self._sealed_lock = threading.Lock()
        self._sealed_jobs: queue.Queue = queue.Queue()
        self._sealed_thread = threading.Thread(target=self._sealed_manager, daemon=True)
        self._sealed_thread.start()
        # The number of connections served right now, held under MAX_CONNECTIONS.
        self._live = 0
        self._live_lock = threading.Lock()
        from harness.runtime import served

        self._conns = served.Connections()
        threading.Thread(target=self._serve, daemon=True).start()

    # Creates and tears down kept sealed targets from this one long-lived thread, so a target's
    # namespace holder (whose parent-death signal is tied to the thread that started it) lives for
    # the broker's life, not a connection's. A None job closes every kept target and ends the
    # thread (broker stop).
    def _sealed_manager(self) -> None:
        import uuid

        while True:
            job = self._sealed_jobs.get()
            if job is None:
                with self._sealed_lock:
                    targets = list(self._sealed.values())
                    self._sealed.clear()
                for target in targets:
                    with contextlib.suppress(Exception):
                        target.close()
                return
            kind, args, box, done = job
            try:
                if kind == "open":
                    target = SealedTarget(*args[0], **args[1])
                    sid = uuid.uuid4().hex
                    with self._sealed_lock:
                        self._sealed[sid] = target
                    box["id"], box["address"] = sid, target.address
                elif kind == "close":
                    with self._sealed_lock:
                        target = self._sealed.pop(args, None)
                    if target is not None:
                        with contextlib.suppress(Exception):
                            target.close()
            except Exception as exc:  # noqa: BLE001 - reported to the waiting caller as a refusal
                box["error"], box["kind"] = str(exc), type(exc).__name__
            finally:
                done.set()

    # Submits a kept-target job to _sealed_manager and waits for it; returns the result box
    # ({"id","address"} on open, {"error","kind"} on failure, {} on close).
    def _sealed_submit(self, kind: str, args) -> dict:
        box: dict = {}
        done = threading.Event()
        self._sealed_jobs.put((kind, args, box, done))
        done.wait()
        return box

    # Says whether p, symlinks resolved, is one of the roots (also resolved) or lies under one.
    def _inside(self, p: Path) -> bool:
        p = Path(os.path.realpath(p))
        return any(p == r or r in p.parents for r in (Path(os.path.realpath(x)) for x in self.roots))

    # Accepts connections until the socket is closed, each served on a daemon thread (_served).
    # Past MAX_CONNECTIONS a connection is closed at once instead of served, so the accept loop
    # never starts threads without bound.
    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if not self._conns.add(conn):
                continue
            with self._live_lock:
                over = self._live >= self.MAX_CONNECTIONS
                if not over:
                    self._live += 1
            if over:
                self._conns.done(conn)
                with contextlib.suppress(OSError):
                    conn.close()
                continue
            threading.Thread(target=self._conns.serving(self._served), args=(conn,),
                             daemon=True).start()

    # Serves one connection (_one), then releases its slot in the live count.
    def _served(self, conn: socket.socket) -> None:
        try:
            self._one(conn)
        finally:
            with self._live_lock:
                self._live -= 1

    # Serves one session on one connection; every answer is one JSON line on it.
    # Inputs: the first line is {"op": "open", app_dir, artifacts, and optionally viewport, seconds,
    #   scale, browser, start_seconds, environment, launch}.
    # Refuses (ready False) unless op is "open" and app_dir and artifacts resolve inside the run's
    #   roots; when the run has an environment of its own, a named environment must be a ready
    #   candidate environment under it. A launch with services is used as sent (open_session
    #   checks it); without one, nothing is started. Then relays each request until close.
    # Side effects: opens the session (open_session) and always closes it and the connection at the
    #   end; a malformed line or a socket error ends the session without an answer.
    def _one(self, conn: socket.socket) -> None:
        f = conn.makefile("rw", encoding="utf-8")
        session = None
        try:
            first = json.loads(f.readline() or "{}")
            op = first.get("op")
            if op in ("sealed-proofs", "sealed-open", "sealed-close", "sealed-terminal"):
                return self._sealed_op(conn, f, first)
            app_dir, artifacts = Path(str(first.get("app_dir") or "")), Path(str(first.get("artifacts") or ""))
            if op != "open" or not self._inside(app_dir) or not self._inside(artifacts):
                f.write(json.dumps({"ready": False, "error": "refused: a session serves a "
                                    "directory of this run only"}) + "\n")
                f.flush()
                return
            # The Python environment the application runs on: the run's own,
            # or the candidate's whose launch it is: one of this run's,
            # named, never a path the sandboxed run gives.
            python = self.python
            own = str(first.get("environment") or "")
            if own and python is not None:
                from harness.runtime import run_python

                python = run_python.RunPython(Path(python)).candidate(own)
                if python is None or not python.ready():
                    f.write(json.dumps({"ready": False, "error": (
                        f"refused: the run has no environment for {own!r}"),
                        "failure": {"phase": "sandbox"}}) + "\n")
                    f.flush()
                    return
            try:
                # The launch the run sends, as sent: open_session validates it against its
                # copy of app_dir, whatever source it claims; with none, nothing starts.
                given = first.get("launch")
                app = given if isinstance(given, dict) else None
                session = open_session(app_dir, artifacts, app,
                                       viewport=tuple(first.get("viewport") or (1280, 800)),
                                       seconds=int(first.get("seconds") or 900),
                                       scale=float(first.get("scale") or 1), hide=self.hide,
                                       python=python,
                                       browser=first.get("browser", True) is not False,
                                       start_seconds=int(first.get("start_seconds") or 0) or None)
            except BrowserError as exc:
                f.write(json.dumps({"ready": False, "error": str(exc), "failure": exc.failure}) + "\n")
                f.flush()
                return
            f.write(json.dumps({"ready": True, "phases": session.phases,
                                "services": session.services}) + "\n")
            f.flush()
            for line in f:
                req = json.loads(line)
                out = session.close() if req.get("op") == "close" else session.request(req)
                f.write(json.dumps(out) + "\n")
                f.flush()
                if req.get("op") == "close":
                    return
        except (OSError, ValueError):
            return
        finally:
            if session is not None:
                session.close()
            try:
                conn.close()
            except OSError:
                pass

    # Serves one sealed-target operation on a connection (security testing). The sealed copy and
    # the testing shells are created on the supervisor side, because a process in the run sandbox
    # cannot make or join a namespace.
    # Ops: sealed-proofs (run every proof on a fresh sealed copy and return which still exploit);
    #   sealed-open (open a sealed target for the Attacker phase and keep it, returning its id and
    #   loopback address); sealed-close (tear one down); sealed-terminal (run a confined,
    #   sandboxed shell joined to a kept sealed target and relay its terminal over this
    #   connection).
    def _sealed_op(self, conn: socket.socket, f, first: dict) -> None:
        op = first.get("op")
        try:
            if op == "sealed-proofs":
                self._sealed_proofs(f, first)
            elif op == "sealed-open":
                self._sealed_open(f, first)
            elif op == "sealed-close":
                self._sealed_close(f, first)
            elif op == "sealed-terminal":
                self._sealed_terminal(conn, f, first)
        except (OSError, ValueError):
            return
        finally:
            with contextlib.suppress(OSError):
                conn.close()

    # Runs each proof on ONE fresh sealed copy of the application (proofs.rerun, supervisor side)
    # and answers with the reproduced and dropped findings. app_dir and artifacts must resolve
    # inside the run's roots; the launch the run sends is used as sent.
    def _sealed_proofs(self, f, first: dict) -> None:
        from harness.specialists import proofs

        app_dir, artifacts = Path(str(first.get("app_dir") or "")), Path(str(first.get("artifacts") or ""))
        if not self._inside(app_dir) or not self._inside(artifacts):
            f.write(json.dumps({"ok": False, "error": "refused: a run's own directories only"}) + "\n")
            f.flush()
            return
        findings = [proofs.Finding(id=str(d.get("id") or ""), weakness=str(d.get("weakness") or ""),
                                   where=str(d.get("where") or ""), impact=str(d.get("impact") or ""),
                                   proof=str(d.get("proof") or ""))
                    for d in first.get("findings") or [] if isinstance(d, dict)]
        launch = first.get("launch") if isinstance(first.get("launch"), dict) else None
        try:
            out = proofs.rerun(app_dir, artifacts, launch, findings, local=True,
                               python=self._proofs_python(first), seconds=int(first.get("seconds") or 300),
                               start_seconds=int(first.get("start_seconds") or 0) or None)
        except Exception as exc:  # noqa: BLE001 - reported as a refusal, nothing started unchecked
            f.write(json.dumps({"ok": False, "error": str(exc),
                                "kind": type(exc).__name__}) + "\n")
            f.flush()
            return
        f.write(json.dumps({"ok": True, "address": out.address,
                            "results": [_proof_entry(r) for r in out.results]}) + "\n")
        f.flush()

    # Returns the Python environment a sealed proof run starts the application on: the run's own
    # candidate environment when named (as a browser session's), else None.
    def _proofs_python(self, first: dict):
        own = str(first.get("environment") or "")
        if own and self.python is not None:
            from harness.runtime import run_python

            cand = run_python.RunPython(Path(self.python)).candidate(own)
            if cand is not None and cand.ready():
                return cand
        return None

    # Opens a sealed target for the Attacker phase and keeps it until sealed-close (or stop).
    # Answers {ok, id, address}. A new id each time; the run drives it by id. app_dir and
    # artifacts must resolve inside the run's roots; the launch the run sends is used as sent.
    def _sealed_open(self, f, first: dict) -> None:
        app_dir, artifacts = Path(str(first.get("app_dir") or "")), Path(str(first.get("artifacts") or ""))
        if not self._inside(app_dir) or not self._inside(artifacts):
            f.write(json.dumps({"ok": False, "error": "refused: a run's own directories only"}) + "\n")
            f.flush()
            return
        launch = first.get("launch") if isinstance(first.get("launch"), dict) else None
        # Created on the manager thread so the namespace holder outlives this connection thread.
        box = self._sealed_submit("open", ((app_dir, artifacts, launch),
                                           {"python": self._proofs_python(first),
                                            "seconds": int(first.get("seconds") or 1800),
                                            "start_seconds": int(first.get("start_seconds") or 0) or None}))
        if box.get("error"):
            f.write(json.dumps({"ok": False, "error": box["error"], "kind": box.get("kind")}) + "\n")
            f.flush()
            return
        f.write(json.dumps({"ok": True, "id": box["id"], "address": box["address"]}) + "\n")
        f.flush()

    # Tears down a kept sealed target (its application and namespace, no process or namespace
    # left), on the manager thread. Any terminal still joined to it was ended by its own
    # connection first.
    def _sealed_close(self, f, first: dict) -> None:
        self._sealed_submit("close", str(first.get("id") or ""))
        f.write(json.dumps({"ok": True}) + "\n")
        f.flush()

    # Runs a confined, sandboxed shell joined to a kept sealed target and relays its terminal over
    # this connection (the Attacker's live terminal). The Broker builds the shell itself
    # (_sealed_shell: bwrap filesystem isolation + the sealed namespace + confine.py app mode to
    # the started application only), never trusting the run; the writable place is the run's own
    # scratch and the working copy is read-only. After a brief start grace, if confine.py refused
    # or the sandbox did not come up the shell has already exited and the answer says so (fail
    # closed). The protocol: this reads nothing more from the text makefile; the ready line and
    # then the raw terminal bytes go on the socket directly (_relay_pty), so no byte is buffered
    # away. On any end the whole tree is killed (switchgate.kill_tree) and the pty is closed.
    def _sealed_terminal(self, conn: socket.socket, f, first: dict) -> None:
        from harness.runtime import switchgate

        sid = str(first.get("sealed") or "")
        with self._sealed_lock:
            target = self._sealed.get(sid)
        workspace = Path(str(first.get("workspace") or ""))
        scratch = Path(str(first.get("scratch") or ""))
        if target is None or not target.address:
            conn.sendall((json.dumps({"ready": False, "error": "no such sealed target"}) + "\n").encode())
            return
        if not self._inside(workspace) or not self._inside(scratch):
            conn.sendall((json.dumps({"ready": False,
                                      "error": "refused: a run's own directories only"}) + "\n").encode())
            return
        master = proc = None
        try:
            master, proc = _sealed_shell(target, workspace, scratch, self.hide,
                                         str(first.get("ps1") or ""))
            # A failed confinement (confine.py exits 126) or sandbox leaves the shell dead within
            # the start grace; a live shell past it is confined and joined.
            deadline = time.time() + SEALED_SHELL_START
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.05)
            if proc.poll() is not None:
                conn.sendall((json.dumps({"ready": False, "error": (
                    "the confined terminal did not start (confinement or sandbox refused)"),
                    "exit": proc.returncode}) + "\n").encode())
                return
            conn.sendall((json.dumps({"ready": True, "address": target.address,
                                      "confined": True}) + "\n").encode())
            _relay_pty(conn, master, proc)
        finally:
            if proc is not None:
                with contextlib.suppress(Exception):
                    switchgate.kill_tree(proc)
            if master is not None:
                with contextlib.suppress(OSError):
                    os.close(master)

    # Stops accepting connections (ending the accept loop), removes the socket file, tears down
    # every kept sealed target (on the manager thread, which then ends), and ends the connections
    # still open, so each open session (and each joined terminal) is closed by its own
    # connection's end (harness.runtime.served).
    def stop(self) -> None:
        from harness.runtime import served

        self._stop = True
        # The manager closes every kept target and ends; wait so no namespace outlives the broker.
        self._sealed_jobs.put(None)
        self._sealed_thread.join(timeout=30)
        try:
            served.close(self.sock)
        finally:
            self.path.unlink(missing_ok=True)
            self._conns.end()


# A session served by the run's broker over its Unix socket, with Session's request and close.
class RemoteSession:

    # Wraps a socket connected to the broker.
    def __init__(self, sock: socket.socket):
        self.sock, self.f = sock, sock.makefile("rw", encoding="utf-8")
        self._lock = threading.Lock()
        self.closed: dict | None = None
        self.phases: list[dict] = []
        self.services: list[dict] = []

    # Sends one action through the broker and returns the answer; after the session has ended, or
    # when the broker's connection ends (which marks it closed), an answer saying so.
    # Errors: ValueError through json.loads for a malformed answer; OSError writing to the socket.
    def request(self, action: dict) -> dict:
        with self._lock:
            if self.closed is not None:
                return {"ok": False, "result": "the browser session has ended"}
            self.f.write(json.dumps(action) + "\n")
            self.f.flush()
            line = self.f.readline()
            if not line:
                self.closed = {"ok": False, "op": "close", "assertions": [], "screenshots": []}
                return {"ok": False, "result": "the browser session ended"}
            return json.loads(line)

    # Ends the session once (sends close, then closes the socket) and returns what it recorded;
    # an empty record when the answer was not a close record.
    def close(self) -> dict:
        if self.closed is None:
            out = self.request({"op": "close"})
            self.closed = out if out.get("op") == "close" else {
                "ok": False, "op": "close", "assertions": [], "screenshots": []}
            try:
                self.sock.close()
            except OSError:
                pass
        return self.closed


# Opens a browser session for this process: through the run's broker when HASKAP_BROWSER_SOCKET
# is set (inside a run's sandbox), otherwise directly (open_session).
# Inputs: app is the candidate's launch, sent to the broker as it is.
# Returns: a RemoteSession through the broker, else a Session.
# Errors: BrowserError when the broker answers that the session did not start, or answers
#   something that is not a JSON object (phase "sandbox"); OSError when its socket cannot be
#   reached; through open_session otherwise.
def session(app_dir: Path, artifacts: Path, app: dict | None = None, *, viewport=(1280, 800),
            seconds: int = 900, scale: float = 1, browser: bool = True,
            start_seconds: int | None = None):
    path = os.environ.get(SOCKET_ENV)
    if path:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(path)
        rs = RemoteSession(s)
        rs.f.write(json.dumps({"op": "open", "app_dir": str(app_dir), "artifacts": str(artifacts),
                               "viewport": list(viewport), "seconds": seconds,
                               "scale": scale, "browser": bool(browser),
                               "start_seconds": start_seconds,
                               # The candidate whose environment it runs on.
                               "environment": environment_of(app),
                               **({"launch": app} if isinstance(app, dict) and "services" in app
                                  else {})}) + "\n")
        rs.f.flush()
        line = ""
        try:
            line = rs.f.readline()
            ready = json.loads(line or "{}")
        except ValueError:          # not UTF-8 (UnicodeDecodeError) or not JSON
            ready = None
        if not isinstance(ready, dict):
            s.close()
            raise BrowserError("the run's browser broker answered in a shape Haskap does not know",
                               {"phase": "sandbox", "log": line[:300]})
        if not ready.get("ready"):
            s.close()
            failure = ready.get("failure")
            raise BrowserError(str(ready.get("error") or "the browser session did not start"),
                               failure if isinstance(failure, dict) else None)
        rs.phases = list(ready.get("phases") or [])
        rs.services = list(ready.get("services") or [])
        return rs
    return open_session(app_dir, artifacts, app, viewport=viewport, seconds=seconds, scale=scale,
                        browser=browser, start_seconds=start_seconds)


# ------------------------------------------------------------------ sealed-target clients

# Returns: The run's broker socket path (SOCKET_ENV), or None outside a run's sandbox. The
#   sealed-target operations below go through it, because a process in the run sandbox cannot
#   make a namespace: the broker runs them on the supervisor side.
def broker_socket() -> str | None:
    return os.environ.get(SOCKET_ENV) or None


# Sends one JSON request to the broker and returns its one-line JSON answer.
# Errors: OSError when the socket cannot be reached; BrowserError when the answer is not a JSON
#   object.
def _broker_rpc(path: str, request: dict) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(path)
    try:
        f = s.makefile("rw", encoding="utf-8")
        f.write(json.dumps(request) + "\n")
        f.flush()
        line = f.readline()
    finally:
        s.close()
    try:
        out = json.loads(line or "{}")
    except ValueError:
        raise BrowserError("the run's broker answered in a shape Haskap does not know") from None
    if not isinstance(out, dict):
        raise BrowserError("the run's broker answered in a shape Haskap does not know")
    return out


# Runs every proof on a fresh sealed copy through the run's broker (supervisor side).
# Returns: {"address", "results": [proof entries]}.
# Errors: BrowserError (or the named kind) when the broker refuses or could not run it.
def sealed_proofs(path: str, app_dir, artifacts, launch, findings, *, environment: str = "",
                  seconds: int = 300, start_seconds: int | None = None) -> dict:
    out = _broker_rpc(path, {"op": "sealed-proofs", "app_dir": str(app_dir),
                             "artifacts": str(artifacts), "launch": launch, "environment": environment,
                             "seconds": seconds, "start_seconds": start_seconds,
                             "findings": list(findings)})
    if not out.get("ok"):
        raise BrowserError(str(out.get("error") or "the proofs could not be re-run"),
                           {"kind": out.get("kind")})
    return out


# Opens a sealed target for the Attacker phase through the run's broker and keeps it until
# close_sealed. Returns {"id", "address"}.
# Errors: BrowserError (with the broker's "kind") when it cannot be opened.
def open_sealed(path: str, app_dir, artifacts, launch, *, environment: str = "",
                seconds: int = 1800, start_seconds: int | None = None) -> dict:
    out = _broker_rpc(path, {"op": "sealed-open", "app_dir": str(app_dir),
                             "artifacts": str(artifacts), "launch": launch, "environment": environment,
                             "seconds": seconds, "start_seconds": start_seconds})
    if not out.get("ok"):
        raise BrowserError(str(out.get("error") or "the sealed target could not be opened"),
                           {"kind": out.get("kind")})
    return out


# Tears down a kept sealed target through the run's broker. Never raises.
def close_sealed(path: str, sealed_id: str) -> None:
    with contextlib.suppress(OSError, BrowserError):
        _broker_rpc(path, {"op": "sealed-close", "id": sealed_id})


# Reads one newline-terminated line from a socket one byte at a time, so no byte past the line is
# taken from the kernel buffer (the bytes after it are the raw terminal stream).
# Returns: the line without its newline; "" at end of stream.
def _recv_line(sock: socket.socket) -> str:
    out = bytearray()
    while True:
        b = sock.recv(1)
        if not b:
            break
        if b == b"\n":
            break
        out += b
    return out.decode("utf-8", "replace")


# Opens a live sealed terminal through the run's broker: connects, asks the broker for a confined,
# sandboxed shell joined to the kept sealed target (sealed_id), and returns the connected socket
# once the broker says the shell is ready. The socket then carries the raw terminal stream in
# both directions (the Broker relays it to the supervisor-side shell's pty).
# Inputs: workspace is the agent's working copy; scratch its writable home; ps1 the prompt to set.
# Returns: (the connected socket, the started application's address).
# Errors: BrowserError when the broker refuses (no such target, refused directories, the shell
#   did not start confined); OSError when the socket cannot be reached.
def connect_sealed_terminal(path: str, sealed_id: str, workspace, scratch, *, ps1: str = "") -> tuple:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(path)
    try:
        s.sendall((json.dumps({"op": "sealed-terminal", "sealed": sealed_id,
                               "workspace": str(workspace), "scratch": str(scratch),
                               "ps1": ps1}) + "\n").encode())
        line = _recv_line(s)
    except OSError:
        s.close()
        raise
    try:
        ready = json.loads(line or "{}")
    except ValueError:
        s.close()
        raise BrowserError("the run's broker answered in a shape Haskap does not know") from None
    if not isinstance(ready, dict) or not ready.get("ready"):
        s.close()
        raise BrowserError(str((ready or {}).get("error") or "the sealed terminal did not start"))
    return s, str(ready.get("address") or "")
