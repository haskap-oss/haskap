# tests/execution/test_request_bound.py
# Purpose: Checks that an agent using its whole request bound pauses the run with its work saved
#   (escalated_request_bound), is resumable and reported as a pause, and is never a Haskap fault.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_request_limit_recovery.py
#   imports Run, _bound_stop, _hooks, _paused_run, _repo and _ticket;
#   tests/ui/test_token_pause_words.py imports GLM_FLASH, Run, _hooks, _repo and _ticket;
#   tests/ui/test_phone_layout.py, test_request_bound_page.py and test_token_pause_endings.py
#   import _paused_run; tests/ui/test_protected_activity_page.py, test_search_backend_ui.py and
#   test_search_ui.py import Run.
# The run's records reproduce a test engineer that, on its GLM Coding Plan backup through the
# pinned Claude Code, used all 40 requests. Checked here: on API keys an agent at its step bound
# pauses the run and no backup of its chain is asked; the stop is recorded with a checkpoint of
# its partial work, which a resumed run puts back and goes on from (continue_origin); the run
# page offers Resume, post-run checks excuse only what was not reached, and the troubleshooting
# report names the agent, the model and the bound with what the requests were spent on.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from harness.agents import chain
from harness.runtime import confine
from harness.subscription import classify, plan_role
from tests.support import chain_world as cw
from tests.support import provider_standin
from tests.support.chain_world import agent, definition, entry

SONNET, GPT = "anthropic/claude-sonnet-5", "openai/gpt-5.6-terra"
GLM_FLASH = "glm-coding/glm-5.3-flash"
KIMI_HS = "kimi-code/kimi-for-coding-highspeed"
SPEND = {"usd": 0.294433, "usd_ceiling": 36.0, "tokens": 79978,
         "usd_by_stage": {"compare": 0.294433}, "usd_by_role": {"rnd_compare": 0.294433},
         "usd_by_builder": {}}


# ------------------------------------------------------------------ the chain, on API keys

# Provides the stand-in provider APIs (chain_world.Apis) for one test and closes them after.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Creates a repository under tmp_path/copy and a worktree of it on a harness run branch.
# Returns: git_ops.create_worktree's result.
def _worktree(tmp_path):
    from harness.runtime import git_ops

    repo = _repo(tmp_path / "copy")
    return git_ops.create_worktree(repo=repo, root=repo / ".haskap-worktrees",
                                   branch="harness/run-chain/bbbbbbbbbb", base_ref="HEAD")


# Creates a git repository at `repo` with one committed app.py on main.
# Returns: repo.
def _repo(repo: Path) -> Path:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("print('hi')\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base"],
                   cwd=repo, check=True, capture_output=True)
    return repo


# An API agent at its own step bound (the SDK's MaxIterationsReached) pauses: its paid backup is
# never asked despite an approved allowance, its work is kept, and the stop carries the
# requests against the bound.
def test_an_agent_at_its_step_bound_pauses_and_no_backup_is_asked(tmp_path, config, monkeypatch, apis):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from harness.runtime import provider_keys

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])
    wt = _worktree(tmp_path)
    w = cw.ChainWorld(tmp_path, config.model_copy(update={"max_iterations_per_agent": 3}),
                      definition({"builder-a": agent("builder", entry("anthropic", SONNET),
                                                     entry("openai", GPT))}, allowance=True),
                      monkeypatch)
    # Every reply is another terminal command, as an agent retrying an install would send.
    apis.replies["anthropic"] = [{"tool": "terminal", "args": {"command": f"echo try {i} >> pip.log"}}
                                 for i in range(8)]

    with pytest.raises(plan_role.RequestBoundReached) as stop:
        w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
               message="Add notes.", workspace=wt.path)

    s = stop.value
    assert (s.failure.kind, s.failure.code) == (classify.BOUND, "MaxIterationsReached")
    assert chain.cause_of(s.failure) is None, "not a reason to leave the entry"
    assert apis.posts("openai") == [], "the paid backup was never asked"
    assert w.transitions() == [] and w.events("chain_exhausted") == []
    assert (s.requests, s.bound) == (3, 3) and s.role == "builder"
    assert len(apis.posts("anthropic")) == 3
    assert (wt.path / "pip.log").read_text().count("try") == 3, "what it did is kept"
    ended = w.events("role_ended")
    assert ended[-1]["outcome"] == "paused" and "MaxIterationsReached" in ended[-1]["detail"]
    extra = s.checkpoint_extra()
    assert extra["kind"] == "request_bound" and extra["bound_setting"] == "max_iterations_per_agent"


# ------------------------------------------------------------------ the test engineer's stop, recorded

# Stand-in for a plan call's conversation: the provider, model, thread, bound and requests the
# stop carries.
class _Plan:
    # Sets the GLM Coding Plan flash model, a fixed thread id, the bound and the requests used.
    def __init__(self, requests: int, bound: int):
        self.provider, self.model, self.model_ref = "glm-coding", "glm-5.3-flash", GLM_FLASH
        self.thread_id, self.bound = "7bb7c178-baa9-4ac0-8c30-640812656512", bound
        self.usage = {"requests": requests}


# Builds the RequestBoundReached that plan_role._raise_for raises for Claude Code's
# error_max_turns report ("Reached maximum number of turns (40)") on the GLM Coding Plan, for
# the test engineer at test_design.
# Returns: the exception (not raised).
def _bound_stop(requests=40, bound=40):
    from harness.models import Role
    from harness.subscription import claude_runtime

    result = claude_runtime.TurnResult(turn_id="t", status="failed")
    result.error = {"code": "error_max_turns", "message": "Reached maximum number of turns (40)"}
    failure = claude_runtime.failure_of(result, "glm-coding")
    assert failure.kind == classify.BOUND
    with pytest.raises(plan_role.RequestBoundReached) as got:
        plan_role._raise_for(failure, _Plan(requests, bound), "msg", Role.TEST_ENGINEER,
                             "test_design")
    return got.value


# Writes a run directory shaped like the paused run's records: run_start on creation, then by
# method the research charge, the Kimi plan refusal and the move to the GLM backup, the
# backup's paused call with 43 tool calls in hooks.jsonl, and the run end.
class Run:
    # Creates the audit log for root/run_id and records run_start (resumed_from when given).
    def __init__(self, root: Path, run_id: str, *, resumed_from: str = ""):
        from harness.record import events
        from harness.record.audit import AuditLog

        self.root, self.run_id, self.dir = root, run_id, root / run_id
        self.audit = AuditLog(root, run_id)
        self.audit.record(events.RunStart(objective="o", ticket_path="t.md", config="c.yaml",
                                          mode="trial", resumed_from=resumed_from,
                                          tool_confinement=confine.abi(),
                                          role_instructions=events.ROLE_INSTRUCTIONS))

    # Records billing routes, the plan with T-1, the charged research call, the test engineer's
    # Kimi Code call refused as model_unsupported and the chain's switch to the GLM Coding Plan.
    def research_and_refusal(self):
        from harness.record import events

        a = self.audit
        a.record(events.BillingRoutes(policy="subscription_first", provider="anthropic",
                                      fallback_usd=40.0, fallback_on=[], kimi_via="signin",
                                      plan_roles=[["test_engineer", GLM_FLASH],
                                                  ["test_engineer", KIMI_HS]]))
        a.record(events.Plan(tickets=[{"id": "T-1", "problem": "p", "expected_files": [],
                                       "definition_of_done": "d"}], ticket_path="t.md"))
        a.record(events.TicketValidated(ticket_id="T-1"))
        a.record(events.RoleStarted(stage="compare", role="rnd_compare", ticket_id="T-1"))
        a.record(events.CallDispatched(call_id="call-r", stage="compare", role="rnd_compare",
                                       model="kimi/kimi-k3", ticket_id="T-1", ceiling_usd=1.0,
                                       overshoot_usd=0.1, hold_usd=1.1, basis="estimated"))
        a.record(events.CallCharged(call_id="call-r", stage="compare", role="rnd_compare",
                                    calculated_usd=0.29, tokens=79978, requests=1, outcome="ok"))
        a.record(events.RoleEnded(stage="compare", role="rnd_compare", outcome="ok", detail="",
                                  ticket_id="T-1"))
        a.record(events.RoleStarted(stage="test_design", role="test_engineer", ticket_id="T-1"))
        a.record(events.PlanCall(call_id="plan-k", conversation_id="629f0a83", stage="test_design",
                                 role="test_engineer", model=KIMI_HS, provider="kimi-code-signin",
                                 thread_id="s1", outcome="error", requests=2,
                                 failure="model_unsupported", ticket_id="T-1", route="kimi-code",
                                 agent_id="test-engineer", entry_index=0))
        a.record(events.RoleEnded(stage="test_design", role="test_engineer", outcome="error",
                                  detail="Model or capability not available on this plan",
                                  ticket_id="T-1"))
        a.record(events.ChainTransition(
            agent_id="test-engineer", profile="test-engineer", role="test_engineer",
            stage="test_design", from_index=0, from_route="kimi-code", from_model=KIMI_HS,
            to_index=1, to_route="glm-coding", to_model=GLM_FLASH, outcome="switched",
            cause={"class": "unavailable", "kind": "model_unsupported", "code": "kimi_plan_access",
                   "label": "Model not included", "reset_at": None, "confirmed": True},
            constraints={}, allowance_admitted=None, ticket_id="T-1"))
        a.record(events.RoleStarted(stage="test_design", role="test_engineer", ticket_id="T-1"))

    # Records the GLM call paused at the request bound and the role's paused end, and appends 43
    # hook rows to hooks.jsonl: repeated pip installs, file edits, then commands carrying a fake
    # API key.
    def bound_call(self, stop, conversation_id="480dbcbc"):
        from harness.record import events

        self.audit.record(events.PlanCall(
            call_id="plan-g", conversation_id=conversation_id, stage="test_design",
            role="test_engineer", model=GLM_FLASH, provider="glm-coding", thread_id=stop.thread_id,
            tool_calls=43, outcome="paused", requests=stop.requests, failure="request_bound",
            ticket_id="T-1", route="glm-coding", agent_id="test-engineer", entry_index=1))
        self.audit.record(events.RoleEnded(stage="test_design", role="test_engineer",
                                           outcome="paused", detail=str(stop), ticket_id="T-1"))
        rows = []
        for i in range(43):
            tool = "file_editor" if i % 4 == 3 or i == 42 else "terminal"
            cmd = (f"str_replace {self.dir}/w/x.py" if tool == "file_editor" else
                   "cd /work/copy && pip install cadquery" if i < 20 else
                   f"python -c 'print({i})' # OPENAI_API_KEY=sk-proj-{'a' * 40}")
            rows.append({"ts": f"2026-10-11T10:{10 + i // 6:02d}:{(i * 7) % 60:02d}+00:00",
                         "run_id": self.run_id, "role": "test_engineer",
                         "conversation_id": conversation_id, "tool_name": tool,
                         "working_dir": "/work/copy", "attempted": cmd, "decision": "allow",
                         "reason": ""})
        with open(self.dir / "hooks.jsonl", "a") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in rows)

    # Records run_end with the fixed SPEND.
    def end(self):
        from harness.record import events

        self.audit.record(events.RunEnd(spend=SPEND, active_seconds=1193.2))

    # Returns: every event of the run's audit.jsonl, parsed.
    def events(self) -> list[dict]:
        return [json.loads(x) for x in (self.dir / "audit.jsonl").read_text().splitlines()]


# Builds engine.Hooks for the run with a test engineer on the GLM flash model calling `traced`;
# origin_dir is the run it resumes from when its run_start names one.
def _hooks(tmp_path, run: Run, repo: Path, traced):
    from harness.config import ModelSpec
    from harness.runtime import git_ops
    from harness.specialists import engine

    # Team member stand-in carrying only the test engineer's model.
    class TE:
        model = ModelSpec(model=GLM_FLASH, api_key_env="ZAI_CODING_API_KEY")

    # Team stand-in that has only a test engineer.
    class Team:
        # Returns the test engineer member for that role, otherwise None.
        def get(self, role):
            return TE() if role == "test_engineer" else None

    cfg = type("Cfg", (), {"runs_root": run.root})()
    origin = None
    start = next(e for e in run.events() if e["event"] == "run_start")
    if start.get("resumed_from"):
        origin = run.root / start["resumed_from"]
    return engine.Hooks(team=Team(), traced=traced, config=cfg, config_path=tmp_path / "c.yaml",
                        run_id=run.run_id, audit=run.audit, repo=repo,
                        worktree_root=tmp_path / "worktrees",
                        create_worktree=git_ops.create_worktree, commit_all=git_ops.commit_all,
                        origin_dir=origin)


# Returns: ticket T-1, which must create tests/test_defects.py.
def _ticket():
    from harness.models import Ticket

    return Ticket(id="T-1", problem="Generate defect samples.", definition_of_done="d",
                  new_files=("tests/test_defects.py",))


# Reproduces the paused run: research and refusal, a test engineer that leaves partial work and
# raises the bound stop, its paused call, record_request_bound, and the run end.
# Inputs: root defaults to tmp_path/runs; monkeypatch is accepted for callers and unused.
# Returns: (Run, repository, the stop).
def _paused_run(tmp_path, monkeypatch, root: Path | None = None):
    from harness.pipeline import record_request_bound
    from harness.record import checkpoints

    root = root or tmp_path / "runs"
    run = Run(root, "run-3525e91ef8ca")
    run.research_and_refusal()
    repo = _repo(tmp_path / "copy")
    stop = _bound_stop()

    # Stand-in test engineer: leaves partial work in its workspace, then raises the bound stop.
    async def traced(**kw):
        ws = Path(kw["workspace"])
        # Partial work: a scratch archive and a test it had begun.
        (ws / "pylibs.zip").write_bytes(b"PK\x03\x04")
        (ws / "tests").mkdir(exist_ok=True)
        (ws / "tests" / "test_defects.py").write_text("def test_started():\n    assert True\n")
        raise stop

    hooks = _hooks(tmp_path, run, repo, traced)
    with pytest.raises(plan_role.RequestBoundReached):
        asyncio.run(hooks.before_rounds(_ticket()))
    run.bound_call(stop)
    tok = checkpoints.RUN_DIR.set(run.dir)
    try:
        record_request_bound(run.audit, "T-1", stop, round_no=0, stage=stop.stage, rounds_used=0)
    finally:
        checkpoints.RUN_DIR.reset(tok)
    run.end()
    return run, repo, stop


# A test engineer at its bound ends the ticket escalated_request_bound with a request_bound
# checkpoint holding the requests, bound, resumable session and committed partial work.
def test_the_test_engineer_at_its_bound_pauses_with_its_work_saved_not_a_fault(tmp_path, monkeypatch):
    run, _, stop = _paused_run(tmp_path, monkeypatch)
    ev = run.events()
    names = [e["event"] for e in ev]
    assert "run_failed" not in names and "budget_exceeded" not in names
    [outcome] = [e for e in ev if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "escalated_request_bound"
    [esc] = [e for e in ev if e["event"] == "escalated"]
    assert esc["reason"] == "request_bound" and "used all 40 requests" in esc["detail"]
    from harness.record import checkpoints

    cp = checkpoints.latest(run.dir)["content"]
    assert cp["kind"] == "request_bound" and cp["stage"] == "test_design"
    assert (cp["requests"], cp["bound"], cp["model_ref"]) == (40, 40, GLM_FLASH)
    assert cp["thread_id"] == stop.thread_id and cp["resumable_session"] is True
    partial = cp["partial"]
    assert partial["role"] == "test_engineer" and partial["changed"] is True
    assert sorted(partial["files"]) == ["pylibs.zip", "tests/test_defects.py"]
    assert partial["commit"], "its worktree was saved with the pause"


# The run page shows the request-bound pause as resumable, never as a Haskap fault, without
# naming a setting to edit or offering a spending approval panel.
def test_the_run_page_offers_resume_and_never_says_harness_fault(tmp_path, monkeypatch):
    from harness.record import statuses
    from harness.ui import reader

    run, _, _ = _paused_run(tmp_path, monkeypatch)
    lv = reader.live_view(run.dir)
    assert lv["outcome"]["status"] == "escalated_request_bound"
    assert "used all 40 requests" in lv["outcome"]["reason"]
    assert (lv["phase"]["phase"], lv["phase"]["action"]) == ("blocked", "resume")
    # The page gives the requests itself: no setting to edit is named.
    assert "max_iterations_per_agent" not in lv["phase"]["next"]
    assert lv["request_bound"]["same_limit_ok"] is True
    assert "escalated_request_bound" in statuses.RESUMABLE
    assert reader.STATUS_LABEL["escalated_request_bound"] != reader.STATUS_LABEL["run_failed"]
    # Not a spending checkpoint: no approval panel is offered for it.
    assert lv.get("checkpoint") in (None, {})


# Post-run checks excuse only the stages after test_design that the paused run never reached;
# the research stage stays expected.
def test_post_run_checks_excuse_only_the_stages_the_run_never_reached(tmp_path, monkeypatch):
    from harness.decide import postrun

    run, _, _ = _paused_run(tmp_path, monkeypatch)
    ev = run.events()
    na = postrun.not_applicable(ev)
    for later in ("build", "review", "synthesize", "escalate", "gate",
                  "synthesizer", "escalation", "dependency_check", "security_reviewer"):
        assert later in na, later
        assert "test_design" in na[later]
    # Reached stages stay expected: research ran, so a missing charge there
    # would still be a violation.
    assert "compare" not in na and "rnd_compare" not in na


# After a run_failed, stages after the one it stopped in are excused with that reason, a reached
# stage with a missing charge is still a violation, and a run with no recorded stop is not scoped.
def test_a_run_that_failed_after_reaching_a_ticket_is_scoped_too_and_reached_stages_still_count():
    from harness.decide import postrun

    ev = [{"event": "run_start"}, {"event": "plan", "tickets": [{"id": "T-1"}]},
          {"event": "ticket_validated"}, {"event": "role_started", "stage": "compare"},
          {"event": "round_start", "round": 1}, {"event": "role_started", "stage": "build", "round": 1},
          {"event": "run_failed", "stage": "build", "outcome": "error", "detail": "x"},
          {"event": "run_end"}]
    na = postrun.not_applicable(ev)
    assert "the run stopped at build (run_failed)" in na["review"]
    assert "build" not in na and "compare" not in na
    cfg = type("C", (), {"budget": type("B", (), {"stage_usd": {"compare": 1.0, "build": 15.0,
                                                                "review": 18.0}})()})()
    violations = postrun.check_stage_spend(cfg, {"usd_by_stage": {"compare": 0.3}}, {}, na)
    assert [v.invariant for v in violations] == ["stage-ceiling-unused"]
    assert "'build'" in violations[0].detail, "the build stage was reached and charged nothing"
    # No recorded stop: everything is still expected.
    assert postrun.not_applicable([e for e in ev if e["event"] != "run_failed"]) == {}


# The troubleshooting report heads the pause with the agent, model, connection and bound, points
# recovery at more requests on the page, names the chain move, and summarises the agent's tool
# calls with paths and secrets redacted.
def test_the_report_names_the_agent_the_model_and_the_bound_and_what_it_spent_requests_on(
        tmp_path, monkeypatch):
    from harness.ui import run_troubleshooting as ts

    run, _, _ = _paused_run(tmp_path, monkeypatch)
    rep = ts.build_run(run.dir)
    s = rep["summary"]
    assert "haskap fault" not in s["headline"].lower() and "harness fault" not in s["headline"].lower()
    assert s["headline"].startswith("Paused with its work saved.")
    assert "Test engineer used all 40 requests on GLM-5.3-Flash" in s["headline"]
    assert "GLM Coding Plan connection" in s["headline"]
    assert "request bound was 40" in s["headline"]
    assert s["recovery"]["action"] == "resume"
    # The page gives more requests itself: the step is there, not a file to edit
    # (where the limit is configured stays as evidence).
    assert "max_iterations_per_agent" in s["recovery"]["bound_setting"]
    assert "pipeline.yaml" not in s["recovery"]["what_to_do"]
    assert "Continue with N more requests" in s["recovery"]["what_to_do"]
    top = min(s["what_failed"], key=lambda p: ts.PROBLEM_RANK.get(p["kind"], 99))
    assert top["kind"] == "request_bound" and top["connection"] == "GLM Coding Plan"
    # The Kimi refusal before it ran on the sign-in, and is named as that.
    refusal = next(p for p in s["what_failed"] if p.get("model") == KIMI_HS)
    assert refusal["connection"] == "Kimi Code (Kimi sign-in)"
    [move] = s["transitions"]
    assert (move["from"]["connection"], move["to"]["connection"]) == (
        "Kimi Code (Kimi sign-in)", "GLM Coding Plan"), "never 'Kimi Code membership'"
    from harness.ui import reader

    said = [a["what"] for a in reader.live_view(run.dir)["activity"]
            if a.get("event") == "chain_transition"]
    assert said == [("continued on GLM Coding Plan after Kimi Code (Kimi sign-in) stopped: "
                     "model not available here")], said
    act = s["failing_agent_activity"]
    assert act["tool_calls"] == 43 and act["by_tool"] == {"terminal": 32, "file_editor": 11}
    assert (act["requests"], act["bound"]) == (40, 40)
    assert act["span_seconds"] > 0 and act["longest_gap_seconds"] > 0
    assert act["worktree"]["changed"] is True
    assert sorted(act["worktree"]["files"]) == ["pylibs.zip", "tests/test_defects.py"]
    shown = act["first_calls"] + act["last_calls"]
    assert all(len(c["attempted"]) <= ts.ACTIVITY_PREFIX for c in shown)
    assert act["first_calls"][0]["attempted"] == "cd <worktree> && pip install cadquery"
    assert {"command": "pip install", "count": 15} in act["repeated"]
    text = json.dumps(act)
    assert "sk-proj-" not in text, "redacted through harness.record.redaction"
    assert str(run.dir) not in text


# A resumed run puts the paused partial work back, uncommitted, in the worktree and continues
# the test engineer's call from its origin's conversation.
def test_resume_puts_the_partial_work_back_and_continues_that_agent(tmp_path, monkeypatch):
    run, repo, _stop = _paused_run(tmp_path, monkeypatch)
    again = Run(run.root, "run-resumed", resumed_from=run.run_id)
    calls: list[dict] = []

    # Stand-in test engineer for the resumed run: records the workspace's files, continue_origin
    # and git status, then completes the test and returns an empty AcceptanceTestsOut.
    async def traced(**kw):
        from harness.agents.schemas import AcceptanceTestsOut

        ws = Path(kw["workspace"])
        calls.append({
            "files": sorted(str(p.relative_to(ws)) for p in ws.rglob("*")
                            if p.is_file() and ".git" not in p.parts),
            "continue_origin": kw.get("continue_origin"),
            "head_is_base": subprocess.run(  # noqa: ASYNC221 - a stand-in agent's look
                ["git", "status", "--porcelain"], cwd=ws, capture_output=True, text=True,
                check=False).stdout})
        # It finishes: the scratch archive goes, the test is completed. (A
        # second call is the fixed rules' correction turn on its fresh answer.)
        (ws / "pylibs.zip").unlink(missing_ok=True)
        (ws / "tests" / "test_defects.py").write_text("def test_defect():\n    assert 1\n")
        return AcceptanceTestsOut(tests=[], untestable=[]), None

    hooks = _hooks(tmp_path, again, repo, traced)
    asyncio.run(hooks.before_rounds(_ticket()))
    seen = calls[0]       # the continued call: what the pause left, put back
    assert "pylibs.zip" in seen["files"] and "tests/test_defects.py" in seen["files"]
    assert seen["continue_origin"] is True, "the call goes on from its origin's conversation"
    # Back as it was: in the working tree, not committed.
    assert "?? pylibs.zip" in seen["head_is_base"]
    [tests] = [e for e in again.events() if e["event"] == "acceptance_tests"]
    assert tests["files"] == ["tests/test_defects.py"]


# Outside a ticket, _record_run_failure records a request-bound stop as run_failed with outcome
# request_bound (shown as the resumable pause); an agent's failure or refusal is agent_failed,
# and only the harness's own exception is a Haskap fault.
def test_outside_a_ticket_the_stop_is_recorded_as_the_request_bound_not_a_fault(tmp_path):
    from harness import cli
    from harness.agents.sdk_stages import PlannerFailed
    from harness.record import events
    from harness.record.audit import AuditLog
    from harness.ui import reader

    stop = _bound_stop()
    for i, (exc, outcome, status) in enumerate((
            (stop, "request_bound", "escalated_request_bound"),
            (PlannerFailed(outcome="error"), "agent_failed", "agent_failed"),
            (plan_role.PlanRefused(classify.Failure(classify.UNSUPPORTED, "no")), "provider_refused",
             "agent_failed"),
            (ExceptionGroup("every builder failed", [plan_role.PlanRefused(
                classify.Failure(classify.ROLE, "x"))]), "agent_failed", "agent_failed"),
            (RuntimeError("a bug in the harness"), "error", "run_failed"))):
        rid = f"run-{i}-{outcome}".replace("_", "-")
        log = AuditLog(tmp_path, rid)
        log.record(events.RunStart(objective="o", ticket_path="t", config="c", mode="trial",
                                   resumed_from="", tool_confinement=confine.abi(),
                                   role_instructions=events.ROLE_INSTRUCTIONS))
        cli._record_run_failure(log, exc)
        log.record(events.RunEnd(spend=SPEND, active_seconds=1.0))
        [rf] = [json.loads(x) for x in (tmp_path / rid / "audit.jsonl").read_text().splitlines()
                if json.loads(x)["event"] == "run_failed"]
        assert rf["outcome"] == outcome, exc
        lv = reader.live_view(tmp_path / rid)
        assert lv["outcome"]["status"] == status, exc
        label = reader.STATUS_LABEL[status]
        assert (label == "Haskap fault") == (status == "run_failed")


# A run recorded by an earlier build (plan call role_failed with request-bound words, then
# run_failed with outcome error and no ticket outcome) is read as that failure: no pause
# headline, no request_bound problem, no Resume.
def test_a_run_an_earlier_build_recorded_is_read_as_the_failure_it_recorded(tmp_path):
    from harness.record import events
    from harness.ui import reader
    from harness.ui import run_troubleshooting as ts

    run = Run(tmp_path / "runs", "run-legacy")
    run.research_and_refusal()
    detail = ("The role could not finish: stopped at the request bound: Reached maximum number "
              "of turns (40)")
    run.audit.record(events.PlanCall(
        call_id="plan-g", conversation_id="480dbcbc", stage="test_design", role="test_engineer",
        model=GLM_FLASH, provider="glm-coding", thread_id="7bb7", tool_calls=43, outcome="error",
        requests=40, failure="role_failed", ticket_id="T-1", route="glm-coding",
        agent_id="test-engineer", entry_index=1))
    run.audit.record(events.RoleEnded(stage="test_design", role="test_engineer", outcome="error",
                                      detail=detail, ticket_id="T-1"))
    run.audit.record(events.RunFailed(stage=None, outcome="error", detail=detail))
    run.end()
    lv = reader.live_view(run.dir)
    assert lv["outcome"]["status"] == "run_failed" and lv["phase"]["action"] != "resume"
    s = ts.build_run(run.dir, live=lv)["summary"]
    assert not s["headline"].startswith("Paused"), s["headline"]
    assert not [p for p in s["what_failed"] if p["kind"] == "request_bound"]
    rf = next(p for p in s["what_failed"] if p["kind"] == "run_failed")
    assert rf.get("covered_by") != "request_bound"


# ------------------------------------------------------------------ why it used its turns

# A refused entry that made no tool calls is not handed to its backup as an earlier attempt that
# may have left changes; the task goes on unchanged. A call that did tool work is handed over.
def test_a_refused_entry_is_not_handed_off_as_an_earlier_attempt():
    import uuid

    from harness.agents import sdk_stages
    from harness.models import Role

    conv = plan_role.PlanConversation(uuid.uuid4(), None, provider="kimi-code-signin",
                                      model="kimi-for-coding-highspeed")
    conv.usage["requests"] = 2
    cause = chain.cause_of(classify.Failure(classify.UNSUPPORTED, "no access", 401,
                                            "kimi_plan_access"))
    entry_ = chain.Entry("kimi-code", KIMI_HS)
    assert sdk_stages._handoff_message("Write the tests.", Role.TEST_ENGINEER, entry_, cause,
                                       conv) == "Write the tests."
    # A call that did work is still handed over.
    conv.tool_calls = [{"tool": "terminal"}]
    assert "earlier attempt" in sdk_stages._handoff_message(
        "Write the tests.", Role.TEST_ENGINEER, entry_, cause, conv)


# The role instructions say to call `finish`, which no plan runtime offers, so each plan
# runtime's answer note names its own way to answer and says there is no `finish` tool.
def test_each_plan_runtime_is_told_the_way_it_takes_the_answer():
    from harness.agents import prompts
    from harness.models import Role

    assert "calling the `finish` tool" in prompts.system_prompt(Role.TEST_ENGINEER)
    for provider, says in (("glm-coding", "calling the `StructuredOutput` tool"),
                           ("claude-code", "calling the `StructuredOutput` tool"),
                           ("openai", "as your final message: one JSON object"),
                           ("kimi-code-signin", "as your final message: one JSON object")):
        note = plan_role.answer_note(provider)
        assert says in note and "no `finish` tool" in note, provider


# The test engineer's prompt says files outside where tests are kept are lost and to keep setup
# short.
def test_the_test_engineer_is_told_to_write_its_tests_where_they_are_kept():
    from harness.agents import prompts
    from harness.models import Role

    body = prompts.system_prompt(Role.TEST_ENGINEER)
    assert "files anywhere else (a scratch or temporary directory) are lost" in body
    assert "Keep setup short" in body


# ------------------------------------------------------------------ more requests: the person's choice

# More requests are added only when --more-requests asks, on top of the bound the run stopped at,
# for SDK and plan calls alike; the page is told the requests, bound, session and saved files.
def test_more_requests_are_given_only_when_asked_and_on_top_of_the_bound_it_stopped_at(
        tmp_path, monkeypatch):
    from harness import cli
    from harness.config import load_config
    from harness.ui import reader

    run, _, _ = _paused_run(tmp_path, monkeypatch)
    args = cli.build_parser().parse_args(["resume", "--more-requests", "25", "--", run.run_id])
    assert args.more_requests == 25
    plain = cli.build_parser().parse_args(["resume", "--", run.run_id])
    assert plain.more_requests == 0, "nothing is added unless asked"
    config = load_config(Path(__file__).resolve().parents[2] / "config" / "pipeline.yaml")
    raised = cli._raised_bound(run.dir, config, 25, "the run page")
    assert raised == {"was": 40, "extra": 25, "bound": 65, "by": "the run page"}
    monkeypatch.delenv("HASKAP_PLAN_MAX_REQUESTS", raising=False)
    args.request_bound = raised
    assert cli._with_request_bound(args, config).max_iterations_per_agent == 65
    assert cli._with_request_bound(plain, config) is config
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "40")
    cli._with_request_bound(args, config)
    assert plan_role.request_bound(config)[0] == 65, "a plan call gets it too"
    # The page is told what to offer.
    rb = reader.live_view(run.dir)["request_bound"]
    assert (rb["requests"], rb["bound"], rb["session"], rb["saved"]) == (40, 40, True, True)
    assert rb["agent_name"] == "Test engineer" and "tests/test_defects.py" in rb["files"]
