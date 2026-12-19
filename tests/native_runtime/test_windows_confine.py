# tests/native_runtime/test_windows_confine.py
# Purpose: confine.py's command on Windows (harness.runtime.windows_jail.confine_argv): a jail of
#   its own whose program gets the allow-listed part of the environment it is started with
#   under the jail's own places (windows_launch.allowed_env and merged_env), only the networks Windows can confine, Program Files read as
#   every AppContainer already may, and git run confined in an agent-writable copy
#   (harness.runtime.host_git.run_confined).
# Used by: pytest (scripts/run_tests.py collects it). The merge and the refusals run anywhere;
#   the rest only on a Windows PC whose sandbox passes its checks.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import windows_jail, windows_launch

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="the Windows sandbox itself")


def test_the_jails_places_replace_the_callers_whatever_their_case():
    got = windows_launch.merged_env({"PATH": "p", "TEMP": "C:\\mine", "Git_Dir": "x"},
                                    {"Temp": "C:\\jail\\tmp", "USERPROFILE": "C:\\jail\\home"})
    assert got == {"PATH": "p", "Temp": "C:\\jail\\tmp", "Git_Dir": "x",
                   "USERPROFILE": "C:\\jail\\home"}


@pytest.mark.parametrize("net", ["open", "anything"])
def test_a_network_windows_cannot_confine_is_refused(net):
    with pytest.raises(ValueError, match="no Windows form"):
        windows_jail.confine_argv(["git.exe"], [], net=net)


# Registry-only needs its proxy, on this PC's loopback, and takes no package index on loopback
# (the container reaches no program of this PC there).
def test_registry_only_needs_its_proxy_and_takes_no_loopback_index():
    with pytest.raises(ValueError, match="proxy"):
        windows_jail.confine_argv(["git.exe"], [], net="registries")
    with pytest.raises(ValueError, match="loopback"):
        windows_jail.confine_argv(["git.exe"], [], net="registries",
                                  proxy="http://127.0.0.1:3128", indexes=["http://127.0.0.1:9/"])


def test_nothing_to_run_is_refused():
    with pytest.raises(ValueError, match="no program"):
        windows_jail.confine_argv([], [])


def _ready() -> bool:
    if sys.platform != "win32":
        return False
    from harness.entries import support

    return not support.windows_readiness()


ready = pytest.mark.skipif(not _ready(), reason="the Windows sandbox does not pass its checks here")


@on_windows
def test_program_files_is_already_readable_by_every_container(tmp_path):
    from harness.runtime import windows_sandbox

    root = os.environ.get("SystemRoot", r"C:\Windows")
    assert windows_sandbox.readable_by_every_container(os.path.join(root, "System32"))
    assert not windows_sandbox.readable_by_every_container(str(tmp_path))


@on_windows
def test_an_interpreters_folder_is_shared_with_containers_once(tmp_path):
    from harness.runtime import windows_sandbox

    folder = tmp_path / "py"
    folder.mkdir()
    (folder / "python.exe").write_bytes(b"MZ")
    assert not windows_sandbox.readable_by_every_container(str(folder))
    windows_sandbox.share_with_containers(str(folder))
    assert windows_sandbox.readable_by_every_container(str(folder))
    before = windows_sandbox.dacl_sddl(str(folder))
    windows_sandbox.share_with_containers(str(folder))         # a second time adds nothing
    assert windows_sandbox.dacl_sddl(str(folder)) == before


# ``stock``: under a folder no container may even look at, whose access list its owner may not
#   change, as a PC's own C:\ and C:\Users are (git looks at every folder above a repository):
#   it is looked at as holding the way down alone, with no administrator's setting.
@ready
@pytest.mark.parametrize("stock", [False, True])
def test_git_runs_confined_in_a_copy_and_reads_nothing_else(tmp_path, stock):
    from harness.runtime import confine, host_git
    from tests.native_runtime.test_windows_exec_guard import _owner_may_only_read

    if stock:
        tmp_path = tmp_path / "stock"
        tmp_path.mkdir()
    repo, outside = tmp_path / "repo", tmp_path / "outside.txt"
    repo.mkdir()
    outside.write_text("not for it\n", encoding="utf-8")
    if stock:
        _owner_may_only_read(tmp_path)
    host_git.run(repo, "init", "-q")
    (repo / "a.txt").write_text("hello\n", encoding="utf-8")
    assert host_git.run_confined(repo, "add", "a.txt", writable=[repo]).returncode == 0
    done = host_git.run_confined(repo, "-c", "user.name=t", "-c", "user.email=t@example.org",
                                 "commit", "-q", "-m", "x", writable=[repo])
    assert done.returncode == 0, done.stderr
    assert "x" in host_git.run_confined(repo, "log", "--oneline", writable=[repo]).stdout
    argv = confine.command([sys.executable, "-I", "-c", f"open(r'{outside}').read()"],
                           [str(repo)], readable=[os.path.dirname(sys.executable),
                                                   sys.base_prefix])
    got = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
    assert got.returncode != 0 and "PermissionError" in got.stderr


@ready
def test_a_jails_program_gets_its_callers_environment_with_named_places_rewritten(tmp_path):
    # As bubblewrap passes its caller's environment on (harness.runtime.jail.argv): a provider
    # runtime's settings reach it, and a place the jail names (/tmp/...) is where it really is.
    from harness.runtime import jail

    work = tmp_path / "w"
    work.mkdir()
    layout = jail.JailSpec(chdir=work, mounts=(jail.rw(work),))
    show = "import os; print(os.environ['HASKAP_PROBE']); print(os.environ['HASKAP_PLACE'])"
    argv = jail.argv(layout, [sys.executable, "-I", "-c", show], missing=RuntimeError("no"))
    got = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False,
                         env={**os.environ, "HASKAP_PROBE": "given", "HASKAP_PLACE": "/tmp/x"})
    probe, place = got.stdout.split()
    assert probe == "given"
    assert not place.startswith("/tmp") and place.endswith("\\tmp\\x")


# The caller's allow-listed environment reaches a confined program (confine.PASSED_ENV, as
# confine.py passes at its exec on Linux); a name it does not know (a token exported in the
# person's shell) does not (tests/security/test_untrusted_environment.py).
@ready
def test_the_callers_environment_reaches_the_program(tmp_path):
    from harness.runtime import confine

    work = tmp_path / "w"
    work.mkdir()
    show = ("import os; print(os.environ.get('GIT_AUTHOR_NAME'), "
            "os.environ.get('HASKAP_PROBE'), os.environ['TEMP'])")
    argv = confine.command([sys.executable, "-I", "-c", show],
                           [str(work)], readable=[os.path.dirname(sys.executable), sys.base_prefix])
    got = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False,
                         env={**os.environ, "GIT_AUTHOR_NAME": "given", "HASKAP_PROBE": "secret"})
    kept, unknown, temp = got.stdout.split()
    assert kept == "given" and unknown == "None"
    assert Path(temp).resolve() != Path(os.environ["TEMP"]).resolve()     # the jail's own


# A registry-only program reaches the proxy it is given, and only through it: the address in
# its HTTPS_PROXY leads, through its jail's forwarder, to the proxy on this PC's loopback (a
# stand-in here that answers every request with its own line).
@ready
def test_a_registry_only_program_reaches_its_proxy_through_its_way_out(tmp_path):
    import socket
    import threading

    from harness.runtime import confine

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def answer() -> None:
        conn, _ = srv.accept()
        with conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 stand-in proxy\r\n\r\n")

    threading.Thread(target=answer, daemon=True).start()
    code = ('import os, socket, urllib.parse\n'
            "u = urllib.parse.urlsplit(os.environ['HTTPS_PROXY'])\n"
            's = socket.create_connection((u.hostname, u.port), 10)\n'
            "s.sendall(b'CONNECT pypi.org:443 HTTP/1.1\\r\\n\\r\\n')\n"
            'print(s.recv(100).decode().split(chr(13))[0])\n')
    argv = confine.command([sys.executable, "-I", "-c", code], [str(tmp_path)],
                           net=confine.REGISTRIES,
                           proxy=f"http://127.0.0.1:{srv.getsockname()[1]}")
    got = subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=str(tmp_path),
                         check=False)
    srv.close()
    assert got.stdout.strip() == "HTTP/1.1 200 stand-in proxy", got
