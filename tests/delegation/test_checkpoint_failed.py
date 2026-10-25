# tests/delegation/test_checkpoint_failed.py
# Purpose: Checks that a helper whose task failed is listed as failed in the delegation
#   checkpoint, never as remaining or resumable work, and that a resumed run asking for
#   it again starts it over.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The delegation tree's checkpoint lists a failed helper under "failed", apart
# from the work a resume can take up. Real DelegationTree with a stand-in runner:
# nothing calls a model.

from __future__ import annotations

import asyncio
from pathlib import Path

from tests.delegation.test_delegation_engine import _events, _parent, _tree


# Runs a lead that asks three helpers under a limit of two: one returns, one fails, the
# third is refused.
# Returns: (the run directory, the checkpoint the tree closed with).
def _origin(root: Path) -> tuple[Path, dict]:
    # Stand-in helper runner: fails the "breaks" task, answers any other.
    # Returns: The helper's report.
    # Errors: RuntimeError for the "breaks" task.
    async def runner(tree, node, parent):
        if node.task == "breaks":
            raise RuntimeError("the agent did not give its answer in the required form (simulated)")
        return {"report": "found it"}

    # Offers the lead, asks and collects the two helpers, asks a third, and closes the
    # tree.
    # Returns: (the third request's answer, the checkpoint).
    async def main():
        tree = _tree(root, runner, run_id="run-origin", max_children=2)
        h = tree.offer(_parent("rnd_compare", role="rnd_compare", round=None))
        a = await asyncio.to_thread(tree.request, h, "works")
        b = await asyncio.to_thread(tree.request, h, "breaks")
        await asyncio.to_thread(tree.results, h, [a["id"], b["id"]])
        c = await asyncio.to_thread(tree.request, h, "one more")
        return c, await tree.close(reason="ended")

    third, cp = asyncio.run(main())
    assert not third["ok"] and "limit of 2 helpers" in third["refused"], third
    return root / "runs" / "run-origin", cp


# The checkpoint lists d1 finished and d2 failed with why, nothing remaining or
# resumable, the same on disk and in the audit event.
def test_a_failed_helper_is_listed_failed_never_remaining_or_resumable(tmp_path):
    from harness.delegation import durable

    run_dir, cp = _origin(tmp_path)
    assert [f["id"] for f in cp["finished"]] == ["d1"]
    assert [f["id"] for f in cp["failed"]] == ["d2"] and "required form" in cp["failed"][0]["why"]
    assert cp["remaining"] == [] and cp["resumable"] == [], cp
    assert durable.checkpoint(run_dir) == cp
    [ev] = _events(run_dir, "delegation_checkpoint")
    assert ev["failed"] == ["d2"] and ev["remaining"] == [] and ev["resumable"] == []


# A resumed run that asks for both helpers again replays d1 and runs the failed d2 from
# the start.
def test_asked_for_again_by_a_resumed_run_a_failed_helper_starts_over(tmp_path):
    origin, _ = _origin(tmp_path)
    ran: list[str] = []

    # Stand-in helper runner: records the task and answers.
    async def runner(tree, node, parent):
        ran.append(node.task)
        return {"report": "now it answered"}

    # Offers the lead on the resumed tree, asks both helpers again, and collects their
    # results.
    # Returns: (the two requests' answers, the results).
    async def main():
        tree = _tree(tmp_path, runner, run_id="run-resumed", replay_from=origin, max_children=2)
        h = tree.offer(_parent("rnd_compare", role="rnd_compare", round=None))
        asked = [await asyncio.to_thread(tree.request, h, t) for t in ("works", "breaks")]
        return asked, await asyncio.to_thread(tree.results, h)

    asked, res = asyncio.run(main())
    by = {r["id"]: r for r in res}
    assert [a["id"] for a in asked] == ["d1", "d2"]
    assert by["d1"]["status"] == "replayed" and ran == ["breaks"], (ran, res)
    assert by["d2"]["status"] == "done", "run again from the start, not taken up part-way"


# The checkpoint panel shows the tree's checkpoint as it was written: nothing is moved or
# converted, whatever its lists hold.
def test_the_checkpoint_panel_shows_the_checkpoint_as_written(tmp_path):
    import json

    from harness.delegation import durable
    from harness.ui import reader

    cp = {"reason": "ended", "finished": [], "failed": [],
          "remaining": [{"id": "d2", "status": "failed", "why": "RuntimeError: no answer"}],
          "resumable": ["d2"]}
    (tmp_path / durable.DIR).mkdir()
    (tmp_path / durable.DIR / "tree.json").write_text(json.dumps(
        {"format": "haskap-delegation-tree/1", "run_id": tmp_path.name, "nodes": [], "checkpoint": cp}))
    assert reader.delegation_checkpoint(tmp_path) == cp


# A helper the run's time limit stopped at work, or one that kept partial work, is not a
# failed task: the checkpoint keeps it as work a resume can take up.
def test_a_helper_stopped_by_the_time_limit_or_with_partial_work_is_not_a_failed_task():
    from harness.delegation import task_failed

    assert task_failed("RuntimeError: no answer")
    assert not task_failed("stopped: the run's time limit was reached while it worked")
    assert not task_failed("not started: the run stopped")
    assert not task_failed("RuntimeError: x", partial=True)
