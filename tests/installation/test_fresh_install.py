# tests/installation/test_fresh_install.py
# Purpose: Checks ./setup.sh in a fresh clone with a home directory of its own,
#   with the real downloads.
# Used by: pytest (scripts/run_tests.py collects it; opt-in, see below).
#
# setup.sh downloads uv, Python, every package in requirements.lock, Node, Codex,
# the Kimi Code CLI and Claude Code, and builds the CAD tools from their pinned
# sources; only the system packages and Google Chrome come from this computer. Opt in with HASKAP_FRESH_INSTALL_TESTS=1: it takes
# several minutes and some hundreds of megabytes. Nothing signs in to anything and
# no model is called.

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# Returns the version config/toolchains.yaml pins for `name`.
def _pinned(name: str) -> str:
    from harness.runtime import toolchains

    return str(toolchains.declared()[name]["version"])

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(os.environ.get("HASKAP_FRESH_INSTALL_TESTS") != "1",
                       reason="needs the network: "
                              "downloads uv, Python, every locked package, Node, Codex, the Kimi Code CLI and Claude Code"
                              " and builds the CAD tools (several minutes, hundreds of MB): set HASKAP_FRESH_INSTALL_TESTS=1"),
]


# Clones this checkout into tmp_path/haskap and returns the clone's path.
def _clone(tmp_path: Path) -> Path:
    dest = tmp_path / "haskap"
    subprocess.run(["git", "clone", "-q", str(ROOT), str(dest)], check=True)
    return dest


# Returns a minimal shell environment with its own HOME: no virtual environment,
# no harness or uv on PATH, no XDG directories set.
def _env(tmp_path: Path) -> dict:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {"HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
            "TERM": "dumb", "USER": os.environ.get("USER", "")}


# Runs ./setup.sh with `args` in the clone and prints its output.
# Returns: stdout and stderr combined.
# Errors: AssertionError when setup.sh exits non-zero.
def _run(clone: Path, env: dict, *args: str, timeout: float = 1800) -> str:
    out = subprocess.run(["./setup.sh", *args], cwd=clone, env=env, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, timeout=timeout, check=False)
    text = out.stdout + out.stderr
    print(text)
    assert out.returncode == 0, text[-3000:]
    return text


# Returns a loopback port no server of this test session bound recently
# (tests/support/testroot.py).
def _free_port() -> int:
    from tests.support import testroot

    return testroot.free_port("127.0.0.1")


# Requests /api/setup/status with a setup token.
# Returns: the HTTP status code.
def _status(port: int, token: str) -> int:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/setup/status",
                                 headers={"X-Haskap-Setup": token})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


# Runs Python code with the clone's own .venv interpreter and environment.
# Returns: its stdout.
# Errors: subprocess.CalledProcessError when the code fails.
def _in_clone(clone: Path, env: dict, code: str) -> str:
    out = subprocess.run([str(clone / ".venv/bin/python"), "-c", code], cwd=clone,
                         env={**env, "OPENHANDS_SUPPRESS_BANNER": "1"}, capture_output=True,
                         text=True, timeout=120, check=True)
    return out.stdout


# Checks a full install: every pinned tool is reported installed, the setup link
# works, all data is in the clone's haskap-data, a rerun finds everything done and
# replaces the link, and after enrollment a rerun prints the sign-in address and no
# setup link.
def test_a_fresh_clone_installs_everything_and_a_rerun_finds_it_done(tmp_path):
    clone, env, port = _clone(tmp_path), _env(tmp_path), _free_port()
    home = Path(env["HOME"])
    try:
        first = _run(clone, env, "--no-browser", "--port", str(port))
        assert f"uv {_pinned('uv')}: downloading" in first
        assert "Python packages: installing from requirements.lock" in first
        for part in (f"Node {_pinned('node')} installed", f"Codex {_pinned('codex')} installed",
                     f"Kimi Code CLI {_pinned('kimi_code')} installed",
                     f"Claude Code {_pinned('claude_code')} installed", "CAD tools installed at"):
            assert part in first, part
        assert "!!" not in first, "nothing failed to install"
        assert "#setup=" in first
        token = first.split("#setup=", 1)[1].split()[0]
        assert _status(port, token) == 200
        # Everything Haskap keeps is in the clone's haskap-data; nothing in the home.
        assert (clone / "haskap-data/state" / f"ui-{port}.log").exists()
        assert json.loads((clone / "haskap-data/config/install.json").read_text())["port"] == port
        assert not (home / ".config/haskap").exists() and not (home / ".local/state/haskap").exists()

        # Again: everything found done, the same Haskap, a new link.
        again = _run(clone, env, "--no-browser", "--port", str(port), timeout=300)
        assert f"uv {_pinned('uv')}: installed" in again and "Python packages: installed" in again
        assert "Installing what Haskap uses" not in again
        assert "already running" in again
        newer = again.split("#setup=", 1)[1].split()[0]
        assert _status(port, newer) == 200 and _status(port, token) == 403

        # Setup done (the owner enrolled): a rerun opens the sign-in page, and
        # no setup link opens anything any more.
        _in_clone(clone, env, "from tests.support import signin; signin.enroll()")
        done = _run(clone, env, "--no-browser", timeout=300)
        assert f"Haskap is ready: open http://127.0.0.1:{port}/" in done
        assert "#setup=" not in done and _status(port, newer) == 403
        state = _run(clone, env, "status", timeout=120)
        assert "Haskap is running" in state
    finally:
        subprocess.run(["./setup.sh", "stop", "--port", str(port)], cwd=clone, env=env,
                       capture_output=True, timeout=60, check=False)


# Checks that setup.sh interrupted with SIGINT during package downloads is not
# marked installed, and that a rerun keeps the finished uv download and completes.
def test_an_interrupted_install_continues_where_it_stopped(tmp_path):
    clone, env = _clone(tmp_path), _env(tmp_path)
    proc = subprocess.Popen(["./setup.sh", "--no-start", "--required-only"], cwd=clone, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, start_new_session=True)
    seen = []
    # uv's cache in the clone's own home: a package in it is a download done.
    archives = Path(env["HOME"]) / ".cache" / "uv"

    # Returns True once uv's cache in the clone's home holds a downloaded archive.
    def downloading() -> bool:
        return any(any(d.iterdir()) for d in archives.glob("archive-v*") if d.is_dir())

    for line in proc.stdout:
        seen.append(line)
        if "Python packages: installing" in line:
            deadline = time.monotonic() + 600       # in the middle of the downloads
            while not downloading():
                assert proc.poll() is None, "".join(seen) + "\nit ended before a download was seen"
                assert time.monotonic() < deadline, "no package download was seen in uv's cache"
                time.sleep(0.05)
            os.killpg(proc.pid, signal.SIGINT)
            break
    rest = proc.stdout.read()
    proc.wait(timeout=60)
    print("".join(seen) + rest)
    assert proc.returncode != 0
    assert not (clone / ".venv/.haskap-installed").exists(), "stopped before it finished"
    again = _run(clone, env, "--no-start", "--required-only")
    assert f"uv {_pinned('uv')}: installed" in again, "the finished download is kept"
    assert "Python packages: installing" in again and "Installed." in again
    assert (clone / ".venv/.haskap-installed").exists()
