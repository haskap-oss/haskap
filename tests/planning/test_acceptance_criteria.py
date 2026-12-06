# tests/planning/test_acceptance_criteria.py
# Purpose: Checks acceptance criteria on Haskap's side: the task check's rule, the
#   planner being sent back until its criteria pass, and the criteria `/api/ticket` shows.
# Used by: pytest (scripts/run_tests.py collects it).
# A task that changes the repository must come with acceptance criteria (AC1, AC2, ...), each
# testable on its own: one statement, long enough to say what is checked, not a question, not a
# repeat, and naming an observable result instead of "works correctly" or "as expected", in
# English or in the person's language (the planner writes them in it). A
# report-only task may have none. The planner tests run Haskap's turn through the
# production path (`spec.metered_run` and `advance`, the SDK, litellm, the egress proxy) to a
# Kimi Code stand-in (tests.support.kimi_standin), on the dormant Kimi Code path lifted for
# tests only. A task checked without criteria is not refused for lacking them, and
# `/api/ticket` shows its definition of done split into criteria (`criteria_source`).

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.agents.schemas import SetupOut
from harness.decide import spec_session, ticket_doc, ticket_gate
from harness.models import Ticket
from harness.runtime import credentials
from harness.runtime import proxy as proxy_mod
from tests.support import kimi_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CRITERIA = ["total([1, 2]) returns 3", "total([]) returns 0",
            "The existing test suite passes"]
TICKET = {"id": "T-1", "problem": "total() adds one to the sum of its arguments.",
          "expected_files": ["app.py"],
          "definition_of_done": "total([1, 2]) returns 3 and total([]) returns 0; the suite passes.",
          "new_files": [], "new_symbols": [], "external_names": []}
SETUP = {"stack": ["research", "implementation", "review", "final-checks"], "builders": 1,
         "verification": ["a regression test for total([1, 2])"],
         "explanation": "A one-line fix with a regression test."}


# Builds the module's T-1 ticket (expected_files as a tuple) with the given fields overridden.
def _ticket(**kw) -> Ticket:
    return Ticket(**{**{k: v for k, v in TICKET.items() if k != "expected_files"},
                     "expected_files": ("app.py",), **kw})


# Returns: (check, detail) for each problem `ticket_gate.criteria_problems` finds in the ticket.
def _checks(ticket: Ticket, change: bool = True) -> list[tuple[str, str]]:
    return [(p.check, p.detail) for p in ticket_gate.criteria_problems(ticket, change=change)]


# ------------------------------------------------------------------ the rule

# A change without criteria (or with only blank entries) is refused as missing; a report-only
# task without criteria, and a change with CRITERIA, have no problems.
def test_a_change_needs_criteria_and_a_report_may_have_none():
    [(check, detail)] = _checks(_ticket())
    assert check == "acceptance_criteria" and "missing" in detail
    assert _checks(_ticket(acceptance_criteria=("  ", ""))) == _checks(_ticket()), \
        "blank entries are not criteria"
    assert _checks(_ticket(), change=False) == []
    assert _checks(_ticket(acceptance_criteria=tuple(CRITERIA))) == []


# Each untestable second criterion is refused as `criterion_untestable`, its detail naming AC2
# and the reason (too short, a question, several criteria, no observable result, a repeat).
@pytest.mark.parametrize("bad, why", [
    ("Fast", "too short"),
    ("Does total() handle an empty list?", "question"),
    ("1. total([1, 2]) returns 3 2. total([]) returns 0", "several criteria"),
    ("The function works correctly for every input", "names no observable result"),
    ("total() behaves as expected", "names no observable result"),
    ("Edge cases such as negatives, floats, etc. are handled", "names no observable result"),
    ("The code is user-friendly", "names no observable result"),
    ("total([1, 2])  RETURNS 3", "repeats AC1"),
])
def test_each_criterion_must_be_testable_and_the_problem_names_it(bad, why):
    [(check, detail)] = _checks(_ticket(acceptance_criteria=(CRITERIA[0], bad, CRITERIA[2])))
    assert check == "criterion_untestable"
    assert detail.startswith("AC2 ") and why in detail, detail


# Concrete criteria with numbers, code, an error type or a command's exit code pass.
def test_concrete_criteria_with_numbers_and_code_pass():
    good = ("`total_pages([1, 2, 3], 2)` returns 2", "per_page below 1 raises ValueError",
            "An empty list has 0 pages.", "Pressing Add one once shows 1",
            "python -m pytest exits 0, including the new tests")
    assert _checks(_ticket(acceptance_criteria=good)) == []


# Criteria in the person's language (the planner writes them in it) are checked the same way:
# a short Chinese criterion is not "too short" for having no spaces, a full-width question mark
# ends a question, and vague wording is known in other languages; English is read as before.
@pytest.mark.parametrize("second, why", [
    ("空列表返回零页", ""),
    ("空のリストは0ページを返す", ""),
    ("Eine leere Liste ergibt 0 Seiten", ""),
    ("修复", "too short"),
    ("空列表会返回零页吗？", "question"),
    ("Die Funktion funktioniert korrekt für jede Eingabe", "names no observable result"),
    ("该函数按预期处理所有输入", "names no observable result"),
    ("入力はすべて期待通りに処理される", "names no observable result"),
    ("La fonction fonctionne correctement", "names no observable result"),
    ("Call foo_bar", "too short"),
])
def test_criteria_in_other_languages_are_checked_alike(second, why):
    got = _checks(_ticket(acceptance_criteria=(CRITERIA[0], second, CRITERIA[2])))
    if not why:
        assert got == []
    else:
        [(check, detail)] = got
        assert check == "criterion_untestable" and detail.startswith("AC2 ") and why in detail


# `spec.validate` applies the criteria rule only for a change and only with criteria checking on;
# `spec.is_change` treats no setup, a default setup or a building stack as a change, and a
# report-only stack as not.
def test_the_rule_runs_in_the_task_check_and_only_for_a_change(config, tmp_path):
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    cfg = config.model_copy(update={"repo_path": tmp_path})
    out = spec_mod.validate(_ticket(), cfg)
    assert [p.split(":")[0] for p in out.ticket_problems] == ["acceptance_criteria"]
    assert spec_mod.validate(_ticket(), cfg, change=False).ticket_problems == ()
    # A task saved before criteria were recorded: its definition of done is
    # its criteria, so the check does not ask for a list it could not have.
    assert spec_mod.validate(_ticket(), cfg, criteria=False).ticket_problems == ()
    assert spec_mod.validate(_ticket(acceptance_criteria=tuple(CRITERIA)), cfg).ticket_problems == ()
    # Which proposals are changes: anything whose stack does not compile to a report (or to a loop
    # that offers no candidate).
    assert spec_mod.is_change(None) and spec_mod.is_change(SetupOut())
    assert spec_mod.is_change(SetupOut(stack=list(SETUP["stack"])))
    assert not spec_mod.is_change(SetupOut(stack=["evidence-research"]))
    assert not spec_mod.is_change(SetupOut(stack=["browser-validation", "browser-screenshots"]))


# ------------------------------------------------------------------ the planner

# Provides a running Kimi Code stand-in as the planner's upstream: kimi-code is the connected,
# ready route, the proxy points at the stand-in and holds its key. Shuts the stand-in down after.
@pytest.fixture
def kimi(monkeypatch):
    from tests.support.planner_world import connected

    connected(monkeypatch, "kimi-code")
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_CODE_API_KEY", kimi_standin.CODE_KEY)
    yield srv
    srv.shutdown()


# Returns: A scripted stand-in reply that calls the planner's `finish` tool, ready, with the given
# ticket and setup.
def _finish(ticket: dict, setup: dict = SETUP) -> dict:
    return {"tool_call": ("finish", {"message": "ready", "ready": True, "reply": "A one-line fix.",
                                     "ticket": ticket, "setup": setup})}


# Runs n turns of Haskap on Kimi Code for a fresh "total() is off by one" conversation, each
# through `spec.metered_run` and `advance`, with the stand-in answering from `replies` in order.
# Returns: (the session as saved after the last turn, the tickets folder).
# Side effects: writes app.py in tmp_path and the session, ticket and run records under it.
def _turns(kimi, tmp_path, config, replies: list[dict], n: int):
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    config = config.model_copy(update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    kimi.replies = list(replies)
    tickets = tmp_path / "tickets"
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="total() is off by one",
                             planner={"model": "kimi-code/kimi-for-coding",
                                      "route": "kimi-code", "allowance_usd": 0.5})
    spec_session.append(s, "human", "total() is off by one")
    spec_session.save(s, tickets)
    for i in range(n):
        current = spec_session.load(tickets, s.session_id)

        # Advances the session by one planner turn under the metered run.
        async def drive(tracer, ledger, current=current):
            return await spec_mod.advance(session=current, config=config,
                                          config_path=ROOT / "config/pipeline.yaml",
                                          tickets_root=tickets, tracer=tracer, ledger=ledger)

        asyncio.run(spec_mod.metered_run(
            session=current, run_id=f"run-planner-{i}", config=config,
            config_path=ROOT / "config/pipeline.yaml", tickets_root=tickets, drive=drive))
    return spec_session.load(tickets, s.session_id), tickets


# A proposal without criteria, then one with a vague AC2, are each sent back with the reason as
# the model's next request; the third is written with AC1..AC3 in order.
def test_the_planner_is_sent_back_until_its_criteria_are_listed_and_testable(kimi, tmp_path,
                                                                            config):
    vague = [CRITERIA[0], "Everything works correctly", CRITERIA[2]]
    done, _ = _turns(kimi, tmp_path, config, [
        _finish(TICKET),
        _finish({**TICKET, "acceptance_criteria": vague}),
        _finish({**TICKET, "acceptance_criteria": CRITERIA})], n=3)
    assert done.status == "ready", done.problems
    feedback = [t.text for t in done.turns if t.who == "system"
                and t.text.startswith(spec_session.VALIDATION_FEEDBACK)]
    assert len(feedback) == 2, [t.text[:80] for t in done.turns]
    assert "acceptance_criteria: missing" in feedback[0]
    assert "criterion_untestable: AC2 " in feedback[1] and "works correctly" in feedback[1]
    # Each send-back reached the model as its next request.
    posts = [s for s in kimi.seen if s["method"] == "POST"]
    assert len(posts) == 3
    assert "acceptance_criteria: missing" in json.dumps(posts[1]["body"]["messages"])
    assert "criterion_untestable" in json.dumps(posts[2]["body"]["messages"])
    # The model was asked for them by its schema too.
    assert "acceptance_criteria" in json.dumps(posts[0]["body"].get("tools"))
    # The ticket file carries them in order, as AC1..AC3.
    text = Path(done.ticket_path).read_text()
    assert "## Acceptance criteria" in text
    parsed, _ = ticket_doc.parse(text)
    assert list(parsed.acceptance_criteria) == CRITERIA


# A report-only proposal without criteria is accepted on the first turn, with no send-back.
def test_a_report_only_proposal_needs_no_criteria(kimi, tmp_path, config):
    report = {"stack": ["evidence-research"], "explanation": "A written answer."}
    done, _ = _turns(kimi, tmp_path, config, [_finish(TICKET, report)], n=1)
    assert done.status == "ready", done.problems
    assert not any(t.who == "system" and t.text.startswith(spec_session.VALIDATION_FEEDBACK)
                   for t in done.turns)


# ------------------------------------------------------------------ /api/ticket

# `server._criteria_fields` gives listed criteria with their AC ids (source "listed"), and splits
# a ticket's numbered definition of done into criteria (source "definition_of_done").
def test_api_ticket_carries_the_criteria_with_their_ids_and_their_source(tmp_path):
    from harness.ui import server

    listed = _ticket(acceptance_criteria=tuple(CRITERIA))
    fields = server._criteria_fields(ticket_doc.parse(
        ticket_doc.write(listed, tmp_path).read_text())[0])
    assert fields == {"acceptance_criteria": [{"id": f"AC{i}", "text": c}
                                              for i, c in enumerate(CRITERIA, 1)],
                      "criteria_source": "listed"}
    older = _ticket(definition_of_done="1. total([1, 2]) returns 3. 2. The suite passes.")
    fields = server._criteria_fields(ticket_doc.parse(
        ticket_doc.write(older, tmp_path / "older").read_text())[0])
    assert fields["criteria_source"] == "definition_of_done"
    assert [c["text"] for c in fields["acceptance_criteria"]] == ["total([1, 2]) returns 3.",
                                                                  "The suite passes."]
