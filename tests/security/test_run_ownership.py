# tests/security/test_run_ownership.py
# Purpose: Checks that a crashed or interrupted run's leftover processes are ended from durable
#   ownership evidence (its keeper, its recorded session, its keeper's member list), and that
#   no unrelated process is ever signalled and missing or damaged evidence ends nothing.
# Used by: pytest (scripts/run_tests.py collects it).
# Every process here is real and started by this test: a stand-in run (RUN) under the real run
# keeper, through the UI's own controlled spawn (UIState._spawn_controlled), leaves a child in
# its session carrying the run's token, a child in a session of its own without the token, and
# a double-forked grandchild in a third session without the token. The "UI" that started it is
# a process of its own (UI), killed outright as a crash would; a UIState made afterwards over the
# same records is the restarted UI. Bystanders (one in this test's own session, one in a session
# of its own) must survive everything.

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.runtime import run_control
from tests.support import audit_fixture as af

ROOT = Path(__file__).resolve().parents[2]

# The stand-in run: argv OUT MODE. Writes OUT (JSON: its pid and its three children's pids)
# once all three run. MODE "exit" ends with code 7 at once; "wait" ends with code 0 on SIGTERM;
# "ignore" counts SIGTERM and goes on. Each SIGTERM is one "TERM" line in OUT.signals. None of
# its children is ended by it.
RUN = r"""
import json, os, signal, subprocess, sys, time
out, mode = sys.argv[1], sys.argv[2]
bare = {k: v for k, v in os.environ.items() if k != "HASKAP_RUN_TOKEN"}
nap = "import os, sys, time\nif sys.argv[1:] == ['own']: os.setsid()\ntime.sleep(300)\n"
double = ("import os, sys, time\nos.setsid()\nif os.fork():\n    os._exit(0)\n"
          "print(os.getpid(), flush=True)\nsys.stdout.close()\ntime.sleep(300)\n")
def term(*_):
    with open(out + ".signals", "a") as fh:
        fh.write("TERM\n")
    if mode == "wait":
        os._exit(0)
signal.signal(signal.SIGTERM, term)
a = subprocess.Popen([sys.executable, "-c", nap, "in"])
b = subprocess.Popen([sys.executable, "-c", nap, "own"], env=bare)
d = subprocess.Popen([sys.executable, "-c", double], env=bare, stdout=subprocess.PIPE, text=True)
c = int(d.stdout.readline())
d.wait()
while any(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[3] == str(os.getpid())
          for p in (b.pid,)):
    time.sleep(0.01)
with open(out + ".tmp", "w") as fh:
    json.dump({"run": os.getpid(), "a": a.pid, "b": b.pid, "c": c}, fh)
os.replace(out + ".tmp", out)
if mode == "exit":
    sys.exit(7)
while True:
    time.sleep(0.2)
"""

# The UI as a process of its own: argv ROOT TMP KEY..., starts each KEY as a run through the
# real controlled spawn, prints "ready" and waits to be killed.
UI = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tests.security import test_run_ownership as t
server, state = t._state(Path(sys.argv[2]))
for key in sys.argv[3:]:
    state._spawn_controlled(key, t._run_argv(Path(sys.argv[2]), key, "wait"), "run")
print("ready", flush=True)
time.sleep(600)
"""


# Returns: (the UI server module, a UIState over config/pipeline.yaml with runs and tickets
#   under tmp).
def _state(tmp: Path):
    from harness.config import load_config
    from harness.ui import server

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp / "runs"})
    return server, server.UIState(config=config, config_path=ROOT / "config/pipeline.yaml",
                                  tickets_root=tmp / "tickets")


# Returns: The stand-in run's argv for key (its tree file in tmp), its run directory made with
#   a run_start so run_orphaned can be recorded.
def _run_argv(tmp: Path, key: str, mode: str) -> list[str]:
    af.write(tmp / "runs" / key, af.run_start())
    return [sys.executable, "-c", RUN, str(tmp / f"{key}.tree"), mode]


# Returns: True when pid runs (not ended, not a zombie).
def _runs(pid: int) -> bool:
    st = run_control.proc_stat(pid)
    return st is not None and st["state"] not in ("Z", "X")


# Waits until pred() is true.
# Errors: AssertionError naming what after timeout seconds.
def _wait(pred, timeout: float, what: str):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        out = pred()
        if out:
            return out
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


# Fixture: identities this test started; each still running is SIGKILLed afterwards (each
# verified by pid and start time first).
@pytest.fixture
def mine():
    idents: list = []
    yield idents
    for ident in idents:
        if ident is not None:
            run_control.send(run_control.Identity(ident.pid, ident.start, ident.boot), 9)


# Fixture: two sleeping bystanders, one in this test's session and one in a session of its own.
@pytest.fixture
def bystanders(mine):
    procs = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"]),
             subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                              start_new_session=True)]
    mine += [run_control.identify(p.pid) for p in procs]
    yield procs
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()


# Returns: The stand-in run's tree once it wrote it ({"run", "a", "b", "c"}), each kept in mine.
def _tree(tmp: Path, key: str, mine) -> dict:
    path = tmp / f"{key}.tree"
    _wait(path.exists, 60, f"{key}'s tree")
    tree = json.loads(path.read_text())
    mine += [run_control.identify(p) for p in tree.values()]
    return tree


# Starts the UI process over tmp running keys; it is killed afterwards if still running.
# Returns: The process, once ready.
def _ui(tmp: Path, *keys: str, request) -> subprocess.Popen:
    ui = subprocess.Popen([sys.executable, "-c", UI, str(ROOT), str(tmp), *keys], cwd=ROOT,
                          stdout=subprocess.PIPE, text=True, start_new_session=True)
    request.addfinalizer(lambda: (ui.poll() is None and ui.kill(), ui.wait()))
    assert ui.stdout.readline().strip() == "ready", "the UI did not start"
    return ui


# Returns: The audit events named name in key's run.
def _events(tmp: Path, key: str, name: str) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    return [e for e in read_jsonl(tmp / "runs" / key / "audit.jsonl") if e.get("event") == name]


# Clean shutdown: a run that ends by itself, leaving three children behind (in its session with
# the token, in a session of their own without it, double-forked): its keeper ends them all and
# exits with the run's code. The record names the keeper and its own session.
def test_a_run_that_ends_leaves_nothing_running(tmp_path, mine, bystanders):
    _server, state = _state(tmp_path)
    proc, _tail = state._spawn_controlled("run-clean", _run_argv(tmp_path, "run-clean", "exit"),
                                          "run")
    tree = _tree(tmp_path, "run-clean", mine)
    assert proc.wait(timeout=30) == 7
    _wait(lambda: not any(_runs(p) for p in tree.values()), 10, "the leftovers ended")
    rec = state.control.read("run-clean")
    assert rec["process"]["pid"] == proc.pid and rec["session"] == proc.pid
    keeper, members, _leads = state.control.members("run-clean", rec["token"])
    assert keeper is not None and keeper.pid == proc.pid and members == {}
    assert all(p.poll() is None for p in bystanders)


# Abrupt crash of the process the keeper supervises (SIGKILL to the run): its keeper ends what
# it left at once; the restarted UI records the run orphaned once and signals nothing else.
def test_a_crashed_run_s_leftovers_are_ended_and_it_reads_orphaned(tmp_path, mine, bystanders,
                                                                    request):
    ui = _ui(tmp_path, "run-crash", request=request)
    tree = _tree(tmp_path, "run-crash", mine)
    ui.kill()
    ui.wait()
    run = next(i for i in mine if i is not None and i.pid == tree["run"])
    assert run_control.send(run, signal.SIGKILL)
    _wait(lambda: not any(_runs(p) for p in tree.values()), 15, "the crashed run's leftovers")
    _server, state = _state(tmp_path)
    keeper = run_control.Identity.from_dict(state.control.read("run-crash")["process"])
    _wait(lambda: not run_control.alive(keeper), 15, "its keeper's end")
    state.control_scan()
    assert state.control.read("run-crash")["done"] is True
    assert [e["pid"] for e in _events(tmp_path, "run-crash", "run_orphaned")] == [keeper.pid]
    state.control_scan()
    assert len(_events(tmp_path, "run-crash", "run_orphaned")) == 1
    assert all(p.poll() is None for p in bystanders)


# Abrupt crash of the UI with two runs live: both go on; the restarted UI takes both over;
# a resume beside a live run is refused; Stop ends one run's whole tree (the token-less
# children in other sessions too) and leaves the other run running.
def test_runs_outlive_a_crashed_ui_and_stop_from_the_next_one_ends_their_whole_tree(
        tmp_path, mine, bystanders, request, monkeypatch):
    ui = _ui(tmp_path, "run-one", "run-two", request=request)
    one, two = _tree(tmp_path, "run-one", mine), _tree(tmp_path, "run-two", mine)
    ui.kill()
    ui.wait()
    time.sleep(0.5)
    assert all(_runs(p) for p in (*one.values(), *two.values())), "a run ended with its UI"
    server, state = _state(tmp_path)
    monkeypatch.setattr(type(state), "RUN_STOP_GRACE", 5.0)
    state.control_scan()
    for key in ("run-one", "run-two"):
        assert state.control.holds(key)
        assert len(_events(tmp_path, key, "control_reattached")) == 1
    # Never a second worker beside a live run.
    monkeypatch.setattr(type(state), "RESUME_WAIT", 0.3)
    spawned: list = []
    monkeypatch.setattr(state, "spawn_run", lambda argv: spawned.append(argv))
    from harness.ui import reader, working_copy

    monkeypatch.setattr(reader, "find_run", lambda *a, **k: tmp_path / "runs" / "run-two")
    monkeypatch.setattr(reader, "record_restriction", lambda *a, **k: None)
    monkeypatch.setattr(reader, "same_limit_refusal", lambda *a, **k: "")
    monkeypatch.setattr(working_copy, "blocks_resume", lambda *a, **k: None)
    monkeypatch.setattr(server, "search_args", lambda *a, **k: ([], None))
    out = state.resume_run("run-two")
    assert out["started"] is False and out["kind"] == "running" and spawned == [], out
    assert state.stop_run("run-one")["stopped"] is True
    _wait(lambda: not any(_runs(p) for p in one.values()), 30, "run-one's whole tree")
    _wait(lambda: state.control.read("run-one").get("done"), 15, "run-one's record closed")
    assert (tmp_path / "run-one.tree.signals").read_text() == "TERM\n"
    assert all(_runs(p) for p in two.values()), "stopping one run touched the other"
    assert all(p.poll() is None for p in bystanders)
    assert state.stop_run("run-two")["stopped"] is True
    _wait(lambda: not any(_runs(p) for p in two.values()), 30, "run-two's whole tree")


# The keeper itself killed outright (the run dies with it): what the run left (a token carrier
# in its session, token-less processes in two other sessions) is found from the record's
# session and the keeper's member list and ended by the restarted UI; the run reads orphaned.
# Without that evidence (only a token and the root's own session) the token-less ones would
# be left running.
def test_a_killed_keeper_s_tree_is_ended_from_its_member_list(tmp_path, mine, bystanders,
                                                             request):
    ui = _ui(tmp_path, "run-keeper", request=request)
    tree = _tree(tmp_path, "run-keeper", mine)
    _server, state = _state(tmp_path)
    rec = state.control.read("run-keeper")
    keeper = run_control.Identity.from_dict(rec["process"])
    _wait(lambda: set(state.control.members("run-keeper", rec["token"])[1])
          >= set(tree.values()), 10, "the keeper's list of the whole tree")
    ui.kill()
    ui.wait()
    assert run_control.send(keeper, signal.SIGKILL)
    _wait(lambda: not _runs(tree["run"]), 10, "the run ending with its keeper")
    time.sleep(0.3)
    left = [tree[k] for k in ("a", "b", "c")]
    assert all(_runs(p) for p in left), "nothing was left: the case is not shown"
    assert not any(run_control.carries(p, rec["token"]) for p in (tree["b"], tree["c"]))
    state.control_scan()
    _wait(lambda: not any(_runs(p) for p in left), 15, "the keeper's leftovers ended")
    assert len(_events(tmp_path, "run-keeper", "run_orphaned")) == 1
    assert all(p.poll() is None for p in bystanders)


# Stale pids, a reused pid, a member list naming strangers, a missing record, a record with no
# evidence, a damaged record and a damaged member list: none of them ends anything, and a
# damaged record is left exactly as it is. A record naming a live process whose token cannot
# be seen blocks a resume.
def test_missing_stale_reused_or_damaged_evidence_ends_nothing(tmp_path, mine, bystanders,
                                                               monkeypatch):
    server, state = _state(tmp_path)
    reg = run_control.Registry(state.runs_root)
    near, far = bystanders
    boot = run_control.boot_id()
    gone = subprocess.Popen(["true"])
    gone.wait()
    token = run_control.new_token()
    # Stale: the pid of a process that ended.
    assert reg.take("run-stale")
    reg.write("run-stale", {"key": "run-stale", "kind": "run", "token": token, "session": gone.pid,
                            "process": {"pid": gone.pid, "start": "1", "boot": boot,
                                        "token": token}})
    # Reused: a stranger's pid with another start time, its session number recorded as the
    # run's, and a member list (with the run's token) naming the bystanders by their pids and
    # true start times: they started before the recorded root, so they are not its.
    st = run_control.proc_stat(far.pid)
    assert reg.take("run-reused")
    reg.write("run-reused", {"key": "run-reused", "kind": "run", "token": token,
                             "session": far.pid,
                             "process": {"pid": far.pid, "start": str(int(st["start"]) + 1),
                                         "boot": boot, "token": token}})
    (reg.dir / "run-reused.members").write_text(json.dumps({
        "token": token, "boot": boot, "leads_session": True,
        "keeper": {"pid": far.pid, "start": str(int(st["start"]) + 1)},
        "members": {str(p.pid): run_control.proc_stat(p.pid)["start"] for p in bystanders}}))
    # No evidence at all: no process, no token.
    assert reg.take("run-bare")
    reg.write("run-bare", {"key": "run-bare", "kind": "run"})
    # Damaged.
    assert reg.take("run-damaged")
    (reg.dir / "run-damaged.json").write_text('{"key": "run-damaged", "process": {"pid": ')
    damaged = (reg.dir / "run-damaged.json").read_bytes()
    reg.release_all()
    # Missing: a process carrying a token no record names.
    loose = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                             env={**os.environ, run_control.TOKEN_ENV: run_control.new_token()},
                             start_new_session=True)
    mine.append(run_control.identify(loose.pid))
    state.control_scan()
    state.control_scan()
    for key in ("run-stale", "run-reused", "run-bare"):
        assert state.control.read(key)["done"] is True, key
    assert (reg.dir / "run-damaged.json").read_bytes() == damaged
    assert not state.control.holds("run-damaged")
    time.sleep(0.3)
    assert near.poll() is None and far.poll() is None and loose.poll() is None
    # A live process at the recorded pid and start time whose token cannot be seen: neither
    # running nor gone, so no resume starts beside it.
    reg = run_control.Registry(state.runs_root)
    assert reg.take("run-unseen")
    reg.write("run-unseen", {"key": "run-unseen", "kind": "run", "token": token,
                             "process": {**run_control.identify(near.pid).as_dict(),
                                         "token": run_control.new_token()}})
    reg.release_all()
    spawned: list = []
    monkeypatch.setattr(state, "spawn_run", lambda argv: spawned.append(argv))
    from harness.ui import reader, working_copy

    monkeypatch.setattr(reader, "find_run", lambda *a, **k: tmp_path / "runs" / "run-unseen")
    monkeypatch.setattr(reader, "record_restriction", lambda *a, **k: None)
    monkeypatch.setattr(reader, "same_limit_refusal", lambda *a, **k: "")
    monkeypatch.setattr(working_copy, "blocks_resume", lambda *a, **k: None)
    monkeypatch.setattr(server, "search_args", lambda *a, **k: ([], None))
    out = state.resume_run("run-unseen")
    assert out["started"] is False and out["kind"] == "unverified" and spawned == [], out
    assert near.poll() is None


# A damaged member list is no evidence: after the keeper is killed, only what the token and
# the root's own session prove is ended; the token-less processes in other sessions are left
# (the case that fails closed), and no bystander is touched.
def test_a_damaged_member_list_fails_closed(tmp_path, mine, bystanders, request):
    ui = _ui(tmp_path, "run-list", request=request)
    tree = _tree(tmp_path, "run-list", mine)
    _server, state = _state(tmp_path)
    keeper = run_control.Identity.from_dict(state.control.read("run-list")["process"])
    ui.kill()
    ui.wait()
    run_control.send(keeper, signal.SIGSTOP)        # it writes no list while the test does
    (state.control.members_path("run-list")).write_text("{damaged")
    assert run_control.send(keeper, signal.SIGKILL)
    _wait(lambda: not _runs(tree["run"]), 10, "the run ending with its keeper")
    state.control_scan()
    _wait(lambda: not _runs(tree["a"]), 10, "the token carrier ended")
    time.sleep(0.5)
    assert _runs(tree["b"]) and _runs(tree["c"]), "ended without evidence"
    assert all(p.poll() is None for p in bystanders)


# Concurrent cancellation: Stop pressed five times at once while scans run, on a run that
# ignores SIGTERM: one SIGTERM reaches the run, the whole tree is killed at the deadline, the
# record is closed once with one run_orphaned, and nothing else is signalled.
def test_concurrent_stops_send_one_sigterm_and_end_the_tree_once(tmp_path, mine, bystanders,
                                                                 monkeypatch):
    _server, state = _state(tmp_path)
    monkeypatch.setattr(type(state), "RUN_STOP_GRACE", 1.5)
    proc, _tail = state._spawn_controlled("run-cancel",
                                          _run_argv(tmp_path, "run-cancel", "ignore"), "run")
    tree = _tree(tmp_path, "run-cancel", mine)
    outs: list = []
    threads = [threading.Thread(target=lambda: outs.append(state.stop_run("run-cancel")))
               for _ in range(5)] + [threading.Thread(target=state.control_scan)
                                     for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len([o for o in outs if o.get("stopped")]) == 5, outs
    assert proc.wait(timeout=30) == -signal.SIGKILL
    _wait(lambda: not any(_runs(p) for p in tree.values()), 15, "the whole tree")
    _wait(lambda: state.control.read("run-cancel").get("done"), 15, "the record closed")
    assert (tmp_path / "run-cancel.tree.signals").read_text() == "TERM\n"
    assert [e["reason"] for e in _events(tmp_path, "run-cancel", "run_orphaned")] \
        == ["stop_escalated"]
    assert all(p.poll() is None for p in bystanders)


# Tree: a member of the run in a session another process made (the root not recorded as the
# leader of its own session) proves nothing about that session; a seed entry counts only with
# its own start time.
def test_a_session_is_gathered_only_when_the_root_led_its_own(mine):
    code = ("import subprocess, sys, time\n"
            "k = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
            "print(k.pid, flush=True)\ntime.sleep(300)\n")
    leader = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                              stdout=subprocess.PIPE, text=True)
    kid = int(leader.stdout.readline())
    mine += [run_control.identify(leader.pid), run_control.identify(kid)]
    start = run_control.proc_stat(leader.pid)["start"]
    root = run_control.Identity(2 ** 22 - 7, str(int(start) - 1), run_control.boot_id(), "")
    kid_start = run_control.proc_stat(kid)["start"]
    tree = run_control.Tree(root, {kid: kid_start})
    tree.gather()
    assert tree.members == {kid: kid_start}, "another session's leader was gathered"
    wrong = run_control.Tree(root, {kid: str(int(kid_start) + 1)}, leader=True)
    wrong.gather()
    assert wrong.members == {}
    assert _runs(leader.pid) and _runs(kid)
    leader.kill()
    leader.wait()


# An approved resume (the page's approval or the plan-limit scheduler) while the paused run's own
# process still runs: the scheduler decides nothing for it and tries again at its next scan;
# the page's resume is refused with a reason and nothing is used, so the same approval starts
# the resume once the process has ended. No resume ever starts beside the live process.
def test_an_approved_resume_waits_for_the_run_s_own_process_and_keeps_the_approval(
        tmp_path, mine, bystanders, monkeypatch):
    from harness.subscription import continuation
    from harness.ui import working_copy

    _server, state = _state(tmp_path)
    monkeypatch.setattr(type(state), "RESUME_WAIT", 0.3)
    proc, _tail = state._spawn_controlled("run-paused", _run_argv(tmp_path, "run-paused", "wait"),
                                          "run")
    tree = _tree(tmp_path, "run-paused", mine)
    (tmp_path / "runs" / "run-paused" / "checkpoints").mkdir()
    spawned: list = []
    decided: list = []

    # Starts nothing: a finished stand-in for the resume's process.
    def spawn(argv):
        spawned.append(argv)
        p = subprocess.Popen(["true"])
        p.wait()
        return p, None

    monkeypatch.setattr(state, "spawn_run", spawn)
    monkeypatch.setattr(working_copy, "blocks_resume", lambda *a, **k: None)
    monkeypatch.setattr(continuation, "due", lambda *a, **k: (True, ""))
    monkeypatch.setattr(continuation, "paused_route", lambda *a, **k: "openai")
    monkeypatch.setattr(continuation, "checkpoint",
                        lambda *a, **k: {"checkpoint_id": "cp-1", "sha256": "0" * 64})
    monkeypatch.setattr(continuation.checkpoints, "continue_plan", lambda *a, **k: decided.append(
        k["key"]) or {"state": "approved", "approval_id": "appr-auto"})
    state.start_continuations()
    state.continuations.stop()                       # scanned by hand below
    state.continuations.account_state = lambda: "connected"
    assert state.continuations.tick() == [] and decided == [] and spawned == []
    out = state._resume_with("run-paused", "appr-page")
    assert out["started"] is False and out["kind"] == "running" and "kept" in out["error"], out
    assert spawned == [] and ("resume-approved", "appr-page") not in state._requests
    assert all(_runs(p) for p in tree.values())
    # The run's process ends (its stop), and its keeper with what it left.
    run_control.send(run_control.Identity.from_dict(state.control.read("run-paused")["process"]),
                     signal.SIGTERM)
    proc.wait(timeout=30)
    _wait(lambda: not state._original_running("run-paused"), 15, "the run's process gone")
    assert state.continuations.tick() == ["run-paused"] and decided == ["auto-cp-1"]
    assert state._resume_with("run-paused", "appr-page")["started"] is True
    assert len(spawned) == 2
    assert all(p.poll() is None for p in bystanders)


# The plan-limit scheduler scans a paused run whose own process is still ending (as it is just
# after its pause is recorded): it decides nothing for it and does not wait for it, so another
# due run in the same scan is resumed at once; the next scan after that process (and its keeper)
# ended resumes it, never beside it.
def test_the_scheduler_skips_a_run_still_ending_without_holding_up_the_others(
        tmp_path, mine, monkeypatch):
    from harness.subscription import continuation
    from harness.ui import working_copy

    _server, state = _state(tmp_path)
    monkeypatch.setattr(type(state), "RESUME_WAIT", 20.0)
    proc, _tail = state._spawn_controlled("run-ending", _run_argv(tmp_path, "run-ending", "wait"),
                                          "run")
    tree = _tree(tmp_path, "run-ending", mine)
    for key in ("run-ending", "run-other"):
        (tmp_path / "runs" / key / "checkpoints").mkdir(parents=True)
    at_spawn: list = []
    decided: list = []

    # Starts nothing; notes the run's own process's exit code when a resume starts.
    def spawn(argv):
        at_spawn.append((argv[-1], proc.poll()))
        p = subprocess.Popen(["true"])
        p.wait()
        return p, None

    monkeypatch.setattr(state, "spawn_run", spawn)
    monkeypatch.setattr(working_copy, "blocks_resume", lambda *a, **k: None)
    monkeypatch.setattr(continuation, "due", lambda *a, **k: (True, ""))
    monkeypatch.setattr(continuation, "paused_route", lambda *a, **k: "openai")
    monkeypatch.setattr(continuation, "checkpoint",
                        lambda run_dir, *a, **k: {"checkpoint_id": f"cp-{Path(run_dir).name}",
                                                  "sha256": "0" * 64})
    monkeypatch.setattr(continuation.checkpoints, "continue_plan", lambda *a, **k: decided.append(
        k["key"]) or {"state": "approved", "approval_id": f"appr-{k['key']}"})
    state.start_continuations()
    state.continuations.stop()                       # scanned by hand below
    state.continuations.account_state = lambda: "connected"
    t0 = time.monotonic()
    assert state.continuations.tick() == ["run-other"]
    assert time.monotonic() - t0 < 5, "the scan waited for the run still ending"
    assert decided == ["auto-cp-run-other"] and at_spawn == [("run-other", None)]
    run_control.send(run_control.Identity.from_dict(state.control.read("run-ending")["process"]),
                     signal.SIGTERM)
    proc.wait(timeout=30)
    _wait(lambda: not state._original_running("run-ending"), 15, "the run's process gone")
    assert state.continuations.tick() == ["run-ending"]
    assert decided == ["auto-cp-run-other", "auto-cp-run-ending"]
    assert at_spawn[-1] == ("run-ending", 0), "the resume started beside the run's own process"
    assert not any(_runs(p) for p in tree.values())


# A record naming a live process at its pid and start time whose token cannot be seen holds a
# resume back, unless that process is the run's keeper and the keeper's closed member list
# (with the record's token, this boot, no members, "ended") says the run and all it left
# ended. An open list, another keeper's or another token's closed list proves nothing. The
# process is never signalled.
def test_an_unverified_process_holds_a_resume_unless_its_keeper_closed_its_list(
        tmp_path, mine, bystanders):
    _server, state = _state(tmp_path)
    near, far = bystanders
    token = run_control.new_token()
    reg = run_control.Registry(state.runs_root)
    assert reg.take("run-closing")
    reg.write("run-closing", {"key": "run-closing", "kind": "run", "token": token,
                              "process": {**run_control.identify(near.pid).as_dict(),
                                          "token": token}})
    reg.release_all()
    boot = run_control.boot_id()
    start = run_control.proc_stat(near.pid)["start"]
    path = reg.dir / "run-closing.members"

    # Writes the member list: keeper (pid, start), its token, closed or open.
    def listed(keeper: tuple[int, str], tok: str, closed: bool) -> None:
        path.write_text(json.dumps({
            "token": tok, "boot": boot, "leads_session": True,
            "keeper": {"pid": keeper[0], "start": keeper[1]},
            "members": {} if closed else {str(near.pid): start},
            **({"ended": True} if closed else {})}))

    assert state._original_running("run-closing") == "unverified"
    far_start = run_control.proc_stat(far.pid)["start"]
    for keeper, tok, closed in (((near.pid, start), token, False),
                                ((far.pid, far_start), token, True),
                                ((near.pid, start), run_control.new_token(), True)):
        listed(keeper, tok, closed)
        assert state._original_running("run-closing") == "unverified", (keeper, closed)
    listed((near.pid, start), token, True)
    assert state._original_running("run-closing") == ""
    assert near.poll() is None and far.poll() is None
