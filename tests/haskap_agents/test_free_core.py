# tests/haskap_agents/test_free_core.py
# Purpose: Checks that nothing in Haskap's core requires a non-free entry (Debian's rule that
#   main never requires non-free, except as a non-default alternative; harness.entries.areas):
#   Haskap's own agent works with Codex alone (the ChatGPT plan's own client, Apache-2.0), so
#   Claude Code is only an alternative; setup never requires Claude Code; and a plan that uses
#   an entry whose licence limits its use is recorded only after the person said, in the
#   questions panel, that the work is within it (with the free alternative offered, a typed
#   Other always possible and no question skipped). Claude Code itself is never asked about.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.entries import areas, registry
from harness.haskap_agents import catalog_view, conversation, hosting, planner
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, _error, opener

# ----------------------------------------------------------------- Codex alone


def _only_chatgpt(monkeypatch):
    from harness.providers import accounts, availability

    routes = {"chatgpt": SimpleNamespace(ok=True)}
    monkeypatch.setattr(accounts, "routes", lambda *a, **k: routes)
    monkeypatch.setattr(availability, "connection_status",
                        lambda r: {"available": r.ok})
    monkeypatch.setattr(availability, "route_models",
                        lambda r: {"chatgpt": ["openai/gpt-6-luna"]}.get(r, []))


def test_haskap_s_agent_works_with_codex_alone(tmp_path, monkeypatch):
    _only_chatgpt(monkeypatch)
    assert hosting.connected_refs() == [CHATGPT]
    op, made = opener([[("call", "list_entries", {}), ("call", "propose_task", TASK),
                        ("text", "Here is a plan.")]])
    view = planner.start("Fix my login bug", CHATGPT, root=tmp_path, opener=op)
    assert made[0].kw["provider"] == "openai" and made[0].kw["model"] == "gpt-6-luna"
    assert view["host"]["entry"]["entry"] == "codex"
    assert view["host"]["entry"]["area"] == "main"
    assert not made[0].results[1]["isError"] and view["task"]["version"] == 1


def test_every_plan_runtime_of_haskap_s_agent_has_a_free_alternative():
    codex = registry.get("codex").manifest
    assert areas.area(codex) == areas.MAIN
    hosts = {registry.get(e).manifest.id: areas.area(registry.get(e).manifest)
             for e in hosting.HOST_ENTRY.values()}
    assert hosts == {"claude-code": "non-free", "codex": "main"}


def test_setup_never_requires_claude_code(monkeypatch):
    from harness import install

    got = {c.id: c for c in install.components()}
    assert "claude-code" in got and not got["claude-code"].required


# ----------------------------------------------------------------- licence questions

NC = "nc-skills"


@pytest.fixture
def nc_entry(monkeypatch):
    # A listed skill pack under CC BY-NC 4.0, kept in nonfree_upstream/ (its manifest is the
    # premortem pack's with that licence), beside the checkout's own entries.
    real = dict(registry.entries())
    base = real["premortem"]
    data = base.manifest.model_dump(by_alias=True, mode="json")
    data.update(id=NC, name="NC skills", shelf=base.manifest.shelf, group=base.manifest.group)
    data["upstream"]["licence"] = "CC-BY-NC-4.0"
    data["source"] = {"path": f"nonfree_upstream/{NC}"}
    from harness.entries import manifest

    m = manifest.EntryManifest.model_validate(data)
    fake = registry.Entry(manifest=m, adapter_dir=base.adapter_dir, source_dir=None)
    listed = {**real, NC: fake}
    monkeypatch.setattr(registry, "entries", lambda base=None: dict(listed))
    monkeypatch.setattr(registry, "get", lambda i, base=None: listed.get(i))
    return m


PLAN = {**TASK, "plan": [{"entry": NC, "does": "check the plan"}], "alternatives": []}


def _ask(alternative=""):
    q = {"question": "x", "sets": "licence", "entry": NC}
    if alternative:
        q["alternative"] = alternative
    return {"questions": [q, {"question": "Which language?", "sets": "other",
                              "options": [{"label": "Python"}, {"label": "Go"}]}]}


def test_a_plan_using_a_non_commercial_entry_needs_the_person_s_answer(tmp_path, nc_entry):
    op, made = opener([[("call", "list_entries", {}), ("call", "propose_task", PLAN),
                        ("call", "ask_questions", _ask()), ("text", "One question first.")],
                       [("call", "propose_task", PLAN), ("text", "Here is the plan.")]])
    view = planner.start("Review my thesis plan", CLAUDE, root=tmp_path, opener=op)
    rows = {r["id"]: r for r in json.loads(made[0].results[0]["content"][0]["text"])}
    assert rows[NC]["licence_line"] == "CC BY-NC 4.0 · non-free"
    assert rows[NC]["allows"] == "Free for non-commercial use only."
    bad, why = _error(made[0].results[1])
    assert bad and f"{NC} is free for non-commercial use only: ask the person first" in why
    assert '"sets": "licence"' in why
    # Haskap words the question itself: it names the entry and what its licence allows, and
    # offers the free alternative the catalog has (an entry on the same shelf and group).
    [s] = view["surveys"]
    q = s["questions"][0]
    assert q["question"] == f"{NC} is free for non-commercial use only. Is this work non-commercial?"
    assert [o["value"] for o in q["options"]][:2] == ["non-commercial", "commercial"]
    alt = q["options"][2]
    assert alt["value"].startswith("use:") and alt["label"].startswith("Use ")
    assert areas.area(registry.get(alt["value"][4:]).manifest) == areas.MAIN
    # No question can be skipped, and Other is always possible (the panel's typed answer).
    with pytest.raises(conversation.AgentError, match="has no answer"):
        planner.answer_survey(view["id"], [{"choice": 0}, {}], root=tmp_path, opener=op)
    view = planner.answer_survey(view["id"], [{"choice": 0}, {"other": "Rust"}],
                                 root=tmp_path, opener=op)
    assert not made[0].results[2]["isError"]
    assert not made[0].results[3]["isError"] and view["task"]["version"] == 1
    assert view["plan"][0]["credit"]["licence_line"] == "CC BY-NC 4.0 · non-free"
    assert planner.licence_blockers(view) == []


@pytest.mark.parametrize("answer", [{"choice": 1}, {"choice": 2}, {"other": "a client's job"}])
def test_commercial_work_never_uses_the_entry(tmp_path, nc_entry, answer):
    op, made = opener([[("call", "ask_questions", _ask("premortem")), ("text", "Asking.")],
                       [("call", "propose_task", PLAN), ("text", "Here is the plan.")]])
    view = planner.start("Review my plan", CLAUDE, root=tmp_path, opener=op)
    q = view["surveys"][0]["questions"][0]
    assert q["options"][2]["value"] == "use:premortem"
    assert q["options"][2]["detail"].endswith("is free for any use (MIT).")
    view = planner.answer_survey(view["id"], [answer, {"choice": 0}], root=tmp_path, opener=op)
    bad, why = _error(made[0].results[1])
    assert bad and f"so the plan may not use {NC}" in why and "Use " in why
    assert view.get("task") is None
    # Even a plan recorded before that answer cannot start.
    v = {**view, "plan": [{"n": 1, "entry": NC}]}
    [blocker] = planner.licence_blockers(v)
    assert "free for non-commercial use only" in blocker and "without it" in blocker


def test_a_licence_question_is_only_for_an_entry_whose_licence_limits_its_use(tmp_path, nc_entry):
    bad_q = {"questions": [{"question": "x", "sets": "licence", "entry": "claude-code"}]}
    bad_alt = {"questions": [{"question": "x", "sets": "licence", "entry": NC,
                              "alternative": "claude-code"}]}
    op, made = opener([[("call", "ask_questions", bad_q), ("call", "ask_questions", bad_alt),
                        ("text", "ok")]])
    planner.start("x", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    assert bad and "does not limit its use" in why
    bad, why = _error(made[0].results[1])
    assert bad and "not a listed entry whose licence is free" in why


def test_claude_code_is_never_asked_about(tmp_path):
    # A plan that uses Claude Code (non-free, on the person's own plan or key) is recorded
    # with no licence question.
    plan = {**TASK, "plan": [{"entry": "claude-code", "does": "make the change"}],
            "alternatives": []}
    op, made = opener([[("call", "propose_task", plan), ("text", "Here is the plan.")]])
    view = planner.start("x", CLAUDE, root=tmp_path, opener=op)
    assert not made[0].results[0]["isError"] and view["task"]["version"] == 1
    assert planner.licence_blockers(view) == []
    assert catalog_view.credit(registry.get("claude-code"))["area"] == "non-free"
