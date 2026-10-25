# tests/delegation/test_replayed_research_lineage.py
# Purpose: Checks that a Delegated research lead's helper replayed in the middle of a
#   resume lineage still meets the workflow's delegation requirement for the next resume
#   and its preview.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The first run makes the research call, corrects it in its own thread, and its
# helper's finding meets the requirement. Its resume takes the call up and
# replays the helper (recorded met). A resume of that run counts the replayed
# helper as met: the preview says the research call is taken up as it is, and
# the resume makes no research request and no correction turn. A middle run that
# stopped before research is resumed by taking up the first run's call and
# helper from the lineage. Stand-in ChatGPT account and scripted answers on the
# pinned Codex.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.delegation.test_delegated_research_on_plans import (
    CORRECTION,
    _codex_answer,
    _compare,
    _events,
    lead_research_on,
)
from tests.delegation.test_delegation_routes import (  # noqa: F401 - fixtures used by name
    _needs_codex,
    _needs_confined_shell,
    chatgpt,
)


# Returns: The preview's rows for the run's research call before the follow-up rule: its
#   finished call, taken up.
def _research_rows(run_dir):
    return [{"conversation_id": json.loads(p.read_text())["key"], "role": "rnd_compare",
             "action": "take_up", "detail": "finished"}
            for p in sorted((run_dir / "conversations").rglob("plan.json"))
            if json.loads(p.read_text()).get("role") == "rnd_compare"]


# Returns: resume_identity.followups for resuming run_dir under the prepare-delegated
#   requirement.
def _preview(run_dir):
    from harness.record import resume_identity
    from harness.workflow import blueprints

    definition = {"stack": {"plan": {
        "delegation_required": blueprints.required_delegation(["prepare-delegated"])}}}
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    return resume_identity.followups(run_dir, audit, _research_rows(run_dir), definition,
                                     state_dir=run_dir.parent / "no-state")


# Origin, middle and last runs: the middle replays the helper without asking, and both
# the preview and the last resume take the research call up with no request or
# correction, the requirement met by run 1's helper.
@pytest.mark.toolchain
@_needs_codex()
def test_a_helper_replayed_in_the_middle_run_still_meets_the_requirement(
        chatgpt, tmp_path, config):  # noqa: F811 - the routes module's fixture
    from harness.config import ModelSpec

    _needs_confined_shell()
    chatgpt.script = _codex_answer
    billing = lead_research_on("chatgpt", "openai/gpt-5.6-terra")
    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")

    # 1. The research call, corrected in its thread; its helper finds.
    _, origin, _ = _compare(tmp_path, config, spec, billing, run_id="run-origin")
    [cond] = _events(origin, "blueprint_condition")
    assert cond["met"] and cond["corrected"], cond
    assert [e["outcome"] for e in _events(origin, "delegation_finished")] == ["done"]
    [pre] = _preview(origin)
    assert pre["action"] == "take_up", pre

    # 2. Its resume: the call taken up, the helper replayed, nothing asked.
    asked = len(chatgpt.requests)
    _, mid, _ = _compare(tmp_path, config, spec, billing, run_id="run-mid",
                         resumed_from="run-origin")
    assert len(chatgpt.requests) == asked, "the middle run asked again"
    [cond] = _events(mid, "blueprint_condition")
    assert cond["met"] and not cond["corrected"], cond
    assert [h["status"] for h in cond["helpers"]] == ["replayed"], cond
    assert [e["outcome"] for e in _events(mid, "delegation_finished")] == ["replayed"]

    # 3. The preview of resuming the middle run: taken up as it is.
    [pre] = _preview(mid)
    assert pre["action"] == "take_up", pre

    # 4. The resume of the middle run decides the same: no research request,
    #    no correction turn, the requirement met by the helper of run 1.
    approaches, last, _ = _compare(tmp_path, config, spec, billing, run_id="run-last",
                                   resumed_from="run-mid")
    assert approaches and all(a.risks == "verified by a helper" for a in approaches)
    assert len(chatgpt.requests) == asked, [CORRECTION in json.dumps(r["body"])
                                            for r in chatgpt.requests[asked:]]
    [cond] = _events(last, "blueprint_condition")
    assert cond["met"] and not cond["corrected"], cond
    assert [h["node"] for h in cond["helpers"]] == ["d1"], cond
    assert not any(c.get("followed") for c in _events(last, "plan_call"))
    # The same research call, taken up (its record carries run 1's own turns).
    assert [r["conversation_id"] for r in _research_rows(last)] == \
        [r["conversation_id"] for r in _research_rows(origin)]


# Returns: How many of the stand-in account's requests were for the research helper.
def _helper_requests(requests) -> int:
    return sum(1 for r in requests if r["path"].endswith("/responses") and "report" in (
        (((r["body"].get("text") or {}).get("format") or {}).get("schema") or {})
        .get("properties") or {}))


# A middle run that stopped before research (its tree carrying the origin's helper, kept
# whole, or only named dormant because writing its whole record failed) is resumed by taking up the origin's research call and
# helper from the lineage, with no request, and the take-up names the origin run.
@pytest.mark.toolchain
@_needs_codex()
@pytest.mark.parametrize("middle", ["kept-whole", "whole-record-not-written"])
def test_a_run_that_never_reached_research_is_resumed_without_asking_research_again(
        chatgpt, tmp_path, config, middle, monkeypatch):  # noqa: F811 - the routes module's fixture
    import asyncio
    import shutil

    from harness import delegation as dlg
    from harness.agents import sdk_stages
    from harness.config import ModelSpec
    from harness.record import resume_identity
    from harness.record.audit import AuditLog
    from harness.record.observability import TraceLog, Tracer
    from harness.workflow import blueprint_run, blueprints

    _needs_confined_shell()
    chatgpt.script = _codex_answer
    billing = lead_research_on("chatgpt", "openai/gpt-5.6-terra")
    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")
    # The stage as a run makes it, with its trace (what the preview reads).
    real, seen = sdk_stages.compare, {}

    # Runs compare with a tracer on its run, recording the configuration it was given.
    # Returns: The result of the real compare.
    async def traced(**kw):
        seen["config"] = kw["config"]
        kw["tracer"] = Tracer(TraceLog(Path(kw["config"].runs_root), kw["run_id"]))
        return await real(**kw)

    monkeypatch.setattr(sdk_stages, "compare", traced)
    _, origin, _ = _compare(tmp_path, config, spec, billing, run_id="run-origin")
    assert _helper_requests(chatgpt.requests) == 1
    [research] = _research_rows(origin)

    # The middle run: its tree takes the origin's over, then it stops.
    runs = origin.parent
    tree = dlg.DelegationTree(dlg.Limits(enabled=True, max_depth=1, max_children=2),
                              run_dir=runs / "run-mid", audit=AuditLog(runs, "run-mid"),
                              agents=None, replay_from=origin)
    asyncio.run(tree.close(reason="stopped"))
    mid = runs / "run-mid"
    with (mid / "audit.jsonl").open("a") as fh:
        fh.write(json.dumps({"event": "run_start", "run_id": "run-mid",
                             "resumed_from": "run-origin"}) + "\n")
    assert not (mid / "conversations").exists(), "the middle run reached no call"
    if middle == "kept-whole":
        # Only the middle run's own records can say what the helper found.
        shutil.rmtree(origin / "delegations")
    else:
        # Writing the carried helper's whole record failed (DelegationTree._keep_carried
        # ignores an OSError): its tree names the helper "dormant", without its result.
        (mid / "delegations" / "d1.json").unlink(missing_ok=True)
        tree._persist()
        recs = json.loads((mid / "delegations" / "tree.json").read_text())["nodes"]
        assert [(r["id"], r["status"], "result" in r) for r in recs] == [("d1", "dormant", False)]

    # The preview of resuming the middle run.
    definition = {"stack": {"plan": {
        "delegation_required": blueprints.required_delegation(["prepare-delegated"])}}}
    found = resume_identity.lineage_calls(mid, seen["config"])
    assert [(c["role"], c["conversation_id"], c["from_run"]) for c in found] == [
        ("rnd_compare", research["conversation_id"], "run-origin")], found
    rows = resume_identity.followups(mid, [], resume_identity.lineage_rows(found, "run-mid"),
                                     definition, state_dir=tmp_path / "no-state")
    assert [(r["action"], r["from_run"]) for r in rows] == [("take_up", "run-origin")], rows
    req = definition["stack"]["plan"]["delegation_required"]["rnd_compare"]
    helped, short = blueprint_run.shortfall(req, blueprint_run.recorded_tree(mid), "rnd_compare",
                                            stage="compare")
    assert not short and [f["node"] for f in helped] == ["d1"], helped

    # The resume of the middle run decides the same.
    asked = len(chatgpt.requests)
    approaches, last, _ = _compare(tmp_path, config, spec, billing, run_id="run-last",
                                   resumed_from="run-mid")
    assert len(chatgpt.requests) == asked, "a request was made: research or its helper asked again"
    assert approaches and all(a.risks == "verified by a helper" for a in approaches)
    [cond] = _events(last, "blueprint_condition")
    assert cond["met"] and not cond["corrected"], cond
    assert [(h["node"], h["status"]) for h in cond["helpers"]] == [("d1", "replayed")], cond
    assert [f["node"] for f in helped] == [h["node"] for h in cond["helpers"]]
    # Copied into the resumed run's own store, and said with the run it came from.
    assert [r["conversation_id"] for r in _research_rows(last)] == [research["conversation_id"]]
    took = [e for e in _events(last, "resume_take_up") if e.get("kind") == "answer"]
    assert [(e["origin_run_id"], e["conversation_id"]) for e in took] == [
        ("run-origin", research["conversation_id"])], took
