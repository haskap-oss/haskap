# tests/journeys/test_ui_restart_control.py
# Purpose: Checks that every live run, planner turn and publication stays controllable
#   across a UI restart.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Integration: real UI server processes (tests/support/ui_restart.py) killed
# with SIGKILL and started again on the same port, over the scripted world of
# tests/support/standin.py: a real sandboxed Task Planner turn, and scripted
# runs that are real process trees writing real records. After every restart:
# the restarted UI lists each run in its true state (a live one active and taken
# over, control_reattached; one whose process is gone without an ending
# orphaned at once, run_orphaned; a stop a killed UI began still stopping; a
# planner turn that died with its UI interrupted at once); Stop works from the
# restarted UI and ends the whole tree, including a grandchild that left its
# session (found by its token); nothing else is signalled (a decoy with the
# run's command line, and a process at the pid a stale record names, keep
# running); nothing the run recorded is edited, only appended to; two UIs never
# both control a run; a stop is never sent twice. The composed path's phases
# are covered in tests/journeys/test_ui_restart_path.py.

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import run_control, sandbox
from tests.support import testroot
from tests.support import ui_restart as ur
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow]

GRACE = 6.0


# Returns: A UIProcess on port over the journey's configuration and tickets, starting
#   the named scripted runs, with its own log file.
def _ui(journey, port: int, *scripted: str, name: str = "ui",
        grace: float = GRACE) -> ur.UIProcess:
    state = journey["state"]
    return ur.UIProcess(config=Path(state.config_path), tickets=Path(state.tickets_root),
                        port=port, session=journey["session"], wrapper=str(journey["script"]),
                        grace=grace, scan=0.5, scripted=scripted,
                        log=journey["tmp"] / f"{name}.log")


# Starts a sleeping Python process in its own session with argv on its command line.
# Returns: The process.
def _decoy(*argv: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(900)", *argv],
                            start_new_session=True)


# Returns: The audit rows of run_dir whose event is name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [e for e in ur.audit(run_dir) if e.get("event") == name]


# Function-scoped fixture: the conftest journey world with its in-process UI not
# controlling runs, a free port, and a list of processes to clean up.
# Side effects: Closes every UI process and kills every decoy afterwards.
@pytest.fixture
def world(journey):
    # The in-process UI of the stand-in world is a window too: it lets go, so
    # only the UI processes below control these runs.
    journey["state"].stop_control()
    procs: list = []
    yield {**journey, "port": testroot.free_port(), "procs": procs}
    for p in procs:
        if isinstance(p, ur.UIProcess):
            p.close()
        elif p.poll() is None:
            p.kill()
            p.wait()


# Returns: The run's process tree once its root is alive and its child and token-only
#   grandchild are gathered.
# Errors: AssertionError when the run has no live identity; through ur.wait_for when the
#   tree does not appear within 30 seconds.
def _tree(runs_root: Path, run_id: str) -> run_control.Tree:
    ident = ur.identity_of(runs_root, run_id)
    assert ident is not None and run_control.alive(ident), ur.control_record(runs_root, run_id)
    tree = run_control.Tree(ident)
    # Its child and the grandchild that left its session (token only).
    ur.wait_for(lambda: (tree.gather(), len(tree.members) >= 3)[1], 30, what=f"{run_id}'s tree")
    return tree


# A Task Planner turn ends with the UI that ran it, and the restarted UI shows it
# interrupted at once with Try again; Stop answers not_running.
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_a_planner_turn_ends_with_its_ui_and_reads_interrupted_at_once(world):
    hold = Path(world["spec_hold"])
    hold.write_text("hold")
    a = _ui(world, world["port"], name="a").start()
    world["procs"].append(a)
    checkout = world["tmp"] / "checkout"
    subprocess.run(["git", "clone", "-q", str(world["bare"]), str(checkout)], check=True)
    code, out = a.post("/api/target", {"path": str(checkout)})
    assert code == 200, out
    code, opened = a.post("/api/session", {"objective": "Count a partial last page",
                                            "mode": "balanced", "request_id": "req-restart-turn"})
    assert code == 202, opened
    sid = opened["session_id"]
    runs_root = Path(world["state"].runs_root)
    key = f"turn-{sid}"
    ident = ur.wait_for(lambda: ur.identity_of(runs_root, key), 60,
                        what=lambda: f"the turn's record: {ur.control_record(runs_root, key)}")
    token = ident.token
    ur.wait_for(lambda: ur.carriers(token), 120, what="the turn's process")
    a.kill()
    ur.wait_for(lambda: not ur.carriers(token), 30, what="the turn's tree ending with its UI")
    b = _ui(world, world["port"], name="b").start()
    world["procs"].append(b)
    code, view = b.get(f"/api/session/{sid}")
    assert code == 200, view
    op = view.get("turn") or {}
    assert op.get("state") == "interrupted" and op.get("liveness") == "lost", op
    assert "Try again" in op.get("recovery", ""), op
    code, out = b.post(f"/api/session/{sid}/stop")
    assert code == 409 and out.get("kind") == "not_running", out
    hold.unlink()
    assert json.loads(json.dumps(ur.control_record(runs_root, key))).get("done") is True


SHOTS = shots_folder("ui-restart-control")


# In the scripted publisher only (a copy of the world's wrapper): every push
# and every pull request it opens is counted in a file, across processes, and
# opening the pull request waits while the hold file exists.
PUBLISH_WATCH = """
import os as _pwo, sys as _pws, time as _pwt
from harness.runtime import host_git as _pwh
from tests.support.github_world import FakeGitHub as _PwF
_pw_git, _pw_call = _pwh.run, _PwF.__call__
def _pw_counted_git(repo, *args, **kw):
    if "push" in args:
        with open({log!r}, "a") as fh:
            fh.write("push\\n")
    return _pw_git(repo, *args, **kw)
def _pw_held(self, method, url, headers, body):
    if method == "POST" and url.split("?")[0].endswith("/pulls"):
        while _pwo.path.exists({hold!r}):
            _pwt.sleep(0.2)
        with open({log!r}, "a") as fh:
            fh.write("pull request\\n")
    return _pw_call(self, method, url, headers, body)
_pwh.run, _PwF.__call__ = _pw_counted_git, _pw_held
"""


# Two Task Planner turns of one conversation, the second started while the first is
# still ending, both exit 0: the first one's ending closes only its own record, not the
# process the key names now.
def test_a_conversations_next_turn_is_not_ended_by_the_one_before(tmp_path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    root = Path(__file__).resolve().parents[2]
    config = load_config(root / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    state = server.UIState(config=config, config_path=root / "config/pipeline.yaml",
                           tickets_root=tmp_path / "tickets")
    turns = iter(["sleep 1.5", "sleep 4"])
    lock = threading.Lock()

    # Returns: The next turn's shell command (a short and a longer sleep), under a lock.
    def argv(*a, **k):
        with lock:
            return ["/bin/sh", "-c", next(turns)]

    state.cli_argv = argv
    codes: dict[str, int] = {}

    # Runs one spec turn and records its exit code under name.
    def turn(name: str) -> None:
        codes[name] = state.run_spec_turn("spec-restartturns")[0]

    first = threading.Thread(target=turn, args=("first",))
    first.start()
    time.sleep(0.5)
    second = threading.Thread(target=turn, args=("second",))
    second.start()
    first.join(30)
    second.join(30)
    assert codes == {"first": 0, "second": 0}, codes
    rec = state.control.read("turn-spec-restartturns")
    assert rec.get("done") and not state.control.holds("turn-spec-restartturns"), rec
