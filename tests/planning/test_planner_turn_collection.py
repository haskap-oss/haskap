# tests/planning/test_planner_turn_collection.py
# Purpose: Checks that a Task Planner turn records how its answer was collected.
# Used by: pytest (scripts/run_tests.py collects it).
# The planner's calls keep no resumable record of their own (no resume_dir), so the audit's
# plan_call event is the turn's record: its runtime field holds the last turn's collection and
# each turn's in turn_collections (source, lengths, whether the stream and the runtime's own
# record agree), as a role's call does. Runs on Kimi sign-in through the stand-in Kimi CLI with
# the pinned toolchains.

from __future__ import annotations

import asyncio
import json

from harness.agents import spec as spec_mod
from tests.planning.test_task_planner_plans import (  # noqa: F401
    CONFIG,
    _session,
    kimi_cli,
)
from tests.support.claude_fixture import toolchains_root


# A planner turn on Kimi sign-in writes one plan_call whose runtime lists every turn's
# collection (read from the runtime's record, stream agreeing) and holds no answer text.
def test_a_planner_turn_on_kimi_records_how_its_answer_was_collected(
        kimi_cli, tmp_path, config, monkeypatch):  # noqa: F811
    from tests.support.planner_world import kimi_script

    seen: list[dict] = []
    kimi_cli.world.script = kimi_script(seen)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    kimi_cli.sign_in()
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    config = config.model_copy(update={"runs_root": tmp_path / "runs"})
    s, tickets = _session(tmp_path, [{"route": "kimi-code", "model": "kimi-code/kimi-for-coding"}])

    # Advances the planning session by one turn with the metered run's tracer and ledger.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=config, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    asyncio.run(spec_mod.metered_run(session=s, run_id="run-kimi-planner", config=config,
                                     config_path=CONFIG, tickets_root=tickets, drive=drive))
    events = [json.loads(x) for x in
              (tmp_path / "runs/run-kimi-planner/audit.jsonl").read_text().splitlines()]
    [call] = [e for e in events if e["event"] == "plan_call"]
    assert call["agent_id"] == "spec" and call["outcome"] == "ok"
    rt = call["runtime"]
    assert rt["turn_collections"] and rt["collection"] == rt["turn_collections"][-1]
    for t in rt["turn_collections"]:
        assert t["source"] == "record" and t["stream_matches_record"] is True
        assert t["recorded_chars"] > 0 and t["foreign_updates"] >= 0
    # Counts and names only: no answer text on the record.
    assert all(not isinstance(v, str) or len(v) < 40 for v in rt["collection"].values())
