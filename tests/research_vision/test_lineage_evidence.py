# tests/research_vision/test_lineage_evidence.py
# Purpose: Checks the required-search evidence gate across a resume's lineage, and the
#   dependency check's own per-call search allowance.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The lineage: run-c resumes run-b, which resumed run-a; research searched in
# run-a, run-b took its answer up without a search of its own. The gate counts
# the lineage's searches, so a taken-up answer whose lineage searched with
# results is never continued (evidence_gate.lineage_dirs). The preview foresees
# any continuation by the same rule (evidence_gate.continues_on_take_up in
# resume_identity.evidence_continued), and what follows it is said as asked
# again. The dependency check makes at most search_cap.PER_CALL searches per
# call, checked before dispatch. The calls go through the real
# sdk_stages.run_traced_role, plan_role.replayed_answer, roles.origin_key and
# resume_notes.Watch; the provider boundary (_chained_call) is a stand-in that
# makes plan_role's own decision on a taken-up answer. Synthetic records only;
# nothing is sent.

from __future__ import annotations

import asyncio
import json
import typing
import uuid
from pathlib import Path

import pytest

from harness.agents import resume_lineage, resume_notes, roles, sdk_stages
from harness.agents.schemas import CompareOut, DependencyOut, SynthesisOut
from harness.models import Role
from harness.record import events, resume_identity
from harness.record.audit import AuditLog
from harness.research import evidence_gate
from harness.research import run as research_run
from harness.research import tools as research_tools
from harness.research.records import ResearchLog
from harness.subscription import plan_role, search_cap
from tests.research_vision import test_search_enforcement as se

world = se.world            # the fixture, by name

ASK = {"rnd_compare": "Produce exactly three approaches for: give notes a slug.",
       "synthesizer": "Choose between the candidates of round 1.",
       "dependency_check": "Assess these dependency changes: + acme-slugs ==4.2.0"}
STAGE = {"rnd_compare": "compare", "synthesizer": "synthesize",
         "dependency_check": "dependency_check"}
SCHEMA = {"rnd_compare": CompareOut, "synthesizer": SynthesisOut,
          "dependency_check": DependencyOut}
ANSWER = {"rnd_compare": {"approaches": []},
          "synthesizer": {"action": "select", "rationale": "the only eligible one",
                          "selected_branch": "harness/run-a-r1/x"},
          "dependency_check": {"risk": "low", "findings": [], "unverified": [],
                               "notes": ["no advisory found; not proof of none"]}}


# Creates run_dir with a run_start record naming resumed_from.
def _start(run_dir: Path, resumed_from: str = "") -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "audit.jsonl").open("a") as f:
        f.write(json.dumps({"event": "run_start", "run_id": run_dir.name,
                            "resumed_from": resumed_from}) + "\n")


# Writes a finished plan record of role's call under store, keyed as the real
# conversation key, marked as taken up by its text when copy_of is set.
# Returns: The record's key in hex.
def _record(cfg, store: Path, role: str, *, copy_of: str = "") -> str:
    r = Role(role)
    key = roles.conversation_key(r, cfg.roles[r].model, SCHEMA[role], ASK[role],
                                 instructions=roles.role_instructions(r, cfg))
    d = store / key.hex
    d.mkdir(parents=True, exist_ok=True)
    rec = {"status": "completed", "answer": ANSWER[role], "key": key.hex, "role": role}
    if copy_of:
        rec.update(recorded_key=key.hex, **{resume_lineage.TAKEN_BY: "text"})
    (d / plan_role.RECORD).write_text(json.dumps(rec))
    return key.hex


# Builds the three-run lineage: run-a (research searched there when searched), run-b
# (resumed it, every call taken up, a research finding but no search), and the name of
# run-c, which resumes run-b.
# Returns: The runs root and the three run directories.
def _lineage(world, *, searched: bool) -> dict:
    runs = world["tmp"] / "runs"
    cfg = world["cfg"]
    # run-c's name is its own: a resumed run counts the places it took up by
    # its id, for the process (resume_notes.Watch).
    a, b, c = runs / "run-a", runs / "run-b", runs / f"run-c{uuid.uuid4().hex[:8]}"
    _start(a)
    _start(b, "run-a")
    if searched:
        se._search_row(a)
    ResearchLog(b, agent="rnd_compare")._write("finding", {"finding": "f"})
    for role in ASK:
        _record(cfg, a / "conversations", role)
        hexid = _record(cfg, b / "conversations", role, copy_of="run-a")
        # run-b's account of the call at its place (resume_notes.Watch reads it).
        with (b / "audit.jsonl").open("a") as f:
            for row in ({"event": "plan_call", "stage": STAGE[role], "role": role,
                         "ticket_id": "T-1", "outcome": "replayed", "conversation_id": hexid,
                         "model": cfg.roles[Role(role)].model},
                        {"event": "role_ended", "stage": STAGE[role], "role": role,
                         "ticket_id": "T-1", "outcome": "replayed"}):
                f.write(json.dumps(row) + "\n")
    return {"runs": runs, "a": a, "b": b, "c": c}


# Stand-in conversation record returned by the boundary.
class _Conv:
    agent = None
    id = "stand-in"


# Runs run-c's resume of run-b: each call in ASK through the real run_traced_role with
# the boundary stand-in in place of _chained_call.
# Returns: ((role, "taken up", "continued" or "asked") per call, run-c's AuditLog, the
#   exception the calls ended with or None).
def _resume(world, shape: dict, definition: dict) -> tuple[list, AuditLog, BaseException | None]:
    cfg = world["cfg"]
    made: list[tuple[str, str]] = []
    audit = AuditLog(shape["runs"], shape["c"].name)
    audit.record(events.RunStart(objective="", ticket_path="", config="c.yaml",
                                 resumed_from="run-b"))

    # Stand-in provider boundary: takes up the recorded answer unless plan_role's
    # follow-up check asks to continue, in which case it notes the continuation and
    # records a search.
    # Returns: (the answer, a _Conv).
    async def boundary(**kw):
        role, spec, schema = kw["role"], kw["spec"], kw["response_schema"]
        told = roles.role_instructions(role, cfg)
        key = roles.conversation_key(role, spec.model, schema, kw["message"], instructions=told)
        rf, own = kw.get("replay_from"), kw.get("resume_dir")
        found = roles.origin_key(rf, role, spec.model, schema, kw["message"], instructions=told)
        got = plan_role.replayed_answer(schema, rf, own, key, found)
        fu = kw.get("followup")
        # plan_role's decision on a taken-up answer: the caller's check.
        more = (roles.ask_followup(fu, got, None) if got is not None and fu is not None
                and getattr(fu, "on_replay", True) else None)
        if got is not None and not more:
            kw["replayed_sink"].append(True)
            made.append((role.value, "taken up"))
            return got, _Conv()
        if more:
            resume_lineage.note(rf, found.hex, resume_lineage.continued(fu))
            # The continued turn searches.
            se._search_row(shape["c"], agent=role.value)
        made.append((role.value, "continued" if more else "asked"))
        return (got if got is not None else DependencyOut(risk="low")), _Conv()

    research = se._research(world, definition, run_dir=shape["c"])
    err = None

    # Runs each call in ASK with run-c's research setup installed.
    async def go():
        tok = research_run.RESEARCH.set(research)
        try:
            for role, message in ASK.items():
                await sdk_stages.run_traced_role(
                    stage=STAGE[role],
                    tracer=None, ledger=None, run_id=shape["c"].name, audit=audit,
                    ticket_id="T-1",
                    role=Role(role), spec=cfg.roles[Role(role)], message=message,
                    response_schema=SCHEMA[role], config=cfg,
                    config_path=Path("config/pipeline.yaml"),
                    replay_from=shape["b"] / "conversations",
                    resume_dir=shape["c"] / "conversations")
        finally:
            research_run.RESEARCH.reset(tok)

    sdk_stages._chained_call, real = boundary, sdk_stages._chained_call
    try:
        asyncio.run(go())
    except BaseException as exc:  # noqa: BLE001 - how it ended is the point
        err = exc
    finally:
        sdk_stages._chained_call = real
    return made, audit, err


# When research searched earlier in the lineage, run-c takes every call up, continuing
# none and asking none again, and writes no limitation record.
def test_three_run_lineage_takes_research_up_and_asks_nothing_again(world):
    shape = _lineage(world, searched=True)
    d = se._definition(world, search_required=True)
    made, audit, err = _resume(world, shape, d)
    assert err is None, err
    # Research's lineage searched: nothing is continued or asked again.
    assert made == [("rnd_compare", "taken up"), ("synthesizer", "taken up"),
                    ("dependency_check", "taken up")]
    rows = audit.entries()
    assert not [r for r in rows if r["event"] == "resume_take_up"
                and resume_lineage.CONTINUED_HEAD in str(r.get("detail"))]
    # Nothing that follows research is a different input.
    assert not [w for w in resume_notes.diverged(audit) if "rnd_compare" in w]
    # The gate's limitation record is not written: the lineage had the search.
    assert not [r for r in ResearchLog(shape["c"], agent="rnd_compare").entries()
                if r.get("kind") == "limitation"]


# With and without research's earlier search, the preview's verdict on research matches
# what the runtime did, and the call after a continued one is said as asked again.
def test_the_preview_and_the_resume_agree_on_a_continuation(world):
    for searched in (True, False):
        world["tmp"] = world["tmp"] / ("with" if searched else "without")
        shape = _lineage(world, searched=searched)
        d = se._definition(world, search_required=True)
        made, _audit, err = _resume(world, shape, d)
        rows = [{"role": r, "round": 1 if r == "synthesizer" else None,
                 "conversation_id": r, "state": "same call", "by": resume_identity.BY_TEXT}
                for r in ("rnd_compare", "synthesizer")]
        rows = resume_identity.evidence_continued(shape["b"], rows, d)
        verdict = {v["role"]: v["verdict"] for v in resume_identity.verdicts(rows, [])}
        runtime = dict(made)
        if searched:
            assert runtime["rnd_compare"] == "taken up" and err is None
            assert verdict == {"rnd_compare": "take_up", "synthesizer": "take_up"}
        else:
            assert runtime["rnd_compare"] == "continued" and err is None
            assert verdict == {"rnd_compare": "take_up_then_continue",
                               "synthesizer": "ask_again"}


# The continuation note on research's record names the search the task needs, not a
# delegation correction.
def test_continued_record_names_the_search_not_the_delegation_correction(world):
    shape = _lineage(world, searched=False)
    d = se._definition(world, search_required=True)
    _made, _audit, _err = _resume(world, shape, d)
    key = next(p.name for p in (shape["b"] / "conversations").iterdir()
               if json.loads((p / plan_role.RECORD).read_text())["role"] == "rnd_compare")
    said = resume_lineage.continued_note(resume_lineage.notes_for(shape["b"] / "conversations", key))
    assert "the search the task needs" in said and "delegation" not in said


# lineage_dirs follows resumed_from from run-c back to run-a.
def test_lineage_dirs_follow_resumed_from(tmp_path):
    runs = tmp_path / "runs"
    _start(runs / "run-a")
    _start(runs / "run-b", "run-a")
    _start(runs / "run-c", "run-b")
    got = evidence_gate.lineage_dirs(runs / "run-c", runs / "run-b")
    assert [p.name for p in got] == ["run-c", "run-b", "run-a"]


# ---------------------------------------------------------- search allowance

# Returns: A ResearchSetup for role with a stand-in search policy and backend, its log
#   in the current test's directory, and the role's per-call cap.
def _setup(role: str, left: int = 20):
    counter = type("C", (), {"left": left, "count": lambda self, n: 0, "token": "t",
                             "take": lambda self: True, "limit": 20})()
    policy = type("P", (), {"own_grant": lambda self, c: left, "counter": counter,
                            "route_meta": lambda self, c: {},
                            "backend_for": lambda self, c, **k: (_Backend(), {})})()
    setup = research_tools.ResearchSetup(
        log=ResearchLog(Path(world_dir[0]), agent=role), charge=lambda *a: None,
        permit=lambda *a: None, web=frozenset({"web_search"}), policy=policy,
        per_call=search_cap.per_call(role))
    return setup


# Stand-in search backend that records each query sent and returns one hit at no cost.
class _Backend:
    name = "stand-in"
    label = "stand-in"
    max_cost_usd = 0.0
    sent: typing.ClassVar[list] = []

    # Records query and returns one stand-in hit.
    def search(self, query, limit):
        from harness.research.search import Hit, SearchResult

        _Backend.sent.append(query)
        return SearchResult(query=query, hits=(Hit(title="t", url="https://example.org",
                                                   snippet="s"),), backend="stand-in",
                            cost_usd=0.0)


world_dir: list = []


# Function-scoped fixture: records tmp_path as the directory _setup logs to.
# Returns: tmp_path.
@pytest.fixture
def run_dir(tmp_path):
    world_dir[:] = [tmp_path]
    return tmp_path


# The dependency check's native search grant is its per-call cap of two, a third is
# refused before dispatch, a backup entry gets nothing more, and other roles have no
# per-call cap.
def test_the_dependency_check_gets_two_searches_per_call_on_its_own_runtime(run_dir):
    setup = _setup("dependency_check")
    handle = research_tools.install(setup)
    try:
        derived, cap = research_tools.native_grant(handle, "claude-code")
        assert cap == search_cap.PER_CALL["dependency_check"] == 2
        # Its session's allowance is that cap: a third search is refused
        # before it is dispatched.
        allowance = search_cap.Allowance(cap)
        assert [allowance.start(str(i)) for i in range(3)] == [True, True, False]
        for q in ("a", "b"):
            research_tools.note_native(derived, {"type": "webSearch", "query": q,
                                                 "status": "completed",
                                                 "action": {"query": q}}, "claude-code")
        # A backup entry of the same call has nothing left on its own runtime.
        assert research_tools.native_grant(handle, "claude-code")[1] is None
    finally:
        research_tools.uninstall(handle)
    # Other roles keep the run's limit only.
    assert research_tools.ResearchSetup.__dataclass_fields__["per_call"].default is None
    assert search_cap.per_call("rnd_compare") is None


# Haskap's web search tool sends two of the dependency check's three searches and
# records the third as a limit failure, not sent.
def test_haskap_web_search_refuses_the_third_search_unsent(run_dir):
    from harness.research.tools import HaskapWebSearchAction, WebSearchExecutor

    _Backend.sent = []
    setup = _setup("dependency_check")
    run = WebSearchExecutor(setup)
    for q in ("acme-slugs release", "acme-slugs advisory", "acme-slugs again"):
        run(HaskapWebSearchAction(query=q))
    assert _Backend.sent == ["acme-slugs release", "acme-slugs advisory"]
    rows = setup.log.entries()
    failed = [r for r in rows if r.get("kind") == "failure"]
    assert len(failed) == 1 and failed[0]["failure"] == "limit"
    assert failed[0]["usage"]["sent"] is False


# The run's research installs the per-call cap of two for the dependency check and none
# for research.
def test_the_allowance_is_given_to_the_check_s_call_by_the_run(world):
    d = se._definition(world)
    research = se._research(world, d)
    handle, _ctx = research.install(web=frozenset({"web_search"}), label="dependency_check",
                                    stage="dependency_check", role="dependency_check",
                                    ledger=None)
    try:
        assert research_tools._setup(handle).per_call.cap == 2
    finally:
        research_tools.uninstall(handle)
    handle, _ctx = research.install(web=frozenset({"web_search"}), label="rnd_compare",
                                    stage="compare", role="rnd_compare", ledger=None)
    try:
        assert research_tools._setup(handle).per_call is None
    finally:
        research_tools.uninstall(handle)


# Run-c's take-up record of research says it was continued in its own thread for the
# search the task needs.
def test_the_run_s_record_says_the_continuation_was_for_the_search(world):
    shape = _lineage(world, searched=False)
    d = se._definition(world, search_required=True)
    _made, audit, _err = _resume(world, shape, d)
    said = [r for r in audit.entries() if r["event"] == "resume_take_up"
            and r.get("agent_role") == "rnd_compare"]
    assert said and "then continued in its own thread" in said[0]["detail"]
    assert "the search the task needs" in said[0]["detail"]


# resume_preview._identities applies the continuation rule: research is taken up, or
# taken up then continued with the next call asked again.
def test_the_preview_composes_the_continuation_into_its_verdicts(world, monkeypatch):
    from harness.record import resume_preview

    for searched in (True, False):
        world["tmp"] = world["tmp"] / ("p-with" if searched else "p-without")
        shape = _lineage(world, searched=searched)
        d = se._definition(world, search_required=True)
        rows = [{"role": "rnd_compare", "round": None, "conversation_id": "r",
                 "state": "same call", "by": resume_identity.BY_TEXT},
                {"role": "builder", "round": 1, "conversation_id": "b", "state": "same call",
                 "by": resume_identity.BY_TEXT}]
        monkeypatch.setattr(resume_identity, "calls", lambda *a, _r=rows: [dict(x) for x in _r])
        monkeypatch.setattr(resume_identity, "lineage_calls", lambda *a: [])
        monkeypatch.setattr(resume_preview, "_config", lambda *a: world["cfg"])
        from harness.workflow import definition as wf

        monkeypatch.setattr(wf, "compile_config", lambda _d, config, _p: config)
        got = resume_preview._identities(shape["b"], [{"event": "run_start"}],
                                         Path("config/pipeline.yaml"), d)
        assert "not checked" not in str(got["call_identities"]), got["call_identities"]
        verdict = {v["role"]: v["verdict"] for v in got["finished"]}
        assert verdict == ({"rnd_compare": "take_up", "builder": "take_up"} if searched else
                           {"rnd_compare": "take_up_then_continue", "builder": "ask_again"})


# The preview identifies a dependency check call by its stable identity, which differs
# from the raw message.
def test_the_preview_reads_the_dependency_check_by_its_stable_identity():
    from harness.research import dependency_search

    msg = ("Assess these dependency changes:\n\n----- untrusted content 1a2b3c4d5e -----\nx\n"
           "----- end untrusted content 1a2b3c4d5e -----" + dependency_search.BRIEF)
    span = {"role": "dependency_check", "prompt": msg, "round": None}
    assert resume_identity._identity(span, [], lambda t: t) == dependency_search.stable(msg)
    assert dependency_search.stable(msg) != msg
