# tests/execution/test_newer_base_ticket_link.py
# Purpose: Checks that starting a paused run again from the newer commit refuses, with an
#   answer, a task file that a link sends outside the tickets folder, and starts nothing.
# Used by: pytest (scripts/run_tests.py collects it).
# A real sandboxed run on the scripted models (tests/support/workcopy_world.py) pauses at its
# spending threshold; the original repository then moves on; the task file in the tickets
# folder is replaced by a link to a copy outside it.

from __future__ import annotations

import subprocess

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, WHY
from tests.storage.test_moved_working_copy_run import post, ui  # noqa: F401 - fixture
from tests.storage.test_origin_moved_during_pause import advance_origin, jsonl

pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# The start is answered ok False naming the link, nothing is spawned, and a retry with the
# same request_id is refused again rather than reported as started.
def test_a_task_file_linked_outside_the_tickets_folder_is_refused(ui, tmp_path):  # noqa: F811
    w = ui["w"]
    first = w.harness("run", "--ticket", str(w.ticket))
    out = first.stdout + first.stderr
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    paused = w.runs / ids[0]
    assert [e["status"] for e in jsonl(paused / "audit.jsonl")
            if e["event"] == "ticket_outcome"] == ["paused_budget"], out[-3000:]
    b = advance_origin(w, tmp_path)
    from harness.runtime import provider_keys

    provider_keys.save("anthropic", "sk-ant-test-not-a-key-0000")
    provider_keys.save("openai", "sk-test-not-a-key-00000000")
    api = f"/api/run/{paused.name}/newer-base"
    plan = post(ui, api, {"action": "preview"})["plan"]
    outside = tmp_path / "elsewhere.md"
    outside.write_bytes(w.ticket.read_bytes())
    w.ticket.unlink()
    w.ticket.symlink_to(outside)
    spawned: list = []

    # Stand-in for the server's spawn: records the command line and runs `true`.
    def capture(argv, **kw):
        spawned.append(list(argv))
        return subprocess.Popen(["true"])

    ui["state"].spawn = capture
    body = {"action": "start", "request_id": "linked", "new_base": b,
            "workflow_sha256": plan["workflow_sha256"], "approve_usd": plan["allowance_usd"],
            "requirement_changes": [],
            "ticket_sha256": (plan.get("requirements") or {}).get("ticket_sha256", "")}
    for _ in range(2):
        r = post(ui, api, body)
        assert r["ok"] is False and "tickets folder" in r["error"], r
    assert spawned == []
