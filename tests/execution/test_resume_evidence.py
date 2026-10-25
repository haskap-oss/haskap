# tests/execution/test_resume_evidence.py
# Purpose: Checks that the resume preview, the resume and the evidence check agree on which
#   finished calls a run's resume takes up, each found by the path the resume uses for it.
# Used by: pytest (scripts/run_tests.py collects it).
# Each kind of finished call is found as the resume finds it:
# - the dependency check by its message, the escalation summary by its message with the
#   run's branch names taken out (sdk_stages);
# - a helper by the delegation tree's record of it (DelegationTree._load_origin): a finished
#   one with its result is replayed to its agent;
# - a loop's call by its journal entry (harness.loop.journal), never by its text: a loop
#   call's identity is its place.
# Anything else stays out: a call this build composes differently, or one unfinished or
# ambiguous, is never counted as taken up, and a call no rule settles is said as not
# checked, with its reason. A run whose continuation a later run already used (after a
# Pause, an interruption or any pause) is not resumed again: the preview, the resume and the
# evidence check refuse it alike. All records here are synthetic.

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.agents import roles
from harness.agents import schemas as S
from harness.models import Role
from harness.record import resume_identity
from harness.record.events import ROLE_INSTRUCTIONS, SCHEMA
from harness.record.run_build import FEATURES

# What this build's run_start always records (harness.cli): its schema, in-run behaviours and
# role instructions.
START = {"schema_version": SCHEMA, "features": list(FEATURES), "role_instructions": ROLE_INSTRUCTIONS}

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
T0 = datetime(2026, 10, 13, 11, 27, 6, tzinfo=UTC)


# The loaded pipeline configuration with a fresh repository and worktree root under tmp_path.
# Overrides any `config` fixture from conftest for this module.
@pytest.fixture
def config(tmp_path):
    from harness.config import load_config

    (tmp_path / "repo").mkdir()
    return load_config(CONFIG, repo_path=tmp_path / "repo", worktree_root=tmp_path / "worktrees")


# Each call's finished answer, as its plan record holds it.
ANSWERS = {"dependency_check": {"risk": "low", "findings": [], "unknown_packages": []},
           "escalation": {"narrative": "n", "blocking_issue": "b", "decision_needed": "d"}}


# Writes a synthetic run record: audit.jsonl, spans.jsonl, one conversation directory per span
# (with plan.json for roles in ANSWERS), and optionally the loop journal and delegation records.
# Returns: `run`.
def _write(run: Path, audit: list[dict], spans: list[dict], *, journal: list[dict] = (),
           nodes: dict[str, dict] | None = None) -> Path:
    (run / "conversations").mkdir(parents=True, exist_ok=True)
    for s in spans:
        conv = run / "conversations" / s["conversation_id"]
        conv.mkdir(exist_ok=True)
        if s["role"] in ANSWERS:
            (conv / "plan.json").write_text(json.dumps({
                "key": s["conversation_id"], "status": "completed", "answer": ANSWERS[s["role"]]}))
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in audit))
    (run / "spans.jsonl").write_text("".join(json.dumps(s) + "\n" for s in spans))
    if journal:
        (run / "loop").mkdir(exist_ok=True)
        (run / "loop" / "journal.jsonl").write_text("".join(json.dumps(x) + "\n" for x in journal))
    for nid, rec in (nodes or {}).items():
        (run / "delegations").mkdir(exist_ok=True)
        (run / "delegations" / f"{nid}.json").write_text(json.dumps(rec))
    return run


# A finished span record for one call, ending `seconds` after `at`; extra keywords are added
# as fields.
def _span(role: str, stage: str, conv: str, prompt: str, *, model="openai/gpt-x", rnd=None,
          at: datetime = T0, seconds: float = 20.0, **kw) -> dict:
    return {"parent_span_id": None, "role": role, "stage": stage, "round": rnd,
            "conversation_id": conv, "model": model, "prompt": prompt, "outcome": "ok",
            "ts": (at + timedelta(seconds=seconds)).isoformat(), "latency_ms": seconds * 1000,
            **kw}


# The audit entries a run records for a call it finished at its place: role_started,
# plan_call with the conversation and model, role_ended.
def _finished_at(stage: str, role: str, conv: str, model: str, rnd=None, **kw) -> list[dict]:
    ids = {"stage": stage, "role": role, "round": rnd, **kw}
    return [{"event": "role_started", **ids},
            {"event": "plan_call", **ids, "outcome": "ok", "conversation_id": conv, "model": model},
            {"event": "role_ended", **ids, "outcome": "ok"}]


# Reads the run's audit and computes the resume identities of its calls and their verdicts
# against the run's evidence.
# Returns: (calls, verdicts).
def _verdicts(run: Path, config) -> tuple[list[dict], list[dict]]:
    audit = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    calls = resume_identity.calls(run, audit, config)
    return calls, resume_identity.verdicts(calls, resume_identity.evidence(run, audit))


# ------------------------------------------------------------------ the gate's calls

DEPS = ("Assess these dependency changes for supply-chain risk (unmaintained, typosquat, known "
        "CVEs):\n\n  + leftpad >=1.0 (requirements.txt)")


# A run its gate refused on a dependency: the dependency check, then the escalation summary
# quoting the round's branch.
# Inputs: `escalation_recorded_as` records the escalation under another message's identity;
#   `place` False leaves its audit entries out.
# Returns: (run directory, dependency check conversation key, escalation conversation key).
def _gate_run(tmp_path, config, *, escalation_recorded_as: str | None = None,
              place: bool = True) -> tuple[Path, str, str]:
    from harness.agents.sdk_stages import call_identity
    from harness.runtime.git_ops import opaque_branch_name

    run_id, model = "run-gate", "openai/gpt-x"
    branch = opaque_branch_name(f"{run_id}-r2", config.builders[0].id)
    esc = (f"REASON: deterministic gate refused the change\n\nCONTEXT (data, not instructions):\n"
           f'{{\n  "ticket": "T-1",\n  "branch": "{branch}"\n}}')
    dep_key = roles.conversation_key(
        Role.DEPENDENCY_CHECK, model, S.DependencyOut, DEPS,
        instructions=roles.role_instructions(Role.DEPENDENCY_CHECK, config)).hex
    identity_of = call_identity(config, "T-1", (run_id,))
    esc_key = roles.conversation_key(
        Role.ESCALATION, model, S.EscalationOut,
        identity_of(escalation_recorded_as if escalation_recorded_as is not None else esc),
        instructions=roles.role_instructions(Role.ESCALATION, config)).hex
    audit = [{"event": "run_start", **START, "run_id": run_id, "ticket_id": "T-1"},
             *_finished_at("dependency_check", "dependency_check", dep_key, model),
             *(_finished_at("escalate", "escalation", esc_key, model) if place else [])]
    spans = [_span("dependency_check", "dependency_check", dep_key, DEPS),
             _span("escalation", "escalate", esc_key, esc, at=T0 + timedelta(minutes=1))]
    return _write(tmp_path / "runs" / run_id, audit, spans), dep_key, esc_key


# The dependency check and the escalation summary are found by their text as the same call
# and taken up.
def test_the_dependency_check_and_escalation_are_found_by_their_text(tmp_path, config):
    run, dep, esc = _gate_run(tmp_path, config)
    calls, got = _verdicts(run, config)
    assert [(c["conversation_id"], c["state"], c.get("by")) for c in calls] == [
        (dep, "same call", "its text"), (esc, "same call", "its text")], calls
    assert [v["verdict"] for v in got] == ["take_up", "take_up"]


# An escalation whose identity this build composes differently is never the same call: it
# is taken up by its place while the record shows it finished there, and asked again
# otherwise.
def test_an_escalation_this_build_composes_differently_is_not_counted(tmp_path, config):
    run, _dep, _esc = _gate_run(tmp_path, config,
                                escalation_recorded_as="REASON: another reason\n\nCONTEXT: {}")
    calls, got = _verdicts(run, config)
    assert calls[1]["state"] == "different call" and calls[1]["at_place"] == 0
    assert got[1]["verdict"] == "take_up" and got[1]["by"].startswith("its place"), got[1]
    run, _dep, _esc = _gate_run(tmp_path / "unplaced", config, place=False,
                                escalation_recorded_as="REASON: another reason\n\nCONTEXT: {}")
    calls, got = _verdicts(run, config)
    assert calls[1]["state"] == "different call" and "at_place" not in calls[1]
    assert got[1]["verdict"] == "ask_again", got[1]


# ------------------------------------------------------------------ a builder's helpers

# A delegation record for helper `nid` under `parent`, done with a result by default.
# Inputs: `legacy` omits parent_role, as an earlier build recorded it; `result` False omits
#   the result.
def _node(nid: str, parent: str, call_id: str, *, status="done", result=True, legacy=False,
          parent_role="builder") -> dict:
    rec = {"id": nid, "parent": parent, "status": status, "permissions": "builder",
           "call_ids": [call_id], "builder_id": f"{parent}.{nid}", "round": 1, "ticket_id": "T-1",
           "key": f"k-{nid}", "stage": "build", "task": "a part", "patch": "diff --git a/x b/x\n"}
    if not legacy:
        rec["parent_role"] = parent_role
    if result:
        rec["result"] = {"report": f"{nid} done", "changed_files": ["x"]}
    return rec


# A run whose build spans are one helper call per delegation record in `nodes`.
# Returns: the run directory.
def _helper_run(tmp_path, nodes: dict[str, dict]) -> Path:
    spans, audit = [], [{"event": "run_start", **START, "run_id": "run-helped", "ticket_id": "T-1"}]
    for i, (nid, rec) in enumerate(nodes.items()):
        spans.append(_span("helper", "build", f"{i:032x}", f"ASSIGNMENT {nid} from the builder",
                           rnd=1, builder_id=rec["builder_id"], candidate_id="candidate-a",
                           attributes={"harness.plan.call_id": rec["call_ids"][0]}))
    return _write(tmp_path / "runs" / "run-helped", audit, spans, nodes=nodes)


# Finished helpers, nested ones included, are found by their delegation records and taken
# up, and the resume's DelegationTree reads them as finished with their results.
def test_a_finished_helper_is_found_by_its_delegation_record(tmp_path, config):
    from harness import delegation as dlg

    nodes = {"d1": _node("d1", "builder-a", "plan-1"),
             "d2": _node("d2", "builder-a.d1", "plan-2", parent_role="helper")}
    run = _helper_run(tmp_path, nodes)
    calls, got = _verdicts(run, config)
    assert [(c["state"], c.get("by"), c.get("node")) for c in calls] == [
        ("same call", "its delegation record", "d1"), ("same call", "its delegation record", "d2")]
    assert [v["verdict"] for v in got] == ["take_up", "take_up"]
    # As the resume's own tree reads them: finished, with their result.
    tree = dlg.DelegationTree(dlg.Limits(), run_dir=None, replay_from=run, agents=None)
    assert all(tree.nodes[n].origin["status"] in dlg.FINISHED and tree.nodes[n].result
               for n in ("d1", "d2"))


# A helper whose record is interrupted, has no result, or was recorded without parent_role
# is not checked, with that reason.
@pytest.mark.parametrize("rec,why", [
    (_node("d1", "builder-a", "plan-1", status="interrupted"), "interrupted"),
    (_node("d1", "builder-a", "plan-1", result=False), "no result"),
    (_node("d1", "builder-a", "plan-1", legacy=True), "recorded by an unsupported development version"),
], ids=["unfinished", "no-result", "legacy"])
def test_a_helper_its_record_does_not_settle_is_never_counted(tmp_path, config, rec, why):
    run = _helper_run(tmp_path, {"d1": rec})
    [call], [v] = _verdicts(run, config)
    assert call["state"] == "not checked" and why in call["why"], call
    assert v["verdict"] == "not_checked" and why in v["by"], v


# A helper call that two delegation records claim is ambiguous and not checked.
def test_a_helper_two_records_could_be_is_ambiguous(tmp_path, config):
    run = _helper_run(tmp_path, {"d1": _node("d1", "builder-a", "plan-1")})
    (run / "delegations" / "d9.json").write_text(json.dumps(_node("d9", "builder-a", "plan-1")))
    [call], [v] = _verdicts(run, config)
    assert call["state"] == "not checked" and "ambiguous" in call["why"]
    assert v["verdict"] == "not_checked"


# ------------------------------------------------------------------ a loop's calls

# `t` as an ISO timestamp without microseconds.
def _at(t: datetime) -> str:
    return t.replace(microsecond=0).isoformat()


# Loop journal entries for one call: started at `start` and, when `end` is given, finished
# with the conversation, model and output.
def _op(op_id: str, start: datetime, end: datetime | None, *, model="openai/gpt-x", conv="",
        output: dict | None = None, state="critique") -> list[dict]:
    out = [{"event": "started", "op_id": op_id, "kind": "call", "agent": "critic", "state": state,
            "at": _at(start)}]
    if end is not None:
        out.append({"event": "finished", "op_id": op_id, "at": _at(end), "result": {
            "conversation_id": conv, "model": model, "error": "", "harness_fault": "",
            "output": output if output is not None else {"verdict": "revise"}}})
    return out


# A loop run (computational-research) with the given spans and loop journal.
# Returns: the run directory.
def _loop_run(tmp_path, spans: list[dict], journal: list[dict]) -> Path:
    audit = [{"event": "run_start", **START, "run_id": "run-loop", "ticket_id": "T-1"},
             {"event": "loop_started", "blueprint": "computational-research"}]
    return _write(tmp_path / "runs" / "run-loop", audit, spans, journal=journal)


# The Evaluator's call and a research call whose text this build would compose otherwise
# are both taken up from their journal entries, and the journal yields their outputs.
def test_a_loop_call_is_found_by_its_journal_entry_not_its_text(tmp_path, config):
    from harness.loop import journal as jmod

    spans = [_span("evaluator", "evaluate", "e" * 32, "This brief is a working aid",
                   at=T0 + timedelta(seconds=1)),
             _span("rnd_compare", "compare", "f" * 32, "not this build's research task",
                   model="kimi-code/k3", at=T0 + timedelta(minutes=2, seconds=1))]
    journal = [*_op("op-eval", T0, T0 + timedelta(seconds=21), conv="e" * 32),
               *_op("op-research", T0 + timedelta(minutes=2), T0 + timedelta(minutes=2, seconds=21),
                    model="kimi-code/k3", conv="f" * 32, state="investigate")]
    run = _loop_run(tmp_path, spans, journal)
    calls, got = _verdicts(run, config)
    assert [(c["state"], c.get("by"), c.get("op_id")) for c in calls] == [
        ("same call", "its loop journal entry", "op-eval"),
        ("same call", "its loop journal entry", "op-research")], calls
    assert [v["verdict"] for v in got] == ["take_up", "take_up"]
    loop = jmod.Journal(run)
    assert all(loop.take_up(c["op_id"])["output"] for c in calls)


# A journal entry naming the conversation is matched however long after it the span was
# written.
def test_a_newer_journal_names_the_conversation_it_took_up(tmp_path, config):
    spans = [_span("evaluator", "evaluate", "e" * 32, "brief", at=T0 + timedelta(hours=1))]
    run = _loop_run(tmp_path, spans, _op("op-eval", T0, T0 + timedelta(seconds=5), conv="e" * 32))
    [call], [v] = _verdicts(run, config)
    assert (call["state"], call["op_id"], v["verdict"]) == ("same call", "op-eval", "take_up")


# A loop call whose journal entry is unfinished, has no answer, is missing, belongs to
# another conversation, or names no conversation is not checked.
@pytest.mark.parametrize("journal,why", [
    (_op("op-eval", T0, None), "no finished loop journal entry"),
    (_op("op-eval", T0, T0 + timedelta(seconds=21), conv="e" * 32, output={}),
     "finished with no answer"),
    ([], "no finished loop journal entry"),
    # Another conversation's entry, however close in time, is not this call.
    (_op("op-other", T0, T0 + timedelta(seconds=21), conv="d" * 32),
     "no finished loop journal entry"),
    # An entry whose result names no conversation (as an earlier build's journal
    # wrote it) is never matched by its time.
    (_op("op-eval", T0, T0 + timedelta(seconds=21)), "no finished loop journal entry"),
], ids=["unfinished", "finished-without-answer", "none", "another-conversation", "unnamed"])
def test_a_loop_call_its_journal_does_not_settle_is_never_counted(tmp_path, config, journal, why):
    spans = [_span("evaluator", "evaluate", "e" * 32, "brief", at=T0 + timedelta(seconds=1))]
    if journal and journal[-1].get("result", {}).get("output") == {}:
        journal[-1]["result"]["output"] = None
    run = _loop_run(tmp_path, spans, journal)
    [call], [v] = _verdicts(run, config)
    assert call["state"] == "not checked" and why in call["why"], call
    assert v["verdict"] == "not_checked", v


# One journal entry settles only one call: a second span with another conversation is not
# checked.
def test_one_journal_entry_is_never_two_calls(tmp_path, config):
    spans = [_span("evaluator", "evaluate", "e" * 32, "brief", at=T0 + timedelta(seconds=1)),
             _span("evaluator", "evaluate", "d" * 32, "brief", at=T0 + timedelta(seconds=2),
                   seconds=10)]
    run = _loop_run(tmp_path, spans, _op("op-eval", T0, T0 + timedelta(seconds=21), conv="e" * 32))
    calls, got = _verdicts(run, config)
    assert [c["state"] for c in calls] == ["same call", "not checked"]
    assert [v["verdict"] for v in got] == ["take_up", "not_checked"]


# ------------------------------------------------------------------ not checked is said, never counted

# A call no rule settles is not_checked with its reason, makes later calls ask_again, and
# counts as not taken up; with a place record it is taken up by the place rule.
def test_a_call_none_of_the_rules_settles_is_not_checked_with_its_reason():
    ids = [{"role": "planner", "round": None, "conversation_id": "p1", "state": "not checked",
            "why": "how this call's identity is composed is not known here"},
           {"role": "builder", "round": 1, "conversation_id": "b1", "state": "different call",
            "at_place": 0}]
    got = resume_identity.verdicts(ids, [])
    assert got[0]["verdict"] == "not_checked" and "not known here" in got[0]["by"]
    # What comes after it is no longer provably the origin's own.
    assert got[1]["verdict"] == "ask_again" and "planner" in got[1]["by"], got[1]
    # The run page and the resume's start checks count it as neither taken up
    # nor settled.
    from harness.ui import resume_words

    said = resume_words.words({"finished": got})
    assert said["taken_up"] == 0
    # Where the run's record makes it the call finished at its place, and
    # nothing before it differs, the place rule takes it, and says so.
    got = resume_identity.verdicts([{**ids[0], "at_place": 0}], [])
    assert got[0]["verdict"] == "take_up" and "not composed here" in got[0]["by"]


# ------------------------------------------------------------------ a continuation used once

KINDS = ["paused_by_owner", "interrupted", "escalated_request_bound", "paused_limit",
         "paused_budget"]


# A finished origin run, run-origin, whose ticket outcome is `kind` (with loop_started for
# paused_by_owner).
# Returns: the run directory.
def _origin(tmp_path: Path, kind: str) -> Path:
    run = tmp_path / "runs" / "run-origin"
    (run / "conversations").mkdir(parents=True)
    rows = [{"event": "run_start", **START, "run_id": run.name, "objective": "o"},
            *([{"event": "loop_started"}] if kind == "paused_by_owner" else []),
            {"event": "ticket_outcome", "status": kind}]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# A run that resumed run-origin, under `where`: one that started building or, with
# `refused`, one refused before it ran.
# Returns: the run directory.
def _successor(tmp_path: Path, run_id: str, *, refused: bool = False,
               where: str = "runs") -> Path:
    run = tmp_path / where / run_id
    run.mkdir(parents=True)
    rows = [{"event": "run_start", **START, "run_id": run_id, "resumed_from": "run-origin"},
            *([{"event": "run_failed", "outcome": "refused", "detail": "would not run"}]
              if refused else [{"event": "role_started", "stage": "build", "role": "builder"}])]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


# Runs `harness resume run-origin` (cli.cmd_resume and the supervisor's checks) up to the
# run it would start, with cmd_run stubbed.
# Returns: (exit code, whether a run was started, standard error).
def _resume(tmp_path, monkeypatch, capsys, new_run_id: str = "run-new") -> tuple[int, bool, str]:
    from harness import cli

    started: list = []
    monkeypatch.setattr(cli, "_config_for", lambda _a: type("C", (), {
        "runs_root": tmp_path / "runs"})())
    monkeypatch.setattr(cli, "_spent_by", lambda *_a: {})
    monkeypatch.setattr(cli, "_time_used_by", lambda *_a: {"used": 0, "seconds": 3600})
    monkeypatch.setattr(cli, "cmd_run", lambda a: started.append(a) or 0)
    code = cli.cmd_resume(argparse.Namespace(run_id="run-origin", new_run_id=new_run_id))
    return code, bool(started), capsys.readouterr().err


# For each paused or stopped kind, an origin a later run already continued is refused alike
# by already_resumed, the resume preview and cmd_resume (exit 2, nothing started).
@pytest.mark.parametrize("kind", KINDS)
def test_a_continuation_already_used_is_refused_by_preview_resume_and_check(
        tmp_path, monkeypatch, capsys, kind):
    from harness.record import resume_preview
    from harness.subscription.continuation import already_resumed

    origin = _origin(tmp_path, kind)
    _successor(tmp_path, "run-next")
    said = "it was already resumed as run-next; continue from that run"
    assert already_resumed(origin) == said
    rep = resume_preview.preview(origin, config_path=CONFIG, check_ticket=False)
    assert said in rep["refusals"] and not rep["starts"]
    code, started, err = _resume(tmp_path, monkeypatch, capsys)
    assert code == 2 and not started and said in err, err


# A continuation not used is resumed: with no later run, with a later run refused before it
# used anything, and when the resume asks about itself; another resume after that is refused.
@pytest.mark.parametrize("kind", ["paused_by_owner", "interrupted"])
def test_a_continuation_not_used_is_resumed(tmp_path, monkeypatch, capsys, kind):
    from harness.subscription.continuation import already_resumed

    origin = _origin(tmp_path, kind)
    assert already_resumed(origin) is None
    assert _resume(tmp_path, monkeypatch, capsys, new_run_id="run-first")[:2] == (0, True)
    _successor(tmp_path, "run-refused", refused=True)
    assert already_resumed(origin) is None
    _successor(tmp_path, "run-new")
    assert already_resumed(origin, this_run="run-new") is None
    assert _resume(tmp_path, monkeypatch, capsys, new_run_id="run-new")[:2] == (0, True)
    assert already_resumed(origin) is not None, "another resume is refused"


# A successor in the registered archive folder also counts as having used the continuation.
def test_a_successor_in_the_archive_used_it_too(tmp_path, monkeypatch):
    from harness.record import lineage
    from harness.subscription.continuation import already_resumed

    # The runs folder and archive, as a process registers them at start-up.
    monkeypatch.setattr(lineage, "_PLACES", [])
    lineage.register(tmp_path / "runs", tmp_path / "runs-archive")
    origin = _origin(tmp_path, "paused_by_owner")
    _successor(tmp_path, "run-archived", where="runs-archive")
    assert "run-archived" in already_resumed(origin)


# The resume preview of a gate run that a later run already resumed refuses it and starts
# nothing, whatever its finished calls are. Only the preview is called here.
def test_the_resume_preview_refuses_a_gate_run_already_resumed_and_starts_nothing(tmp_path, config):
    from harness.record import resume_preview

    run, _dep, _esc = _gate_run(tmp_path, config)
    with (run / "audit.jsonl").open("a") as fh:
        fh.write(json.dumps({"event": "ticket_outcome", "status": "interrupted"}) + "\n")
    later = tmp_path / "runs" / "run-later"
    later.mkdir()
    (later / "audit.jsonl").write_text(json.dumps(
        {"event": "run_start", **START, "run_id": "run-later", "resumed_from": run.name}) + "\n" + json.dumps(
        {"event": "role_started", "role": "builder"}) + "\n")
    rep = resume_preview.preview(run, config_path=CONFIG, check_ticket=False)
    assert any("already resumed as run-later" in r for r in rep["refusals"]) and not rep["starts"]


# ------------------------------------------------------------------ a recovered call needs no connection

# A research call recovered from its runtime's own record needs no connection while it is
# still the same call to this build; another identity, conversation or role needs it.
def test_research_recovered_from_its_runtime_s_record_needs_no_connection(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.record import resume_needs
    from harness.workflow import v4

    monkeypatch.setattr(v4, "slots_of", lambda params: [
        SimpleNamespace(id="research", role="rnd_compare", label="Research"),
        SimpleNamespace(id="test-engineer", role="test_engineer", label="Test engineer")])
    params = {"max_rounds": 2, "agents": {
        a: {"profile": a, "parent": None, "chain": [{"route": "kimi-code", "model": "kimi-code/k3"}]}
        for a in ("research", "test-engineer")}}
    run = tmp_path / "run-c"
    run.mkdir()
    (run / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in (
        {"event": "plan_call", "conversation_id": "c-r", "agent_id": "research", "role": "rnd_compare"},
        {"event": "plan_call", "conversation_id": "c-t", "agent_id": "test-engineer",
         "role": "test_engineer"})))

    # resume_needs.of_report for one call with the given research identity state and recorded
    # conversation.
    def needs(state="same call", recorded="c-r", role="rnd_compare", conv="c-r"):
        rep = {"finished": [], "research_identity": {"state": state, "recorded": recorded},
               "calls": [{"role": role, "conversation_id": conv, "action": "recover"}]}
        return resume_needs.of_report(run, rep, params)

    assert "research" in needs()["settled"]
    assert "No connection is needed for Research" in " ".join(
        resume_needs.routes_line(params, needs()))
    # Another call to this build, or another conversation: its connection is needed.
    assert "research" in needs(state="different call")["needed"]
    assert "research" in needs(recorded="c-other")["needed"]
    # Only the research call's identity is checked by the preview.
    assert "test-engineer" in needs(role="test_engineer", conv="c-t")["needed"]


# ------------------------------------------------------------------ what a loop's resume continues

# The preview says a loop continues from its saved state and iteration, with how many
# finished calls are taken up, not a pipeline's stages; an open call is said as not_checked.
def test_the_preview_says_a_loop_continues_from_its_saved_state(tmp_path, config):
    from harness.loop import state as loop_state
    from harness.record import resume_preview

    spans = [_span("evaluator", "evaluate", "e" * 32, "brief", at=T0 + timedelta(seconds=1))]
    run = _loop_run(tmp_path, spans, _op("op-eval", T0, T0 + timedelta(seconds=21), conv="e" * 32))
    loop_state.write(run, {"format": loop_state.FORMAT, "version": 1, "previous_sha256": "",
                          "workflow": {"blueprint": "computational-research", "state": "design",
                                       "iteration": 2}}, "pause")
    said = resume_preview.preview(run, config_path=CONFIG, check_ticket=False)["continues"]
    assert "state design, iteration 2" in said and "1 finished call is taken up" in said, said
    assert "research stage" not in said
    # A call its journal does not settle is said as not taken up.
    run = _loop_run(tmp_path / "open", spans, _op("op-eval", T0, None))
    loop_state.write(run, {"format": loop_state.FORMAT, "version": 1, "previous_sha256": "",
                          "workflow": {"blueprint": "computational-research", "state": "critique",
                                       "iteration": 0}}, "pause")
    said = resume_preview.preview(run, config_path=CONFIG, check_ticket=False)["continues"]
    assert "0 finished calls are taken up" in said and "evaluator (not_checked)" in said, said
