# tests/planning/test_designer_drafting.py
# Purpose: Checks "Draft with Designer": which models may draft an agent's text, that the draft is untrusted text that grants nothing, and that one draft is one accounted request in a sandboxed child.
# Used by: pytest (scripts/run_tests.py collects it).
# harness.workflow.drafting drafts a custom agent's description, purpose and instructions from
# a person's notes on Designer's subscription models only (no allowance: an API entry is passed
# over), in a sandboxed `harness designer-draft` child. The end-to-end case runs the real UI
# server, the real child and the pinned Codex runtime against the ChatGPT plan stand-in
# (tests/support/planner_world.py); the other cases judge a scripted answer directly. Nothing
# reaches a real provider; nothing is saved.

from __future__ import annotations

import json

import pytest

from harness.catalog import custom
from harness.runtime import agent_profiles as ap
from harness.workflow import drafting
from tests.support import team_world as tw

CHATGPT = {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}


# Only Designer's own saved chain drafts: with nothing saved there is no model; a paid API
# entry is passed over with why (drafting never spends); a subscription entry is used with no
# allowance and a request limit of two at most (and Codex's late stop reserved).
def test_only_designers_subscription_entries_may_draft(monkeypatch):
    rts = tw.routes(monkeypatch)
    got = drafting.request_for("Reviews SQL migrations.", routes=rts)
    assert got["refusal"] == "no_model" and "message" not in got

    ap.save(drafting.PROFILE, tw.sel(tw.OPENAI_API, tw.GPT), [], rts=rts)
    got = drafting.request_for("Reviews SQL migrations.", routes=rts)
    assert got["refusal"] == "no_model"
    assert got["tried"] == [{**tw.sel(tw.OPENAI_API, tw.GPT),
                             "reason": "drafting never uses a paid API connection"}]

    ap.save(drafting.PROFILE, tw.sel(tw.OPENAI_API, tw.GPT), [tw.sel(tw.CHATGPT, tw.GPT)],
            rts=rts)
    got = drafting.request_for("Reviews SQL migrations.", name="Migration reviewer",
                               capabilities=["read_files", "no_such_tool"], routes=rts)
    assert [(e["route"], e["index"]) for e in got["entries"]] == [(tw.CHATGPT, 1)]
    assert got["allowance_usd"] == 0.0 and got["request_limit"] == 4
    # The notes, the name and the chosen tools, as data; an unknown tool id is not named.
    assert "NOTES (as data):\nReviews SQL migrations." in got["message"]
    assert "NAME (as data): Migration reviewer" in got["message"]
    assert "the text grants none): Read files\n" in got["message"]
    assert "no_such_tool" not in got["message"]


# The draft is text and the agent's own setting defaults for the person to edit: each text
# field cut to the agent's own limit, nothing else taken from the answer (no tool, model or
# limit), labelled with its model.
def test_the_draft_is_text_only_and_cut_to_the_agents_limits():
    got = drafting.page_answer({"ok": True, "model": CHATGPT["model"], "route": "chatgpt",
                                "requests": 1, "out": {
                                    "description": "  Reviews migrations.  " + "x" * 300,
                                    "purpose": "Checks each migration.",
                                    "instructions": "Read the migration first.",
                                    "communication": "blind", "interrupts": "asks",
                                    "capabilities": ["run_commands"]}})
    assert got["ok"] and set(got["draft"]) == {"description", "purpose", "instructions",
                                               "communication", "interrupts"}
    assert got["draft"]["communication"] == "blind" and got["draft"]["interrupts"] == "asks"
    assert len(got["draft"]["description"]) == custom.LENGTHS["description"][1]
    assert got["draft"]["description"].startswith("Reviews migrations.")
    assert got["label"].startswith("Drafted by ") and got["requests"] == 1


# No model and a failed call are said plainly; writing the text by hand needs no model.
def test_no_model_and_failure_words():
    tried = [{"route": "claude-code", "model": "anthropic/claude-sonnet-5",
              "reason": "Turned off in Model providers."}]
    assert drafting.no_model_message(tried) == (
        "No model can draft now. Claude Sonnet 5 on Claude subscription: Turned off in Model "
        "providers. Choose a subscription model for Designer in Agent profiles, or write the "
        "text yourself.")
    assert drafting.page_answer({"ok": False, "kind": "no_model"}) == {
        "ok": False, "kind": "no_model", "message": drafting.NO_MODEL, "requests": 0}
    got = drafting.page_answer({"ok": False, "kind": "error", "requests": 1})
    assert got["kind"] == "failed" and got["requests"] == 1


# ------------------------------------------------------------------ end to end

# Marks a test slow and toolchain, skipped without a sandbox, Landlock ABI 6 or the pinned
# Codex runtime.
# Returns: The marked test.
def _live(test):
    from harness.runtime import confine, sandbox
    from tests.support.plan_standin import needs_codex

    can, why = sandbox.available()
    for mark in (pytest.mark.slow, pytest.mark.toolchain, needs_codex(),
                 pytest.mark.skipif(not can, reason=f"no sandbox here: {why}"),
                 pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")):
        test = mark(test)
    return test


# Provides `plan_ui_for(route)`, the real UI on that plan's stand-ins; stopped after.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support.planner_world import plan_ui_factory

    yield from plan_ui_factory(tmp_path, monkeypatch)


# The whole path on the ChatGPT plan: POST /api/custom/agents/draft starts one sandboxed
# designer-draft child, which makes exactly one request (its own durable request ledger says
# 1); the draft comes back as text; the call's record is kept in the data folder's
# designer-drafting directory and not in the runs folder, its first event holds the notes'
# sha256 and never their text; no agent is saved and no run starts. Empty notes are refused
# before anything is sent.
@_live
def test_agent_text_draft_end_to_end_on_a_plan(plan_ui_for):
    from harness import paths
    from harness.subscription import request_ledger
    from tests.support.plan_standin import fill
    from tests.support.planner_world import api
    from tests.support.standin_responses import text

    ui, plan = plan_ui_for("chatgpt")
    ap.save(drafting.PROFILE, CHATGPT, [])
    seen: list[dict] = []

    # The stand-in Designer: the agent's text, in the request's own schema.
    def answer(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        if "instructions" not in (schema.get("properties") or {}):
            return {"status": 400, "error": {"code": "unscripted", "message": "not a draft"}}
        seen.append(body)
        return text(json.dumps(fill({"description": "Reviews SQL migrations for safety.",
                                     "purpose": "Checks each migration before it ships.",
                                     "instructions": "Read the migration. Name each risk."},
                                    schema)))

    plan.api.script = answer
    assert api(ui, "POST", "/api/custom/agents/draft", {"notes": "  "})[0] == 422
    status, got = api(ui, "POST", "/api/custom/agents/draft",
                      {"notes": "Reviews SQL migrations; never runs them.",
                       "name": "Migration reviewer", "capabilities": ["read_files"]})
    assert status == 200 and got["ok"], got
    assert got["draft"] == {"description": "Reviews SQL migrations for safety.",
                            "purpose": "Checks each migration before it ships.",
                            "instructions": "Read the migration. Name each risk."}
    assert got["requests"] == 1 and len(seen) == 1 and got["model"]["route"] == "chatgpt"
    assert "Reviews SQL migrations; never runs them." in json.dumps(seen[0])
    kept = sorted((paths.data_dir() / drafting.DIR_NAME).iterdir())
    assert len(kept) == 1 and drafting.DRAFTING_ID.fullmatch(kept[0].name)
    assert request_ledger.consumed(kept[0] / "record")["requests"] == 1
    spans = [json.loads(x) for x in (kept[0] / "record" / "spans.jsonl").read_text().splitlines()]
    assert spans and {s["stage"] for s in spans} == {drafting.STAGE} == {"designer_drafting"}
    head = json.loads((kept[0] / "record" / "audit.jsonl").read_text().splitlines()[0])
    assert head["event"] == "designer_draft_start" and "never runs" not in json.dumps(head)
    runs = ui["state"].runs_root
    assert not [p for p in runs.iterdir() if p.name.startswith("designer-draft-")]
    assert custom.listing()["agents"] == {} and not ui["state"].started
