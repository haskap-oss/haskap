# adapters/bambooai_adapter/shim/haskap_bamboo_app.py
# Purpose: Runs BambooAI's own web app (the app entry point, `bambooai serve`, unmodified from
#   its pinned source) with its analysis EXECUTION_MODE set to "api", so the web app's
#   integrations (SweatStack, Intervals.icu, Endura) work: upstream implements their data fetch only in
#   the executor service, and there is no Docker in the jail. This shim starts that executor
#   (catalog_upstream/bambooai/containers/executor/code_executor_api.py, a Flask app the hosted
#   service runs) in the jail, as a loopback service on 127.0.0.1:5000, and points the web app
#   at it.
#   This module is the app entry point's GRANT_RUN target (runner.py launches it as
#   ``python -m haskap_bamboo_app`` under grant_env.guard_python). So before its code runs,
#   Haskap's grant guard (adapters/_shared/injail/grant_guard.install, via grant_run.py) is
#   installed in this process: the grant is held in this process alone, and every subprocess
#   this process starts is confined in a Landlock domain of its own with the grant's variables
#   stripped from its environment. Therefore:
#   * the executor is spawned as a subprocess of this process with a clean environment that
#     holds no grant token and no model or integration secret, so it runs confined and
#     grant-free — the same proven path that already confines BambooAI's local kernel worker.
#     The executor runs the Python its model writes (exec() at /execute) and fetches integration
#     data with tokens the web app passes per request in the HTTP body; it calls no model and
#     needs no grant;
#   * the web app itself runs IN this process (werkzeug, no fork), so it keeps the grant its
#     model client reads (the LLM calls through Haskap's proxy).
#   Each analysis asked in it says as its steps begin (haskap_bamboo_steps.py).
#   On exit, the executor child is stopped.
# Used by: adapters/bambooai_adapter/runner.py (_app), inside the jail; this folder is on
#   PYTHONPATH. Runs under the entry's own Python.
#
# Exit status: 0 when the web app was closed; non-zero when the executor never became healthy.

from __future__ import annotations

import argparse
import atexit
import glob
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# The port the executor binds (0.0.0.0:5000, hard-coded in its code_executor_api.py __main__;
# upstream is never changed, so this is fixed). Internal to the jail, not previewed.
EXECUTOR_PORT = 5000
EXECUTOR_BASE_URL = f"http://127.0.0.1:{EXECUTOR_PORT}"
# How long to wait for the executor to answer /health before giving up (its first start loads
# pandas, pyarrow, matplotlib and the analysis libraries).
HEALTH_TIMEOUT_S = 90
# What the executor's downloads need of this process's environment, and no secret: the run's one
# way out (its jail has no other route to its data sources) and the certificates trusted there.
NETWORK_ENV = ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy",
               "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")


# Returns: The clean environment the executor runs with: HOME, TMPDIR and the cache folders
#   under ``exec_dir`` (all writable scratch), PATH and LANG carried through, PYTHONPATH the
#   executor's own source (for its sibling ``intervals_store`` and kernel modules) and the
#   venv's site-packages, matplotlib headless, byte-compilation off (its source is read-only),
#   and the way out its downloads take (NETWORK_ENV).
#   It holds NO grant token and NO model or integration secret: the executor calls no model and
#   is handed each request's integration token in the HTTP body, so it needs none.
def executor_env(source: Path, venv_python: Path, exec_dir: Path) -> dict[str, str]:
    venv = venv_python.resolve().parent.parent
    site = glob.glob(str(venv / "Lib" / "site-packages" if sys.platform == "win32"
                         else venv / "lib" / "python*" / "site-packages"))
    pythonpath = os.pathsep.join([str(source), *site])
    cache = exec_dir / "cache"
    mpl = exec_dir / "matplotlib"
    for d in (exec_dir, cache, mpl):
        d.mkdir(parents=True, exist_ok=True)
    return {
        "HOME": str(exec_dir), "TMPDIR": str(exec_dir),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
        "PYTHONPATH": pythonpath,
        "XDG_CACHE_HOME": str(cache),
        "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(mpl),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
        "TERM": "dumb", "NO_COLOR": "1",
        # The executor's kernel session cap, as the hosted service's container sets it.
        "KERNEL_MAX_SESSIONS": "4",
        # (Windows: its system folder, which sockets and the C library need, and its own names
        # for the home and temporary folders.)
        **({"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"), "TEMP": str(exec_dir),
            "TMP": str(exec_dir), "USERPROFILE": str(exec_dir)}
           if sys.platform == "win32" else {}),
        **{k: os.environ[k] for k in NETWORK_ENV if k in os.environ},
    }


# Returns: The executor started as a subprocess of this process, with ``executor_env`` (no
#   grant, no secret). Because Haskap's grant guard is already installed in this process
#   (GRANT_RUN), this child is confined in a Landlock domain of its own and grant-free. Its
#   working folder is ``exec_dir`` (its datasets cache lives under it); it binds 0.0.0.0:5000.
def start_executor(source: Path, venv_python: Path, exec_dir: Path) -> subprocess.Popen:
    script = source / "code_executor_api.py"
    if not script.is_file():
        raise SystemExit(f"bambooai: the executor source is missing ({script})")
    return subprocess.Popen([str(venv_python), str(script)],
                            env=executor_env(source, venv_python, exec_dir),
                            cwd=str(exec_dir))


# Returns: True once the executor answers GET /health with 200 within ``timeout`` seconds, or
#   False if it exits or never does.
def wait_healthy(proc: subprocess.Popen, timeout: float = HEALTH_TIMEOUT_S) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(f"{EXECUTOR_BASE_URL}/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


# Stops the executor child (a plain terminate, then a kill if it lingers).
def stop_executor(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run BambooAI's web app with an in-jail executor.")
    # The executor's own source folder (…/containers/executor), holding code_executor_api.py
    # and its sibling modules (intervals_store, the kernel).
    ap.add_argument("--source", required=True)
    ap.add_argument("--venv-python", required=True)
    # The web app's working folder (its threads, datasets, memory, settings), kept across runs.
    ap.add_argument("--home", required=True)
    ap.add_argument("--app-port", type=int, required=True)
    # Where the executor runs and keeps its datasets cache (a writable scratch folder).
    ap.add_argument("--exec-dir", required=True)
    args = ap.parse_args(argv)

    proc = start_executor(Path(args.source), Path(args.venv_python), Path(args.exec_dir))
    atexit.register(stop_executor, proc)
    if not wait_healthy(proc):
        stop_executor(proc)
        print(f"bambooai: the executor did not become healthy at {EXECUTOR_BASE_URL}/health "
              f"within {HEALTH_TIMEOUT_S}s", file=sys.stderr)
        return 1
    print(f"bambooai: executor healthy at {EXECUTOR_BASE_URL}", file=sys.stderr)

    # Point the web app at the in-jail executor: upstream's DIRECT_EXECUTOR_URL path, which
    # makes EXECUTION_MODE api and ignores BAMBOO_COMPUTE (bambooai/web_app/app.py,
    # bambooai/cli.py resolve_compute). Read at the web app's import, so set before serve.
    os.environ["EXECUTION_MODE"] = "api"
    os.environ["EXECUTOR_API_BASE_URL"] = EXECUTOR_BASE_URL
    # Serve in this one process (werkzeug, no fork), so the web app stays the grant-holding
    # guarded process; its model client reads the grant here. gunicorn would fork a worker.
    os.environ["BAMBOO_SERVER"] = "werkzeug"

    # A plain stop (SIGTERM) unwinds through serve so the executor is stopped on the way out.
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))

    from bambooai import cli
    from haskap_bamboo_export import limit_exports
    from haskap_bamboo_steps import say_steps

    say_steps()
    limit_exports()
    try:
        cli.main(["serve", "--home", args.home, "--host", "127.0.0.1",
                  "--port", str(args.app_port), "--no-browser"])
    finally:
        stop_executor(proc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
