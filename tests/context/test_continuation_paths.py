# tests/context/test_continuation_paths.py
# Purpose: Checks the continuation paths of a loop run and the check before each goes on
#   (harness/context/continuity.py, harness/context/brief.py): fresh sessions per milestone,
#   a model change on the agent's chain, and a restart from an origin run.
# Used by: pytest (scripts/run_tests.py collects it).
# Long-horizon sessions: three milestones, each in a fresh session of the pinned Claude Code
#   (stand-in Anthropic) after a checkpoint, each brief carrying the same constraints. A
#   model change: the next chain entry gets the brief built from a checkpoint and the
#   previous model's own account, labelled; a state that lost a constraint is refused before
#   anything is sent. A restart: the origin's last state is adopted and checked; a damaged
#   bundle, record, protected copy or changed constraint refuses the continuation.

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from harness.context import brief as briefs
from harness.context import continuity
from harness.loop import state as st
from harness.models import Role

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
C1 = {"id": "C1", "text": "no third-party dependencies", "source": "ticket", "check": "mechanical",
      "since_version": 1}
C2 = {"id": "C2", "text": "storage stays JSON Lines", "source": "ticket", "check": "mechanical",
      "since_version": 1}
SCOPE = {"sha256": "b" * 64, "constraints": [C1, C2],
         "requirements": [{"id": f"AC{i}"} for i in (1, 2, 3)]}


# Audit log stand-in that keeps the events recorded to it.
class Audit:
    # Starts with no events.
    def __init__(self):
        self.events = []

    # Keeps ev.
    def record(self, ev):
        self.events.append(ev)

    # Returns: the kept events whose EVENT is name.
    def of(self, name):
        return [e for e in self.events if e.EVENT == name]

    # Returns: the EVENT names of the kept events, in order.
    def names(self):
        return [e.EVENT for e in self.events]


# Writes the first loop state of run: ticket T-7, constraints C1 and C2, three open criteria
#   and bounds; extra passes further st.initial arguments.
# Returns: the state document.
def start_state(run: Path, **extra) -> dict:
    doc = st.initial(
        run_id=run.name, root_run_id=run.name,
        goal={"ticket_id": "T-7", "title": "notes-cli", "ticket_sha256": "a" * 64,
              "summary": "A notes CLI with add, list and search."},
        scope={"accepted_sha256": "b" * 64, "requirements": ["AC1", "AC2", "AC3"]},
        constraints=[C1, C2], protected={"manifest_sha256": "c" * 64, "paths": []},
        permissions={"network": "none"},
        workflow={"phases": ["long-horizon"], "phase": "long-horizon", "state": "increment"},
        ledger={"accepted_sha256": "b" * 64, "items": [
            {"id": f"AC{i}", "text": t, "kind": "criterion", "required": True, "status": "open"}
            for i, t in ((1, "add a note"), (2, "list notes"), (3, "search notes"))],
            "findings": [], "next_actions": [{"id": "N1", "requirement_ids": ["AC1"],
                                              "brief": "implement add"}]},
        bounds={"limits": {"iterations": 6, "requests": 600}, "used": {"iterations": 0,
                                                                       "requests": 0}},
        **extra)
    st.write(run, doc, "start")
    return doc


# ------------------------------------------------------------------ 1. long-horizon sessions

from tests.subscriptions.test_claude_runtime import (  # noqa: F401
    lift_claude_relay,
    world,
)
from tests.support.claude_standin import (
    answer_schema,
    minimal,
    needs_claude_code,
)


# Checks that three milestones run in three conversations and runtime threads, each
#   session_continued follows a session_change checkpoint and passes every continuity check,
#   every brief carries the first brief's constraint section verbatim, later briefs know
#   what was verified, and each brief is stored by its digest.
@pytest.mark.toolchain
@needs_claude_code()
def test_three_milestones_each_in_a_fresh_session_with_the_same_constraints(world, tmp_path):  # noqa: F811
    from harness.agents import schemas
    from harness.config import ModelSpec, load_config
    from harness.subscription import plan_role

    run = tmp_path / "runs" / "run-lh"
    run.mkdir(parents=True)
    start_state(run)
    audit = Audit()
    sent: list[str] = []

    # Stand-in provider answer: records the first user message and returns a structured
    #   builder answer.
    # Returns: the scripted reply.
    def reply(body, n):
        first = next(m for m in body["messages"] if m["role"] == "user")
        sent.append(json.dumps(first["content"]))
        return {"structured": minimal(answer_schema(body), value={
            "implemented": True, "what_changed": f"milestone {len(sent)}", "test_added": "none"})}

    world.reply = reply
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    (tmp_path / "ws").mkdir()
    threads, convs, prepared = [], [], []
    previous = ("", "")
    for m, ac in (("M1", "AC1"), ("M2", "AC2"), ("M3", "AC3")):
        p = continuity.prepare_session(
            run, audit, ticket_id="T-7", agent="builder-a", role=Role.BUILDER,
            assignment={"text": f"Implement milestone {m}.", "focus": [ac], "milestone": m,
                        "schema": "BuilderOut"},
            reason="milestone", from_conversation=previous[0], from_thread=previous[1],
            scope=SCOPE, ticket_sha256="a" * 64)
        assert p.validated, p.checks
        prepared.append(p)
        out, conv = asyncio.run(plan_role.run_role_on_plan(
            role=Role.BUILDER, spec=ModelSpec(model="anthropic/claude-sonnet-5",
                                              api_key_env="ANTHROPIC_API_KEY"),
            message=p.text, response_schema=schemas.BuilderOut, config=config,
            config_path=CONFIG, workspace=tmp_path / "ws", hook_log=tmp_path / "hooks.jsonl",
            provider="claude-code", resume_dir=run / "conversations"))
        assert out is not None
        threads.append(conv.thread_id)
        convs.append(conv.id.hex)
        previous = (conv.id.hex, conv.thread_id)
        # The milestone verified (as the loop's judge would record it): the
        # next session starts from that state.
        latest = st.latest(run)
        items = [{**i, "status": "verified", "verified": {"by": "haskap:tests"}}
                 if i["id"] == ac else i for i in latest["ledger"]["items"]]
        continuity.checkpoint(run, audit, ticket_id="T-7", reason="milestone",
                              ledger={**latest["ledger"], "items": items})
    # Three sessions: three conversations and three runtime threads.
    assert len(set(threads)) == 3 and len(set(convs)) == 3
    # Each session_continued follows its own state_checkpoint (session_change).
    names = [(e.EVENT, getattr(e, "reason", "")) for e in audit.events]
    for i, ev in enumerate(audit.of("session_continued")):
        before = names[:names.index(("session_continued", ev.reason), 0) + 1] if i == 0 else names
        assert ("state_checkpoint", "session_change") in before
        assert ev.validated and {c["name"] for c in ev.checks} == set(continuity.CHECKS)
        assert ev.checkpoint_version == prepared[i].version
    order = [n for n, _ in names if n in ("state_checkpoint", "session_continued")]
    assert order[:2] == ["state_checkpoint", "session_continued"]
    # What each builder call received: the brief, whose constraint section is
    # the first one's, verbatim, in milestone 2 and 3 as in 1.
    assert len(sent) == 3
    texts = ["\n".join(b.get("text", "") for b in json.loads(s) if isinstance(b, dict))
             if s.startswith("[") else json.loads(s) for s in sent]
    sections = [probes.constraints_of(t) for t in texts]
    assert sections[0] and "C1: no third-party dependencies" in sections[0]
    assert sections[1] == sections[0] and sections[2] == sections[0]
    # And the later ones know what was verified.
    assert "AC1: verified by haskap:tests" in texts[2]
    assert all((run / "loop" / "briefs" / f"{p.sha256}.txt").read_text() == p.text
               for p in prepared)


# ------------------------------------------------------------------ 2. a model change

from tests.execution.test_chain_execution import (  # noqa: F401
    OPUS,
    SONNET,
    _worktree,
    apis,
    connected,
    kimi_api,
)
from tests.support import chain_world as cw
from tests.support import probes
from tests.support.chain_world import agent, definition, entry


# Checks that when the first chain entry fails after partial work, the next entry's first
#   message holds the scope, the constraints verbatim, the assignment and then the labelled
#   previous model's account, after a before_handoff checkpoint and a validated
#   handoff_supplied event.
@pytest.mark.toolchain
def test_the_next_entry_gets_the_brief_and_the_previous_models_account(
        tmp_path, config, monkeypatch, kimi_api, apis, connected):  # noqa: F811
    from harness.agents.schemas import BuilderOut

    wt = _worktree(tmp_path)
    w = cw.ChainWorld(tmp_path, config, definition({"builder-a": agent(
        "builder", entry("anthropic", SONNET), entry("anthropic", OPUS))}), monkeypatch)
    start_state(w.run_dir)
    apis.replies["anthropic"] = [{"tool": "terminal",
                                  "args": {"command": "echo partial > partial.txt"}}]
    apis.fail["anthropic/claude-sonnet-5"] = cw.overloaded()
    apis.default["anthropic"] = {"tool": "finish", "args": {
        "message": "done", "implemented": True, "what_changed": "finished it"}}
    audit = Audit()
    token = continuity.ACTIVE.set(continuity.LoopCall(
        run_dir=w.run_dir, audit=audit, ticket_id="T-7", agent="builder-a", role=Role.BUILDER,
        assignment={"text": "Implement milestone M1.", "focus": ["AC1"]}, scope=SCOPE))
    try:
        out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                        message="Add notes.", workspace=wt.path)
    finally:
        continuity.ACTIVE.reset(token)
    assert out is not None and out.implemented
    [hop] = w.transitions()
    assert hop["to_model"] == OPUS
    last = apis.posts("anthropic")[-1]["body"]
    first_user = next(m for m in last["messages"] if m["role"] == "user")["content"]
    text = first_user if isinstance(first_user, str) else " ".join(
        b.get("text", "") for b in first_user if isinstance(b, dict))
    # The brief: scope, the constraints verbatim, the assignment; then the
    # previous model's own account, labelled, and the task.
    assert "ACCEPTED SCOPE" in text and "- C1: no third-party dependencies" in text
    assert "Implement milestone M1." in text and "Add notes." in text
    assert continuity.PREVIOUS_ACCOUNT in text
    assert text.index("CONSTRAINTS") < text.index(continuity.PREVIOUS_ACCOUNT)
    # A checkpoint before it, then the handoff, checked.
    names = audit.names()
    assert names.index("state_checkpoint") < names.index("handoff_supplied")
    [cp] = audit.of("state_checkpoint")
    assert cp.reason == "before_handoff"
    [h] = audit.of("handoff_supplied")
    assert h.validated and all(c["ok"] for c in h.checks)
    assert (h.from_model, h.to_model) == (SONNET.split("/", 1)[-1] if "/" not in
                                          hop["from_model"] else hop["from_model"], OPUS)
    assert h.state_version == cp.version and h.brief_sha256
    [sup] = audit.of("context_supplied")
    assert sup.kind == "handoff" and sup.included["constraints"] == ["C1", "C2"]


# Checks that handoff_message raises ContinuityRefused when the latest state no longer
#   carries C1 verbatim, records a handoff_supplied event that fails only the constraints
#   check, and supplies nothing.
def test_a_handoff_from_a_state_that_lost_a_constraint_is_refused(tmp_path):
    run = tmp_path / "run-x"
    start_state(run)
    # The state's constraint was rewritten (a defect): C1 no longer verbatim.
    st.write(run, st.advance(st.latest(run), constraints=[{**C1, "text": "few dependencies"}, C2]),
             "transition")
    audit = Audit()
    token = continuity.ACTIVE.set(continuity.LoopCall(
        run_dir=run, audit=audit, ticket_id="T-7", agent="builder-a", role=Role.BUILDER,
        assignment="Implement M1.", scope=SCOPE))
    try:
        with pytest.raises(continuity.ContinuityRefused) as refused:
            continuity.handoff_message("Add notes.", "- did things", from_model="a", from_route="x",
                                       to_model="b", to_route="y")
    finally:
        continuity.ACTIVE.reset(token)
    assert "constraints" in str(refused.value)
    [h] = audit.of("handoff_supplied")
    assert not h.validated
    assert [c["name"] for c in h.checks if not c["ok"]] == ["constraints"]
    assert not audit.of("context_supplied"), "nothing was supplied"


# ------------------------------------------------------------------ 3. a restart

# Creates an origin run with a candidate bundle and its index, a protected evaluator copy, a
#   frozen scope and a second state that names the candidate.
# Returns: the origin run directory.
def _origin_with_work(tmp_path: Path) -> Path:
    origin = tmp_path / "runs" / "run-origin"
    origin.mkdir(parents=True)
    bundle = origin / "working-state" / "builder-a-r1.bundle"
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"synthetic bundle bytes\n")
    import hashlib

    sha = hashlib.sha256(bundle.read_bytes()).hexdigest()
    (origin / "working-state" / "index.jsonl").write_text(json.dumps(
        {"kind": "candidate", "commit": "1" * 40, "bundle": bundle.name, "bundle_sha256": sha,
         "candidate_id": "a", "round": 1}) + "\n")
    pristine = origin / "loop" / "protected"
    pristine.mkdir(parents=True)
    ev = b"print('evaluator')\n"
    ev_sha = hashlib.sha256(ev).hexdigest()
    (pristine / ev_sha).write_bytes(ev)
    scope = {**SCOPE, "protected": [{"path": "bench/evaluate.py", "sha256": ev_sha}]}
    (origin / "loop" / "scope.json").write_text(json.dumps(scope))
    start_state(origin)
    st.write(origin, st.advance(st.latest(origin), artifacts={
        "current": {"candidate_id": "a", "commit": "1" * 40, "bundle_sha256": sha},
        "best": {}, "environment": {"run_env_lock_sha256": "e" * 64}}), "milestone")
    return origin


# Checks that restore adopts the origin's last state (version 3, resumed from run-origin,
#   constraints unchanged) with every check passing and records a validated context_restored
#   event.
def test_a_restart_restores_the_last_state_and_confirms_it(tmp_path):
    origin = _origin_with_work(tmp_path)
    scope = json.loads((origin / "loop" / "scope.json").read_text())
    new = tmp_path / "runs" / "run-new"
    new.mkdir()
    audit = Audit()
    cur, checks = continuity.restore(new, origin, audit, ticket_id="T-7", run_id="run-new",
                                     scope=scope, ticket_sha256="a" * 64)
    assert cur is not None and all(c["ok"] for c in checks), checks
    assert {c["name"] for c in checks} == set(continuity.CHECKS)
    assert cur["version"] == 3 and cur["resumed_from"]["run_id"] == "run-origin"
    assert [c["text"] for c in cur["constraints"]] == [C1["text"], C2["text"]]
    [ev] = audit.of("context_restored")
    assert ev.validated and ev.origin_run_id == "run-origin" and ev.state_version == 3


# Checks that restore refuses a copy of the origin with a changed bundle, a state file
#   edited in place, a consistently rewritten constraint, or an edited protected copy,
#   failing exactly the matching check, and that the refusal says Haskap could not confirm
#   the state.
@pytest.mark.parametrize("damage", ["bundle", "constraint_in_file", "constraint_rewritten",
                                    "pristine_copy"])
def test_a_restart_from_damaged_records_is_refused(tmp_path, damage):
    origin = _origin_with_work(tmp_path)
    copy = tmp_path / "runs" / "run-copy"
    shutil.copytree(origin, copy)
    scope = json.loads((copy / "loop" / "scope.json").read_text())
    if damage == "bundle":
        (copy / "working-state" / "builder-a-r1.bundle").write_bytes(b"something else\n")
    elif damage == "constraint_in_file":
        last = copy / "state" / "v000002.json"
        last.write_text(last.read_text().replace(C1["text"], "few dependencies"))
    elif damage == "constraint_rewritten":
        # A state chain written anew with the constraint changed: consistent in
        # itself, not with the scope frozen at the start.
        st.write(copy, st.advance(st.latest(copy), constraints=[
            {**C1, "text": "few dependencies"}, C2]), "transition")
    else:
        (copy / "loop" / "protected" / scope["protected"][0]["sha256"]).write_bytes(b"edited\n")
    new = tmp_path / "runs" / "run-new"
    new.mkdir()
    audit = Audit()
    cur, checks = continuity.restore(new, copy, audit, ticket_id="T-7", run_id="run-new",
                                     dirs=[new, copy], scope=scope, ticket_sha256="a" * 64)
    assert cur is None
    [ev] = audit.of("context_restored")
    assert ev.validated is False and not all(c["ok"] for c in checks)
    failed = {c["name"] for c in checks if not c["ok"]}
    assert failed == {"bundle": {"artifacts"}, "constraint_in_file": {"state"},
                      "constraint_rewritten": {"constraints"},
                      "pristine_copy": {"protected"}}[damage]
    assert "Haskap could not confirm" in continuity.refusal(checks)


# Checks that a long state's brief keeps every constraint and criterion in full, points to
#   run_records for the findings it leaves out, and that removing a constraint line fails
#   validate_brief.
def test_a_brief_never_cuts_scope_or_constraints():
    long_findings = [{"id": f"F{i}", "detector": "placeholder", "requirement_ids": ["AC1"],
                      "detail": "x" * 400, "open": True} for i in range(80)]
    state = {"version": 9, "goal": {"ticket_id": "T-7", "summary": "s"},
             "constraints": [C1, C2, {"id": "C3", "text": "y" * 3000}],
             "ledger": {"items": [{"id": f"AC{i}", "text": "t" * 300, "required": True}
                                  for i in range(40)], "findings": long_findings},
             "bounds": {"limits": {"iterations": 6}, "used": {"iterations": 2}}}
    text, manifest = briefs.build(state, {"text": "do it", "focus": ["AC1"]})
    assert briefs.validate_brief(text, state) == []
    assert "y" * 3000 in text and all(f"- AC{i} [" in text for i in range(40))
    assert "more not shown: run_records" in text
    assert "4 of 6 left" in text and manifest["constraints"] == ["C1", "C2", "C3"]
    assert briefs.validate_brief(text.replace("- C2: storage stays JSON Lines", ""), state) == [
        "constraint C2 is not in the brief verbatim"]
