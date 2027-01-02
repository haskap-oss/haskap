# tests/runtime/test_container_mount.py
# Purpose: harness.runtime.container_mount: a container's files are mounted once, for this process and the commands it
#   starts on them alone: any number work on them at once, nobody else sees them, and nothing is left of them however
#   this process ends, a kill included, or when they cannot be mounted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import container, container_mount, jail

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Haskap's container engine runs on Linux only")
# Haskap's part, as a process that can be killed: it mounts what is in folder argv[2], starts a command on it that
# waits and says so, one more in the middle of its start, and waits itself.
HOLDS = '''
import subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from tests.runtime.test_container_mount import command, mounted
m = mounted(Path(sys.argv[2]))
p = subprocess.Popen(command(m.inside(), m.at, "echo on; sleep 600"), stdout=subprocess.PIPE)
p.stdout.readline()
q = subprocess.Popen(command(m.inside(), m.at, "sleep 600"))
print("on", flush=True)
time.sleep(600)
'''


# Returns: The files of the folder ``top``, made there, mounted.
def mounted(top: Path, **how) -> container_mount.Mount:
    for name in ("image/srv", "upper", "work", "at"):
        (top / name).mkdir(parents=True, exist_ok=True)
    (top / "image" / "srv" / "image").write_text("image\n", encoding="utf-8")
    return container_mount.make(top / "image", top / "upper", top / "work", top / "at", **how)


# Returns: The command that runs the shell's ``line`` in a jail on the files, as the engine's are made: this computer's
#   programs are in it for that.
def command(inside: container_mount.Inside, at: Path, line: str) -> list[str]:
    usr = [a for d in ("bin", "lib", "lib64", "sbin") if Path("/", d).exists() for a in ("--ro-bind", f"/{d}", f"/{d}")]
    return [*inside.argv(), "bwrap", "--unshare-user", "--uid", "0", "--gid", "0", "--bind", str(at), "/", *usr,
            *jail.ro("/usr"), "--unshare-net", *jail.BASE_FLAGS, "--", "/bin/sh", "-c", line]


# Returns: The processes that have something of the folder ``top`` mounted.
def still(top: Path) -> list[str]:
    found = []
    for p in Path("/proc").glob("[0-9]*/mountinfo"):
        with contextlib.suppress(OSError):
            if str(top) in p.read_text(encoding="utf-8", errors="replace"):
                found.append(p.parent.name)
    return found


# Waits until nothing of ``top`` is mounted in any process. (The last of it is written to disk first.)
def gone(top: Path) -> None:
    end = time.monotonic() + 90
    while still(top):
        assert time.monotonic() < end, still(top)
        time.sleep(0.05)


@pytest.fixture(autouse=True)
def _here():
    why = container.problem() or container_mount.problem()
    if why:
        pytest.skip(why)


# Checks that a command sees what another one and this process put there, that only what is started on them does, and
#   that they are gone with the last one.
def test_what_is_mounted_is_for_what_is_started_on_it(tmp_path):
    m = mounted(tmp_path)
    assert not still(tmp_path) and not list((tmp_path / "at").iterdir())
    inside = m.inside()
    try:
        run = subprocess.Popen(command(inside, m.at, "cat /srv/image; read _; cat /srv/mine; echo hers >/srv/image"),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert run.stdout.readline() == "image\n" and still(tmp_path)
        with open(os.open("srv/mine", os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=m.root), "w", encoding="utf-8") as f:
            f.write("mine\n")
        # Closed here, it stays for the command, and for one that was to start on it.
        began = time.monotonic()
        m.close()
        assert time.monotonic() - began < 1
        late = subprocess.run(command(inside, m.at, "cat /srv/mine"), capture_output=True, text=True, check=False)
        assert late.stdout == "mine\n", late
        assert run.communicate("\n")[0] == "mine\n" and run.returncode == 0
    finally:
        inside.close()
    gone(tmp_path)
    assert (tmp_path / "image" / "srv" / "image").read_text(encoding="utf-8") == "image\n"
    assert (tmp_path / "upper" / "srv" / "image").read_text(encoding="utf-8") == "hers\n"


# Checks that nothing runs or is mounted any more once the process that holds it was killed.
def test_nothing_of_it_outlives_haskap(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", HOLDS, str(ROOT), str(tmp_path)], stdout=subprocess.PIPE, text=True,
                         cwd=ROOT)
    try:
        assert p.stdout.readline() == "on\n" and len(still(tmp_path)) >= 2
    finally:
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
    gone(tmp_path)


# Checks that a start that fails, or is ended, says so and leaves nothing open or running.
def test_what_cannot_be_mounted_leaves_nothing(tmp_path):
    held, seen = len(os.listdir("/proc/self/fd")), []
    with pytest.raises(container_mount.MountError, match="bwrap: "):
        mounted(tmp_path, more=["--bind", str(tmp_path / "none"), str(tmp_path / "at")], started=seen.append)
    with pytest.raises(container_mount.MountError):
        mounted(tmp_path, started=lambda p: (seen.append(p), p.kill()))
    assert [p.poll() is not None for p in seen] == [True, True] and len(os.listdir("/proc/self/fd")) == held
    gone(tmp_path)
