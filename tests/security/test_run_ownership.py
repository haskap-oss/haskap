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
import signal
import subprocess
import sys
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


