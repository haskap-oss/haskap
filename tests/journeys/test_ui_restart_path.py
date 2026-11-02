# tests/journeys/test_ui_restart_path.py
# Purpose: Checks that a composed run stays controllable while its UI is killed and
#   started again at each of its phases.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Simulated end to end: the approval-ready path of tests/support/approval_path.py
# (the real sandboxed `harness run`, the egress proxy, the pinned Claude Code,
# Chrome) started from a real UI server process (tests/support/ui_restart.py);
# the models are the scripted stand-ins, each held at a known request while the
# UI restarts. The UI is killed with SIGKILL and started again on its port during
# model execution (the researcher's first request, in Claude Code); during the
# composition hand-off, with a second UI open meanwhile that is refused control
# and stops nothing; during the browser check (Chrome in the run's tree); and
# during cancellation (Stop pressed, then the UI killed while the run still
# writes its record; the next UI finishes the stop at its deadline). Each time
# the restarted UI lists the run as running and controls it
# (control_reattached), nothing the run recorded is edited, and a decoy with the
# run's command line is never signalled. At the end the whole tree is gone and
# the request ledger counts exactly the requests the stand-ins answered.

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, run_control, sandbox
from tests.support import testroot
from tests.support import ui_restart as ur
from tests.support.glm_coding_fixture import needs_claude

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser, pytest.mark.toolchain, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

GRACE = 15.0
# Roles that finish before the browser check, with what they ask on the path.
FINISHED = {"rnd_compare": 3, "builder": 7, "documentation": 6, "evaluator": 3}
# The run, once stopped, takes its time writing its record while this file
# exists (as a run with a slow archive would): the stop is still under way
# when its UI is killed.
SLOW_STOP = """
import os as _stop_os, time as _stop_time
from harness import lifecycle as _stop_lc
_stop_end = _stop_lc.Metered.end
def _stop_slow_end(self):
    while self.terminated and _stop_os.path.exists({path!r}):
        _stop_time.sleep(0.2)
    return _stop_end(self)
_stop_lc.Metered.end = _stop_slow_end
"""


# Returns: True once the run's audit records the hand-off to Refine against a rubric.
def _handed(run_dir: Path) -> bool:
    return any(e.get("event") == "loop_handoff" and e.get("outcome") == "handed"
               and e.get("to_blueprint") == "quality-refinement"
               for e in ur.audit(run_dir)) if (run_dir / "audit.jsonl").exists() else False


# Returns: True for a browser worker's request that carries at least one tool result.
def _browser(s) -> bool:
    from tests.support import loop_journeys as lj

    return {"checks", "observations"} <= lj.finish_props(s) and s.results >= 1


# Returns: The pids in the run's process tree whose command line names Chrome or
#   Chromium.
def _chrome_in(tree: run_control.Tree) -> list[int]:
    tree.gather()
    out = []
    for pid in tree.running():
        try:
            if b"chrom" in Path(f"/proc/{pid}/cmdline").read_bytes().lower():
                out.append(pid)
        except OSError:
            continue
    return out


# Through four UI restarts (model execution, hand-off, browser check, mid-stop) the run
# is taken over each time, its records only grow, a second UI controls nothing, the stop
# is finished with one escalation, and every finished role's requests are counted once
# in the ledger.
def test_a_composed_run_stays_controllable_across_restarts(tmp_path):
    from tests.support import approval_path as ap

    out = ap.world(tmp_path / "w")
    w = out["world"]
    uis: list[ur.UIProcess] = []
    decoy = None
    try:
        w.state.stop_control()          # the world's own UI lets go: these UIs control the run
        slow = w.switches / "slow-stop"
        ap.patch_child(w, SLOW_STOP.format(path=str(slow)))
        gate = ur.Gate(w.script)
        port = testroot.free_port()
        runs_root = Path(w.state.runs_root)

        # Starts a UIProcess on port at with the world's configuration and wrapper.
        # Returns: The started UIProcess.
        def ui(name: str, at: int = port) -> ur.UIProcess:
            u = ur.UIProcess(config=Path(w.state.config_path), tickets=Path(w.state.tickets_root),
                             port=at, session=w.ui["session"], wrapper=str(w.wrapper),
                             grace=GRACE, scan=0.5, log=tmp_path / f"{name}.log",
                             github_git=w.state.github_git)
            uis.append(u)
            return u.start()

        # Returns: The run's live view in UI u.
        # Errors: AssertionError when the request does not answer 200.
        def live(u: ur.UIProcess) -> dict:
            code, body = u.get(f"/api/run/{run_id}/live")
            assert code == 200, (code, body)
            return body

        # Kills old and starts UI name, then asserts that the run survived, is taken
        # over and listed live, its files were only appended to, and the decoy still
        # runs.
        # Returns: The new UIProcess.
        def restart(old: ur.UIProcess, name: str) -> ur.UIProcess:
            before = ur.files_of(run_dir)
            old.kill()
            assert run_control.alive(root), "the run ended with its UI"
            new = ui(name)
            got = ur.wait_for(lambda: (x := live(new))["control"].get("controller") == "here"
                              and x, 30, what=f"{name} taking the run over")
            assert got["running"] and got["control"]["reattached"], got["control"]
            _, rows = new.get("/api/runs")
            row = next(r for r in (rows if isinstance(rows, list) else rows.get("runs", []))
                       if r.get("run_id") == run_id)
            assert row["live"], row
            assert not ur.only_appended(before, ur.files_of(run_dir)), "a record was edited"
            assert decoy.poll() is None
            return new

        a = ui("a")
        s = out["session"]
        gate.arm(lambda q: q.role is not None and q.role.value == "rnd_compare")
        body = {"ticket_path": Path(s.ticket_path).name, "mode": out["definition"]["mode"],
                "workflow": out["definition"], "request_id": "restart-path-run"}
        code, started = a.post("/api/run", body)
        if started.get("kind") == "base_unchecked":
            # The stand-in GitHub's API is this process's only: the base is
            # used as it is, as the page lets a person choose.
            code, started = a.post("/api/run", {**body, "unchecked_base": started["base"]["sha"]})
        assert code == 200 and "run_id" in started, started
        run_id = started["run_id"]
        run_dir = runs_root / run_id
        decoy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1800)",
                                  "harness.cli", "run", "--run-id", run_id],
                                 start_new_session=True)
        root = ur.identity_of(runs_root, run_id)
        assert root is not None and root.token

        # ---- model execution
        gate.wait(600, "the researcher's first request")
        b = restart(a, "b")
        gate.arm(lambda q: _handed(run_dir))
        gate.release()

        # ---- the composition hand-off, and a second UI meanwhile
        gate.wait(1200, "the hand-off to Refine against a rubric")
        c = restart(b, "c")
        other = ui("other", testroot.free_port())
        time.sleep(1.5)
        seen = live(other)["control"]
        assert seen["controller"] == "elsewhere", seen
        _, refused = other.post(f"/api/run/{run_id}/stop")
        assert refused["stopped"] is False and refused["kind"] == "controlled_elsewhere"
        other.kill()
        gate.arm(_browser)
        gate.release()

        # ---- the browser check: Chrome is in the run's tree
        gate.wait(1200, "the browser check")
        tree = run_control.Tree(root)
        assert ur.wait_for(lambda: _chrome_in(tree), 60, what="Chrome in the run's tree")
        d = restart(c, "d")

        # ---- cancellation: Stop pressed, then the UI killed mid-stop
        slow.write_text("hold")
        _, stopped = d.post(f"/api/run/{run_id}/stop")
        assert stopped["stopped"] is True and stopped["pid"] == root.pid, stopped
        pressed = time.time()
        tree.gather()
        d.kill()
        gate.release()
        e = ui("e")
        ctl = ur.wait_for(lambda: (x := live(e)["control"]).get("controller") == "here" and x,
                          30, what="the stop taken over")
        assert ctl["state"] == "stopping", ctl
        ur.wait_for(lambda: not run_control.alive(root), GRACE + 60, what="the stop finished")
        assert time.time() - pressed >= GRACE - 1
        ur.wait_for(lambda: not tree.running() and not ur.carriers(root.token), 30,
                    what="the whole tree ended")
        assert decoy.poll() is None, "the decoy was signalled"

        # ---- the record: what the run wrote, and the UIs' own lines only
        ur.wait_for(lambda: any(x["event"] == "run_orphaned" for x in ur.audit(run_dir)), 15,
                    what="the escalated stop on the record")
        events = ur.audit(run_dir)
        names = [x["event"] for x in events]
        assert names.count("control_reattached") == 4, names
        assert "run_interrupted" in names and "run_end" not in names
        assert [x.get("reason") for x in events if x["event"] == "run_orphaned"] \
            == ["stop_escalated"]
        final = live(e)
        assert not final["running"] and final["control"]["state"] == "stopped", final["control"]
        # The ledger: the requests of every role that finished before the stop
        # are those the uninterrupted path makes (test_approval_ready_path's
        # PATH_REQUESTS): none lost or counted twice across the restarts.
        from harness.subscription import request_ledger

        counted = ap.requests_counted(run_dir)
        assert {r: counted.get(r) for r in FINISHED} == FINISHED, counted
        lines = [json.loads(x) for x in (run_dir / request_ledger.FILE).read_text().splitlines()
                 if x.strip()]
        for op in ("reserve", "take"):
            ids = [x["id"] for x in lines if x.get("op") == op]
            assert len(ids) == len(set(ids)), f"a {op} written twice"
        used = request_ledger.consumed(run_dir)
        assert used["source"] == "ledger" and used["requests"] >= sum(counted.values()), used
    finally:
        try:
            for u in uis:
                u.close()
            if decoy is not None and decoy.poll() is None:
                decoy.kill()
                decoy.wait()
        finally:
            ap.close(out)
