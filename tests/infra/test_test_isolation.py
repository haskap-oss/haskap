# tests/infra/test_test_isolation.py
# Purpose: Checks the suite's own isolation (tests/conftest.py, tests/support/realhome.py):
#   it never works in the person's directories or with their git configuration, reaches
#   repositories over file:// only, guards the person's Haskap places and the checkout's
#   haskap-data, and a required sandbox that is missing stops the run.
# Used by: pytest (scripts/run_tests.py collects it).
# Several tests run a child pytest with tests.conftest on stand-in homes and checkouts in
#   tmp_path, never on the real ones.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().relative_to(ROOT).as_posix()
PLACES = ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
          "HASKAP_ARCHIVE_ROOT", "HASKAP_ROOTS_HOME")
PROBE = "HASKAP_ISOLATION_PROBE"


# Runs pytest -q in a child process from the checkout with env added and without the test
#   root and queue variables.
# Returns: the completed process.
def _child_pytest(*args: str, env: dict) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if k not in ("HASKAP_TEST_ROOT", "HASKAP_TEST_QUEUE")}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
                          cwd=ROOT, env={**base, **env}, capture_output=True, text=True,
                          timeout=300, check=False)


# The arguments that run a probe in folder ``probe`` from the checkout: on Windows its folder is
#   the root of the probe's collection, since pytest otherwise collects down from the folder
#   holding both the checkout and the temporary folder (the home folder there), where other
#   programs' temporary folders come and go while it lists them.
def _probe(probe: Path) -> tuple[str, ...]:
    rooted = ("--rootdir", str(probe)) if sys.platform == "win32" else ()
    return ("-p", "tests.conftest", *rooted, str(probe / "test_probe.py"))


# Checks that every place the product keeps data in is outside the home directory and is not
#   a value exported to the session (the PROBE variable names those when run by the next
#   test), that HASKAP_DATA_HOME is unset, and that git ignores global and system config.
def test_the_session_works_in_places_of_its_own():
    from tests.support import testroot

    home = Path.home().resolve()
    exported = json.loads(os.environ.get(PROBE) or "{}")
    # Windows keeps the temporary folder, and with it the run's root, inside the home folder
    # (AppData\Local\Temp): there every place must be inside the run's own root instead.
    root = testroot.current_root() if sys.platform == "win32" else None
    for name in PLACES:
        value = Path(os.environ[name]).resolve()
        if sys.platform == "win32":
            assert root is not None and Path(root).resolve() in value.parents, (name, value, root)
        else:
            assert home not in value.parents and value != home, (name, value)
        assert str(value) != exported.get(name), f"{name} kept the exported {exported.get(name)}"
    assert "HASKAP_DATA_HOME" not in os.environ
    assert os.environ["GIT_CONFIG_GLOBAL"] == os.devnull and os.environ["GIT_CONFIG_NOSYSTEM"] == "1"


# Checks, in a child pytest whose environment exports places and HASKAP_DATA_HOME, that the
#   previous test passes and nothing is created at the exported places.
def test_exported_places_never_reach_the_tests(tmp_path):
    # Named places a shell might export (here, the test's own stand-ins for them).
    exported = {name: str(tmp_path / "exported" / name.lower()) for name in PLACES}
    out = _child_pytest(f"{HERE}::test_the_session_works_in_places_of_its_own",
                        env={**exported, PROBE: json.dumps(exported), "HASKAP_DATA_HOME": str(tmp_path / "d")})
    assert out.returncode == 0, out.stdout + out.stderr
    assert "1 passed" in out.stdout
    assert not (tmp_path / "exported").exists() and not (tmp_path / "d").exists()


# Checks that the test process's git and the harness's host_git both refuse https, ssh and
#   http URLs, and that file:// still works.
def test_git_reaches_repositories_over_file_only(tmp_path):
    from harness.runtime import host_git

    for url in ("https://github.com/acme/widgets.git", "git@github.com:acme/widgets.git",
                "ssh://git@github.com/acme/widgets.git", "http://127.0.0.1:9/x.git"):
        own = subprocess.run(["git", "ls-remote", url], capture_output=True, text=True,
                             timeout=30, check=False)
        assert own.returncode != 0 and "not allowed" in own.stderr, (url, own.stderr)
        product = host_git.run(tmp_path, "ls-remote", url, timeout=30)
        assert product.returncode != 0 and "not allowed" in product.stderr, (url, product.stderr)
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    assert host_git.run(tmp_path, "ls-remote", f"file://{bare}").returncode == 0, "file:// still works"


# Checks that with HASKAP_SANDBOX_TESTS=required and no bubblewrap on PATH collection fails
#   naming both, and that without the requirement it succeeds.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="bubblewrap is Linux's sandbox; on Windows a required sandbox also "
                           "requires the read guard, which needs Linux namespaces, so the run "
                           "stops at that first")
def test_a_required_sandbox_that_is_missing_stops_the_run_and_says_why(tmp_path):
    no_tools = tmp_path / "bin"                  # a PATH without bubblewrap
    no_tools.mkdir()
    out = _child_pytest("--collect-only", HERE, env={"PATH": str(no_tools), "HASKAP_SANDBOX_TESTS": "required"})
    assert out.returncode != 0
    said = out.stdout + out.stderr
    assert "HASKAP_SANDBOX_TESTS=required" in said and "bubblewrap" in said, said
    # Without the requirement, the same run collects (the sandbox tests then skip, naming why).
    assert _child_pytest("--collect-only", HERE, env={"PATH": str(no_tools), "HASKAP_SANDBOX_TESTS": ""}).returncode == 0


# Writes "x" to target.
def _write(target: Path) -> None:
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("x")


# Checks that writing, making, removing or renaming under the person's XDG data, config,
#   state and cache Haskap places is refused by a guard: PermissionError from the suite's
#   (tests/support/realhome.py), or RealDataRefused from harness.paths' write hook, which is
#   installed first (each path's parent does not exist, so an unguarded attempt would fail
#   differently), while writing elsewhere works.
def test_this_process_cannot_change_the_persons_own_places(tmp_path):
    import pytest

    from harness.paths import RealDataRefused
    from tests.support import realhome

    places = realhome.real_places(environ={}, home=Path.home())
    assert Path.home() / ".local/share/haskap" in places and Path.home() / ".config/haskap" in places
    for place in places[:4]:
        target = place / "never-made-by-tests" / "x"
        for attempt in (_write, os.mkdir, os.rmdir, lambda t: os.rename(t, t.with_name("y"))):
            with pytest.raises((PermissionError, RealDataRefused),
                               match="never changes the person's own Haskap places|the person's own Haskap data"):
                attempt(target)
    _write(tmp_path / "x")                          # elsewhere, writing goes on as usual
    assert (tmp_path / "x").read_text(encoding="utf-8") == "x"


# Checks that realhome.changes names entries that appeared or disappeared and a place that
#   was created.
def test_what_changed_in_the_persons_places_is_named(tmp_path, monkeypatch):
    from tests.support import realhome

    place, absent = tmp_path / "data", tmp_path / "later"
    (place / "kept").mkdir(parents=True)
    (place / "removed").mkdir()
    monkeypatch.setattr(realhome, "_before", {str(place): realhome._listing(place),
                                              str(absent): realhome._listing(absent)})
    assert realhome.changes() == []
    (place / "removed").rmdir()
    (place / "appeared").mkdir()
    absent.mkdir()
    assert sorted(realhome.changes()) == sorted([f"{place}/appeared: appeared", f"{place}/removed: disappeared",
                                                 f"{absent}: created"])


# Checks, on a stand-in home, that a child process that creates and removes directories in
#   the Haskap data place makes the session fail and names each change.
def test_a_child_process_changing_the_persons_places_fails_the_session(tmp_path):
    home = tmp_path / "home"
    (home / ".local/share/haskap/runs").mkdir(parents=True)
    probe = tmp_path / "probe"
    probe.mkdir()
    # (The child is Python, which every platform has; a path is written as a literal.)
    (probe / "test_probe.py").write_text(
        "import subprocess, sys\n"
        "def test_a_child_writes_where_it_must_not():\n"
        "    subprocess.run([sys.executable, '-c', 'import os, sys; os.mkdir(sys.argv[1])', "
        f"{str(home / '.local/share/haskap/copies')!r}], check=True)\n"
        "    subprocess.run([sys.executable, '-c', 'import os, sys; os.rmdir(sys.argv[1])', "
        f"{str(home / '.local/share/haskap/runs')!r}], check=True)\n", encoding="utf-8")
    blank = {name: "" for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")}
    # (Windows finds the home folder by USERPROFILE, not HOME.)
    out = _child_pytest(*_probe(probe),
                        env={"HOME": str(home), "USERPROFILE": str(home), **blank})
    said = out.stdout + out.stderr
    assert out.returncode == 1, said
    assert "1 passed" in said and "own Haskap places changed" in said
    assert f"{home / '.local/share/haskap'}/copies: appeared" in said
    assert f"{home / '.local/share/haskap'}/runs: disappeared" in said


# Checks, on a stand-in checkout, that a child process's created and changed files in
#   haskap-data fail the run and are named, and that the test process itself may not write
#   there.
def test_a_change_to_the_checkouts_own_haskap_data_fails_the_run(tmp_path):
    fake = tmp_path / "checkout"
    data = fake / "haskap-data"
    (data / "config").mkdir(parents=True)
    kept = data / "config" / "provider-keys.json"
    kept.write_text("{}\n", encoding="utf-8")
    os.utime(kept, ns=(1_000_000_000, 1_000_000_000))
    probe = tmp_path / "probe"
    probe.mkdir()
    # (The child is Python, which every platform has; a path is written as a literal.)
    write = "import sys; [open(p, 'w').write(t) for p, t in zip(sys.argv[1::2], sys.argv[2::2])]"
    (probe / "test_probe.py").write_text(
        "import subprocess, sys, pytest\n"
        "def test_a_child_writes_into_the_installation():\n"
        f"    subprocess.run([sys.executable, '-c', {write!r}, "
        f"{str(data / 'config' / 'access-owner.json')!r}, 'x\\n', {str(kept)!r}, 'changed\\n'], "
        "check=True)\n"
        "def test_this_process_may_not():\n"
        "    with pytest.raises(PermissionError):\n"
        f"        open({str(data / 'state.json')!r}, 'w')\n", encoding="utf-8")
    out = _child_pytest(*_probe(probe),
                        env={"HASKAP_REALHOME_CHECKOUT": str(fake)})
    said = out.stdout + out.stderr
    assert out.returncode == 1, said
    assert "2 passed" in said and "own Haskap places changed" in said
    assert f"{data}/config/access-owner.json: appeared" in said, said
    assert f"{data}/config/provider-keys.json: changed" in said, said
    assert not (data / "state.json").exists()


# Checks, on a stand-in checkout, that a change to haskap-data by a process outside the run
#   still fails it, and that the report gives the file's modification time, the watched
#   window, the process started in the checkout that holds the file open, and the writers
#   log of the sessions file.
# Side effects: Kills the stand-in writer process it started.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="the writer is found by its working folder and the files it holds open, "
                           "read from /proc (Linux), and started with setsid and sh")
def test_a_change_to_the_checkouts_data_is_reported_with_its_time_and_the_processes_that_may_have_made_it(
        tmp_path):
    import time

    fake = tmp_path / "checkout"
    data = fake / "haskap-data"
    (data / "config").mkdir(parents=True)
    sessions = data / "config" / "access-sessions.json"
    sessions.write_text("{}\n", encoding="utf-8")
    os.utime(sessions, ns=(1_000_000_000, 1_000_000_000))
    (data / "config" / "access-sessions.writers.log").write_text("", encoding="utf-8")
    pidfile = tmp_path / "server.pid"
    probe = tmp_path / "probe"
    probe.mkdir()
    # The writer: outside the test run's process tree (setsid -f), started in
    # the checkout, the file open, as a server on this checkout's data is.
    (probe / "test_probe.py").write_text(
        "import subprocess, time\n"
        "from pathlib import Path\n"
        "def test_something_else_writes_into_the_installation():\n"
        f"    subprocess.run(['setsid', '-f', 'sh', '-c', 'echo $$ > {pidfile}; echo changed > {sessions}; "
        f"exec sleep 120 3<{sessions}'], cwd={str(fake)!r}, check=True)\n"
        "    for _ in range(100):\n"
        f"        if Path({str(pidfile)!r}).read_text().strip() if Path({str(pidfile)!r}).exists() else '':\n"
        "            break\n"
        "        time.sleep(0.05)\n"
        "    time.sleep(0.3)\n", encoding="utf-8")
    try:
        out = _child_pytest(*_probe(probe),
                            env={"HASKAP_REALHOME_CHECKOUT": str(fake)})
        server = pidfile.read_text(encoding="utf-8").strip()
        said = out.stdout + out.stderr
    finally:
        if pidfile.exists() and pidfile.read_text(encoding="utf-8").strip():
            subprocess.run(["kill", pidfile.read_text(encoding="utf-8").strip()], check=False)
    # The guard is as it was: the run fails, naming the file.
    assert out.returncode == 1, said
    assert "1 passed" in said and f"{sessions}: changed" in said, said
    # When: the file's own time, in UTC and local time, and the watched window.
    mtime = os.stat(sessions).st_mtime
    assert f"{sessions}: last modified {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(mtime))}" in said, said
    assert "watched from " in said, said
    # Who may have: the process started in the checkout, with the file open.
    line = next((x for x in said.splitlines() if x.strip().startswith(f"pid {server},")), "")
    assert f"cwd {fake}:" in line and "sleep 120" in line and str(sessions) in line, said
    assert f"which process wrote it, and why: {data}/config/access-sessions.writers.log" in said, said
