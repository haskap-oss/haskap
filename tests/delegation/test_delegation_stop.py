# tests/delegation/test_delegation_stop.py
# Purpose: Checks stopping a run with a helper at work, and resuming it, through the
#   real UI server and a real sandboxed `harness run` (the model and GitHub are the
#   stand-ins of tests/support/standin.py).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The builder hands the empty-list test to a helper; the helper makes its change
# and is still working when the person presses Stop (SIGTERM to the run). The
# stop reaches the helper: its change is committed on its own branch, marked
# interrupted and never merged; the run's delegation checkpoint says it can
# resume, with its calls settled; no process the run started outlives it.
# Resumed, the builder asks for the same helper, which goes on from what it
# reached and runs once; the run reaches review.

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.shots import shots_dir

ROOT = Path(__file__).resolve().parents[2]
# The bound for this run to end after SIGTERM: its helper stopped, its work
# saved, its record, checkpoint, post-run validation and archive written. The
# stop normally completes in about a second; the bound leaves room for a busy
# machine. A helper that does not stop is given up on after
# harness.delegation.STOP_WAIT_SECONDS, longer than this bound.
STOP_SECONDS = 60
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Polls pred every 0.3 seconds.
# Returns: The first truthy value pred gives.
# Errors: AssertionError naming what when timeout seconds pass.
def _wait(pred, what: str, timeout: float = 240.0):
    t = time.monotonic()
    while True:
        got = pred()
        if got:
            return got
        assert time.monotonic() - t < timeout, f"timed out waiting for {what}"
        time.sleep(0.3)


# Returns: The rows of run_dir/audit.jsonl.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]


# Returns: "<pid>: <command line>" for every other process whose command line contains
#   one of needles.
def _processes_mentioning(*needles: str) -> list[str]:
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
        except OSError:
            continue
        if any(n in cmd for n in needles):
            out.append(f"{pid}: {cmd[:200]}")
    return out


# Stopping the run while its helper works ends it within STOP_SECONDS with exit 143 and
# nothing left running; the helper's partial change is committed and checkpointed, never
# merged; the page says so; the resume runs the helper once to review.
def test_stop_with_a_helper_at_work_keeps_its_work_and_a_resume_finishes_it(journey,
                                                                            monkeypatch):
    import sys

    from harness.decide import postrun
    from harness.delegation import durable
    from harness.github import auth
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough as demo

    from tests.support import procs, run_diag

    state, switches = journey["state"], journey["switches"]
    hold = switches / "helper-hold"
    monkeypatch.setenv("HASKAP_JOURNEY_HELPER_HOLD", str(hold))
    diag = journey["tmp"] / "diag"
    monkeypatch.setenv(run_diag.ENV, str(diag))
    auth.save_token(standin.TOKEN)
    assert state.github_select(standin.FULL)["ok"]
    conv = demo._conversation(state, "Count a partial last page; a helper adds the "
                                     "empty-list test", "req-dlg")
    journey["delegate"].write_text("delegate")
    hold.write_text("hold")
    # The builder runs as the Lead Builder: the helper it asks for is the one
    # declared under it (the person's saved builder-helper profile).
    run_id = demo._run(state, conv, "req-dlg-run", builders=1, until_running=True,
                       variants={"builder": "lead-builder"})
    run_dir = state.runs_root / run_id

    # The helper has made its change and is still at work.
    # Returns: The running helper's node once its workspace holds the empty-list test,
    #   otherwise None.
    def helper_at_work():
        tree = durable.read(run_dir) or {}
        node = next((n for n in tree.get("nodes") or [] if n["status"] == "running"), None)
        ws = Path(node["workspace"]) if node else None
        return node if ws and "test_an_empty_list_has_no_pages" in (
            (ws / "test_paginate.py").read_text() if (ws / "test_paginate.py").exists() else "") \
            else None
    node = _wait(helper_at_work, "the helper's first change")
    proc = state.started[run_id].process
    # Everything the run has started by now: the helper's sandboxed shell
    # and tools among them.
    started = procs.commands()
    below = {pid: started.get(pid) for pid in procs.descendants(proc.pid)}
    assert below, "the run has processes of its own at work"
    assert state.stop_run(run_id)["stopped"]
    stopping = time.monotonic()
    try:
        code = proc.wait(timeout=STOP_SECONDS)
    except subprocess.TimeoutExpired:
        # What the run was doing: its threads, its tasks and its processes;
        # then a little longer, to tell a slow stop from a hung one.
        tail = [(e["ts"][11:23], e["event"]) for e in _audit(run_dir)[-15:]]
        stacks = run_diag.collect(proc, diag)
        try:
            code = proc.wait(timeout=STOP_SECONDS)
            ended = f"it ended {time.monotonic() - stopping:.0f} s after the stop"
        except subprocess.TimeoutExpired:
            ended = "it had not ended after twice that"
        pytest.fail(f"the run did not stop within {STOP_SECONDS} s ({ended}): its record "
                    f"ends {tail}; its tree: "
                    f"{(run_dir / 'delegations' / 'tree.json').read_text()[:2000]}\n\n{stacks}")
    assert code == 128 + 15, code
    # Everything it had started ended with it.
    now = procs.commands()
    assert not [pid for pid, argv in below.items() if now.get(pid) == argv], below

    audit = _audit(run_dir)
    names = [e["event"] for e in audit]
    fin = [e for e in audit if e["event"] == "delegation_finished"]
    assert [(e["node_id"], e["outcome"]) for e in fin] == [(node["id"], "interrupted")]
    assert not [e for e in audit if e["event"] == "delegation_integrated"], "nothing was merged"
    assert names.index("delegation_checkpoint") < names.index("run_end")
    tree = durable.read(run_dir)
    [n] = tree["nodes"]
    assert n["status"] == "interrupted" and n["tip"] and n["call_ids"]
    assert "test_paginate.py" in n["changed_files"]
    cp = tree["checkpoint"]
    assert cp["reason"] == "interrupted" and cp["resumable"] == [n["id"]]
    assert cp["remaining"][0]["partial"]["commit"] == n["tip"]
    assert cp["outstanding"]["calls"] == [], "every call the helper made was settled at the stop"
    record = json.loads((run_dir / n["record"]).read_text())
    assert "test_an_empty_list_has_no_pages" in record["patch"]
    copy = Path(next(e["path"] for e in audit if e["event"] == "working_copy"))
    message = subprocess.run(["git", "-C", str(copy), "log", "-1", "--format=%B", n["tip"]],
                             capture_output=True, text=True, check=True).stdout
    assert f"Haskap-Delegation: {n['id']} (interrupted)" in message
    [result] = [e for e in audit if e["event"] == "postrun_result"]
    assert not [v for v in result["failed"] + result["missing"] if "delegation" in v["invariant"]]
    assert postrun.check_delegation(audit, [json.loads(x) for x in (
        run_dir / "spans.jsonl").read_text().splitlines()]) == []
    deadline = time.monotonic() + 10
    while _processes_mentioning(run_id, str(journey["script"])) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _processes_mentioning(run_id, str(journey["script"])) == [], "nothing outlived the run"

    # The page says what the helper left and what a resume takes up.
    from tests.journeys.test_ui_journey import CHROME
    from tests.support import signin
    from tests.support.browser import Page

    if CHROME is not None:
        page = Page(journey["tmp"] / "chrome-stop")
        try:
            signin.open_signed_in(page, journey, f"/#run/{run_id}/activity")
            shown = page.js("""const s = await until(() => document.getElementById('helpers-checkpoint'), 30000);
                document.querySelectorAll('[data-part=helper-group]').forEach(d => { d.open = true; });
                return {panel: s.innerText, helper: (document.querySelector('[data-part=helper]') || {}).innerText || ''}""")
            shots = shots_dir("delegation-stop")
            if shots:
                Path(shots).mkdir(parents=True, exist_ok=True)
                page.screenshot(Path(shots) / "stopped-run-helpers-checkpoint.png")
            assert not page.errors, page.errors
        finally:
            page.close()
        assert shown["panel"].startswith("Helpers when the run stopped"), shown
        # The helper by its name (its id is in the technical details).
        from harness.ui import reader

        [named] = [x for x in reader.live_view(run_dir)["delegation"] if x["id"] == n["id"]]
        assert named["path"] in shown["panel"] and "partial work saved on its own branch" in shown["panel"], shown
        assert "Interrupted work is never merged on its own" in shown["panel"], shown
        assert shown["helper"].startswith("Interrupted"), shown

    # Resumed: the same helper, from what it reached, once; the run reaches review.
    hold.unlink()
    resumed = state.resume_run(run_id, "req-dlg-resume")["run_id"]
    state.started[resumed].process.wait(timeout=600)
    again = state.runs_root / resumed
    audit2 = _audit(again)
    assert [e["status"] for e in audit2 if e["event"] == "ticket_outcome"] == ["awaiting_approval"]
    tree2 = durable.read(again)
    [m] = [x for x in tree2["nodes"] if x["id"] == n["id"]]
    assert m["status"] == "done" and m["integrated"] and m["origin"]["run"] == run_id
    req = [e for e in audit2 if e["event"] == "delegation_requested"]
    assert [e["resumed_from"] for e in req] == [run_id]
    assert len([e for e in audit2 if e["event"] == "delegation_admitted"]) == 1, "it ran once"
    [build] = [e for e in audit2 if e["event"] == "build"]
    assert [h["node"] for h in build["helpers"]] == [n["id"]], "its work is in the candidate's ancestry"
    [result2] = [e for e in audit2 if e["event"] == "postrun_result"]
    assert result2["state"] == "passed", result2
