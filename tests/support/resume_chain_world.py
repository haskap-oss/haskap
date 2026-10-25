# tests/support/resume_chain_world.py
# Purpose: Chains of runs and resumes on stand-ins for the request-limit, work-plan and paused-call tests.
# Used by: tests/execution/test_resume_plan.py, tests/subscriptions/test_request_budget.py,
#   tests/subscriptions/test_request_allowance.py, tests/review_gate/test_paused_spans.py,
#   tests/ui/test_resume_plan_ui.py and 6 other test modules.
# An original run, its resumes, interrupted resumes, a provider change and a search-permission
# change: each is a run folder of its own whose run_start.resumed_from names the run before.
# Real: sdk_stages.run_traced_role (take-up by text and by place, resume_notes.Watch, the evidence
# gate, the call context the request limit reads), plan_role.run_role_on_plan (replay,
# request_limit.before_send, the per-turn reservation) and harness.cli._request_limit_setup.
# Stand-ins: the plan runtime's session (plan_role.session: each turn answers the call's schema
# with its least valid answer and reports `requests` requests) and the chain step around the call
# (sdk_stages._run_traced_role_call: it records the call's role_started, role_ended, plan_call
# and span, as the real one does). Synthetic records only.

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from harness.agents import schemas as S
from harness.agents import sdk_stages
from harness.config import ModelSpec, load_config
from harness.models import Role
from harness.record import events
from harness.record.audit import AuditLog
from harness.subscription import plan_role, request_limit, schema

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
MODEL = "openai/gpt-5.6-terra"
# The workflow's calls, in order: research, the coordinator's evaluation,
# the dependency check and the escalation summary (tool-less but research).
CALLS = (("compare", Role.RND_COMPARE, S.CompareOut, "Produce exactly three approaches for: T"),
         ("synthesize", Role.SYNTHESIZER, S.SynthesisOut, "Decide between the candidates of T"),
         ("dependency_check", Role.DEPENDENCY_CHECK, S.DependencyOut, "Check the packages of T"),
         ("escalate", Role.ESCALATION, S.EscalationOut, "Summarise why T stopped"))


# A stand-in plan runtime session. Every turn reports `world.requests` requests and answers
# with the world's given answer for a matching schema property, else the schema's minimal answer.
# A turn whose `max_requests` is below `world.requests` fails at the request bound instead.
class Session:
    # Keeps the world; on_item, on_started and server exist only because callers set them.
    def __init__(self, world: World):
        self.world, self.on_item, self.on_started, self.server = world, None, None, None

    # Answers one turn and appends its text and max_requests to `world.turns`.
    # Returns: a completed result, or a failed one with code haskapRequestBound when
    #   world.requests exceeds max_requests.
    def turn(self, *, text, images, output_schema, effort=None, timeout=5400, cancelled=None,
             max_requests=None, idle_seconds=None):
        n = self.world.requests
        self.world.turns.append({"text": text, "max_requests": max_requests})
        if max_requests is not None and n > max_requests:
            from harness.subscription import classify

            return {"status": "failed", "text": "", "usage": {}, "requests": max_requests,
                    "failure": classify.Failure(
                        classify.BOUND, f"stopped at the request bound of {max_requests}",
                        code="haskapRequestBound").view(), "runtime": {}}
        from tests.support.claude_standin import minimal

        props = set((output_schema or {}).get("properties") or {})
        given = next((v for k, v in self.world.answers.items() if k in props), None)
        return {"status": "completed", "text": json.dumps(given if given is not None
                                                          else minimal(output_schema)),
                "usage": {}, "requests": n, "failure": None, "runtime": {}}

    # Nothing to release.
    def close(self):
        pass


# One test's stand-in world: a runs folder, the loaded pipeline config and the patched plan runtime.
# State: turns (every turn sent), requests (what each turn reports, default 2) and answers
#   (an answer by a property name its schema has, for example "risk" for the dependency check).
class World:
    # Sets up the runs folder and config and patches the plan session, the plan gates, the traced
    # call, the request-enforcement overshoot (0) and the resume caches for this test.
    # Side effects: monkeypatches harness modules for the test's lifetime; resets request_limit.
    def __init__(self, tmp: Path, monkeypatch):
        self.tmp, self.runs = Path(tmp), Path(tmp) / "runs"
        self.runs.mkdir(parents=True, exist_ok=True)
        self.config = load_config(CONFIG).model_copy(update={"runs_root": self.runs,
                                                             "repo_path": Path(tmp)})
        self.turns: list[dict] = []
        self.requests = 2
        # An answer by a property its schema has ("risk": the dependency check).
        self.answers: dict[str, dict] = {}
        monkeypatch.setattr(plan_role, "session",
                            lambda **k: (Session(self), {"thread_id": "T", "resumed": False}))
        monkeypatch.setattr(plan_role, "_gates", {})
        monkeypatch.setattr(sdk_stages, "_run_traced_role_call", self._call)
        # This world's sessions stop exactly at what a turn is given, so no
        # turn holds a margin for a late stop (harness.subscription.
        # request_enforcement; the pinned Codex's is tested in
        # tests/subscriptions/test_request_enforcement.py).
        from harness.subscription import request_enforcement

        monkeypatch.setattr(request_enforcement, "overshoot", lambda provider, fresh=False: 0)
        # The process's caches of what each run took up, by run id and place:
        # this world's alone (its run ids repeat across tests).
        from harness.agents import resume_lineage, resume_notes

        for mod, names in ((resume_notes, ("_SEEN", "_FINISHED", "_STARTED", "_DIVERGED",
                                           "_HELD")),
                           (resume_lineage, ("LINEAGE", "FOUND_IN", "BY_PLACE"))):
            for name in names:
                if hasattr(mod, name):
                    monkeypatch.setattr(mod, name, {})
        request_limit.reset()

    # Stand-in for sdk_stages._run_traced_role_call: runs the real run_role_on_plan and records what
    # the real chain step records (role_started, role_ended, plan_call and a span line).
    # Returns: run_role_on_plan's (answer, plan record).
    # Errors: re-raises whatever the call raises, after recording a paused role_ended.
    # Side effects: writes audit events and appends to <run>/spans.jsonl.
    async def _call(self, *, stage, tracer, ledger, ticket_id=None, candidate_id=None,
                    builder_id=None, round=None, share=1, span_ids=None, run_id="",
                    replayed_sink=None, audit=None, tool_sink=None, **kw):
        role, spec = kw["role"], kw["spec"]
        audit.record(events.RoleStarted(stage=stage, role=role, round=round))
        replayed: list = []
        try:
            out, plan = await plan_role.run_role_on_plan(
                role=role, spec=spec, message=kw["message"], response_schema=kw["response_schema"],
                config=kw["config"], config_path=kw["config_path"], resume_dir=kw.get("resume_dir"),
                replay_from=kw.get("replay_from"), identity=kw.get("identity"),
                replayed_sink=replayed, followup=kw.get("followup"), run_id=run_id, stage=stage,
                research=kw.get("research"))
        except BaseException:
            audit.record(events.RoleEnded(stage=stage, role=role, outcome="paused", round=round))
            raise
        if replayed_sink is not None and replayed:
            replayed_sink.append(True)
        outcome = "replayed" if replayed else "ok"
        audit.record(events.RoleEnded(stage=stage, role=role, outcome=outcome, round=round))
        audit.record(events.PlanCall(
            call_id=f"plan-{plan.id.hex[:8]}", conversation_id=plan.id.hex, stage=stage,
            role=role, model=spec.model, provider="openai", outcome=outcome,
            requests=int(plan.usage.get("requests") or 0), round=round))
        with (self.runs / run_id / "spans.jsonl").open("a") as f:
            f.write(json.dumps({"span_id": plan.id.hex[:8], "parent_span_id": None,
                                "conversation_id": plan.id.hex, "prompt": kw["message"],
                                "role": role.value, "stage": stage, "round": round,
                                "model": spec.model, "outcome": outcome}) + "\n")
        return out, plan

    # The ModelSpec for `role`: the model from `models` when given, else MODEL, on OPENAI_API_KEY.
    def spec(self, role: Role, models: dict | None) -> ModelSpec:
        return ModelSpec(model=(models or {}).get(role, MODEL), api_key_env="OPENAI_API_KEY")

    # Runs one run of the chain: the calls in order, stopping (interrupted) after `stop_after` of them.
    # Inputs: resumed_from names the run this one resumes; guard applies the work plan and request
    #   limit as `harness resume` sets them; limit, approve_larger and approve_larger_budget are its
    #   arguments; outcome is the ticket outcome written when every call ran.
    # Returns: a dict with the turns sent by this run, the requests used, the ScopePaused exception
    #   (or None), the approved resume plan (or None) and the run's audit events.
    # Errors: AssertionError when the request-limit setup refuses the run.
    # Side effects: writes the run's records under world.runs and traces under the test folder.
    def run(self, run_id: str, resumed_from: str = "", *, stop_after: int | None = None,
            models: dict | None = None, calls=CALLS, guard: bool = True, limit: int = 0,
            approve_larger: bool = False, outcome: str | None = None,
            approve_larger_budget: bool = False) -> dict:
        from harness.cli import _request_limit_setup
        from harness.record.observability import TraceLog, Tracer

        audit = AuditLog(self.runs, run_id)
        audit.record(events.RunStart(objective="T", ticket_path="", config=str(CONFIG),
                                     resumed_from=resumed_from,
                                     tool_confinement=events.MIN_CONFINEMENT,
                                     role_instructions=events.ROLE_INSTRUCTIONS))
        before = len(self.turns)
        args = SimpleNamespace(config=str(CONFIG), request_limit=limit, approved_plan="",
                               approve_larger=approve_larger, approved_by="",
                               approve_larger_budget=approve_larger_budget)
        request_limit.reset()
        if guard:
            why = _request_limit_setup(args, self.config, audit, None, resumed_from)
            assert not why, why
            if getattr(args, "resume_plan", None):
                audit.record(events.ResumePlanApproved(**args.resume_plan))
        tracer = Tracer(TraceLog(self.tmp / "traces", run_id))
        paused = None
        try:
            for i, (stage, role, sch, msg, *place) in enumerate(calls):
                if stop_after is not None and i >= stop_after:
                    break
                # A call may name its round (a fifth item): a call in a round.
                asyncio.run(sdk_stages.run_traced_role(
                    stage=stage, tracer=tracer, ledger=None, run_id=run_id, audit=audit,
                    **({"round": place[0]} if place else {}),
                    ticket_id="T-1", role=role, spec=self.spec(role, models), message=msg,
                    response_schema=sch, config=self.config, config_path=CONFIG,
                    replayed_sink=[],
                    **sdk_stages._persistence(self.config, run_id, resumed_from)))
        except request_limit.ScopePaused as exc:
            from harness.pipeline import record_scope_pause
            from harness.record import checkpoints

            tok = checkpoints.RUN_DIR.set(audit.dir)
            try:
                record_scope_pause(audit, "T-1", exc, round_no=0, stage=exc.stage, rounds_used=0)
            finally:
                checkpoints.RUN_DIR.reset(tok)
            paused = exc
        if paused is None and (stop_after is None or stop_after >= len(calls)):
            audit.record(events.TicketOutcome(ticket_id="T-1", status=outcome or "escalated_gate",
                                              rounds_used=1))
        elif paused is None:
            audit.record(events.RunInterrupted())
        audit.record(events.RunEnd(spend=events.Spend(
            usd=0.0, usd_ceiling=0.0, tokens=0, usd_by_stage={},
            usd_by_builder={}, usd_by_role={})))
        return {"sent": self.turns[before:], "requests": request_limit.used(),
                "paused": paused, "plan": getattr(args, "resume_plan", None),
                "audit": [json.loads(x) for x in (audit.dir / "audit.jsonl").read_text().splitlines()]}


# Rewrites `role`'s recorded answer in `run_id` so this build cannot read it (a field of the
# wrong type), so a resume asks the call again.
# Errors: ValueError when the run has not exactly one plan_call for the role.
# Side effects: rewrites the conversation's plan.json.
def unreadable_answer(world: World, run_id: str, role: str) -> None:
    audit = [json.loads(x) for x in (world.runs / run_id / "audit.jsonl").read_text().splitlines()]
    [conv] = [e["conversation_id"] for e in audit
              if e.get("event") == "plan_call" and e.get("role") == role]
    record = world.runs / run_id / "conversations" / conv / "plan.json"
    rec = json.loads(record.read_text())
    rec["answer"] = {**rec["answer"], "risk": "not a risk level"}
    record.write_text(json.dumps(rec))


# The resume_take_up events of a run result.
def take_ups(result: dict) -> list[dict]:
    return [e for e in result["audit"] if e.get("event") == "resume_take_up"]


# The plan_call events of a run result.
def plan_calls(result: dict) -> list[dict]:
    return [e for e in result["audit"] if e.get("event") == "plan_call"]


__all__ = ("CALLS", "CONFIG", "MODEL", "World", "plan_calls", "schema", "take_ups",
           "unreadable_answer")
