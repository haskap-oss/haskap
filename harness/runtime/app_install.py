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
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# What the page may install: the setup components with an installer that works on a Mac.
# git is left out (Apple's command-line tools provide it); uv is installed by the
# components that need it (voice: harness.voice.install).
APP_COMPONENTS = ("node", "codex", "kimi-code", "claude-code", "pnpm", "chrome", "cad",
                  "documents", "writing", "voice")
# Graphviz is built from source within writing: allow a long time, then stop the job.
TIMEOUT = 3600
_RESULT = "HASKAP-APP-INSTALL-RESULT "
_LOCK = threading.Lock()
_JOB: dict = {"state": "idle"}
_PROCESS: subprocess.Popen | None = None


# Returns: True when this backend is the native Mac app (harness.desktop_host).
def available() -> bool:
    from harness import desktop_host

    return desktop_host.kind() == desktop_host.NATIVE_MACOS


# Returns: The current job as the page reads it: {"available", "state" (idle, running,
#   installed, failed, cancelled, timed_out), "component", "name", "lines", "result",
#   "started", "finished"}.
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
        return 404, {"error": "Installs from this page are available in the Haskap Mac app only. "
                              "On Linux, ./setup.sh install <name> installs a component."}
    if cid not in APP_COMPONENTS:
        return 400, {"error": "Choose one of Haskap's components to install."}
    from harness import install

    comp = next((c for c in install.components() if c.id == cid), None)
    if comp is None or not comp.installable or comp.state == "unavailable":
        why = comp.view()["detail"] if comp is not None else ""
        return 409, {"error": f"{comp.name if comp else cid} cannot be installed on this Mac."
                              + (f" {why}" if why else "")}
    if busy:
        return 409, {"error": "Finish or stop the runs and conversations that are under way, "
                              "then install: an install may replace tools they use."}
    with _LOCK:
        if _JOB.get("state") == "running":
            return 409, {"error": f"{_JOB.get('name') or 'Another component'} is being installed; "
                                  "wait for it to finish."}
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
                                    stderr=subprocess.STDOUT, text=True, errors="replace",
                                    start_new_session=True)
            _PROCESS = proc
        timer = threading.Timer(TIMEOUT, _stop, args=(proc,))
        timer.start()
        try:
            for raw in proc.stdout:
                line = raw.rstrip("\n")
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
            _JOB.update(state=state, result=result[:2000], finished=time.time())
        try:
            from harness.subscription import native_claude

            native_claude.find(fresh=True)   # the next status read sees a new install at once
        except Exception:  # noqa: BLE001, S110 - only a cache refresh
            pass


def _stop(proc: subprocess.Popen) -> None:
    with _LOCK:
        if proc.poll() is None:
            _JOB["timed_out"] = True
    _kill(proc)


def _kill(proc: subprocess.Popen) -> None:
    # The job's own process group only (start_new_session); never by name.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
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
    ok, line = install.install_component(argv[0])
    print(_RESULT + json.dumps({"ok": ok, "line": line}), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    # Isolated mode (-I) puts neither this folder nor the working directory on sys.path.
    sys.path.insert(0, str(ROOT))
    sys.stdout.reconfigure(line_buffering=True)
    sys.exit(_main(sys.argv[1:]))
