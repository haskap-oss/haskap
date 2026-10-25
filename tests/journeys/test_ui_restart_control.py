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
import signal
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


# Returns: The UI's live view of run_id.
# Errors: AssertionError when the request does not answer 200.
def _live(ui: ur.UIProcess, run_id: str) -> dict:
    code, body = ui.get(f"/api/run/{run_id}/live")
    assert code == 200, (code, body)
    return body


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


# Across a UI kill and restart: the live run is taken over, a run whose record lacked
# its process is found by its token, crashed and stale runs are orphaned at once, a
# forged record is neither taken over nor signalled, a second UI controls nothing, and a
# stop begun by a killed UI is finished by the other UI at its deadline with one
# SIGTERM.
def test_runs_stay_controllable_across_ui_restarts(world):
    runs_root = Path(world["state"].runs_root)
    switches = Path(world["state"].tickets_root).parent / "switches"
    switches.mkdir(parents=True, exist_ok=True)
    port = world["port"]
    a = _ui(world, port, "run-restart-live", "run-restart-crash", "run-restart-stale", "run-restart-early",
            name="a").start()
    world["procs"].append(a)
    for rid in ("run-restart-live", "run-restart-crash", "run-restart-stale", "run-restart-early"):
        ur.wait_for(lambda r=rid: (runs_root / f"{r}.ready").exists(), 60, what=rid)
    live_tree = _tree(runs_root, "run-restart-live")
    live_token = ur.identity_of(runs_root, "run-restart-live").token
    crash_tree = _tree(runs_root, "run-restart-crash")
    # A decoy with the live run's own command line (but not its process).
    look_alike = _decoy("harness.cli", "run", "--run-id", "run-restart-live")
    world["procs"].append(look_alike)
    before = {r: ur.files_of(runs_root / r) for r in ("run-restart-live", "run-restart-early")}

    # ---- the UI crashes; runs go on without it
    a.kill()
    assert run_control.alive(live_tree.root), "a run ended with its UI"
    # While no UI runs: one run crashes (no run_end), another's process is gone
    # and its pid stands for a stranger in its stale record, and one record
    # its UI never completed (killed between the spawn and the identity).
    assert run_control.send(crash_tree.root, signal.SIGKILL)
    stale_ident = ur.identity_of(runs_root, "run-restart-stale")
    assert run_control.send(stale_ident, signal.SIGKILL)
    ur.wait_for(lambda: not run_control.alive(stale_ident), 30, what="the stale run's end")
    stranger = _decoy()
    world["procs"].append(stranger)
    reg = run_control.Registry(runs_root)
    assert reg.take("run-restart-stale") and reg.take("run-restart-early")
    reg.update("run-restart-stale", process={**stale_ident.as_dict(), "pid": stranger.pid})
    early = reg.read("run-restart-early")
    early_pid = early["process"]["pid"]
    reg.write("run-restart-early", {k: v for k, v in early.items() if k != "process"})
    # A record naming a live process by its pid and start time, but with a
    # token that process was never given: it cannot be shown to be the run.
    from tests.support import audit_fixture as af

    af.write(runs_root / "run-restart-forged", af.run_start())
    assert reg.take("run-restart-forged")
    reg.write("run-restart-forged", {"key": "run-restart-forged", "kind": "run",
                                 "token": run_control.new_token(), "spawned_at": time.time(),
                                 "process": {**run_control.identify(look_alike.pid).as_dict(),
                                             "token": run_control.new_token()}})
    reg.release_all()

    # ---- the restarted UI
    b = _ui(world, port, name="b").start()
    world["procs"].append(b)
    lv = ur.wait_for(lambda: (x := _live(b, "run-restart-live"))["control"].get("reattached") and x,
                     30, what="the live run taken over")
    assert lv["running"] and lv["control"] == {"state": "active", "controller": "here",
                                               "reattached": True}, lv["control"]
    assert [e["pid"] for e in _events(runs_root / "run-restart-live", "control_reattached")] \
        == [live_tree.root.pid]
    # Found by its token when its record had no process.
    ur.wait_for(lambda: _live(b, "run-restart-early")["control"].get("reattached"), 30,
                what="the run whose record was incomplete")
    assert ur.identity_of(runs_root, "run-restart-early").pid == early_pid
    # Gone without an ending: orphaned now, not minutes later, recorded once,
    # and what it left running is ended.
    crashed = ur.wait_for(lambda: (x := _live(b, "run-restart-crash"))["control"]["state"]
                          == "orphaned" and x, 30, what="the crashed run orphaned")
    assert not crashed["running"] and crashed["state"] == "interrupted", crashed["state"]
    assert len(_events(runs_root / "run-restart-crash", "run_orphaned")) == 1
    # The record itself says so, to every reader (no control record needed).
    from harness.ui import reader

    assert reader.live_view(runs_root / "run-restart-crash")["liveness"] == "lost"
    ur.wait_for(lambda: not crash_tree.running(), 15, what="the crashed run's leftovers ended")
    # A stale record: the stranger at its pid is not the run, and is left alone.
    stale = ur.wait_for(lambda: (x := _live(b, "run-restart-stale"))["control"]["state"]
                        == "orphaned" and x, 30, what="the stale run orphaned")
    assert not stale["running"]
    _, out = b.post("/api/run/run-restart-stale/stop")
    assert out["stopped"] is False and "pid" not in out, out
    # The forged record: neither taken over, nor called gone, nor signalled.
    _, out = b.post("/api/run/run-restart-forged/stop")
    assert out["stopped"] is False and out.get("kind") == "unverified", out
    assert not _events(runs_root / "run-restart-forged", "run_orphaned")
    assert not _events(runs_root / "run-restart-forged", "control_reattached")
    assert look_alike.poll() is None
    # Nothing the runs recorded was edited: appended to, at most.
    for rid, files in before.items():
        assert not ur.only_appended(files, ur.files_of(runs_root / rid)), rid

    # ---- a second UI while the first one runs: it controls nothing
    other_port = testroot.free_port()
    c = _ui(world, other_port, name="c").start()
    world["procs"].append(c)
    time.sleep(1.5)                       # three of its scans
    seen = _live(c, "run-restart-live")["control"]
    assert seen["controller"] == "elsewhere" and seen.get("port") == port, seen
    _, out = c.post("/api/run/run-restart-live/stop")
    assert out["stopped"] is False and out.get("kind") == "controlled_elsewhere", out
    assert ur.control_record(runs_root, "run-restart-live").get("stop") is None
    assert run_control.alive(live_tree.root)

    # ---- Stop, graceful: the run whose record was completed by its token
    _, out = b.post("/api/run/run-restart-early/stop")
    assert out["stopped"] is True, out
    ended = ur.wait_for(lambda: (x := _live(b, "run-restart-early"))["control"]["state"]
                        in ("stopped", "ended") and x, 30, what="the graceful stop")
    assert ended["state"] == "stopped" and _events(runs_root / "run-restart-early", "run_end")
    assert not _events(runs_root / "run-restart-early", "run_orphaned")

    # ---- Stop pressed, then the UI killed while the run is still stopping
    (switches / "slow-stop").write_text("hold")
    _, out = b.post("/api/run/run-restart-live/stop")
    assert out["stopped"] is True and out["pid"] == live_tree.root.pid, out
    pressed = time.time()
    b.kill()
    # The other UI takes the run over and finishes the stop at its deadline:
    # no second SIGTERM, then the whole tree.
    took = ur.wait_for(lambda: (x := _live(c, "run-restart-live"))["control"].get("controller")
                       == "here" and x, 30, what="the other UI taking over")
    assert took["control"]["state"] == "stopping", took["control"]
    ur.wait_for(lambda: not run_control.alive(live_tree.root), GRACE + 30,
                what="the stop finished")
    assert time.time() - pressed >= GRACE - 1, "killed before its grace was over"
    ur.wait_for(lambda: not live_tree.running() and not ur.carriers(live_token), 15,
                what="the whole tree ended")
    assert (runs_root / "run-restart-live.signals").read_text() == "TERM\n", "SIGTERM sent twice"
    orphaned = ur.wait_for(lambda: _events(runs_root / "run-restart-live", "run_orphaned"), 15,
                           what="the escalated stop on the record")
    assert [e["reason"] for e in orphaned] == ["stop_escalated"], orphaned
    assert not ur.only_appended(before["run-restart-live"], ur.files_of(runs_root / "run-restart-live"))
    # Untouched throughout: the look-alike and the stranger at a stale pid.
    assert look_alike.poll() is None and stranger.poll() is None
    final = _live(c, "run-restart-live")
    assert not final["running"] and final["control"]["state"] == "stopped", final["control"]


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


# In Chrome the run page says in plain words when the run was taken over after a restart
# (with Stop), when another window controls it (no Stop), and when a stop is being
# finished (Stopping).
@pytest.mark.browser
def test_the_run_page_says_who_controls_the_run(world):
    from tests.support.browser import Page
    from tests.support.signin import open_signed_in

    runs_root = Path(world["state"].runs_root)
    switches = Path(world["state"].tickets_root).parent / "switches"
    switches.mkdir(parents=True, exist_ok=True)
    # A long grace: the stop is still being finished when the page is read.
    a = _ui(world, world["port"], "run-restart-page", name="a", grace=120).start()
    world["procs"].append(a)
    ur.wait_for(lambda: (runs_root / "run-restart-page.ready").exists(), 60, what="the run")
    a.kill()
    b = _ui(world, world["port"], name="b", grace=120).start()
    world["procs"].append(b)
    c = _ui(world, testroot.free_port(), name="c", grace=120).start()
    world["procs"].append(c)
    ur.wait_for(lambda: _live(b, "run-restart-page")["control"].get("reattached"), 30,
                what="the run taken over")

    # Returns: The run-control text and the Stop button's label and disabled state once
    #   the control part of kind is shown.
    def words(page, kind: str) -> dict:
        return page.js(f"""
          await until(() => document.querySelector('[data-part=run-control][data-control={kind}]'), 20000);
          const b = document.querySelector('#stop-run-restart-page');
          return {{text: document.querySelector('[data-part=run-control]').textContent,
                   stop: b ? b.textContent : null, disabled: b ? b.disabled : null}};""")

    # Takes desktop and phone screenshots when a screenshot folder is configured.
    def shots(page, name: str) -> None:
        if SHOTS.parts:
            SHOTS.mkdir(parents=True, exist_ok=True)
            for w_, h_ in ((1440, 900), (390, 844)):
                page.size(w_, h_)
                page.js("await new Promise(r => setTimeout(r, 400)); return 1")
                page.shot(SHOTS / f"{name}-{w_}x{h_}-standin.png")
            page.size(1440, 900)

    page = Page(world["tmp"] / "chrome")
    try:
        open_signed_in(page, b.base, "/#run/run-restart-page", session=world["session"])
        here = words(page, "reattached")
        assert "Haskap was restarted while this run was going" in here["text"], here
        assert here["stop"] == "Stop run" and here["disabled"] is False, here
        shots(page, "run-reattached")
        open_signed_in(page, c.base, "/#run/run-restart-page", session=world["session"])
        there = words(page, "elsewhere")
        assert "Another Haskap window" in there["text"] and there["stop"] is None, there
        shots(page, "run-other-window")
        (switches / "slow-stop").write_text("hold")
        _, out = b.post("/api/run/run-restart-page/stop")
        assert out["stopped"] is True, out
        # Stopped after the restart, in the window that took it over: the
        # restart came first, so the page does not say it came while stopping.
        open_signed_in(page, b.base, "/#run/run-restart-page", session=world["session"])
        after = words(page, "stopping")
        assert after["text"] == "Stopping: the run is writing its record.", after
        shots(page, "run-stopped-after-restart")
        b.kill()
        ur.wait_for(lambda: _live(c, "run-restart-page")["control"].get("reattached"), 30,
                    what="the stop taken over")
        open_signed_in(page, c.base, "/#run/run-restart-page", session=world["session"])
        stopping = words(page, "stopping")
        assert "finishing the stop" in stopping["text"], stopping
        # Its outcome is recorded already: no Stop; one shown would be "Stopping…".
        assert stopping["stop"] in (None, "Stopping…") and stopping["disabled"] in (None, True)
        shots(page, "run-stopping-after-restart")
        assert not page.errors, page.errors
        # Let it finish writing its record; the window that took over ends its tree.
        token = ur.identity_of(runs_root, "run-restart-page").token
        (switches / "slow-stop").unlink()
        ur.wait_for(lambda: not ur.carriers(token), GRACE + 30, what="the run's tree ended")
    finally:
        page.quit()
        (switches / "slow-stop").unlink(missing_ok=True)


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


# A UI killed while its publisher waits to open the pull request: the restarted UI shows
# the publication in progress and starts no second one; once the publisher dies it reads
# failed and nothing restarts by itself; resuming the same authorization reuses the pushed
# branch, for one push and one pull request.
def test_a_publication_survives_a_ui_restart_and_is_never_repeated(world):
    import sys as _sys

    from harness.github import auth
    from harness.github.record import read_publication
    from harness.ui import reader
    from tests.support import standin

    state = world["state"]
    sys_path = str(Path(__file__).resolve().parents[2] / "scripts")
    if sys_path not in _sys.path:
        _sys.path.insert(0, sys_path)
    import demo_walkthrough as demo

    # A run waiting for approval, made in the world's own (in-process) UI.
    auth.save_token(standin.TOKEN)
    assert state.github_select(standin.FULL)["ok"]
    conv = demo._conversation(state, "Count a partial last page, publish it", "req-publish")
    run_id = demo._run(state, conv, "req-publish", builders=1)
    run_dir = Path(state.runs_root) / run_id
    diff = state.run_diff(run_dir)
    tip = diff["tip"]
    body = {"operation": "open_pr", "confirm": True, "repo": standin.FULL, "base": "main",
            "head_branch": f"haskap/{run_id}", "candidate_commit": tip,
            "candidate_tree": diff["tree"], "commit_message": "fix: count a partial last page",
            "pr_title": "fix: count a partial last page", "pr_body": "Summary"}

    hold, log = world["tmp"] / "pr-hold", world["tmp"] / "github.log"
    hold.write_text("hold")
    script = Path(world["script"])
    watched = script.with_name("scripted_harness_publish_watch.py")
    watched.write_text(script.read_text().replace(
        "from harness import cli\n",
        PUBLISH_WATCH.format(log=str(log), hold=str(hold)) + "from harness import cli\n", 1))

    # Starts a UIProcess whose publisher is the watched wrapper (pushes and pull
    # requests counted).
    # Returns: The started UIProcess.
    def ui(name: str) -> ur.UIProcess:
        u = ur.UIProcess(config=Path(state.config_path), tickets=Path(state.tickets_root),
                         port=world["port"], session=world["session"], wrapper=str(watched),
                         grace=GRACE, scan=0.5, log=world["tmp"] / f"{name}.log",
                         github_git=state.github_git, github_api=state.github_api)
        world["procs"].append(u)
        return u.start()

    # Returns: The publication part of the run's live view in UI u.
    def pub(u: ur.UIProcess) -> dict:
        return _live(u, run_id)["publication"]

    # Returns: How many times what was logged by the watched publisher.
    def counted(what: str) -> int:
        return log.read_text().splitlines().count(what) if log.exists() else 0

    try:
        a = ui("a")
        _, out = a.post(f"/api/run/{run_id}/git/authorize", body)
        assert out.get("started"), out
        runs_root = Path(state.runs_root)
        ur.wait_for(lambda: any(r.get("event") == "pushed" for r in read_publication(run_id)),
                    120, what="the branch pushed")
        publisher = ur.identity_of(runs_root, f"publish-{run_id}")
        assert publisher is not None and run_control.alive(publisher)
        a.kill()
        assert run_control.alive(publisher), "the publisher ended with its UI"

        b = ui("b")
        assert pub(b)["state"] == "in_progress", pub(b)
        _, again = b.post(f"/api/run/{run_id}/git/authorize", body)
        assert again.get("started") is False and again.get("kind") == "busy", again
        # The publisher dies before opening the pull request: interrupted,
        # truthfully, and nothing starts again by itself.
        assert run_control.send(publisher, signal.SIGKILL)
        failed = ur.wait_for(lambda: (p := pub(b))["state"] == "failed" and p, 30,
                             what="the publication interrupted")
        assert failed.get("kind") == "interrupted" or "without finishing" in str(failed), failed
        time.sleep(3)                     # several of its scans
        assert counted("push") == 1 and counted("pull request") == 0
        assert pub(b)["state"] == "failed"

        # The person resumes the same authorization: the pushed branch is reused, one PR opens.
        hold.unlink()
        _, out = b.post(f"/api/run/{run_id}/git/resume", {"auth_id": failed["auth_id"]})
        assert out.get("started"), out
        done = ur.wait_for(lambda: (p := pub(b))["state"] == "published" and p, 120,
                           what="the publication")
        assert done.get("pr_number") == 1, done
        assert counted("push") == 1 and counted("pull request") == 1
        assert [r.get("reused") for r in read_publication(run_id)
                if r.get("event") == "pushed"] == [False, True]
        assert reader.publication_of(run_dir)["state"] == "published"
        second = ur.identity_of(runs_root, f"publish-{run_id}")
        assert second is not None and second.pid != publisher.pid
        ur.wait_for(lambda: not run_control.alive(second), 60, what="the publisher's exit")
    finally:
        hold.unlink(missing_ok=True)
        watched.unlink(missing_ok=True)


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
