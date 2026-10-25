# tests/review_gate/test_turn_backed.py
# Purpose: Checks that a browser correction turn is given, and said, only as its
#   records show it: a record made before the not-found fields existed is read from a
#   locator's own error words or the session's trace (never a replay made now); a
#   record marked offered by a turn no recorded call backs is given the turn in one
#   call; another call's answer is never taken up by key or by place; and what is said
#   of the turn agrees with the records (selector_fix.unbacked_claims).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs on the engine Hooks' real take-up and correction step; only the model call and
# Haskap's browser replay are stand-ins.

from __future__ import annotations

import asyncio
import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest

from harness.agents import resume_lineage
from harness.agents.schemas import BrowserCorrectionItemOut, BrowserCorrectionOut
from harness.config import ModelSpec
from harness.record import events
from harness.specialists import runners, selector_fix, trace_names
from harness.subscription import plan_role
from tests.review_gate import test_correction_turn_takeup as ct
from tests.review_gate import test_selector_takeup as tk

WRONG = "button[aria-label='Filter by work']"
PLACE = {"ticket_id": "T-1", "stage": "acceptance", "role": "browser_acceptance", "round": 7,
         "candidate_id": "candidate-a", "builder_id": None}
# The browser session's own answer, as its schema reads it (what the live
# turn's record held).
SESSION_ANSWER = {"checks": [{"criterion": "AC5", "assertions": ["A6"], "outcome": "checked",
                              "note": "the filter buttons"}],
                  "observations": ["checked"], "injection_attempt_reported": False}


# ---------------------------------------------------------------- fixtures

# Returns the number of nodes (strings and elements) in a snapshot tree, as Playwright
# traces index them.
def _count(n) -> int:
    if isinstance(n, str):
        return 1
    has = len(n) > 1 and isinstance(n[1], dict)
    return 1 + sum(_count(c) for c in (n[2:] if has else n[1:]))


# Writes a Playwright trace zip as the browser worker's session leaves it: two
# queryCount calls for `selector` returning `count`, each with the page's DOM snapshot
# (the second by reference to the first).
def _trace_zip(path: Path, selector: str, count: int) -> None:
    html = ["HTML", {}, ["HEAD", {}], ["BODY", {},
            ["H1", {}, "Notes"],
            ["LABEL", {"for": "note-tags"}, "Tags (comma-separated)"],
            ["INPUT", {"id": "note-tags"}],
            ["UL", {}, ["LI", {}, "Alpha ",
                        ["BUTTON", {"type": "button", "aria-label": "Show notes tagged work"},
                         "work"]]],
            ["SCRIPT", {}, "ignored()"]]]
    rows = [{"type": "before", "callId": "call@1", "method": "queryCount",
             "params": {"selector": selector}},
            {"type": "frame-snapshot", "snapshot": {"callId": "call@1", "phase": "before",
                                                     "frameId": "f1", "html": html,
                                                     "isMainFrame": True}},
            {"type": "after", "callId": "call@1", "result": {"value": count}},
            {"type": "before", "callId": "call@2", "method": "queryCount",
             "params": {"selector": selector}},
            # The same DOM, by reference to the earlier snapshot's root (as
            # traces do: [[snapshots back, node index in post-order]]).
            {"type": "frame-snapshot", "snapshot": {"callId": "call@2", "phase": "before",
                                                     "frameId": "f1", "html": [[1, _count(html) - 1]],
                                                     "isMainFrame": True}},
            {"type": "after", "callId": "call@2", "result": {"value": count}}]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("trace.trace", "".join(json.dumps(r) + "\n" for r in rows))
    path.write_bytes(buf.getvalue())


# Returns A1 (passed) and A6 (failed on WRONG) as a record made before `matches`
# existed; `extra` adds fields to A6.
def _legacy(**extra) -> list[dict]:
    return [{"id": "A1", "kind": "assert_visible", "passed": True, "selector": "h1"},
            {"id": "A6", "kind": "assert_visible", "passed": False, "selector": WRONG,
             "expected": "visible", "actual": "not visible", **extra}]


# Writes the origin run (selector_takeup._origin) with `assertions`, the session's
# steps and, when `trace`, a trace in which WRONG matched nothing.
# Returns: the origin run directory.
def _origin(tmp: Path, assertions, *, trace: bool = False):
    origin = tk._origin(tmp, assertions)
    art = origin / "specialists" / "acceptance" / "candidate-a-r7"
    (art / "steps.json").write_text(json.dumps(
        [{"n": 1, "op": "goto", "path": "/"},
         {"n": 2, "op": "assert_visible", "assertion": "A1", "selector": "h1"},
         {"n": 3, "op": "assert_visible", "assertion": "A6", "selector": WRONG}]))
    if trace:
        _trace_zip(art / "trace.zip", WRONG, 0)
    return origin


# Records a plan_call for the correction turn as the real call path does.
def _record_call(audit, *, outcome="ok", requests=1, conv=""):
    audit.record(events.PlanCall(call_id=f"plan-{uuid.uuid4().hex[:6]}", conversation_id=conv,
                                 stage="acceptance", role="browser_acceptance",
                                 model="openai/gpt-6-sol", provider="openai", outcome=outcome,
                                 requests=requests, ticket_id="T-1", candidate_id="candidate-a",
                                 round=7))


# Returns a stand-in correction call that records its message in `asked` and its call
# on `audit`, and answers a correction of A6 (or no answer, or marks itself replayed).
def _corrector(audit, asked: list, *, replayed=False, answer=True):
    # Stand-in correction call: asserts the correction schema, records the call,
    # and returns the answer.
    async def traced(**kw):
        assert kw["response_schema"] is BrowserCorrectionOut
        asked.append(kw["message"])
        if replayed:
            kw["replayed_sink"].append(True)
        _record_call(audit, outcome="replayed" if replayed else "ok" if answer else "error",
                     requests=0 if replayed else 1)
        if not answer:
            return None, None
        return BrowserCorrectionOut(corrections=[BrowserCorrectionItemOut(
            assertion="A6", selector="button[aria-label='Show notes tagged work']",
            reason="its accessible name is 'Show notes tagged work'")]), None
    return traced


# Returns a stand-in for Haskap's replay: the names replay finds `names_matches`
# elements for WRONG (with the page's names when none); every other step holds.
def _replay(names_matches: int = 0):
    # Returns the replay's assertion results for `steps`.
    def replay(_app_dir, art, _app, steps, seconds=300):
        out = []
        for st in steps:
            if not st.get("assertion"):
                continue
            if Path(art).name == "replay-names" and st["selector"] == WRONG:
                out.append({"id": st["assertion"], "kind": "assert_visible", "passed": False,
                            "matches": names_matches, "actual": "not visible",
                            "target": "not_found" if names_matches == 0 else "found",
                            **({"page_names": [{"tag": "button",
                                                "aria_label": "Show notes tagged work"}]}
                               if names_matches == 0 else {})})
            else:
                out.append({"id": st["assertion"], "kind": "assert_visible", "passed": True,
                            "matches": 1, "actual": "visible", "selector": st["selector"]})
        return {"assertions": out, "blocked": []}
    return replay


# Runs the real Hooks.check_candidate on the resumed loop's build in round 7 with
# `traced` and the stand-in replay. Returns: (result with .hooks set, audit, the
# names of the replays run). Side effects: monkeypatches runners.replay.
def _check(tmp_path, monkeypatch, origin, traced, *, names_matches=0):
    h, audit = tk._hooks(tmp_path, origin)
    h.run_id = f"run-{uuid.uuid4().hex[:12]}"
    h.traced = traced(audit)
    h.team.specialists[0].model = ModelSpec(model="openai/gpt-6-sol", api_key_env="NONE")
    calls: list = []
    real = _replay(names_matches)

    # Records the replay folder's name, then runs the stand-in replay.
    def replay(*a, **k):
        calls.append(Path(a[1]).name)
        return real(*a, **k)
    monkeypatch.setattr(runners, "replay", replay)
    [r] = asyncio.run(h.check_candidate(ct._ticket(), tk._build(tmp_path), 7))
    r.hooks = h
    return r, audit, calls


# Returns the audit log's rows.
def _rows(audit) -> list[dict]:
    return [json.loads(x) for x in audit.path.read_text().splitlines()]


# ---------------------------------------------------------------- legacy shapes

# Checks that a locator's timeout words say not found, "resolved to" says found, a
# bare "not visible" is undetermined, and a recorded count decides.
def test_a_legacy_record_s_own_words_say_whether_its_selector_found_anything():
    nothing = {"id": "A6", "kind": "assert_visible", "passed": False, "selector": WRONG,
               "actual": "TimeoutError: Timeout 5000ms exceeded. waiting for locator(\"" + WRONG
                         + "\")"}
    assert selector_fix.not_found(nothing)
    found = dict(nothing, actual="TimeoutError: waiting for locator(\"x\") - locator resolved to "
                                 "<button>work</button>")
    assert not selector_fix.not_found(found) and not selector_fix.undetermined(found)
    # "not visible" with no count: not said either way, so the trace or a replay decides.
    vague = _legacy()[1]
    assert not selector_fix.not_found(vague) and selector_fix.undetermined(vague)
    assert selector_fix.never_offered({"assertions": _legacy()})
    # Counted (this version's shape): the count says.
    assert selector_fix.not_found(dict(vague, matches=0))
    assert not selector_fix.not_found(dict(vague, matches=2))


# Checks that trace_names reads the selector's count and the page's names (no script
# text) from the trace, fills them into the legacy record, and says nothing when the
# counts disagree.
def test_the_trace_gives_a_legacy_record_its_count_and_the_page_s_names(tmp_path):
    z = tmp_path / "trace.zip"
    _trace_zip(z, WRONG, 0)
    rows = trace_names.rows(z)
    assert trace_names.matches(rows, WRONG) == 0
    assert trace_names.matches(rows, "#other") is None              # not counted: unknown
    names = trace_names.page_names(rows, WRONG)
    assert {"tag": "button", "type": "button", "aria_label": "Show notes tagged work",
            "text": "work"} in names
    assert {"tag": "input", "id": "note-tags", "label": "Tags (comma-separated)"} in names
    assert not any("ignored" in json.dumps(n) for n in names)        # no script text
    a = _legacy()
    assert trace_names.fill(a, z) == ["A6"]
    assert a[1]["matches"] == 0 and a[1]["from_trace"] == ["matches", "page_names"]
    assert selector_fix.not_found(a[1])
    # Counts that disagree say nothing.
    _trace_zip(z, WRONG, 0)
    rows2 = rows + [{"type": "before", "callId": "call@9", "method": "queryCount",
                     "params": {"selector": WRONG}},
                    {"type": "after", "callId": "call@9", "result": {"value": 1}}]
    assert trace_names.matches(rows2, WRONG) is None


# Checks that a legacy record with a trace gets exactly one turn using the trace's
# names, no names replay, and the corrected result passes with no unbacked claim.
def test_a_legacy_record_with_its_trace_is_given_one_turn_with_the_trace_s_names(
        tmp_path, monkeypatch):
    origin = _origin(tmp_path, _legacy(), trace=True)
    asked: list = []
    r, audit, replays = _check(tmp_path, monkeypatch, origin, lambda a: _corrector(a, asked))
    assert len(asked) == 1                                           # exactly one turn
    assert 'aria-label: "Show notes tagged work"' in asked[0]         # the trace's names
    assert "replay-names" not in replays                              # no replay was needed
    a6 = next(a for a in r.assertions if a["id"] == "A6")
    assert a6["passed"] and a6["corrected"]["from"] == WRONG
    assert a6["offered"] == {"round": 7, "answered": "asked"}
    assert r.outcome == "passed", r.summary
    assert selector_fix.unbacked_claims(_rows(audit)) == []


# Checks that a legacy record without a trace gets no turn whatever a replay finds,
# stays the candidate's failure, and the take-up says it was not checked again.
@pytest.mark.parametrize("names_matches", [0, 1], ids=["replay-misses", "replay-finds"])
def test_a_legacy_record_without_a_trace_gets_no_turn_whatever_a_replay_finds(
        tmp_path, monkeypatch, names_matches):
    origin = _origin(tmp_path, _legacy())
    asked: list = []
    r, audit, _replays = _check(tmp_path, monkeypatch, origin, lambda a: _corrector(a, asked),
                                names_matches=names_matches)
    assert asked == [] and r.outcome == "failed" and r.blocking      # the candidate's, as before
    assert not any(e.startswith(selector_fix.OWED_WORDS) for e in r.evidence)  # no turn, none said
    [took] = [x for x in _rows(audit) if x["event"] == "resume_take_up"
              and x.get("check") == "browser_acceptance"]
    assert "given to their author" not in took["detail"]
    assert "not checked again" in took["detail"]


# ---------------------------------------------------------------- a turn without an answer

# Writes an origin whose A6 is marked offered (`mark`: by default by a turn that returned no
# answer) and not corrected, and whose one call at the turn's place is a replay of a record
# holding `answer` under another key.
# Returns: the origin run directory.
def _offered_unbacked(tmp_path: Path, *, answer, mark=None) -> Path:
    mark = mark or {"round": 7, "answered": "none"}
    marked = [dict(a, **({"offered": mark} if not a["passed"] else {}))
              for a in ct.NEVER_OFFERED]
    origin = ct._ec92_origin(tmp_path, marked)
    hexid, was = uuid.uuid4().hex, uuid.uuid4().hex
    (origin / "conversations" / hexid).mkdir(parents=True)
    (origin / "conversations" / hexid / "plan.json").write_text(json.dumps(
        {"key": hexid, "recorded_key": was, "role": "browser_acceptance", "status": "completed",
         "answer": answer}))
    with (origin / "audit.jsonl").open("a") as f:
        f.write(json.dumps({"event": "plan_call", "conversation_id": hexid, "outcome": "replayed",
                            "requests": 0, "model": "openai/gpt-6-sol", **PLACE}) + "\n")
        f.write(json.dumps({"event": "role_ended", "outcome": "replayed", **PLACE}) + "\n")
    return origin


# Checks that a turn marked offered but backed by no call is given now in one call,
# the pre-turn brief is kept under the reviewed candidate, and the take-up words are
# backed.
def test_a_turn_no_recorded_call_backs_is_given_now_in_exactly_one_call(tmp_path, monkeypatch):
    origin = _offered_unbacked(tmp_path, answer=SESSION_ANSWER)
    rec = next(json.loads(x) for x in (origin / "audit.jsonl").read_text().splitlines()
               if json.loads(x)["event"] == "specialist_checked")
    assert not selector_fix.never_offered(rec)                       # marked offered...
    assert not selector_fix.turn_backed(rec)                         # ...by no answer
    assert selector_fix.needs_turn(rec, origin)
    asked: list = []
    monkeypatch.setattr(runners, "replay", ct._replayed)
    r, audit, _ = _check(tmp_path, monkeypatch, origin, lambda a: _corrector(a, asked))
    assert len(asked) == 1
    assert next(a for a in r.assertions if a["id"] == "A6")["offered"]["answered"] == "asked"
    # What its reviewers were shown before, kept under the candidate they review.
    assert set(r.hooks.__dict__["before_turn"]) == {"candidate-a-b7"}
    rows = _rows(audit)
    [took] = [x for x in rows if x["event"] == "resume_take_up" and x.get("check") == "browser_acceptance"]
    assert "were given to their author in this run (one call)" in took["detail"]
    assert "A6 held" in took["detail"]
    assert selector_fix.unbacked_claims(rows) == []


# Checks that a mark is backed only when it says how the turn was answered: "asked" or
# "taken_up" is backed; "none" or a mark without that field is not.
def test_a_turn_is_backed_only_by_its_answered_mark():
    def rec(mark):
        return {"assertions": [{"id": "A6", "kind": "assert_visible", "passed": False,
                                "matches": 0, "offered": mark}]}
    assert selector_fix.turn_backed(rec({"round": 7, "answered": "asked"}))
    assert selector_fix.turn_backed(rec({"round": 7, "answered": "taken_up"}))
    assert not selector_fix.turn_backed(rec({"round": 7, "answered": "none"}))
    assert not selector_fix.turn_backed(rec({"round": 7}))
    assert selector_fix.needs_turn(rec({"round": 7}), None)


# Checks that a mark without how the turn was answered is not backed by a correction answer
# found at the turn's place in the run's records: nothing is inferred from the place.
def test_a_mark_without_its_answer_is_not_backed_by_a_call_found_at_its_place(tmp_path):
    origin = _offered_unbacked(tmp_path, answer={"corrections": [],
                                                 "uncorrected": ["A6: the page lacks it"]},
                               mark={"round": 7})
    rec = next(json.loads(x) for x in (origin / "audit.jsonl").read_text().splitlines()
               if json.loads(x)["event"] == "specialist_checked")
    assert not selector_fix.turn_backed(rec) and selector_fix.needs_turn(rec, origin)


# Checks that a turn whose call was replayed from the resumed run is said to be taken
# up with no call made, not given in this run.
def test_a_turn_answered_from_the_run_being_resumed_is_said_as_taken_up(tmp_path, monkeypatch):
    origin = _origin(tmp_path, _legacy(), trace=True)
    asked: list = []
    _r, audit, _ = _check(tmp_path, monkeypatch, origin,
                          lambda a: _corrector(a, asked, replayed=True))
    rows = _rows(audit)
    [took] = [x for x in rows if x["event"] == "resume_take_up" and x.get("check") == "browser_acceptance"]
    assert "taken up from the run being resumed (no call made)" in took["detail"]
    assert "given to their author in this run" not in took["detail"]
    assert selector_fix.unbacked_claims(rows) == []


# Checks that a turn whose call returned no answer is incomplete and says exactly that,
# not that the author did not correct.
def test_a_turn_that_returned_no_answer_says_so_and_nothing_else(tmp_path, monkeypatch):
    origin = _origin(tmp_path, _legacy(), trace=True)
    asked: list = []
    r, audit, _ = _check(tmp_path, monkeypatch, origin, lambda a: _corrector(a, asked, answer=False))
    assert len(asked) == 1 and r.outcome == "incomplete"
    assert "the correction call returned no answer" in r.summary
    assert "did not correct" not in r.summary
    rows = _rows(audit)
    [took] = [x for x in rows if x["event"] == "resume_take_up" and x.get("check") == "browser_acceptance"]
    assert "the call returned no answer: none corrected" in took["detail"]
    assert selector_fix.unbacked_claims(rows) == []


# Checks that unfound assertions are said not given to their author when the session
# recorded no steps to replay a correction with.
def test_assertions_with_no_steps_to_replay_are_said_not_given(tmp_path):
    from harness.specialists.runners import SpecialistResult

    base = SpecialistResult(stage="acceptance", role="browser_acceptance", profile="p",
                            candidate_id="candidate-a", revision="r", outcome="failed",
                            authority="blocking", summary="", reproduced=True,
                            assertions=[dict(a) for a in ct.NEVER_OFFERED[:2]])
    for a in base.assertions:
        a.pop("route", None), a.pop("uncorrected", None)

    # Stand-in traced runner: any call fails the test.
    async def never(**_kw):
        raise AssertionError("no call: nothing to replay a correction with")
    asyncio.run(selector_fix.correct(base, traced=never, ticket=ct._ticket(), specialist=None,
                                     config=None, config_path=None, app_dir=tmp_path,
                                     art=tmp_path, app=None, steps=[], replayed=[], round_no=7))
    runners.settle(base)
    assert "they were not given to their author (the session recorded no steps" in base.summary
    assert "did not correct" not in base.summary
    assert selector_fix.turn_of(base.assertions)["state"] == "not_given"


# ---------------------------------------------------------------- the words and the records

# Checks that unbacked_claims finds both claims of the recorded words that disagree
# with the records: "did not correct them" and "the turn was given".
def test_the_live_words_disagree_with_their_records_and_are_found():
    rec = {"event": "specialist_checked", "role": "browser_acceptance", "round": 7,
           "summary": "2 of 26 assertions failed only because their selectors matched nothing on "
                      "the page (A6, A26); they are tied to no criterion and their author did not "
                      "correct them. Not shown to be the change's, and not a pass.",
           "assertions": [dict(a, offered={"round": 7}) for a in ct.NEVER_OFFERED]}
    rows = [{"event": "plan_call", "stage": "acceptance", "role": "browser_acceptance",
             "round": 7, "outcome": "replayed", "requests": 0},
            rec,
            {"event": "resume_take_up", "check": "browser_acceptance", "round": 7,
             "detail": "Browser acceptance: the session run-ec9229360131 recorded on the same "
                       "revision is kept with its evidence; its assertions whose selectors matched "
                       "nothing were given to their author to correct in this run, and Haskap "
                       "replayed the corrections (its outcome now: incomplete)"}]
    found = selector_fix.unbacked_claims(rows)
    assert len(found) == 2, found
    assert "did not correct them" in found[0] and "turn was given" in found[1]


# ---------------------------------------------------------------- another call's answer

# Writes a completed plan.json under `store`/`key` with `rec`.
def _plan_record(store: Path, key: str, **rec) -> None:
    (store / key).mkdir(parents=True, exist_ok=True)
    (store / key / "plan.json").write_text(json.dumps({"key": key, "status": "completed", **rec}))


# Checks that a record copied under this call's key holding another call's answer is
# not taken up (and is named as such), a copied answer of this call's shape is, and
# the call's own record is read as this version reads it.
def test_another_call_s_answer_is_never_taken_up_by_key(tmp_path):
    store = tmp_path / "conversations"
    k, j = uuid.uuid4(), uuid.uuid4()
    # The correction turn's key, holding the session's answer copied by its place.
    _plan_record(store, k.hex, recorded_key=j.hex, answer=SESSION_ANSWER)
    assert plan_role.replayed_answer(BrowserCorrectionOut, store, None, k) is None
    assert "another call's answer" in resume_lineage.unreadable(store, k.hex, BrowserCorrectionOut)
    assert resume_lineage.foreign_answer(json.loads((store / k.hex / "plan.json").read_text()),
                                  BrowserCorrectionOut)
    # A copy under another key of an answer of this call's shape: taken up.
    _plan_record(store, k.hex, recorded_key=j.hex, answer={"corrections": []})
    got = plan_role.replayed_answer(BrowserCorrectionOut, store, None, k)
    assert isinstance(got, BrowserCorrectionOut) and got.corrections == []
    # The call's own record (never copied): read as this version reads it.
    _plan_record(store, k.hex, answer={"corrections": [], "a_field_since_removed": 1})
    assert plan_role.replayed_answer(BrowserCorrectionOut, store, None, k) is not None


# Checks that the resume preview marks a call holding another call's answer as asked
# again, and a copied correction answer as the turn's own.
def test_the_preview_says_another_call_s_answer_is_asked_again(tmp_path):
    origin = _offered_unbacked(tmp_path, answer=SESSION_ANSWER)
    conv = next(p.name for p in (origin / "conversations").iterdir()
                if (p / "plan.json").is_file())
    assert "another call's answer" in selector_fix.foreign_turn_record(origin, conv)
    from harness.subscription import runtime_records

    rows = runtime_records.preview(origin)["calls"]
    [row] = [r for r in rows if r["conversation_id"] == conv]
    assert row["action"] == "ask_again" and "another call's answer" in row["detail"], row
    # A correction answer copied the same way is the turn's own.
    rec = json.loads((origin / "conversations" / conv / "plan.json").read_text())
    rec["answer"] = {"corrections": []}
    (origin / "conversations" / conv / "plan.json").write_text(json.dumps(rec))
    assert selector_fix.foreign_turn_record(origin, conv) == ""
