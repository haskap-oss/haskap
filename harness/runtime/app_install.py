# harness/runtime/app_install.py
# Purpose: Runs one owner-requested install of a pinned Haskap component at a time, from the native Mac app's page.
# Used by: harness.ui.server (GET/POST /api/install, GET /api/install/job), and as a script (the job's child process).
"""In-app installs for the native Mac app, which has no ./setup.sh.

The page names a component id and nothing else: no URL, path, command or
environment comes from the browser. The install runs in a child process of
the backend (never in the renderer), started from this file with the backend's
own interpreter in isolated mode (-I) and the credential-free environment of
``run_env.subprocess_env``; the child calls ``harness.install.install_component``,
the same installer ``harness setup install`` uses, with every checksum and
signature check unchanged. Everything goes into the app's own data folder
(``toolchains.install_root``): no sudo, nothing outside it.

Refused (nothing starts) when: this backend is not the native Mac app; the id is
not one of APP_COMPONENTS, or the component cannot be installed on this Mac;
another install is running; or a workflow run or conversation turn of this
backend is under way (an install may replace a toolchain folder that a running
agent uses). One job at a time; its state and output lines are memory-only and
shown to the signed-in owner on this Mac.
"""
from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness.runtime import run_control
from harness.ui.words import tr

ROOT = Path(__file__).resolve().parents[2]
# What the page may install: the setup components with an installer that works on a Mac.
# git is left out (Apple's command-line tools provide it); uv is installed by the
# components that need it (voice: harness.voice.install).
APP_COMPONENTS = ("node", "codex", "kimi-code", "claude-code", "chrome", "documents", "voice")
# An install's downloads can be large: allow a long time, then stop the job.
TIMEOUT = 3600
_RESULT = "HASKAP-APP-INSTALL-RESULT "
# The child's download progress, one marked JSON line at a time (_watch_downloads):
# {"name": the file, "done": its bytes so far, "total": its size or 0 when the server gives
# none, "all": every download's bytes so far}.
_PROGRESS = "HASKAP-APP-INSTALL-PROGRESS "
# How often the child says a download's progress, at most (seconds).
PROGRESS_EVERY = 0.5
_LOCK = threading.Lock()
_JOB: dict = {"state": "idle"}
_PROCESS: subprocess.Popen | None = None


# Returns: True when this backend is the native Mac app (harness.desktop_host).
def available() -> bool:
    from harness import desktop_host

    return desktop_host.kind() == desktop_host.NATIVE_MACOS


# Returns: The current job as the page reads it: {"available", "state" (idle, running,
#   installed, failed, cancelled, timed_out), "component", "name", "lines", "result",
#   "started", "finished", and while a download runs "progress" ({"name", "done", "total",
#   "all"}, as _PROGRESS)}.
def snapshot() -> dict:
    with _LOCK:
        job = {**_JOB, "lines": list(_JOB.get("lines") or [])}
    job["available"] = available()
    job["components"] = list(APP_COMPONENTS)
    return job


# Returns: (http status, answer). Starts the install of cid in a background thread, or
#   refuses with why. busy says whether a workflow run or conversation turn of this backend
#   is under way.
def start(cid: str, *, busy: bool) -> tuple[int, dict]:
    if not available():
        return 404, {"error": tr("Installs from this page are available in the Haskap Mac app only. "
                                 "On Linux, ./setup.sh install <name> installs a component.")}
    if cid not in APP_COMPONENTS:
        return 400, {"error": tr("Choose one of Haskap's components to install.")}
    from harness import install

    comp = next((c for c in install.components() if c.id == cid), None)
    if comp is None or not comp.installable or comp.state == "unavailable":
        why = comp.view()["detail"] if comp is not None else ""
        return 409, {"error": tr("{name} cannot be installed on this Mac.",
                                 name=comp.name if comp else cid) + (f" {why}" if why else "")}
    if busy:
        return 409, {"error": tr("Finish or stop the runs and conversations that are under way, "
                                 "then install: an install may replace tools they use.")}
    with _LOCK:
        if _JOB.get("state") == "running":
            return 409, {"error": tr("{name} is being installed; wait for it to finish.",
                                     name=_JOB.get("name")) if _JOB.get("name")
                         else tr("Another component is being installed; wait for it to "
                                 "finish.")}
        _JOB.clear()
        _JOB.update(state="running", component=cid, name=comp.name, started=time.time(),
                    lines=[f"Installing {comp.name}…"], result="")
        threading.Thread(target=_run, args=(cid,), daemon=True).start()
    return 202, snapshot()


# The child's command line: this file under the backend's interpreter, isolated.
def command(cid: str) -> list[str]:
    if cid not in APP_COMPONENTS:
        raise ValueError(cid)
    return [sys.executable, "-I", str(Path(__file__).resolve()), cid]


def _add(line: str) -> None:
    with _LOCK:
        lines = _JOB.setdefault("lines", [])
        lines.append(line[:600])
        del lines[:-200]


def _run(cid: str) -> None:
    global _PROCESS
    from harness.runtime.run_env import subprocess_env

    state, result = "failed", ""
    try:
        with _LOCK:
            if _JOB.get("cancel_requested"):
                state = "cancelled"
                return
            proc = subprocess.Popen(command(cid), cwd=ROOT, env=subprocess_env(cwd=ROOT),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                    start_new_session=True)
            _PROCESS = proc
        timer = threading.Timer(TIMEOUT, _stop, args=(proc,))
        timer.start()
        try:
            for raw in proc.stdout:
                line = raw.rstrip("\n")
                if line.startswith(_PROGRESS):
                    _progress(line[len(_PROGRESS):])
                    continue
                if line.startswith(_RESULT):
                    try:
                        answer = json.loads(line[len(_RESULT):])
                    except ValueError:
                        continue
                    result = str(answer.get("line") or "")
                    state = "installed" if answer.get("ok") else "failed"
                elif line.strip():
                    _add(line)
            code = proc.wait()
        finally:
            timer.cancel()
            proc.stdout.close()
        if _JOB.get("cancel_requested"):
            state = "cancelled"
        elif _JOB.get("timed_out"):
            state = "timed_out"
        elif code != 0 and state == "installed":
            state = "failed"
        elif code != 0 and not result:
            result = f"The installer stopped (exit {code})."
    except Exception as exc:  # noqa: BLE001 - any failure to run the job is reported as failed
        state, result = "failed", f"The install could not run ({type(exc).__name__})."
    finally:
        with _LOCK:
            _PROCESS = None
            _JOB.pop("progress", None)
            _JOB.update(state=state, result=result[:2000], finished=time.time())
        try:
            from harness.subscription import native_claude

            native_claude.find(fresh=True)   # the next status read sees a new install at once
        except Exception:  # noqa: BLE001, S110 - only a cache refresh
            pass


# Keeps the child's latest download progress (a _PROGRESS line's JSON) on the job; a line that
#   is not one is left out.
def _progress(raw: str) -> None:
    try:
        got = json.loads(raw)
        view = {"name": str(got.get("name") or "")[:120], "done": max(0, int(got["done"])),
                "total": max(0, int(got.get("total") or 0)), "all": max(0, int(got["all"]))}
    except (ValueError, TypeError, KeyError, AttributeError):
        return
    with _LOCK:
        _JOB["progress"] = view


def _stop(proc: subprocess.Popen) -> None:
    with _LOCK:
        if proc.poll() is None:
            _JOB["timed_out"] = True
    _kill(proc)


def _kill(proc: subprocess.Popen) -> None:
    # The job's own process group only (start_new_session); never by name.
    try:
        run_control.signal_popen_group(proc, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


# Ends a running job when the backend closes. An install interrupted this way leaves the
# previous state (each installer renames a finished folder into place).
def cancel() -> None:
    with _LOCK:
        if _JOB.get("state") != "running":
            return
        _JOB["cancel_requested"] = True
        proc = _PROCESS
    if proc is not None:
        _kill(proc)


# In the child only: every download made through urllib.request.urlopen says its progress as
#   _PROGRESS lines (the file's name, its bytes so far and its size when the server gives one,
#   and all downloads' bytes so far), at most every PROGRESS_EVERY seconds and at its end. The
#   bytes read are unchanged: each installer checks them as before.
def _watch_downloads(out=None) -> None:
    import urllib.parse
    import urllib.request

    out = out or sys.stdout
    real = urllib.request.urlopen
    seen = {"all": 0}

    class Counted:
        def __init__(self, resp, url: str):
            self._resp, self._done, self._said = resp, 0, 0.0
            self._name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
            try:
                self._total = int(resp.headers.get("Content-Length") or 0)
            except (TypeError, ValueError, AttributeError):
                self._total = 0

        def _say(self, end: bool = False) -> None:
            now = time.monotonic()
            if not end and now - self._said < PROGRESS_EVERY:
                return
            self._said = now
            print(_PROGRESS + json.dumps({"name": self._name, "done": self._done,
                                          "total": self._total, "all": seen["all"]}),
                  file=out, flush=True)

        def read(self, *args, **kwargs):
            block = self._resp.read(*args, **kwargs)
            self._done += len(block)
            seen["all"] += len(block)
            self._say(end=not block)
            return block

        def readinto(self, buf):
            n = self._resp.readinto(buf)
            self._done += n or 0
            seen["all"] += n or 0
            self._say(end=not n)
            return n

        def __enter__(self):
            self._resp.__enter__()
            return self

        def __exit__(self, *exc):
            return self._resp.__exit__(*exc)

        def __iter__(self):
            return iter(self._resp)

        def __getattr__(self, name):
            return getattr(self._resp, name)

    def urlopen(url, *args, **kwargs):
        target = url if isinstance(url, str) else getattr(url, "full_url", "")
        return Counted(real(url, *args, **kwargs), str(target))

    urllib.request.urlopen = urlopen


# The child: installs one component through harness.install.install_component and prints
# its result as one marked JSON line (the installers' own progress lines come before it).
def _main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in APP_COMPONENTS:
        print(_RESULT + json.dumps({"ok": False, "line": "unknown component"}), flush=True)
        return 2
    from harness import install

    if not install.native_mac():
        print(_RESULT + json.dumps({"ok": False, "line": "refused: not the Haskap Mac app"}),
              flush=True)
        return 2
    _watch_downloads()
    ok, line = install.install_component(argv[0])
    print(_RESULT + json.dumps({"ok": ok, "line": line}), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    # Isolated mode (-I) puts neither this folder nor the working directory on sys.path.
    sys.path.insert(0, str(ROOT))
    from harness.platform import leaving

    with leaving.process():
        sys.stdout.reconfigure(line_buffering=True)
        sys.exit(_main(sys.argv[1:]))
