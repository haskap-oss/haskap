# tests/native_runtime/test_windows_grant_guard.py
# Purpose: The grant guard (adapters/_shared/injail/grant_guard.py) on Windows, where Popen takes
#   no preexec_fn: a guarded program starts its commands (install() and confine_others()), each
#   without the grant, and, in a real AppContainer of this PC, no other process of the container
#   can open the guarded one to read its memory (confine.protect_process), which a process of the
#   same container can do by default; and a folder of a program's own made there
#   (confine.private_folder: a nested client's home) is one it can use.
# Used by: pytest (scripts/run_tests.py collects it). The jailed checks run only on a Windows PC
#   whose sandbox passes its checks.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INJAIL = ROOT / "adapters" / "_shared" / "injail"

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' Popen and sandbox")


def _sandbox_problem() -> str:
    if sys.platform != "win32":
        return "not Windows"
    from harness.runtime import windows_jail

    return windows_jail.problem()


# What the guarded program runs, holding the grant: the guard installed (or confine_others, with "others"), a
# child started (it would raise ValueError with a preexec_fn), which reports whether it has the
# grant and whether it can open its parent to read its memory.
PROGRAM = r'''
import ctypes, os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import grant_guard
mode = sys.argv[2]
if mode != "child":
    # (Set here: a jail passes its program only the allow-listed part of its environment.)
    os.environ.update(HX_GRANT="hx-" + "g" * 32, HASKAP_CLIENT_ONLY="HX_GRANT")
if mode == "child":
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    h = k.OpenProcess(0x0010 | 0x0400, False, int(sys.argv[3]))
    print("grant=" + str("HX_GRANT" in os.environ), "open=" + str(bool(h)))
    sys.exit(0)
got = grant_guard.install() if mode == "install" else grant_guard.confine_others()
env = None if mode == "install" else {k: v for k, v in os.environ.items() if k != "HX_GRANT"}
p = subprocess.run([sys.executable, "-I", __file__, sys.argv[1], "child", str(os.getpid())],
                   capture_output=True, text=True, env=env)
print(p.stdout.strip() or p.stderr[-400:])
'''


@on_windows
@pytest.mark.parametrize("mode", ["install", "confine_others"])
def test_a_guarded_program_starts_its_commands_on_windows(tmp_path, mode):
    prog = tmp_path / "guarded.py"
    prog.write_text(PROGRAM, encoding="utf-8")
    env = {**{k: os.environ[k] for k in ("SystemRoot", "PATH") if k in os.environ},
           "HX_GRANT": "hx-" + "g" * 32, "HASKAP_CLIENT_ONLY": "HX_GRANT"}
    p = subprocess.run([sys.executable, "-I", str(prog), str(INJAIL), mode],
                       capture_output=True, text=True, timeout=120, env=env, check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    # Outside a container the person's own processes may open it; the grant never reaches the
    # child.
    assert "grant=False" in p.stdout, p.stdout


@pytest.mark.skipif(bool(_sandbox_problem()), reason="Windows' sandbox does not pass its checks")
@pytest.mark.parametrize("mode", ["install", "confine_others"])
def test_no_other_process_of_the_container_can_read_the_guarded_one(tmp_path, mode):
    from harness.runtime import confine

    prog = tmp_path / "prog" / "guarded.py"
    prog.parent.mkdir()
    prog.write_text(PROGRAM, encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    argv = confine.command([sys.executable, "-I", str(prog), str(INJAIL), mode], [str(work)],
                           readable=[str(prog.parent), str(INJAIL)])
    env = {**{k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ},
           "HX_GRANT": "hx-" + "g" * 32, "HASKAP_CLIENT_ONLY": "HX_GRANT"}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert "grant=False open=False" in p.stdout, (p.stdout, p.stderr[-1500:])


# What a program run with -I (as the nested clients' wrappers are, so the jail's sitecustomize
# does not help it) does with a folder of its own: makes it, writes a file in it as a nested
# Codex's home gets its auth.json (O_EXCL, 0o600), and reads it back.
PRIVATE = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
import confine
home = confine.private_folder("nested-x-", sys.argv[2])
fd = os.open(os.path.join(home, "auth.json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write("{}")
print("made", os.path.basename(home), open(os.path.join(home, "auth.json")).read())
'''


# In a real AppContainer, a folder of its own made with private_folder is one it may use, where a
# folder Python makes private by mode (3.12.4 and later) names no container.
@pytest.mark.skipif(bool(_sandbox_problem()), reason="Windows' sandbox does not pass its checks")
def test_a_private_folder_made_in_the_container_is_its_own(tmp_path):
    from harness.runtime import confine

    prog = tmp_path / "prog" / "private.py"
    prog.parent.mkdir()
    prog.write_text(PRIVATE, encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    argv = confine.command([sys.executable, "-I", str(prog), str(INJAIL), str(work)], [str(work)],
                           readable=[str(prog.parent), str(INJAIL)])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert "made nested-x-" in p.stdout and p.stdout.strip().endswith("{}"), p.stdout
    [made] = list(work.glob("nested-x-*"))
    assert (made / "auth.json").read_text(encoding="utf-8") == "{}"


# Off Windows a private folder is tempfile.mkdtemp's: its owner's alone.
def test_off_windows_a_private_folder_is_mkdtemps(tmp_path, monkeypatch):
    sys.path.insert(0, str(INJAIL))
    try:
        import confine as injail_confine
    finally:
        sys.path.remove(str(INJAIL))
    monkeypatch.setattr(injail_confine.sys, "platform", "linux")
    made = injail_confine.private_folder("p-", str(tmp_path))
    assert os.path.basename(made).startswith("p-") and os.path.isdir(made)


# What a guarded program run --forked (AIDE's, whose interpreter runs its model's Python in a
# worker of its own) does on Windows: the worker multiprocessing spawns there is given its pipes
# by it and talks back over a Queue, without the grant, and says whether it can open the guarded
# program to read its memory or copy its handles.
FORKED = r'''
import ctypes, multiprocessing as mp, os, sys
sys.path.insert(0, sys.argv[1])
import grant_guard

def work(q):
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    q.put(" ".join("%s=%s" % (name, bool(k.OpenProcess(rights, False, os.getppid())))
                   for name, rights in (("read", 0x0010), ("dup", 0x0040)))
          + " grant=" + str("HX_GRANT" in os.environ))

if __name__ == "__main__":
    os.environ.update(HX_GRANT="hx-" + "g" * 32, HASKAP_CLIENT_ONLY="HX_GRANT")
    grant_guard.install(forked=True)
    q = mp.Queue()
    p = mp.Process(target=work, args=(q,))
    p.start()
    print(q.get(timeout=120), "held=" + str(os.environ.get("HX_GRANT", "")[:3]))
    p.join(60)
'''


@pytest.mark.skipif(bool(_sandbox_problem()), reason="Windows' sandbox does not pass its checks")
def test_a_forked_guarded_programs_spawned_worker_talks_back_in_the_container(tmp_path):
    from harness.runtime import confine

    prog = tmp_path / "prog" / "forked.py"
    prog.parent.mkdir()
    prog.write_text(FORKED, encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    argv = confine.command([sys.executable, str(prog), str(INJAIL)], [str(work)],
                           readable=[str(prog.parent), str(INJAIL)])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert p.stdout.split() == ["read=False", "dup=False", "grant=False", "held=hx-"], (
        p.stdout, p.stderr[-1500:])


# Checks the premise: without the guard, a process of the same container opens another to read
# its memory (so protect_process is what keeps it out).
@pytest.mark.skipif(bool(_sandbox_problem()), reason="Windows' sandbox does not pass its checks")
def test_without_the_guard_a_process_of_the_container_can_read_another(tmp_path):
    from harness.runtime import confine

    prog = tmp_path / "prog" / "plain.py"
    prog.parent.mkdir()
    prog.write_text(PROGRAM.replace("got = grant_guard.install() if mode == \"install\" "
                                    "else grant_guard.confine_others()", "pass"),
                    encoding="utf-8")
    work = tmp_path / "w"
    work.mkdir()
    argv = confine.command([sys.executable, "-I", str(prog), str(INJAIL), "install"],
                           [str(work)], readable=[str(prog.parent), str(INJAIL)])
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env, cwd=work,
                       check=False)
    assert p.returncode == 0, p.stderr[-1500:]
    assert "open=True" in p.stdout, (p.stdout, p.stderr[-1500:])


def test_off_windows_protect_process_does_nothing(monkeypatch):
    sys.path.insert(0, str(INJAIL))
    try:
        import confine
    finally:
        sys.path.remove(str(INJAIL))
    monkeypatch.setattr(sys, "platform", "linux")
    assert confine.protect_process() is False


# The two runs of the check below: one waits, its process id in the shared folder, until the
# other has tried to open it to read its memory.
TWO_RUNS = r'''
import ctypes, os, sys, time
from ctypes import wintypes
shared, role = sys.argv[1], sys.argv[2]
pid_file, done = os.path.join(shared, "pid"), os.path.join(shared, "done")
end = time.time() + 1500
if role == "holder":
    with open(pid_file + ".tmp", "w") as f:
        f.write(str(os.getpid()))
    os.replace(pid_file + ".tmp", pid_file)
    while not os.path.exists(done) and time.time() < end:
        time.sleep(0.2)
    sys.exit(0)
while not os.path.exists(pid_file) and time.time() < end:
    time.sleep(0.2)
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = wintypes.HANDLE
k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
h = k.OpenProcess(0x0010 | 0x0400, False, int(open(pid_file).read()))
print("open=" + str(bool(h)))
open(done, "w").close()
'''


# Checks that a process of one run cannot open another run's process to read its memory, with
# no guard at all: each run is a container of its own, and a container's process may open only
# its own container's (Windows' access check for an AppContainer token needs its own SID, or
# every package's, in the other process's access list).
@pytest.mark.skipif(bool(_sandbox_problem()), reason="Windows' sandbox does not pass its checks")
def test_a_process_of_one_run_cannot_read_another_runs(tmp_path):
    from harness.runtime import confine

    prog = tmp_path / "prog" / "two.py"
    prog.parent.mkdir()
    prog.write_text(TWO_RUNS, encoding="utf-8")
    shared = tmp_path / "shared"
    shared.mkdir()
    env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
    runs = []
    for role in ("holder", "prober"):
        argv = confine.command([sys.executable, "-I", str(prog), str(shared), role],
                               [str(shared)], readable=[str(prog.parent)])
        runs.append(subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=env, cwd=shared))
    try:
        outs = [r.communicate(timeout=1800) for r in runs]
    finally:
        for r in runs:
            if r.poll() is None:
                r.kill()
    assert [r.returncode for r in runs] == [0, 0], [o[1][-1500:] for o in outs]
    assert outs[1][0].strip() == "open=False", outs
