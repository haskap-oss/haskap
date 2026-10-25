# tests/review_gate/test_unsettled_takeup.py
# Purpose: Checks that on resume a finished call is taken up by its place only when its
#   answer is settled: a dependency check that could not complete is asked again (and
#   the record says why), a settled answer is taken up, the calls after a re-asked
#   check stay taken up until its new answer is used (resume_notes.hold and release),
#   another call's answer is never taken, and the preview says which calls are asked
#   again.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Also checks the take-up words for the browser correction turn, and the search
# evidence given to the escalation and to a resumed check. Synthetic records only;
# nothing is sent.

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents import resume_lineage, resume_notes, sdk_stages
from harness.agents import roles as roles_mod
from harness.agents.schemas import DependencyOut, SynthesisOut
from harness.models import Diff, Role
from harness.pipeline import DependencyAssessment
from harness.record.audit import AuditLog
from harness.subscription import plan_role
from tests.review_gate import test_dependency_policy as dep_policy

MODEL = "anthropic/claude-haiku-5-5"
ADDED = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
         "+++ b/requirements.txt\n@@ -1 +1,2 @@\n flask==3.0.3\n+acme-slugs==4.2.0\n")
# In this version's shape (`unverified`). An answer recorded with the older single
# list (`unknown_packages`) is not settled either (see test_dependency_notes.py).
COULD_NOT = {"risk": "low", "findings": ["acme-slugs is a known name"],
             "unverified": ["acme-slugs==4.2.0 (could not check the registry here)"]}
APPROVED = {"risk": "low", "findings": [], "unverified": []}
REFUSED = {"risk": "high", "findings": ["acme-slugs 4.2.0 is yanked"], "unverified": []}
SYNTH = {"action": "select", "selected_branches": ["b1"], "rationale": "the only one",
         "blocking_concerns": []}


# Writes a completed dependency_check plan.json with `answer` under `store`/`hexid`;
# `more` adds fields. Returns: the call's directory.
def _plan(store: Path, hexid: str, answer: dict, **more) -> Path:
    (store / hexid).mkdir(parents=True, exist_ok=True)
    (store / hexid / "plan.json").write_text(json.dumps(
        {"key": hexid, "status": "completed", "answer": answer, "role": "dependency_check",
         **more}))
    return store / hexid


# ------------------------------------------------------------------ the rule

# Checks that only a dependency check answer that could not complete is unsettled,
# naming what it could not verify; approved, refused and other schemas are settled.
def test_only_an_answer_that_could_not_complete_is_not_settled():
    assert "could not complete" in resume_lineage.unsettled_answer(DependencyOut, COULD_NOT)
    assert "acme-slugs==4.2.0" in resume_lineage.unsettled_answer(DependencyOut, COULD_NOT)
    assert resume_lineage.unsettled_answer(DependencyOut, APPROVED) == ""
    assert resume_lineage.unsettled_answer(DependencyOut, REFUSED) == ""        # settled on evidence
    assert resume_lineage.unsettled_answer(SynthesisOut, SYNTH) == ""           # no rule: settled


# Checks that the origin key found by place is the recorded call only when its
# answer is settled.
@pytest.mark.parametrize("answer, taken", [(COULD_NOT, False), (APPROVED, True), (REFUSED, True)])
def test_a_call_is_taken_by_its_place_only_when_its_answer_is_settled(tmp_path, answer, taken):
    store = tmp_path / "conversations"
    hexid = uuid.uuid4().hex
    _plan(store, hexid, answer)
    pos = {"store": str(store), "hex": hexid, "model": MODEL, "role": "dependency_check",
           "why": "taken up by its place (test)"}
    tok = resume_lineage.POSITION.set(pos)
    try:
        key = roles_mod._origin_key_in(store, Role.DEPENDENCY_CHECK, MODEL, DependencyOut,
                                       "a text no recorded call was made with", instructions="")
    finally:
        resume_lineage.POSITION.reset(tok)
    assert (key.hex == hexid) is taken


# Checks that an unsettled copy taken in by its place (no taken_by mark) is not
# replayed and is named not settled, while a copy found by text, a settled copy, and
# the call's own record are replayed.
def test_a_copy_taken_by_its_place_is_never_carried_on(tmp_path):
    store = tmp_path / "conversations"
    key = uuid.uuid4()
    other = uuid.uuid4().hex
    _plan(store, key.hex, COULD_NOT, recorded_key=other)       # a copy, made before TAKEN_BY
    assert plan_role.replayed_answer(DependencyOut, store, None, key) is None
    assert "not a settled result" in resume_lineage.unreadable(store, key.hex, DependencyOut)
    _plan(store, key.hex, COULD_NOT, recorded_key=other, taken_by="text")
    assert plan_role.replayed_answer(DependencyOut, store, None, key) is not None
    _plan(store, key.hex, APPROVED, recorded_key=other)
    assert plan_role.replayed_answer(DependencyOut, store, None, key) is not None
    _plan(store, key.hex, COULD_NOT)                           # the call's own record
    assert plan_role.replayed_answer(DependencyOut, store, None, key) is not None


# Checks that replayed_answer marks each copy it writes with how it was found: by text
# or by place.
def test_a_copy_says_how_it_was_found(tmp_path):
    origin, own = tmp_path / "o", tmp_path / "own"
    found = uuid.uuid4()
    _plan(origin, found.hex, APPROVED)
    by_text, by_place = uuid.uuid4(), uuid.uuid4()
    plan_role.replayed_answer(DependencyOut, origin, own, by_text, found)
    resume_lineage.BY_PLACE[(str(origin), by_place.hex)] = found.hex
    plan_role.replayed_answer(DependencyOut, origin, own, by_place, found)
    read = {k: json.loads((own / k.hex / "plan.json").read_text())[resume_lineage.TAKEN_BY]
            for k in (by_text, by_place)}
    assert read == {by_text: "text", by_place: "place"}


# ------------------------------------------------------------------ the resume

# Writes a finished origin run whose calls are the dependency check (answering
# `dep_answer`) and round 2's coordinator.
# Returns: (conversations store, dependency check hex, coordinator hex).
def _origin(tmp_path: Path, dep_answer: dict) -> tuple[Path, str, str]:
    run = tmp_path / "runs" / "run-origin"
    store = run / "conversations"
    dep, syn = uuid.uuid4().hex, uuid.uuid4().hex
    _plan(store, dep, dep_answer)
    _plan(store, syn, SYNTH)
    dplace = {"stage": "dependency_check", "role": "dependency_check"}
    splace = {"stage": "synthesize", "role": "synthesizer", "round": 2}
    rows = [{"event": "run_start"},
            {"event": "plan_call", "outcome": "ok", "conversation_id": dep, "model": MODEL,
             **dplace},
            {"event": "role_ended", "outcome": "ok", **dplace},
            {"event": "plan_call", "outcome": "ok", "conversation_id": syn, "model": MODEL,
             **splace},
            {"event": "role_ended", "outcome": "ok", **splace}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return store, dep, syn


# Prepares a resumed run that drives the real run_traced_role with the provider
# boundary replaced. Returns: (audit, roles of calls made, the stand-in chained call,
# a call function for one role).
def _resume(config, tmp_path, store, run_id):
    audit = AuditLog(tmp_path / "runs", run_id)
    made: list[str] = []

    # Stand-in _chained_call: replays the answer the real replay decision finds,
    # otherwise records the call as made and answers approved or select.
    async def chained(*, stage, replayed_sink=None, audit=None, **kw):
        role, schema = kw["role"], kw["response_schema"]
        identity = kw.get("identity") if kw.get("identity") is not None else kw["message"]
        key = roles_mod.conversation_key(role, kw["spec"].model, schema, identity,
                                         instructions=roles_mod.role_instructions(role, config))
        found = roles_mod.origin_key(store, role, kw["spec"].model, schema, identity,
                                     instructions=roles_mod.role_instructions(role, config))
        got = plan_role.replayed_answer(schema, store, None, key, found)
        if got is not None:
            replayed_sink.append(True)
            return got, SimpleNamespace(id=found.hex)
        made.append(role.value)
        return (DependencyOut(**APPROVED) if schema is DependencyOut
                else SynthesisOut(**SYNTH)), SimpleNamespace(id=key.hex)

    # Runs one role through run_traced_role on the resumed run. Returns: its result.
    def call(role, stage, rnd, message, schema):
        spec = config.roles[Role.DEPENDENCY_CHECK].model_copy(update={"model": MODEL})
        return asyncio.run(sdk_stages.run_traced_role(
            stage=stage, tracer=None, ledger=None, audit=audit, run_id=run_id, ticket_id="T-1",
            round=rnd, role=role, spec=spec, message=message, response_schema=schema,
            config=config, config_path=Path("config/pipeline.yaml"), replay_from=store))

    return audit, made, chained, call


# Returns the run's resume_take_up entries.
def _said(audit) -> list[dict]:
    return [e for e in audit.entries() if e["event"] == "resume_take_up"]


# Checks that a resumed dependency check that could not complete is asked again with
# the reason recorded (an approved one is taken up by its place), and that round 2's
# coordinator, worded anew, is still taken up.
@pytest.mark.parametrize("dep_answer", [COULD_NOT, APPROVED])
def test_a_resume_asks_a_check_that_could_not_complete_again_and_takes_up_the_rest(
        config, tmp_path, monkeypatch, dep_answer):
    store, dep, _syn = _origin(tmp_path, dep_answer)
    run_id = f"run-{uuid.uuid4().hex[:12]}"
    audit, made, chained, call = _resume(config, tmp_path, store, run_id)
    monkeypatch.setattr(sdk_stages, "_chained_call", chained)
    out, _ = call(Role.DEPENDENCY_CHECK, "dependency_check", None,
                  "Assess these dependency changes (now with the run's evidence)", DependencyOut)
    if dep_answer is COULD_NOT:
        assert made == ["dependency_check"] and out.unverified == []
        [why] = _said(audit)
        assert why["kind"] == "asked_again" and why["conversation_id"] == dep
        assert "not a settled result" in why["detail"]
        assert "could not complete" in why["detail"] and "acme-slugs==4.2.0" in why["detail"]
    else:
        assert made == [] and out.risk == "low"               # settled: taken by its place
        assert "taken up by its place" in _said(audit)[0]["detail"]
    # What follows is still the origin's: round 2's coordinator, whose text
    # now differs, is taken up by its place, not asked again.
    assert resume_notes.diverged(audit) == []
    out2, _ = call(Role.SYNTHESIZER, "synthesize", 2, "a coordinator text worded anew",
                   SynthesisOut)
    assert out2.action == "select" and "synthesizer" not in made


# Checks that once the re-asked check's refusal is released to the builders, the run
# has diverged and the coordinator is asked again.
def test_a_refusal_after_it_is_asked_again_makes_what_follows_new(config, tmp_path, monkeypatch):
    store, _dep, _syn = _origin(tmp_path, COULD_NOT)
    run_id = f"run-{uuid.uuid4().hex[:12]}"
    audit, made, chained, call = _resume(config, tmp_path, store, run_id)
    monkeypatch.setattr(sdk_stages, "_chained_call", chained)
    call(Role.DEPENDENCY_CHECK, "dependency_check", None, "Assess (worded anew)", DependencyOut)
    resume_notes.release(audit, "dependency_check", "its answer, a refusal, is given to the "
                                                     "next round's builders")
    assert resume_notes.diverged(audit) and "a refusal" in resume_notes.diverged(audit)[0]
    call(Role.SYNTHESIZER, "synthesize", 2, "a coordinator text worded anew", SynthesisOut)
    assert made == ["dependency_check", "synthesizer"]


# ------------------------------------------------------------------ where the new answer is used

# Places a hold for the dependency check on run-test. Returns: the run directory.
def _held(tmp_path) -> Path:
    where = tmp_path / "run-test"
    resume_notes.hold(where, "dependency_check", "dependency_check was asked again")
    return where


# Checks that a refusal sent to the next round's builders ends the hold with that
# reason.
def test_a_refusal_given_to_the_builders_ends_the_hold_before_the_next_round(config, ticket,
                                                                             tmp_path):
    where = _held(tmp_path)
    stages, seen, _asked = dep_policy._stages(fixes=False)          # refuses: sent to round 2's builders
    dep_policy._go(config, ticket, stages, tmp_path)
    assert "refused" in seen[1]["chain"].findings
    assert resume_notes.diverged(where) == [
        ("dependency_check was asked again, and its answer, a refusal, is given to the next "
         "round's builders")]


# Checks that an answer that again could not complete ends the hold only when the gate
# reads it.
def test_could_not_complete_again_ends_the_hold_only_at_the_gate(config, ticket, tmp_path):
    where = _held(tmp_path)
    stages, _seen, asked = dep_policy._stages(fixes=False)

    # Stand-in dependency check: records the patch and answers incomplete.
    async def dependency_check(diff):
        asked.append(diff.patch)
        return DependencyAssessment(approved=False, risk="low",
                                    unknown_packages=("flask>=2.2 (could not verify)",),
                                    incomplete=True)

    dep_policy._go(config, ticket, replace(stages, dependency_check=dependency_check), tmp_path)
    assert resume_notes.diverged(where) == [
        "dependency_check was asked again, and the gate reads its answer"]


# Checks that the loop's final checks reading the answer end the hold.
def test_a_loop_s_final_checks_end_the_hold_too(tmp_path):
    from harness.loop import judge

    # Stand-in dependency check that approves.
    async def dependency_check(diff):
        return DependencyAssessment(approved=True)

    audit = AuditLog(tmp_path, "run-loop")
    resume_notes.hold(audit, "dependency_check", "dependency_check was asked again")
    build = SimpleNamespace(gate_diff=Diff(patch=ADDED, files=("requirements.txt",),
                                           lines_changed=1), branch="b1", candidate_id="c")
    asyncio.run(judge._dependency_check(build, SimpleNamespace(id="T-1"),
                                        SimpleNamespace(dependency_check=dependency_check),
                                        {}, audit, 1))
    assert resume_notes.diverged(audit) == [
        "dependency_check was asked again, and the final checks read its answer"]


# ------------------------------------------------------------------ the brief's identity

# Checks that the random marker fencing untrusted evidence changes the text but not
# its stable form.
def test_the_check_s_identity_does_not_change_with_its_evidence_marker():
    from harness.research import dependency_search, evidence

    found = [{"query": "acme-slugs 4.2.0", "route": "r", "freshness": "", "citations": [],
              "results": [{"title": "t", "url": "https://example.test/a", "snippet": ""}]}]
    one, two = (["x", *evidence.untrusted_block(found), "y"] for _ in range(2))
    assert one != two                                          # a random marker each time
    assert dependency_search.stable("\n".join(one)) == dependency_search.stable("\n".join(two))


# Checks that an unsettled copy stored under this version's key is asked again with
# the reason recorded, without a divergence.
def test_a_copy_found_under_its_key_is_asked_again_and_said(config, tmp_path, monkeypatch):
    store, _dep, _syn = _origin(tmp_path, APPROVED)
    message = "Assess these dependency changes (as this version composes it)"
    key = roles_mod.conversation_key(
        Role.DEPENDENCY_CHECK, MODEL, DependencyOut, message,
        instructions=roles_mod.role_instructions(Role.DEPENDENCY_CHECK, config))
    _plan(store, key.hex, COULD_NOT, recorded_key=uuid.uuid4().hex)
    rows = (store.parent / "audit.jsonl").read_text().replace(_dep, key.hex)
    (store.parent / "audit.jsonl").write_text(rows)
    run_id = f"run-{uuid.uuid4().hex[:12]}"
    audit, made, chained, call = _resume(config, tmp_path, store, run_id)
    monkeypatch.setattr(sdk_stages, "_chained_call", chained)
    call(Role.DEPENDENCY_CHECK, "dependency_check", None, message, DependencyOut)
    assert made == ["dependency_check"]
    [why] = _said(audit)
    assert why["kind"] == "asked_again" and "not a settled result" in why["detail"]
    assert resume_notes.diverged(audit) == []


# ------------------------------------------------------------------ the preview

# Checks that the resume preview asks an unsettled same call again and takes up the
# later different calls by their place.
def test_the_preview_asks_it_again_and_takes_up_what_follows():
    from harness.record import resume_identity as ri

    rows = [{"role": "dependency_check", "round": None, "state": "same call",
             "unsettled": resume_lineage.UNSETTLED_WORDS.format(why="it could not verify acme-slugs")},
            {"role": "builder", "round": 2, "state": "different call", "at_place": 0},
            {"role": "security_reviewer", "round": 2, "state": "different call", "at_place": 0}]
    got = ri.verdicts(rows, [])
    assert [(v["role"], v["verdict"]) for v in got] == [
        ("dependency_check", "ask_again"), ("builder", "take_up"), ("security_reviewer", "take_up")]
    assert "not a settled result" in got[0]["by"] and "its place" in got[1]["by"]


# ------------------------------------------------------------------ the reviewers' take-up words

# Returns a stand-in browser result with correction rows and assertion marks.
def _browser(rows, marks):
    return SimpleNamespace(corrections=rows, assertions=marks)


# Checks that before_turn_note words what the correction turn settled (withdrawn,
# unfound selectors corrected, an unlinked assertion corrected) and the default note.
def test_the_take_up_words_say_what_the_turn_settled():
    anchored = _browser(
        [{"assertion": "A7", "result": "withdrawn"}, {"assertion": "A15", "result": "withdrawn"}],
        [{"id": "A7", "unlinked": True, "contradiction": {"with": "A8", "why": "escaped"}},
         {"id": "A15", "unlinked": True}])
    said = sdk_stages.before_turn_note(anchored)
    assert "A7, A15 (tied to no criterion, A7 contradicting A8) withdrawn" in said
    assert "matched nothing" not in said
    unfound = _browser([{"assertion": "A6", "result": "passed"}], [{"id": "A6"}])
    assert "the selectors that matched nothing of A6 corrected" in sdk_stages.before_turn_note(
        unfound)
    fixed = _browser([{"assertion": "A9", "result": "passed", "anchoring": True}],
                     [{"id": "A9", "unlinked": True}])
    assert "A9 (tied to no criterion) corrected" in sdk_stages.before_turn_note(fixed)
    assert sdk_stages.before_turn_note(None) == sdk_stages.BEFORE_TURN_NOTE
    assert "matched nothing" not in sdk_stages.BEFORE_TURN_NOTE


# Checks that a reviewer's take-up after a checker-only turn is noted on its stored
# call in the turn's own words.
def test_the_reviewers_take_up_is_noted_in_the_turn_s_own_words(config, tmp_path, monkeypatch):
    from harness.agents.schemas import VerdictOut
    from harness.review.blind import select_reviewer_models
    from harness.specialists.engine import Hooks
    from tests.review_gate import test_review_takeup_after_turn as rt
    from tests.review_gate import test_review_tree_binding as tb

    monkeypatch.setattr(Hooks, "browser_now", lambda self, d: _browser(
        [{"assertion": "A16", "result": "withdrawn"}], [{"id": "A16", "unlinked": True}]))
    repo, base, c1, _c2 = tb._repo(tmp_path)
    build = tb._build(repo, "candidate-a", c1, base)
    seen0: list = []
    cfg, stages, audit = rt._stages(config, tmp_path, monkeypatch, repo, seen0, "run-o",
                                    brief="B0")
    tb._review(cfg, stages, audit, build)
    sec0 = next(s for s in seen0 if s["role"] == "security_reviewer")
    model = select_reviewer_models(build=build, config=cfg)[Role.SECURITY_REVIEWER].model
    key = roles_mod.conversation_key(Role.SECURITY_REVIEWER, model, VerdictOut, sec0["identity"],
                                     instructions=roles_mod.role_instructions(
                                         Role.SECURITY_REVIEWER, cfg))
    store = tmp_path / "runs" / "run-o" / "conversations"
    (store / key.hex).mkdir(parents=True)
    (store / key.hex / "plan.json").write_text(json.dumps(
        {"key": key.hex, "status": "completed", "answer": {"verdict": "pass", "reasoning": "r",
                                                           "checked": ["app.py"]}}))
    cfg1, stages1, audit1 = rt._stages(config, tmp_path, monkeypatch, repo, [], "run-r",
                                       resumed_from="run-o", brief="B1", was="B0")
    tb._review(cfg1, stages1, audit1, build)
    [said] = [n for n in resume_lineage.notes_for(store, key.hex) if "correction turn" in n]
    assert "A16 (tied to no criterion) withdrawn" in said and "matched nothing" not in said


# ------------------------------------------------------------------ the escalation's facts

# Checks that the escalation facts carry Research's searches from the resumed origin,
# with who made them, as untrusted, but not a reviewer's own, and the incomplete check.
def test_the_escalation_is_given_the_run_s_search_evidence_and_who_found_it(tmp_path):
    from harness.record import escalation_facts
    from harness.research.records import ResearchLog
    from harness.research.search import Hit, SearchResult

    runs = tmp_path / "runs"
    origin, run = runs / "run-origin", runs / "run-resumed"
    for d, start in ((origin, {"event": "run_start"}),
                     (run, {"event": "run_start", "resumed_from": "run-origin"})):
        d.mkdir(parents=True)
        (d / "audit.jsonl").write_text(json.dumps({**start, "run_id": d.name}) + "\n")
    log = ResearchLog(origin, "research", role="rnd_compare")
    log.add_search(SearchResult(query="acme-slugs 4.2.0 release", backend="stand-in",
                                hits=(Hit(title="acme-slugs 4.2.0", url="https://example.test/a"),),
                                cost_usd=0.0),
                   connection="claude-code", via="helper", citations=["https://example.test/a"])
    ResearchLog(origin, "security-reviewer", role="security_reviewer", independent=True
                ).add_search(SearchResult(query="reviewer's own", backend="stand-in",
                                          hits=(Hit(title="r", url="https://example.test/r"),),
                                          cost_usd=0.0), connection="claude-code", via="own")
    with (run / "audit.jsonl").open("a") as f:
        f.write(json.dumps({"event": "dependency_check", "round": 1, "candidate_id": "c",
                            "outcome": "incomplete", "risk": "low", "when": "baseline",
                            "specs": ["added acme-slugs ==4.2.0"],
                            "unknown_packages": ["acme-slugs==4.2.0"]}) + "\n")
    facts = escalation_facts.facts(run / "audit.jsonl")
    [s] = facts["web_evidence"]["searches"]
    assert s["by"] == "Research" and s["in_run"] == "run-origin"
    assert s["query"] == "acme-slugs 4.2.0 release" and s["citations"] == ["https://example.test/a"]
    assert "untrusted" in facts["web_evidence"]["note"]
    [d] = facts["dependency_checks"]
    assert d["outcome"] == "incomplete" and d["could_not_verify"] == ["acme-slugs==4.2.0"]
    assert escalation_facts.facts(tmp_path / "none" / "audit.jsonl").get("web_evidence") is None


# Checks that a resumed run's dependency check evidence includes the origin's Research
# searches.
def test_a_resumed_check_is_given_the_searches_of_the_run_it_continues(tmp_path):
    from harness.research import dependency_search
    from harness.research.records import ResearchLog
    from harness.research.search import Hit, SearchResult

    runs = tmp_path / "runs"
    origin, run = runs / "run-origin", runs / "run-resumed"
    for d, start in ((origin, {"event": "run_start"}),
                     (run, {"event": "run_start", "resumed_from": "run-origin"})):
        d.mkdir(parents=True)
        (d / "audit.jsonl").write_text(json.dumps({**start, "run_id": d.name}) + "\n")
    ResearchLog(origin, "research", role="rnd_compare").add_search(
        SearchResult(query="acme-slugs 4.2.0 release", backend="stand-in",
                     hits=(Hit(title="acme-slugs 4.2.0", url="https://example.test/a"),),
                     cost_usd=0.0), connection="claude-code", via="helper")
    said = "\n".join(dependency_search.evidence_lines(run, ["acme-slugs"]))
    assert "acme-slugs 4.2.0 release" in said and "untrusted" in said


# Checks that browser_now returns this run's result for the reviewed diff and None
# otherwise.
def test_the_browser_result_the_words_are_read_from_is_this_run_s(tmp_path):
    from tests.review_gate import test_review_takeup_after_turn as rt

    h = rt._hooks(tmp_path)
    assert h.browser_now("d1") is None
    now = rt._after()
    h.results["candidate-a-b7"] = [now]
    assert h.browser_now("d1") is now and h.browser_now("other") is None


# Checks that the dependency check's message carries freshly fenced evidence each time
# while its identity stays the same.
def test_the_check_is_the_same_call_each_time_its_evidence_is_given(config, tmp_path, monkeypatch):
    from harness.research.records import ResearchLog
    from harness.research.search import Hit, SearchResult

    audit = AuditLog(tmp_path / "runs", "run-x")
    ResearchLog(audit.dir, "research", role="rnd_compare").add_search(
        SearchResult(query="acme-slugs 4.2.0 release", backend="stand-in",
                     hits=(Hit(title="acme-slugs 4.2.0", url="https://example.test/a"),),
                     cost_usd=0.0), connection="claude-code", via="helper")
    seen: list = []

    # Stand-in _chained_call: records the message and identity, answers approved.
    async def chained(**kw):
        seen.append((kw["message"], kw.get("identity")))
        return DependencyOut(**APPROVED), SimpleNamespace(id="x")

    monkeypatch.setattr(sdk_stages, "_chained_call", chained)
    for _ in range(2):
        asyncio.run(sdk_stages.check_dependencies(
            diff=Diff(patch=ADDED, files=("requirements.txt",), lines_changed=1), config=config,
            config_path=Path("config/pipeline.yaml"), audit=audit))
    (m1, i1), (m2, i2) = seen
    assert "acme-slugs 4.2.0 release" in m1 and m1 != m2       # its evidence, freshly fenced
    assert i1 == i2 and "<marker>" in i1
