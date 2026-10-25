# tests/review_gate/test_correction_turn_takeup.py
# Purpose: Checks that a taken-up browser session whose unfound assertions were never
#   offered to their author gets the correction turn as one new call, and the take-up
#   rules behind it: a session taken up with its check consumes its place, and a call
#   is taken up by its place only when its recorded answer has this call's shape.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _ec92_origin,
#   _replayed, _ticket and NEVER_OFFERED are imported by
#   tests/review_gate/test_review_takeup_after_turn.py, test_replay_agreement.py and
#   test_turn_backed.py.
#
# A recorded result whose unfound assertions carry no `offered` mark was never
# offered: it is not final and is given the turn (exactly one call). The rules are
# resume_notes.consume and resume_lineage.answer_fits.

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

from harness.agents import resume_lineage, resume_notes
from harness.agents import roles as roles_mod
from harness.agents.schemas import (
    BrowserAcceptanceOut,
    BrowserCorrectionItemOut,
    BrowserCorrectionOut,
)
from harness.config import ModelSpec
from harness.models import Role
from harness.specialists import runners, selector_fix
from tests.review_gate import test_selector_takeup as tk

SESSION_ANSWER = {"checks": [{"criterion": "AC5", "assertions": ["A6"], "outcome": "checked",
                              "note": "the filter buttons"}], "observations": "checked",
                  "injection_attempt_reported": False}
# A recorded result whose two unfound assertions were never offered to their author.
NEVER_OFFERED = [
    {"id": "A1", "kind": "assert_visible", "passed": True, "selector": "h1", "matches": 1},
    {"id": "A6", "kind": "assert_visible", "passed": False, "matches": 0, "expected": "visible",
     "selector": "button[aria-label='Filter by work']", "uncorrected": "not corrected",
     "route": "checker", "page_names": [{"tag": "button", "aria_label": "Show notes tagged work"}]},
    {"id": "A26", "kind": "assert_visible", "passed": False, "matches": 0, "expected": "visible",
     "selector": "label:has-text('Tags') input", "uncorrected": "not corrected", "route": "checker",
     "page_names": [{"tag": "input", "id": "note-tags", "label": "Tags (comma-separated)"}]}]


# Writes the origin run (selector_takeup._origin) with its browser check recorded as
# incomplete for unfound selectors never offered, the session's answer, and the
# recorded steps. Returns: the origin run directory.
def _ec92_origin(tmp: Path, assertions):
    origin = tk._origin(tmp, assertions)
    rows = [json.loads(x) for x in (origin / "audit.jsonl").read_text().splitlines()]
    for r in rows:
        if r["event"] == "specialist_checked":
            r.update({"outcome": "incomplete", "blocking": False,
                      "classification": selector_fix.CLASSIFICATION,
                      "summary": "2 of 3 assertions failed only because their selectors matched "
                                 "nothing on the page (A6, A26); they are tied to no criterion and "
                                 "their author did not correct them.",
                      "evidence": [(selector_fix.OWED_WORDS + "for assertions whose selector "
                                    "matched nothing unanswered; this run gave it that turn")],
                      "answer": SESSION_ANSWER})
    (origin / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (origin / "specialists" / "acceptance" / "candidate-a-r7" / "steps.json").write_text(json.dumps(
        [{"n": 1, "op": "goto", "path": "/"},
         {"n": 2, "op": "assert_visible", "assertion": "A1", "selector": "h1"},
         {"n": 3, "op": "assert_visible", "assertion": "A6", "selector": "button[aria-label='Filter by work']"},
         {"n": 4, "op": "assert_visible", "assertion": "A26", "selector": "label:has-text('Tags') input"}]))
    return origin


# Stand-in replay: every assertion step passes with one match.
def _replayed(_app_dir, _art, _app, steps, seconds=300):
    return {"assertions": [{"id": st["assertion"], "kind": "assert_visible", "passed": True,
                            "matches": 1, "actual": "visible", "selector": st["selector"]}
                           for st in steps if st.get("assertion")], "blocked": []}


# Returns the tags ticket (one criterion, AC5) parsed from its ticket document.
def _ticket():
    from harness.decide import ticket_doc

    return ticket_doc.parse("# T-1: Tags\n\n<!-- haskap-ticket v2 -->\n\n## Problem\n\nAdd tags.\n\n"
                            "## Expected files\n\n- README.md\n\n## Definition of done\n\nTags.\n\n"
                            "## Acceptance criteria\n\n- AC5: The page has a button per tag.\n")[0]


# Checks that a never-offered result gets exactly one correction call, made as a new
# call even though the origin's session is the only finished call at that place; the
# corrected result passes, the assertions are marked offered, and the take-up is
# recorded with the turn's words once.
def test_a_never_offered_incomplete_result_is_given_the_turn_once(tmp_path, monkeypatch):
    origin = _ec92_origin(tmp_path, [dict(a) for a in NEVER_OFFERED])
    # Its one finished call at the turn's place: the session (whatever its answer).
    hexid = uuid.uuid4().hex
    (origin / "conversations" / hexid).mkdir(parents=True)
    place = {"ticket_id": "T-1", "stage": "acceptance", "role": "browser_acceptance", "round": 7,
             "candidate_id": "candidate-a", "builder_id": None}
    with (origin / "audit.jsonl").open("a") as f:
        f.write(json.dumps({"event": "plan_call", "conversation_id": hexid, "outcome": "ok",
                            "model": "openai/gpt-6-sol", **place}) + "\n")
        f.write(json.dumps({"event": "role_ended", "outcome": "ok", **place}) + "\n")
    h, audit = tk._hooks(tmp_path, origin)
    h.run_id = f"run-{uuid.uuid4().hex[:12]}"          # its own places, whatever ran before
    asked: list = []

    # Stand-in correction call: asserts the correction schema and that the
    # resume finds no origin call at this place, then corrects A6 and A26.
    async def traced(**kw):
        assert kw["response_schema"] is BrowserCorrectionOut, kw.get("response_schema")
        # The resume's account of this call at its place: the session there
        # was taken up with its check, so this is a new call, never it.
        w = resume_notes.Watch(audit=audit, origin_store=origin / "conversations",
                               run_id=h.run_id, stage=kw["stage"], role=kw["role"],
                               ticket_id="T-1", rnd=kw["round"], candidate_id=kw["candidate_id"],
                               builder_id=None, kwargs={"replay_from": origin / "conversations"})
        assert w.origin_call is None, w.origin_call
        asked.append(kw["message"])
        return BrowserCorrectionOut(corrections=[
            BrowserCorrectionItemOut(assertion="A6", selector="button[aria-label='Show notes tagged work']",
                                     reason="its accessible name is 'Show notes tagged work'"),
            BrowserCorrectionItemOut(assertion="A26", selector="input#note-tags",
                                     reason="the label is tied with for=note-tags")]), None

    h.traced = traced
    h.team.specialists[0].model = ModelSpec(model="openai/gpt-6-sol", api_key_env="NONE")
    monkeypatch.setattr(runners, "replay", _replayed)
    [r] = asyncio.run(h.check_candidate(_ticket(), tk._build(tmp_path), 7))
    assert len(asked) == 1                                      # exactly one call
    assert "button[aria-label='Filter by work']" in asked[0]
    assert r.outcome == "passed", (r.outcome, r.summary)
    assert [c["result"] for c in r.corrections] == ["passed", "passed"]
    assert all(a.get("offered") == {"round": 7, "answered": "asked"}
               for a in r.assertions if a["id"] in ("A6", "A26"))
    # Said once, not twice: the old turn line is replaced by the turn's own words.
    assert sum(e.startswith(selector_fix.OWED_WORDS) for e in r.evidence) == 1
    assert sum("were given to their author in this run (one call)" in e for e in r.evidence) == 1
    rows = [json.loads(x) for x in audit.path.read_text().splitlines()]
    [took] = [x for x in rows if x["event"] == "resume_take_up" and x.get("check") == "browser_acceptance"]
    assert "were given to their author in this run (one call)" in took["detail"]


# Checks that a result whose turn was asked (offered marks saying the turn's call answered)
# is taken up as incomplete without a new call.
def test_a_result_whose_turn_was_asked_is_taken_up_as_it_is(tmp_path, monkeypatch):
    hexid = uuid.uuid4().hex
    offered = [dict(a, **({"offered": {"round": 7, "answered": "asked", "conversation": hexid}}
                          if not a["passed"] else {}))
               for a in NEVER_OFFERED]
    origin = _ec92_origin(tmp_path, offered)
    # The turn's own call on the record, its answer a correction answer.
    (origin / "conversations" / hexid).mkdir(parents=True)
    (origin / "conversations" / hexid / "plan.json").write_text(json.dumps(
        {"key": hexid, "status": "completed",
         "answer": {"corrections": [], "uncorrected": ["A6: the page lacks it"]}}))
    place = {"ticket_id": "T-1", "stage": "acceptance", "role": "browser_acceptance", "round": 7,
             "candidate_id": "candidate-a", "builder_id": None}
    with (origin / "audit.jsonl").open("a") as f:
        f.write(json.dumps({"event": "plan_call", "conversation_id": hexid, "outcome": "ok",
                            "requests": 3, "model": "openai/gpt-6-sol", **place}) + "\n")
        f.write(json.dumps({"event": "role_ended", "outcome": "ok", **place}) + "\n")
    h, _audit = tk._hooks(tmp_path, origin)

    # Stand-in traced runner: any call fails the test.
    async def no_call(**_kw):
        raise AssertionError("asked again: its author already had the turn")

    h.traced = no_call
    [r] = asyncio.run(h.check_candidate(_ticket(), tk._build(tmp_path), 7))
    assert r.outcome == "incomplete" and r.classification == selector_fix.CLASSIFICATION


# Writes an origin whose one finished call at (acceptance, 7, candidate-a,
# browser_acceptance) is the browser session with its answer.
# Returns: (origin directory, the call's conversation hex).
def _origin_with_session(tmp: Path) -> tuple[Path, str]:
    origin = tmp / "runs" / "run-s1"
    hexid = uuid.uuid4().hex
    conv = origin / "conversations" / hexid
    conv.mkdir(parents=True)
    (conv / "plan.json").write_text(json.dumps({"status": "completed", "answer": SESSION_ANSWER}))
    place = {"ticket_id": "T-1", "stage": "acceptance", "role": "browser_acceptance", "round": 7,
             "candidate_id": "candidate-a", "builder_id": None}
    rows = [{"event": "plan_call", "conversation_id": hexid, "model": "openai/gpt-6-sol",
             "outcome": "ok", **place},
            {"event": "role_ended", "outcome": "ok", **place}]
    (origin / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return origin, hexid


# Returns a resume_notes.Watch for run `run_id` at that place in `origin`.
def _watch(origin: Path, run_id: str):
    from harness.record.audit import AuditLog

    audit = AuditLog(origin.parent, run_id)
    return resume_notes.Watch(audit=audit, origin_store=origin / "conversations", run_id=run_id,
                              stage="acceptance", role=Role.BROWSER_ACCEPTANCE, ticket_id="T-1",
                              rnd=7, candidate_id="candidate-a", builder_id=None,
                              kwargs={"replay_from": origin / "conversations"})


# Checks that the next call at the place is the origin's session until
# resume_notes.consume marks the place used for the run.
def test_a_session_taken_up_with_its_check_consumes_its_place(tmp_path):
    origin, hexid = _origin_with_session(tmp_path)
    # Without the take-up, the next call at that place is the origin's session.
    assert (_watch(origin, "run-a").origin_call or {}).get("conversation_id") == hexid
    resume_notes.consume("run-b", stage="acceptance", role=Role.BROWSER_ACCEPTANCE, rnd=7,
                         candidate_id="candidate-a")
    assert _watch(origin, "run-b").origin_call is None


# Checks that a call found by its place keeps the origin key only for the schema its
# recorded answer fits, and answer_fits accepts a missing store.
def test_a_call_is_taken_up_by_its_place_only_when_its_answer_has_the_call_s_shape(tmp_path):
    origin, hexid = _origin_with_session(tmp_path)
    store = origin / "conversations"
    pos = {"store": str(store), "hex": hexid, "model": "openai/gpt-6-sol",
           "role": "browser_acceptance", "why": "taken up by its place (test)"}
    tok = resume_lineage.POSITION.set(pos)
    try:
        # Returns the origin key found for `schema` at the set position.
        def key(schema):
            return roles_mod._origin_key_in(store, Role.BROWSER_ACCEPTANCE, "openai/gpt-6-sol",
                                            schema, "a text no recorded call was made with",
                                            instructions="")
        assert key(BrowserAcceptanceOut).hex == hexid           # the same kind of call
        assert key(BrowserCorrectionOut).hex != hexid           # another kind: asked anew
    finally:
        resume_lineage.POSITION.reset(tok)
    assert resume_lineage.answer_fits(store / hexid, BrowserAcceptanceOut)
    assert not resume_lineage.answer_fits(store / hexid, BrowserCorrectionOut)
    assert resume_lineage.answer_fits(None, BrowserCorrectionOut)       # nothing says otherwise


# Checks never_offered on results with and without corrections or offered marks, and
# that as_before_the_turn restores a failed, blocking result without route or
# uncorrected marks but with the page names.
def test_never_offered_reads_the_records_of_both_kinds():
    assert selector_fix.never_offered({"assertions": NEVER_OFFERED, "corrections": []})
    assert not selector_fix.never_offered({"assertions": NEVER_OFFERED,
                                           "corrections": [{"assertion": "A6"}]})
    marked = [dict(a, offered={"round": 7}) for a in NEVER_OFFERED]
    assert not selector_fix.never_offered({"assertions": marked, "corrections": []})
    before = selector_fix.as_before_the_turn({"assertions": NEVER_OFFERED, "outcome": "incomplete",
                                              "classification": selector_fix.CLASSIFICATION,
                                              "authority": "blocking", "evidence": []})
    assert before["outcome"] == "failed" and before["blocking"]
    assert not any("route" in a or "uncorrected" in a for a in before["assertions"])
    assert before["assertions"][1]["page_names"]                 # what the page offered is kept
