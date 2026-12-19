# tests/infra/test_test_infra.py
# Purpose: Checks the test infrastructure's own guarantees (tests/support/testroot.py,
#   tests/support/rootplugin.py, scripts/run_tests.py): a run's temporary files, ports and
#   processes belong to it and go with it, only what carries its marker is removed, and two
#   runs at once share no state.
# Used by: pytest (scripts/run_tests.py collects it).
# The checks use real processes and real files: the runner is started in a subprocess on
#   tiny suites of its own, each with its own temp base and cache (HASKAP_TEST_TMP,
#   HASKAP_TEST_CACHE), so nothing here touches the real ones.

from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.runtime import run_control, winsock_unix
from tests.support import testroot
from tests.support.browser import CHROME

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # Windows has none: its SIGTERM ends a process at once

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "scripts" / "run_tests.py"
CONFTEST = ("from tests.support.rootplugin import *  # noqa: F401,F403\n"
            "from tests.support.rootplugin import _browsers_end_with_their_module, "
            "_browsers_end_with_their_test  # noqa: F401\n")
Usage = collections.namedtuple("Usage", "total used free")
# Windows: testroot.stop_recorded and signal_verified signal nothing there, by design: with no
#   /proc and no pidfd no recorded pid can be shown to be the run's still. Each worker's
#   kill-on-close job ends what its tests leave instead (scripts/run_tests.py), which
#   test_a_passing_run_leaves_nothing_of_its_own checks there.
BY_PID_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="stop_recorded verifies a pid through /proc and a pidfd, which Windows lacks; a worker's "
           "kill-on-close job ends its leftovers there (test_a_passing_run_leaves_nothing_of_its_own)")


# Creates a run root under base from a child process that then ends, as a killed run leaves
#   it, and sets its marker's status and end time.
# Returns: the root's path.
# Errors: Raises subprocess.CalledProcessError when the child fails.
def _dead_root(base: Path, *, status: str = "running", ended: float | None = None) -> Path:
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); from tests.support import testroot; "
            "print(testroot.create_root(sys.argv[1], kind='run'))")
    out = subprocess.run([sys.executable, "-c", code, str(base)], capture_output=True, text=True,
                         check=True, cwd=ROOT).stdout.strip()
    root = Path(out)
    marker = json.loads((root / testroot.OWNER_FILE).read_text(encoding="utf-8"))
    marker.update(status=status, ended=ended)
    (root / testroot.OWNER_FILE).write_text(json.dumps(marker), encoding="utf-8")
    return root


# Returns: True when testroot can still identify process pid.
def _alive(pid: int) -> bool:
    return testroot.identity(pid) is not None


# Waits up to seconds for the processes pids to end.
# Returns: the pids still alive.
def _wait_gone(pids: list[int], seconds: float = 15.0) -> list[int]:
    stop = time.monotonic() + seconds
    while time.monotonic() < stop and any(_alive(p) for p in pids):
        time.sleep(0.1)
    return [p for p in pids if _alive(p)]


# Returns: a started "sleep 300" process, optionally in a new session and with env added.
def _sleeper(*, new_session: bool = False, env: dict | None = None) -> subprocess.Popen:
    return subprocess.Popen(["sleep", "300"], start_new_session=new_session,
                            env={**os.environ, **(env or {})})


# Per test: an empty temp base in tmp_path, separate from the surrounding run's root.
@pytest.fixture
def base(tmp_path):
    path = tmp_path / "base"
    path.mkdir()
    return path


# ------------------------------------------------------------ ownership marker


# Checks that remove_root removes a marked root whose creator is gone, keeps unmarked
#   directories and a live creator's root, and lets the creator remove its own root.
def test_a_root_is_removed_only_when_it_is_owned_and_its_creator_is_gone(base):
    live = testroot.create_root(base)                      # this process made it, and runs
    dead = _dead_root(base)
    unmarked = base / "haskap-tests-handmade"
    unmarked.mkdir()
    (unmarked / "notes.txt").write_text("not the suite's", encoding="utf-8")
    other = base / "not-a-test-root"
    other.mkdir()

    assert testroot.remove_root(unmarked) is False and unmarked.exists()
    assert testroot.remove_root(other) is False and other.exists()
    assert testroot.remove_root(live) is False and live.exists(), "a live creator's root stays"
    assert testroot.remove_root(dead) is True and not dead.exists()
    # Its creator, finishing, may remove it.
    assert testroot.remove_root(live, mine=True) is True and not live.exists()
    assert (unmarked / "notes.txt").read_text(encoding="utf-8") == "not the suite's"


# Checks that a copied marker, a symbolic link to a root and an unreadable marker do not
#   make a directory removable.
def test_a_copied_or_moved_marker_does_not_make_a_directory_ours(base):
    dead = _dead_root(base)
    copy = base / "haskap-tests-copy"
    copy.mkdir()
    (copy / testroot.OWNER_FILE).write_text((dead / testroot.OWNER_FILE).read_text(encoding="utf-8"), encoding="utf-8")
    assert testroot.read_owner(copy) is None and testroot.remove_root(copy) is False and copy.exists()
    link = base / "haskap-tests-link"
    link.symlink_to(dead, target_is_directory=True)
    assert testroot.read_owner(link) is None and testroot.remove_root(link) is False and dead.exists()
    # A marker that is not a marker at all (not JSON).
    junk = base / "haskap-tests-junk"
    junk.mkdir()
    (junk / testroot.OWNER_FILE).write_text("{not json", encoding="utf-8")
    assert testroot.remove_root(junk) is False and junk.exists()


# Checks that a marker with the same pid but another start time is not alive, and that
#   another host's marker is treated as alive.
def test_a_reused_pid_does_not_keep_a_dead_run_s_root_alive(base):
    root = testroot.create_root(base)
    marker = json.loads((root / testroot.OWNER_FILE).read_text(encoding="utf-8"))
    assert testroot.owner_alive(marker)
    # The same pid, but it started at another time: another process now.
    assert not testroot.owner_alive({**marker, "start": marker["start"] - 1})
    # Another machine's: not for this one to delete.
    assert testroot.owner_alive({**marker, "host": "somewhere-else", "pid": 1})
    testroot.remove_root(root, mine=True)


# Checks, on Windows, that a run whose creator this process may not open (a run started from a
# sandboxed shell cannot open the others' processes) is alive, so its root is never removed
# under it; one whose creator has ended is not.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' process access")
def test_a_run_whose_creator_cannot_be_opened_here_is_alive(base, monkeypatch):
    root = testroot.create_root(base)
    marker = json.loads((root / testroot.OWNER_FILE).read_text(encoding="utf-8"))
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    try:
        assert not testroot._windows_denied(os.getpid())
        assert not testroot.owner_alive({**marker, "pid": ended.pid})
        monkeypatch.setattr(testroot, "identity", lambda pid, **kw: None)
        assert not testroot.owner_alive(marker)
        monkeypatch.setattr(testroot, "_windows_denied", lambda pid: pid == marker["pid"])
        assert testroot.owner_alive(marker)
        assert testroot.remove_root(root) is False and root.exists()
    finally:
        monkeypatch.undo()
        testroot.remove_root(root, mine=True)


# Checks that prune_stale names every stale root in a dry run, keeps the newest failed roots
#   (keep_failed), removes killed and kept dead roots, never touches live or unmarked ones,
#   and with everything=True removes the remaining failed roots.
def test_pruning_keeps_the_newest_failed_roots_and_removes_the_rest_of_the_dead(base):
    now = time.time()
    failed = [_dead_root(base, status="failed", ended=now - 100 * i) for i in range(4)]     # 0 newest
    killed = _dead_root(base)                                                              # still "running"
    kept = _dead_root(base, status="kept", ended=now - 5000)
    live = testroot.create_root(base)
    unmarked = base / "haskap-tests-older"
    unmarked.mkdir()

    would = testroot.prune_stale(base, dry_run=True)
    assert set(would) == {*failed, killed, kept}, "a dry run names every stale root and no live one"
    removed = testroot.prune_stale(base, keep_failed=2)
    assert set(removed) == {failed[2], failed[3], killed, kept}
    assert failed[0].exists() and failed[1].exists() and live.exists() and unmarked.exists()
    assert not killed.exists() and not kept.exists()

    assert set(testroot.prune_stale(base, everything=True)) == {failed[0], failed[1]}
    assert live.exists() and unmarked.exists()
    testroot.remove_root(live, mine=True)


# Checks that finishing a failed root keeps only its marker, logs and the failing tests'
#   directories, and that a third failed run removes the oldest failed root.
def test_finishing_a_failed_root_keeps_its_failing_dirs_and_only_the_newest_two_roots(base):
    # Creates a root with a temp folder, a log and a passing and a failing test directory,
    #   and finishes it as failed keeping the failing one.
    # Returns: the root.
    def failed_run() -> Path:
        root = testroot.create_root(base)
        (root / "tmp").mkdir()
        (root / "logs").mkdir()
        (root / "logs" / "w0.log").write_text("log", encoding="utf-8")
        for name in ("test_ok0", "test_bad0"):
            (root / "w0" / name).mkdir(parents=True)
            (root / "w0" / name / "f").write_text(name, encoding="utf-8")
        assert testroot.finish(root, "failed", keep=[root / "w0" / "test_bad0"], failed=["t::bad"]) == root
        return root

    first = failed_run()
    assert sorted(p.name for p in first.iterdir()) == [testroot.OWNER_FILE, "logs", "w0"]
    assert sorted(p.name for p in (first / "w0").iterdir()) == ["test_bad0"]
    assert json.loads((first / testroot.OWNER_FILE).read_text(encoding="utf-8"))["status"] == "failed"
    # (this process "finished" them, so they are alive; the next ones see them dead only when
    # their creator is gone, which is the case in a real run: age them by faking the pid.)
    for r in (first,):
        marker = json.loads((r / testroot.OWNER_FILE).read_text(encoding="utf-8"))
        (r / testroot.OWNER_FILE).write_text(json.dumps({**marker, "start": marker["start"] - 1}), encoding="utf-8")
    second = failed_run()
    marker = json.loads((second / testroot.OWNER_FILE).read_text(encoding="utf-8"))
    (second / testroot.OWNER_FILE).write_text(json.dumps({**marker, "start": marker["start"] - 1}), encoding="utf-8")
    third = failed_run()
    left = {p.name for p in base.iterdir()}
    assert left == {second.name, third.name}, "the third failed run pushed the oldest out"


# Checks that finishing a root as passed or interrupted removes it whole.
def test_a_passed_or_interrupted_root_is_removed_whole(base):
    for outcome in ("passed", "interrupted"):
        root = testroot.create_root(base)
        (root / "tmp").mkdir()
        (root / "tmp" / "leftover").write_text("x", encoding="utf-8")
        assert testroot.finish(root, outcome) is None
        assert not root.exists()


# Checks that a directory and a tools socket the run registered outside its root are removed
#   with it, while forged records naming unmarked directories are ignored.
def test_a_directory_the_run_made_outside_its_root_goes_with_it(base, tmp_path, monkeypatch):
    root = testroot.create_root(base)
    monkeypatch.setenv(testroot.ENV_ROOT, str(root))
    mine = tmp_path / "switches"
    mine.mkdir()
    (mine / "scripted.py").write_text("x", encoding="utf-8")
    theirs = tmp_path / "somebody-elses"
    theirs.mkdir()
    sock = testroot.tools_socket("infra")

    s = winsock_unix.unix_bind(str(sock))
    s.close()
    testroot.own_external(mine)
    # A forged record naming a directory that was never marked is not removed.
    with open(root / "external.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"path": str(theirs), "kind": "dir"}) + "\n")
        fh.write(json.dumps({"path": str(tmp_path), "kind": "dir"}) + "\n")
    testroot.finish(root, "passed")
    assert not root.exists() and not mine.exists() and not sock.exists()
    assert theirs.exists() and tmp_path.exists()


# Checks that the Claude stand-in's socket path fits AF_UNIX, lies in a private directory
#   under $TMPDIR when that is short enough, and that closing removes the directory.
def test_the_standin_sign_in_world_removes_its_private_socket_directory(tmp_path):
    from tests.support.claude_standin import ClaudeWorld

    deep = tmp_path / ("d" * 40) / ("e" * 40) / ("f" * 40)
    world = ClaudeWorld(deep)
    private = world.socket_path.parent
    assert private != deep and private.name.startswith("haskap-claude-") and private.exists()
    tmp = str(Path(os.environ.get("TMPDIR") or "/tmp"))
    assert len(str(world.socket_path)) <= 107, "a Unix socket's path fits AF_UNIX"
    assert str(private).startswith(tmp if len(tmp) <= 70 else "/tmp"), \
        "made under $TMPDIR, removed with the test root, when it fits there"
    world.close()
    assert not private.exists()


# ------------------------------------------------------------------- preflight


# Checks that preflight refuses below the free-space threshold, naming the free and needed
#   space, the stale roots and --prune-stale and that unmarked directories are left alone,
#   and that the threshold can be set by parameter and environment.
def test_the_preflight_refuses_below_the_threshold_and_names_what_could_be_pruned(base, monkeypatch):
    dead = _dead_root(base, status="failed", ended=time.time())
    (dead / "bulk").write_text("x" * 2048, encoding="utf-8")
    (base / "haskap-tests-handmade").mkdir()
    monkeypatch.setattr(testroot.shutil, "disk_usage", lambda p: Usage(100 << 30, 97 << 30, 3 << 30))
    message = testroot.preflight(base)
    assert message and "3.0 GB free" in message and "needs 6.0 GB" in message
    assert str(dead) in message and "--prune-stale" in message
    assert "haskap-tests-handmade" not in message and "no ownership marker" in message
    monkeypatch.setattr(testroot.shutil, "disk_usage", lambda p: Usage(100 << 30, 90 << 30, 10 << 30))
    assert testroot.preflight(base) is None
    assert testroot.preflight(base, min_free_gb=11) is not None, "the threshold is a parameter"
    monkeypatch.setenv(testroot.ENV_MIN_FREE, "2")
    monkeypatch.setattr(testroot.shutil, "disk_usage", lambda p: Usage(100 << 30, 97 << 30, 3 << 30))
    assert testroot.preflight(base) is None, "and an environment setting"


# Checks the free space read during a run: plenty says nothing; under LOW_FREE_GB it is said
#   once; under STOP_FREE_GB the run stops, with how to free space.
def test_a_run_says_once_when_space_runs_low_and_stops_before_the_disk_fills(base):
    gb, said = 1 << 30, set()
    assert testroot.space_check(base, said, free=10 * gb) == ("", False)
    note, stop = testroot.space_check(base, said, free=int(1.5 * gb))
    assert "1.5 GB free" in note and "stops below 0.5 GB" in note and not stop
    assert testroot.space_check(base, said, free=int(1.4 * gb)) == ("", False), "said once"
    note, stop = testroot.space_check(base, said, free=200 << 20)
    assert stop and note.startswith("stopping: only 0.20 GB free") and testroot.ENV_BASE in note


# Returns: the current environment without the run's root, queue, worker and browser
#   variables, pointed at a base and cache in tmp_path, with extra added.
def _env(tmp_path: Path, **extra) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in (testroot.ENV_ROOT, "HASKAP_TEST_QUEUE", "HASKAP_TEST_WORKER", "HASKAP_BROWSER_TESTS")}
    return {**env, testroot.ENV_BASE: str(tmp_path / "base"), "HASKAP_TEST_CACHE": str(tmp_path / "cache"),
            "PYTHONUNBUFFERED": "1", **extra}


# Writes a suite directory tmp_path/name with the rootplugin conftest and one test_<name>.py
#   per entry of tests.
# Returns: the suite directory.
def _suite(tmp_path: Path, name: str, **tests: str) -> Path:
    where = tmp_path / name
    where.mkdir()
    (where / "conftest.py").write_text(CONFTEST, encoding="utf-8")
    for fname, body in tests.items():
        (where / f"test_{fname}.py").write_text(body, encoding="utf-8")
    return where


# Returns: scripts/run_tests.py started with args in a new session, output captured.
def _runner(tmp_path: Path, args: list[str], **env) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(RUNNER), *args], cwd=ROOT, env=_env(tmp_path, **env),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            start_new_session=True)


# Runs scripts/run_tests.py with args and waits for it.
# Returns: (exit code, output).
# Errors: Raises subprocess.TimeoutExpired after timeout seconds.
def _run(tmp_path: Path, args: list[str], timeout: float = 120, **env) -> tuple[int, str]:
    p = _runner(tmp_path, args, **env)
    out, _ = p.communicate(timeout=timeout)
    return p.returncode, out


# Checks that the runner exits with code 3 when the free space is below --min-free-gb, names
#   the stale root and --prune-stale, and removes nothing.
def test_the_runner_refuses_to_start_without_the_free_space_and_says_what_is_stale(tmp_path, base):
    suite = _suite(tmp_path, "s", a="def test_a():\n    pass\n")
    stale = _dead_root(base, status="failed", ended=time.time())
    code, out = _run(tmp_path, ["-n", "2", "--min-free-gb", "99999999", str(suite)])
    assert code == 3, out
    assert str(stale) in out and "--prune-stale" in out
    assert stale.exists(), "refusing prunes nothing it was not asked to"


# Checks that run_tests.py --prune-stale removes dead marked roots, keeps live and unmarked
#   ones, and stops the process a dead root's registry names.
def test_prune_stale_removes_only_marked_dead_roots(tmp_path, base):
    dead = _dead_root(base, status="failed", ended=time.time())
    killed = _dead_root(base)
    live = testroot.create_root(base)
    unmarked = base / "haskap-tests-older"
    unmarked.mkdir()
    (unmarked / "x").write_text("x", encoding="utf-8")
    sleeper = _sleeper()
    testroot.register_process(sleeper.pid, "test", killed)       # a killed run's recorded child
    try:
        code, out = _run(tmp_path, ["--prune-stale"])
        assert code == 0, out
        assert not dead.exists() and not killed.exists()
        assert live.exists() and unmarked.exists() and (unmarked / "x").exists()
        assert "no ownership marker" in out
        if sys.platform != "win32":         # (BY_PID_ONLY: no recorded pid is signalled there)
            assert _wait_gone([sleeper.pid], 5) == [], "and the process its registry named is stopped"
    finally:
        sleeper.kill()
        sleeper.wait()
        testroot.remove_root(live, mine=True)


# ------------------------------------------------------------ process registry


# Checks that stop_recorded stops only a recorded process whose start time and command still
#   match, never a look-alike, a reused pid or an unrecorded process.
@BY_PID_ONLY
def test_cleanup_stops_only_the_processes_that_still_match_their_record(base):
    root = testroot.create_root(base)
    mine = _sleeper(new_session=True)
    lookalike = _sleeper()                   # the same command line; recorded with another start time
    reused = _sleeper()                      # recorded under the right start time but another command
    unrecorded = _sleeper()
    try:
        for proc in (mine, lookalike, reused):
            assert testroot.register_process(proc.pid, "test", root)
        entries = {e["pid"]: e for e in testroot.recorded(root)}
        entries[lookalike.pid]["start"] -= 1
        entries[reused.pid]["cmd"] = "0" * 16
        entries[2 ** 22 - 3] = {"pid": 2 ** 22 - 3, "start": 1, "cmd": "x", "leader": False, "by": 0}   # never was
        (root / "procs.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries.values()), encoding="utf-8")

        stopped = testroot.stop_recorded(root, grace=2.0)
        assert [pid for pid, _ in stopped] == [mine.pid]
        assert mine.wait(timeout=10) in (-signal.SIGTERM, -SIGKILL)
        for survivor in (lookalike, reused, unrecorded):
            assert survivor.poll() is None, "not recorded as this process: not stopped"
    finally:
        for proc in (mine, lookalike, reused, unrecorded):
            proc.kill()
            proc.wait()
        testroot.remove_root(root, mine=True)


# Checks that stop_recorded also stops an unrecorded process that carries the root's
#   environment mark, not one of another root, and that a worker stopping its own children
#   (by=pid) leaves others alone. Then a recorded group leader that has gone: a worker
#   stopping its own children stops the member of the leader's group that carries the mark
#   and leaves the member that does not.
@BY_PID_ONLY
def test_cleanup_stops_what_carries_the_roots_mark_and_a_gone_leaders_group(base):
    root = testroot.create_root(base)
    marked = _sleeper(env={testroot.ENV_ROOT: str(root)})             # started by a child the registry missed
    elsewhere = _sleeper(env={testroot.ENV_ROOT: str(base / "another-root")})
    leader = None
    members: list[int] = []
    member_ids: list = []
    try:
        assert [pid for pid, _ in testroot.stop_recorded(root, by=os.getpid(), grace=1.0)] == [], \
            "a worker stopping its own children does not sweep the others'"
        assert marked.poll() is None
        assert [pid for pid, _ in testroot.stop_recorded(root, grace=2.0)] == [marked.pid]
        marked.wait(timeout=10)
        assert elsewhere.poll() is None
        # A leader of its own group with two members, one without the mark.
        leader = subprocess.Popen(
            ["sh", "-c", (f"sleep 300 & echo $!; env -u {testroot.ENV_ROOT} sleep 300 & echo $!; "
                          "exec sleep 300")],
            start_new_session=True, stdout=subprocess.PIPE, text=True,
            env={**os.environ, testroot.ENV_ROOT: str(root)})
        members = [int(leader.stdout.readline()) for _ in range(2)]
        member_ids = [run_control.identify(p) for p in members]
        group_member, unmarked = members
        assert testroot.register_process(leader.pid, "leader", root)
        leader.kill()
        leader.wait()
        assert _alive(group_member) and _alive(unmarked), "the members outlive their leader"
        stopped = [pid for pid, _ in testroot.stop_recorded(root, by=os.getpid(), grace=2.0)]
        assert stopped == [group_member], stopped
        assert _wait_gone([group_member], 10) == []
        assert _alive(unmarked), "a member without the root's mark is not the root's"
    finally:
        for proc in (marked, elsewhere, *((leader,) if leader else ())):
            proc.kill()
            proc.wait()
        for ident in member_ids:
            if ident is not None:
                run_control.send(ident, SIGKILL)
        testroot.remove_root(root, mine=True)


# Checks that the process tracker records 30 started children with their command line
#   ("sleep 300"); the kernel shows an empty command line while an exec finishes, and a
#   record made then would match nothing.
@BY_PID_ONLY
def test_a_started_child_is_recorded_after_its_exec_has_finished(base, monkeypatch):
    root = testroot.create_root(base)
    monkeypatch.setenv(testroot.ENV_ROOT, str(root))
    testroot.install_process_tracker()          # (the run's conftest did already: it is idempotent)
    procs = [subprocess.Popen(["sleep", "300"]) for _ in range(30)]
    try:
        mine = {p.pid for p in procs}
        entries = [e for e in testroot.recorded(root) if e["pid"] in mine]
        assert {e["pid"] for e in entries} == mine
        assert all(e["head"] == "sleep 300" for e in entries)
        assert len(testroot.stop_recorded(root, grace=2.0)) == 30
        assert _wait_gone(list(mine), 5) == []
    finally:
        for p in procs:
            p.kill()
            p.wait()
        testroot.remove_root(root, mine=True)


# Checks that pruning a dead run's root also stops the process it recorded.
@BY_PID_ONLY
def test_a_dead_runs_root_is_removed_with_the_processes_it_recorded(base):
    root = _dead_root(base)
    sleeper = _sleeper(new_session=True)
    try:
        testroot.register_process(sleeper.pid, "server", root)
        assert testroot.prune_stale(base) == [root]
        assert sleeper.wait(timeout=10) is not None and not root.exists()
    finally:
        sleeper.kill()
        sleeper.wait()


# ------------------------------------------------------------------- the ports


# Checks that with the port quarantine 300 successive ephemeral binds never repeat a port,
#   each is quarantined and shared with the run's other workers, and free_port avoids them.
def test_a_port_bound_or_released_lately_is_never_handed_out_again(base, monkeypatch):
    import http.server

    root = testroot.create_root(base)
    monkeypatch.setenv(testroot.ENV_ROOT, str(root))
    monkeypatch.setattr(testroot, "_recent", {})
    testroot.install_port_quarantine()          # (the run's conftest did already: it is idempotent)
    # free_port's reservations are kept for the process's life; the 200 made here serve no
    # server and are released at the end, not held by this worker for the rest of the run.
    monkeypatch.setattr(testroot, "_reserved", [])
    try:
        ports = []
        for _ in range(300):
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
            ports.append(srv.server_address[1])
            srv.server_close()
        # Without the quarantine 300 draws from ~28 000 ports repeat one more often than not.
        assert len(set(ports)) == len(ports), "a port a closed server had was bound again"
        assert all(testroot.quarantined(p) for p in ports)
        assert all((root / "ports" / str(p)).exists() for p in ports), "shared with the run's other workers"
        fresh = [testroot.free_port() for _ in range(200)]
        assert not set(fresh) & set(ports) and len(set(fresh)) == len(fresh)
    finally:
        for s in testroot._reserved:
            s.close()
        testroot.remove_root(root, mine=True)


# Checks that the allocator skips quarantined ports, takes the first port that is not, and
#   releases the refused ones.
def test_a_quarantined_candidate_is_skipped_and_not_left_bound(monkeypatch):
    import http.server
    import socket

    monkeypatch.setattr(testroot, "_recent", {})
    testroot.install_port_quarantine()
    offered: list[int] = []
    real = testroot.quarantined

    me = threading.get_ident()

    # Stand-in for testroot.quarantined: for this test's thread, records each offered port
    #   and reports the first three as quarantined; other threads get the real answer.
    # Returns: True when the port counts as quarantined.
    def three_are_quarantined(port, seconds=testroot.QUARANTINE_SECONDS):
        # Only this test's own binds: another server in the process may bind at
        # the same moment, and its offers are not part of what is asserted.
        if threading.get_ident() != me:
            return real(port, seconds)
        offered.append(port)
        return len(offered) <= 3 or real(port, seconds)

    monkeypatch.setattr(testroot, "quarantined", three_are_quarantined)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    try:
        # Three refused here, then the first the run has not used lately (in
        # a busy parallel run a port offered after them may be one another
        # worker used: that one is refused too, for its own reason).
        assert len(offered) >= 4 and srv.server_address[1] == offered[-1]
        assert all(real(p) for p in offered[3:-1]), "only quarantined ports were passed over"
        assert len(set(offered)) == len(offered), "each retry is a different port"
        freed = 0
        for port in offered[:3]:                      # the refused ones are free again
            try:
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", port))
                freed += 1
            except OSError:                           # another process took it since
                pass
        assert freed >= 1, "every refused port is still bound: they were leaked"
    finally:
        srv.server_close()


# Checks that when every port offered is quarantined the allocator asks MAX_TRIES times,
#   uses the port quarantined longest ago, and releases the others.
def test_when_every_port_offered_is_quarantined_the_longest_quarantined_is_used(monkeypatch):
    import http.server
    import socket

    testroot.install_port_quarantine()
    monkeypatch.setattr(testroot, "MAX_TRIES", 6)
    ages: dict[int, float] = {}
    n = iter(range(1, 100))

    # Returns: a quarantine age for port that is larger for each newly offered port.
    def age(port):
        return ages.setdefault(port, float(next(n)))          # older each time a new port is offered

    monkeypatch.setattr(testroot, "quarantine_age", age)
    monkeypatch.setattr(testroot, "quarantined", lambda port, seconds=0: True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    try:
        assert len(ages) == 6, "it asked the kernel for six ports"
        assert srv.server_address[1] == max(ages, key=ages.get), "and took the one quarantined longest ago"
        for port in ages:
            if port != srv.server_address[1]:
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", port))        # the five others are not left bound
    finally:
        srv.server_close()
    assert testroot.free_port() > 0


# ----------------------------------------------------- the runner, end to end


# Checks that a passing runner run removes its root, temporary directories its tests left,
#   and the children they started.
def test_a_passing_run_leaves_nothing_of_its_own(tmp_path, base):
    pids = tmp_path / "pids"
    suite = _suite(tmp_path, "s", a=(
        "import os, subprocess, tempfile\n"
        "def test_makes_things(tmp_path):\n"
        "    d = tempfile.mkdtemp(prefix='candidate-x-')\n"           # as tests that never clean up do
        "    open(d + '/f', 'w').write('x')\n"
        "    assert os.environ['TMPDIR'].startswith(os.environ['HASKAP_TEST_ROOT'])\n"
        "    assert d.startswith(os.environ['HASKAP_TEST_ROOT'])\n"
        "    a = subprocess.Popen(['sleep', '300'])\n"
        "    b = subprocess.Popen(['sleep', '301'], start_new_session=True)\n"
        f"    open({str(pids)!r}, 'w').write(f'{{a.pid}} {{b.pid}}')\n"))
    code, out = _run(tmp_path, ["-n", "2", "-q", str(suite)])
    assert code == 0, out
    assert list(base.iterdir()) == [], "the root, with the directories nothing removed, is gone"
    assert _wait_gone([int(x) for x in pids.read_text(encoding="utf-8").split()], 5) == [], "and the children the test left"


# Checks that a failing run keeps only its marker, logs and the failing test's directory,
#   and that the next run does not remove that root.
def test_a_failing_run_keeps_only_the_failing_tests_dirs_and_the_logs(tmp_path, base):
    suite = _suite(tmp_path, "s", a=(
        "def test_ok(tmp_path):\n"
        "    (tmp_path / 'fine').write_text('x')\n"
        "def test_broken(tmp_path):\n"
        "    (tmp_path / 'evidence').write_text('look here')\n"
        "    assert False\n"))
    code, out = _run(tmp_path, ["-n", "2", "-q", str(suite)])
    assert code == 1, out
    [root] = list(base.iterdir())
    owner = json.loads((root / testroot.OWNER_FILE).read_text(encoding="utf-8"))
    assert owner["status"] == "failed" and any("test_broken" in n for n in owner["failed"])
    found = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    kept = [f for f in found if f.endswith("evidence")]
    assert len(kept) == 1 and (root / kept[0]).read_text(encoding="utf-8") == "look here"
    assert not [f for f in found if f.endswith("fine")], "a passing test's directory is not kept"
    assert {f.split("/")[0] for f in found} <= {testroot.OWNER_FILE, "logs", "failed", kept[0].split("/")[0]}
    assert not (root / "tmp").exists() and not (root / "queue").exists() and not (root / "ports").exists()
    assert (root / "logs" / "w0.log").exists()
    # And the next start does not remove it (it is one of the newest two), a passing run included.
    suite2 = _suite(tmp_path, "t", b="def test_b():\n    pass\n")
    code, out = _run(tmp_path, ["-n", "2", "-q", str(suite2)])
    assert code == 0, out
    assert root.exists()


# Checks that SIGINT or SIGTERM to the runner makes it exit with code 2, remove its root and
#   stop its worker and the children the test started.
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows delivers no SIGINT or SIGTERM to another process: os.kill ends it "
                           "outright, as test_a_killed_run_s_worker_ends_itself_and_the_next_start_"
                           "removes_the_root checks")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupted_run_removes_its_root_and_stops_its_children(tmp_path, base, sig):
    marker = tmp_path / "pids"
    suite = _suite(tmp_path, "s", a=(
        "import os, subprocess, time\n"
        "def test_waits(tmp_path):\n"
        "    kept = subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
        "    plain = subprocess.Popen(['sleep', '300'])\n"
        "    (tmp_path / 'f').write_text('x')\n"
        f"    open({str(marker)!r} + '.tmp', 'w').write(f'{{os.getpid()}} {{kept.pid}} {{plain.pid}} {{os.getppid()}}')\n"
        f"    os.rename({str(marker)!r} + '.tmp', {str(marker)!r})\n"
        "    time.sleep(240)\n"))
    p = _runner(tmp_path, ["-n", "2", "-q", str(suite)])
    try:
        stop = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < stop:
            time.sleep(0.1)
        assert marker.exists(), "the test never started"
        pids = [int(x) for x in marker.read_text(encoding="utf-8").split()]
        assert all(_alive(x) for x in pids[:3])
        assert list(base.iterdir()), "a root exists while the run goes"
        os.kill(p.pid, sig)
        out, _ = p.communicate(timeout=90)
    finally:
        if p.poll() is None:
            os.killpg(p.pid, SIGKILL)
    assert p.returncode == 2, out
    assert list(base.iterdir()) == [], "the interrupted run's root is removed"
    assert _wait_gone(pids[:3], 10) == [], f"its worker and the children the test started are stopped: {out}"


# Checks that after SIGKILL of the runner its worker notices and stops with its children,
#   and that the next run names and removes the stale root.
def test_a_killed_run_s_worker_ends_itself_and_the_next_start_removes_the_root(tmp_path, base):
    marker = tmp_path / "pids"
    suite = _suite(tmp_path, "s", a=(
        "import os, subprocess, time\n"
        "def test_waits(tmp_path):\n"
        "    kept = subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
        f"    open({str(marker)!r} + '.tmp', 'w').write(f'{{os.getpid()}} {{kept.pid}}')\n"
        f"    os.rename({str(marker)!r} + '.tmp', {str(marker)!r})\n"
        "    time.sleep(240)\n"))
    p = _runner(tmp_path, ["-n", "2", "-q", str(suite)])
    try:
        stop = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < stop:
            time.sleep(0.1)
        assert marker.exists()
        pids = [int(x) for x in marker.read_text(encoding="utf-8").split()]
        os.kill(p.pid, SIGKILL)                  # nothing can be done in that process
        p.wait(timeout=10)
        [root] = list(base.iterdir())
        assert testroot.read_owner(root)["status"] == "running"
        assert _wait_gone(pids, 30) == [], "the worker saw its creator go and stopped, with its children"
    finally:
        if p.poll() is None:
            os.killpg(p.pid, SIGKILL)
    suite2 = _suite(tmp_path, "t", b="def test_b():\n    pass\n")
    code, out = _run(tmp_path, ["-n", "2", "-q", str(suite2)])
    assert code == 0, out
    assert root.name in out and list(base.iterdir()) == [], "the stale root, named and removed"


# Checks that two overlapping runner runs both pass in roots of their own, leave nothing
#   behind, and both merge their times into the shared durations file.
def test_two_runs_at_once_share_nothing_and_both_pass(tmp_path, base):
    # Returns: a suite whose test sleeps 2 seconds and records its time span.
    def suite(name: str) -> Path:
        return _suite(tmp_path, name, **{name: (
            "import json, os, time\n"
            "def test_a(tmp_path):\n"
            f"    t0 = time.time(); time.sleep(2.0)\n"
            f"    open({str(tmp_path / (name + '.span'))!r}, 'w').write(json.dumps([t0, time.time()]))\n"
            "    (tmp_path / 'f').write_text(os.environ['HASKAP_TEST_ROOT'])\n"
            "    assert str(tmp_path).startswith(os.environ['HASKAP_TEST_ROOT'])\n")})

    a, b = suite("one"), suite("two")
    pa = _runner(tmp_path, ["-n", "2", "-q", str(a)])
    pb = _runner(tmp_path, ["-n", "2", "-q", str(b)])
    out_a, _ = pa.communicate(timeout=120)
    out_b, _ = pb.communicate(timeout=120)
    assert pa.returncode == 0, out_a
    assert pb.returncode == 0, out_b
    one, two = (json.loads((tmp_path / f"{n}.span").read_text(encoding="utf-8")) for n in ("one", "two"))
    assert one[0] < two[1] and two[0] < one[1], "the two runs overlapped"
    assert list(base.iterdir()) == []
    durations = json.loads((tmp_path / "cache" / "haskap-durations.json").read_text(encoding="utf-8"))
    assert len(durations) == 2, "each run's times were merged into the shared file, neither lost"
    assert not list((tmp_path / "cache").glob("*.tmp"))


# Returns: the completed process of a plain pytest run on suite with flags.
def _plain_pytest(tmp_path: Path, suite: Path, *flags: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *flags, str(suite)],
                          cwd=ROOT, env=_env(tmp_path), capture_output=True, text=True, timeout=120, check=False)


# Checks that a plain pytest run makes its own root and $TMPDIR, removes them and its
#   children on success, keeps only the failing test's directory on failure, and keeps no
#   root when --basetemp is the person's own.
def test_a_plain_pytest_makes_a_root_of_its_own_and_ends_it_the_same_way(tmp_path, base):
    pids = tmp_path / "pids"
    suite = _suite(tmp_path, "s", a=(
        "import os, subprocess, tempfile\n"
        "def test_ok(tmp_path):\n"
        "    assert os.environ['TMPDIR'].startswith(os.environ['HASKAP_TEST_ROOT'])\n"
        "    assert str(tmp_path).startswith(os.environ['HASKAP_TEST_ROOT'])\n"
        "    tempfile.mkdtemp(prefix='candidate-')\n"
        "    child = subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
        f"    open({str(pids)!r}, 'w').write(str(child.pid))\n"))
    done = _plain_pytest(tmp_path, suite)
    assert done.returncode == 0, done.stdout + done.stderr
    assert list(base.iterdir()) == []
    assert _wait_gone([int(pids.read_text(encoding="utf-8"))], 5) == []

    broken = _suite(tmp_path, "t", b=(
        "def test_ok(tmp_path):\n"
        "    (tmp_path / 'fine').write_text('x')\n"
        "def test_bad(tmp_path):\n"
        "    (tmp_path / 'evidence').write_text('here')\n"
        "    assert False\n"))
    done = _plain_pytest(tmp_path, broken)
    assert done.returncode == 1 and "failing tests' directories are kept in" in done.stdout, done.stdout
    [root] = list(base.iterdir())
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    assert [f for f in files if f.endswith("evidence")] and not [f for f in files if f.endswith("fine")]
    assert json.loads((root / testroot.OWNER_FILE).read_text(encoding="utf-8"))["status"] == "failed"

    # With a --basetemp of the person's own, the failing directories are theirs: no root is kept for them.
    own = _plain_pytest(tmp_path, broken, f"--basetemp={tmp_path / 'mine'}")
    assert own.returncode == 1
    assert (tmp_path / "mine").is_dir() and list(base.iterdir()) == [root]


# Checks that a runner run writes nothing to the checkout's shared parallel cache and says
#   where its logs are.
def test_a_run_has_its_own_queue_and_logs_not_the_checkouts(tmp_path, base):
    shared = ROOT / ".pytest_cache" / "haskap-parallel"
    before = sorted(shared.rglob("*")) if shared.exists() else None
    suite = _suite(tmp_path, "s", a="def test_a():\n    pass\n")
    code, out = _run(tmp_path, ["-n", "2", "-q", str(suite)])
    assert code == 0, out
    assert (sorted(shared.rglob("*")) if shared.exists() else None) == before, \
        "nothing of this run in the checkout's shared cache directory"
    assert str(base) in out, "says where its logs are"


# Checks that a headless Chrome a failing test leaves open is gone before the next test and
#   after the run.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_a_browser_a_test_leaves_open_does_not_outlive_its_test_or_its_run(tmp_path):
    import shutil
    import tempfile

    # Short: Chrome's profile holds a Unix socket, and a path over ~100 characters fails.
    short = Path(tempfile.mkdtemp(prefix="hi-", dir="/tmp"))
    profile_file = tmp_path / "profile"
    suite = _suite(tmp_path, "s", a=(
        "from pathlib import Path\n"
        "from tests.support import testroot\n"
        "from tests.support.browser import Page\n"
        "def test_1_leaks_a_page(tmp_path):\n"
        "    page = Page(tmp_path / 'chrome')\n"
        f"    Path({str(profile_file)!r}).write_text(f'{{tmp_path / \"chrome\"}}\\n{{page.proc.pid}}')\n"
        "    page.goto('about:blank')\n"
        "    assert page.js('return 1') == 1\n"
        "    assert False, 'fails with the page open'\n"
        "def test_2_the_next_test_finds_it_gone():\n"
        f"    pid = int(Path({str(profile_file)!r}).read_text().split()[-1])\n"
        "    assert testroot.identity(pid) is None and not testroot._group_members(pid)\n"))
    try:
        code, out = _run(tmp_path, ["-n", "2", "-q", str(suite)], **{testroot.ENV_BASE: str(short)})
        assert code == 1 and profile_file.exists(), out
        assert "1 passed" in out and "1 failed" in out, "only the leaking test fails; the next sees it gone: " + out
        profile = profile_file.read_text(encoding="utf-8").split()[0].encode()
        left = [d for d in os.listdir("/proc") if d.isdigit() and profile in _cmdline(d)]
        assert left == [], "no Chrome of that run is left"
    finally:
        shutil.rmtree(short, ignore_errors=True)


# Returns: the command line of process pid from /proc, or b"" when it cannot be read.
def _cmdline(pid: str) -> bytes:
    try:
        return (Path("/proc") / pid / "cmdline").read_bytes()
    except OSError:
        return b""
