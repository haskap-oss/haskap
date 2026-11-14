# harness/loop/calls.py
# Purpose: How the loop engine reaches agents: typed role calls and builds through the SDK stages.
# Used by: harness.loop.engine, harness.cli.
#
# One interface, two implementations. Agents is what the engine needs: a typed
# role call (call) and a builder call that leaves a committed candidate (build),
# each returning who answered (agent, model, route). The requests they used are
# counted in the run's request ledger (harness.subscription.request_ledger), each
# line tagged with the loop operation it was made for; the engine reads its count
# there and never constructs a model call itself. SdkAgents is the real one: a
# call goes through sdk_stages.run_traced_role (the agent's saved chain, its
# handoffs, request bounds, the conversation key a resumed run takes a finished
# call up by, research tools where the profile has them) and a build through the
# run's Stages.build with a repair Chain on the base commit and the findings, as a
# revision round builds. Tests give the engine a stand-in with the same interface
# (tests/support/loop_world.py).

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from harness.record.taken_up_candidate import loop_id as _loop_id


# An agent of the loop: the blueprint role key, its profile, engine role, builder count and
# the team slots the graph shows it as.
@dataclass(frozen=True)
class AgentRef:
    key: str
    profile: str
    role: str
    builders: int = 1
    # The team slots the graph shows this agent as (one per parallel builder).
    slots: tuple[str, ...] = ()

    # Returns the team slot of the index-th parallel builder (modulo the slots), or the role key
    # when there are no slots.
    def label(self, index: int = 0) -> str:
        return self.slots[index % len(self.slots)] if self.slots else self.key


# One typed role call the engine asks for: agent, role, schema, message, the identity that
# keys it across a resume, and the commit, families and images it is about.
@dataclass
class CallRequest:
    agent: str
    role: str
    schema: str
    message: str
    # What identifies the call across a resume: the assignment, never the
    # state version (a resumed run re-derives the same key for the same step).
    identity: str
    state: str
    iteration: int
    session: str = "fresh"
    read_only: bool = True
    index: int = 0              # the n-th parallel call of a fanout
    # The families whose work the call judges (an Evaluator's independence,
    # ``chain.CANDIDATE_FAMILIES``), and images it is given (screenshots).
    families: tuple[str, ...] = ()
    images: tuple[str, ...] = ()
    # The team slot the agent is (``chain.CURRENT_AGENT``).
    slot: str = ""
    # The artifact the call judges or describes: its workspace is a read-only
    # snapshot of this commit (as a reviewer's is), never the base.
    commit: str = ""
    candidate_id: str = ""
    # A confirming evaluation, shown no earlier one (the engine's _confirming): it gets no
    # run_records.
    blind: bool = False
    # What the step needs of a model beyond its profile (vision for a visual review): every
    # chain entry, backup and retry of the call is held to it (chain.EXTRA_NEEDS).
    needs: tuple[str, ...] = ()
    # A CAD review step's 3D viewer tool parameters (harness.agents.cad_view_tool.
    # review_params), bound to the candidate it reviews; None for any other call.
    cad_review: dict | None = None


# The answer of one role call and who gave it, or its error. harness_fault marks a
# Haskap-side failure; limit marks a stop on a usage limit.
@dataclass
class CallResult:
    output: BaseModel | None
    agent: str
    model: str = ""
    route: str = ""
    family: str = ""
    conversation_id: str = ""
    error: str = ""
    # Haskap-side failure (a tool server, the sandbox): a defect, not the model's.
    harness_fault: str = ""
    # The call stopped on a usage limit (the engine re-raises the pause).
    limit: bool = False


# One build the engine asks for: the builder index, base commit, findings, brief and the
# build's serial (unique in the run).
@dataclass
class BuildRequest:
    agent: str
    builder_index: int
    base_ref: str
    findings: str
    brief: str
    state: str
    iteration: int
    candidate_hint: str = ""
    # A number unique to this build in the run (its working copy's branch and
    # the build's "round" are cut from it; a repair within one iteration is a
    # build of its own).
    serial: int = 0
    # Why the Documentation role does not run on this build, by the state's
    # contract ("" when it may): a reproduction adds tests only
    # (harness.specialists.documentation.BUILD_CONTRACT).
    documentation: str = ""
    # An agent step's model slot (chain.CURRENT_AGENT for the build: its own agent's
    # chain) and what the step needs of a model (chain.EXTRA_NEEDS); empty for others.
    slot: str = ""
    needs: tuple[str, ...] = ()
    # A build whose turn a catalog entry makes (harness.entries.builder): its id and entry
    # point; empty for a builder agent's own turn.
    entry: str = ""
    entry_point: str = ""


# The result of one build: the candidate, its commit (empty for an abstention), changed
# files, test result, who built it and the pipeline BuildResult.
@dataclass
class BuildOutcome:
    candidate_id: str
    commit: str
    branch: str = ""
    worktree: str = ""
    patch: str = ""
    files: tuple[str, ...] = ()
    # What this build changed from the base it was given (``files`` is the
    # whole change since the run's start).
    delta_files: tuple[str, ...] | None = None
    tests_passed: bool | None = None
    tests_summary: str = ""
    agent: str = ""
    model: str = ""
    route: str = ""
    family: str = ""
    completion: dict[str, Any] = field(default_factory=dict)
    text: str = ""
    error: str = ""
    harness_fault: str = ""
    # Not filled by a build: its structured answer is asked on its commit
    # (engine._build_output). Kept so journal rows that carry it still load.
    output: dict | None = None
    # The pipeline's BuildResult, when one was made (the judge reads it).
    build: Any = None
    # The builder abstained (committed nothing, saying why).
    abstain_reason: str = ""
    # The round its build was recorded in (``events.Build.round``: the build's
    # serial, not the loop's iteration); 0 when unknown. The judge records its
    # reviews, checks and gate under it, so they are this build's.
    round: int = 0
    # For a candidate taken up without its BuildResult (a resumed run): what its build
    # record says of its efficacy check and its base (taken_up_candidate.RECORDED).
    recorded: dict[str, Any] = field(default_factory=dict)
    # The CAD exports Haskap's CAD check of this candidate made, ((path, model source), ...),
    # set by the engine from the check's record before the candidate is judged
    # (harness.cad.check.generated_for); the judge's diff carries them (Diff.generated).
    generated: tuple[tuple[str, str], ...] = ()


# The interface the engine needs of agents: call, build, has_commit and batch.
class Agents(Protocol):
    # Runs one typed role call.
    async def call(self, req: CallRequest) -> CallResult: ...

    # Runs one build that leaves a committed candidate (or an abstention).
    async def build(self, req: BuildRequest) -> BuildOutcome: ...

    # Tells whether the run's repository has commit.
    def has_commit(self, commit: str) -> bool: ...

    # Returns a context admitting n parallel calls of agent together on the run's allowance;
    # it yields how many may run at once.
    def batch(self, agent: str, n: int):
        ...


# Whether a loop call is a confirming evaluation (CallRequest.blind: Refine against a rubric's
# confirmation, "you are not shown earlier scores"). Such a call gets no run_records: the
# run's records (loop/journal.jsonl, loop/artifacts, state/, the audit log, loop/report.md)
# hold earlier evaluations in too many forms to hide reliably.
def _fresh_evaluation(role, req) -> bool:
    return bool(getattr(req, "blind", False))


# Returns the harness.models.Role for a role value.
# Errors: ValueError for an unknown value.
def _role(value: str):
    from harness.models import Role

    return Role(value)


# The real agents of a loop run: role calls through sdk_stages.run_traced_role and builds
# through the run's build stage. Holds the run's ticket, config, records and team.
class SdkAgents:
    # Holds the run's ticket, config, records (audit, request ledger, tracer), build stages,
    # team and the blueprint roles.
    def __init__(self, *, ticket, config, config_path, run_id: str, resumed_from: str,
                 audit, ledger, tracer, stages, team, roles: dict[str, AgentRef],
                 definition: dict | None = None):
        self.ticket, self.config, self.config_path = ticket, config, Path(config_path)
        self.run_id, self.resumed_from = run_id, resumed_from
        self.audit, self.ledger, self.tracer = audit, ledger, tracer
        self.stages, self.team, self.roles = stages, team, roles
        self.definition = definition or {}
        # The run's one sealed target for the Attacker phase (its live terminals join it), opened
        # on the first app-scoped (attack_app) call and kept by the run's broker until the phase
        # ends (close_attacker_sealed) or the broker stops. None until opened; {} when it could
        # not be opened (the terminal then stays fail-closed: code-reading, never uncontained).
        self._attacker_sealed: dict | None = None
        self._attacker_sealed_lock = None

    # Returns the definition's agent id whose profile is profile (a loop's helpers are agents of
    # the definition under their lead), or "".
    def _helper_agent(self, profile: str) -> str:
        agents = ((self.definition.get("parameters") or {}).get("agents")) or {}
        return next((k for k, a in sorted(agents.items())
                     if isinstance(a, dict) and a.get("profile") == profile), "")

    # Returns the base model spec of role: the team's, else the config's role, else the first
    # configured builder's.
    # Errors: LookupError when none is set.
    def _spec(self, role):
        sp = self.team.get(role.value) if self.team is not None else None
        if sp is not None:
            return sp.model
        if role in self.config.roles:
            return self.config.roles[role]
        builders = getattr(self.config, "builders", ())
        if builders:
            return builders[0].llm
        raise LookupError(f"no model is configured for {role.value}")

    # Admits n parallel calls of one agent together on the run's allowance
    # (Ledger.open_batch, shrinkable: as many as fit), as a build round's builders are.
    # Returns: a context manager yielding the number admitted; all n when n <= 1, without a
    #   ledger that batches, or when the role's backend is not the API (a subscription plan).
    def batch(self, agent: str, n: int):
        import contextlib

        from harness.record.budget import concurrent_calls, current_batch
        from harness.subscription.policy import current

        ref = self.roles.get(agent)
        role_v, spec = self._effective(agent, (ref.role if ref is not None else "builder"))
        role = role_v.value
        stage = _STAGE.get(role, "compare")

        # Yields how many of the n calls may run at once, holding the batch and the
        # concurrent-call context until the block exits.
        @contextlib.contextmanager
        def admitted():
            model = getattr(spec, "model", "")
            if self.ledger is None or not hasattr(self.ledger, "open_batch") or n <= 1 or \
                    current().backend_for(role, model) != "api":
                yield n
                return
            batch = self.ledger.open_batch(stage=stage, roles=(role,), models=[model], size=n,
                                           shrinkable=True)
            parallel = concurrent_calls.set(batch.size)
            token = current_batch.set(batch)
            try:
                yield batch.size
            finally:
                current_batch.reset(token)
                concurrent_calls.reset(parallel)
                self.ledger.close_batch(batch)
        return admitted()

    # Returns what the call reads: a read-only snapshot of the commit it judges or describes
    # (review.snapshot, compared with the commit's tree as a reviewer's is), else the run's
    # working copy.
    # Errors: TreeMismatch through snapshot.create when the snapshot is not that commit.
    def _workspace(self, req: CallRequest, slot: str) -> Path:
        if not req.commit:
            return Path(self.config.repo_path)
        from harness.review import snapshot as snapshot_mod

        root = (self.config.resolved_snapshot_root / self.run_id / "loop").resolve()
        snap = snapshot_mod.create(
            repo=Path(self.config.repo_path), sha=req.commit,
            candidate_id=f"{req.candidate_id or req.commit[:12]}-{req.state}-{req.iteration}",
            reviewer_slot=slot or req.agent, root=root, forbidden_tokens=[],
            # Compared with the commit's tree before the agent is given it
            # (harness.review.tree_binding), as a reviewer's snapshot is.
            expect_commit=req.commit)
        return snap.path

    # Returns (the Role the call runs as, its base model spec): a fan-out helper runs as an
    # rnd_compare call on the first model of its own agent's chain (else rnd_compare's spec);
    # other roles run as themselves, with None when no spec is configured.
    def _effective(self, agent: str, role_value: str):
        from harness.models import Role

        role = _role(role_value)
        if role is Role.HELPER:
            ref = self.roles.get(agent)
            slot = self._helper_agent(ref.profile) if ref is not None else ""
            agents = ((self.definition.get("parameters") or {}).get("agents")) or {}
            first = next(iter((agents.get(slot) or {}).get("chain") or []), {})
            if first.get("model"):
                from harness.workflow import v4

                return Role.RND_COMPARE, v4.spec_for(first["model"], "rnd_compare",
                                                     self.config_path)
            return Role.RND_COMPARE, self._spec(Role.RND_COMPARE)
        try:
            return role, self._spec(role)
        except LookupError:
            return role, None

    # Returns the base model spec of an agent step's slot: its chain's first model as the
    # role runs it; None for a slot that is not a step's or has no chain.
    def _slot_spec(self, slot: str, role_value: str):
        from harness.workflow import composed

        if not slot or not slot.startswith(composed.SLOT_PREFIX):
            return None
        agents = ((self.definition.get("parameters") or {}).get("agents")) or {}
        first = next(iter((agents.get(slot) or {}).get("chain") or []), {})
        if not first.get("model"):
            return None
        from harness.workflow import v4

        return v4.spec_for(first["model"], role_value, self.config_path)

    # Returns the run-scoped run_records tool parameters for a loop role, or {} when it cannot
    # be registered. The scope is the role's (records_tool.Scope): a writer reads no
    # independent agent's records, a reviewer only its own of them, the Evaluator all.
    def _records(self, role) -> dict:
        try:
            from harness.context import records_tool

            run_dir = Path(self.audit.dir)
            return {"records": records_tool.register(run_dir, run_dir.parent,
                                                     role=role.value)}
        except Exception:  # noqa: BLE001 - the tool is an aid; its absence is not a failure
            return {}

    # For an app-scoped (attack_app) call only: ensures the run's one sealed target is open (its
    # live terminal joins it, on the supervisor side through the run's broker) and returns
    # {"id","address"}. Returns {} for every other call, so a non-app terminal is untouched; and
    # when there is no broker, no launch information, or the target cannot be opened, so the
    # app-scoped terminal stays fail-closed (code-reading), never uncontained. Any failure returns
    # {}: the terminal never becomes uncontained on an error.
    async def _sealed_for(self, slot: str, workspace) -> dict:
        import asyncio

        try:
            from harness.runtime import terminal_net

            if not slot or not terminal_net.app_terminal(slot):
                return {}
            from harness.specialists import browser

            sock = browser.broker_socket()
            if not sock:
                return {}
            if self._attacker_sealed_lock is None:
                self._attacker_sealed_lock = asyncio.Lock()
            async with self._attacker_sealed_lock:
                if self._attacker_sealed is None:
                    self._attacker_sealed = await asyncio.to_thread(
                        self._open_attacker_sealed, sock, Path(workspace))
            return self._attacker_sealed or {}
        except Exception:  # noqa: BLE001 - any failure leaves the terminal fail-closed
            return {}

    # Opens the run's Attacker sealed target through the broker from the call's workspace launch.
    # Returns {"id","address"}, or {} when the project states no launch or it cannot be opened.
    def _open_attacker_sealed(self, sock: str, workspace: Path) -> dict:
        from harness.specialists import browser
        from harness.specialists import launch as launch_mod

        rec = launch_mod.resolve(workspace, None)
        if rec.get("status") != "resolved" or not rec.get("services"):
            return {}
        art = Path(self.config.runs_root) / self.run_id / "attack"
        art.mkdir(parents=True, exist_ok=True)
        try:
            out = browser.open_sealed(sock, workspace, art, rec)
        except browser.BrowserError:
            return {}
        return {"id": str(out.get("id") or ""), "address": str(out.get("address") or "")}

    # Tears down the run's Attacker sealed target (its application and namespace) when the
    # Attacker phase is done. The broker also tears down every kept target on stop, so a crash,
    # a stop or the run's end leaves no orphan. Never raises.
    def close_attacker_sealed(self) -> None:
        info, self._attacker_sealed = self._attacker_sealed, None
        if not info or not info.get("id"):
            return
        with contextlib.suppress(Exception):
            from harness.specialists import browser

            sock = browser.broker_socket()
            if sock:
                browser.close_sealed(sock, info["id"])

    # Runs one loop role call through sdk_stages.run_traced_role on the call's workspace, with
    # the agent's chain, the schema req.schema and the run's records tool (none for a blind
    # call, CallRequest.blind).
    # Returns: a CallResult with the answer and the last chain entry that did work (the base
    #   spec when no chain entry was used), or with error set. A refused snapshot is a
    #   harness_fault (also recorded as tree_mismatch) and nothing is asked; a context overflow
    #   is a harness_fault; any other model or tool error is a plain error.
    # Errors: re-raises PlanPaused, ContinuityRefused and any spending stop (find_budget_error);
    #   an error other than TreeMismatch from making the snapshot propagates.
    # Side effects: sets chain.CURRENT_AGENT, CANDIDATE_FAMILIES (the Evaluator may not share a
    #   family with what it judges), EXTRA_NEEDS (vision for images) and, for a builder asked
    #   about its commit, runtime_records.WORK_KEPT for the call, and resets
    #   them however it ends (a snapshot error included); model requests; records.
    async def call(self, req: CallRequest) -> CallResult:
        from harness.agents import sdk_stages
        from harness.loop.schemas import SCHEMAS
        from harness.subscription import plan_role

        helper = req.role == "helper"
        role, spec = self._effective(req.agent, req.role)
        # An agent step runs on its own agent's primary (its slot's chain), whatever
        # model the engine role has elsewhere in the run.
        spec = self._slot_spec(req.slot, role.value) or spec
        stage = _STAGE.get(role.value, "compare")
        persistence = sdk_stages._persistence(self.config, self.run_id, self.resumed_from)
        conv_ids: list = []
        used: list = []                 # chain entries that did work (harness.agents.chain.Entry)
        from harness.agents import chain as chain_mod

        tokens = []
        slot = req.slot
        ref = self.roles.get(req.agent)
        # A loop's fan-out: Haskap admits each sub-question as a call of the
        # helper agent (its own chain: CURRENT_AGENT), answering the loop's
        # schema with sources quoted. It runs as a research call (the lead's
        # research tools), not as a delegation-tree node: a tree helper answers
        # only HelperOut and is admitted by its lead's tool call.
        if helper and ref is not None:
            slot = self._helper_agent(ref.profile) or slot
            tokens.append((chain_mod.LOOP_HELPER, chain_mod.LOOP_HELPER.set(True)))
        if slot:
            tokens.append((chain_mod.CURRENT_AGENT, chain_mod.CURRENT_AGENT.set(slot)))
        if req.families:
            # The Evaluator may not share a family with what it judges: a chain
            # entry that does is skipped at run time, as a reviewer's is.
            tokens.append((chain_mod.CANDIDATE_FAMILIES,
                           chain_mod.CANDIDATE_FAMILIES.set(frozenset(req.families))))
        needs = tuple(dict.fromkeys((*(("vision",) if req.images else ()), *req.needs)))
        if needs:
            # Images attached, or a step that needs them: no chain entry without image
            # input answers it, backups and retries included.
            tokens.append((chain_mod.EXTRA_NEEDS, chain_mod.EXTRA_NEEDS.set(needs)))
        extra = {"images": [Path(p) for p in req.images]} if req.images else {}
        if req.cad_review:
            extra["cad_review"] = dict(req.cad_review)
        from harness.review import tree_binding as _tb

        try:
            workspace = self._workspace(req, slot)
        except BaseException as exc:
            # Nothing is asked: the chain variables set above are reset
            # whatever stopped the snapshot.
            for var, tok in reversed(tokens):
                var.reset(tok)
            if not isinstance(exc, _tb.TreeMismatch):
                raise
            # The snapshot is not the commit the call is about: nothing is
            # asked on it, and it is Haskap's defect.
            from harness.record import events as _events

            self.audit.record(_events.TreeMismatch(
                ticket_id=self.ticket.id, round=int(req.iteration or 0),
                candidate_id=req.candidate_id or "", examined_by="check", commit=req.commit,
                detail=str(exc)[:1000]))
            return CallResult(output=None, agent=req.agent, error=str(exc)[:400],
                              harness_fault=str(exc)[:400])
        from harness.subscription import runtime_records

        # An app-scoped (attack_app) call's live terminal joins the run's sealed target: point this
        # call's terminal at it (TARGETS, the only address it may reach, and SEALED, the target to
        # join). Reset with the other call variables (the finally below). No sealed target (not an
        # Attacker, no broker, no launch) leaves them unset: the terminal is then fail-closed.
        sealed = await self._sealed_for(slot, workspace)
        if sealed.get("address") and sealed.get("id"):
            from harness.runtime import terminal_net

            tokens.append((terminal_net.TARGETS, terminal_net.TARGETS.set((sealed["address"],))))
            tokens.append((terminal_net.SEALED, terminal_net.SEALED.set(sealed["id"])))
        # A builder asked about a commit it made answers from a read-only snapshot of it: what
        # it describes is kept in that commit (a resume may take its recorded answer up).
        kept = runtime_records.WORK_KEPT.set(True) if role.value == "builder" and req.commit \
            else None
        try:
            out, conv = await sdk_stages.run_traced_role(
                stage=stage, tracer=self.tracer, ledger=self.ledger, run_id=self.run_id,
                audit=self.audit, ticket_id=self.ticket.id, role=role, spec=spec,
                message=req.message, identity=req.identity, response_schema=SCHEMAS[req.schema],
                config=self.config, config_path=self.config_path,
                workspace=workspace, candidate_id=req.candidate_id or None,
                builder_id=(req.slot or req.agent) if role.value == "builder" else None,
                hook_log=sdk_stages.hook_log_for(self.config, self.run_id),
                entries_used=used,
                _call_sink=conv_ids, **({} if _fresh_evaluation(role, req) else self._records(role)), **extra, **persistence)
        except plan_role.PlanPaused:
            raise
        except Exception as exc:
            from harness.record.budget import find_budget_error

            if type(exc).__name__ == "ContinuityRefused":
                raise           # a Haskap defect: the loop ends on it, nothing is retried
            if find_budget_error(exc) is not None:
                raise           # a spending stop pauses or stops the run, as everywhere
            from harness.runtime import faults

            # A context overflow is Haskap's defect (the size bound let it
            # through), never the work's: it opens a tool_defect blocker.
            fault = faults.find_context_overflow(exc)
            return CallResult(output=None, agent=req.agent, error=f"{type(exc).__name__}: {exc}"[:400],
                              harness_fault=str(fault or ""))
        finally:
            if kept is not None:
                runtime_records.WORK_KEPT.reset(kept)
            for var, tok in reversed(tokens):
                var.reset(tok)
        # The model that answered, after the chain's transitions (an entry
        # skipped for independence did not judge): the last chain entry that
        # did work; the base spec only when no chain was used.
        last = used[-1] if used else None
        model = last.model if last is not None else getattr(spec, "model", "")
        return CallResult(output=out, agent=req.agent, model=model,
                          route=(last.route if last is not None
                                 else str(getattr(spec, "provider", "") or "")),
                          family=_family(model), conversation_id=_conversation_id(conv_ids, conv))

    # Runs one build through the run's Stages.build (approach loop-<builder index modulo the
    # configured builders>, a repair Chain on req.base_ref with its findings) and records it
    # as a build round does.
    # Returns: the BuildOutcome; an abstention has no commit; no configured builder is a
    #   harness_fault; any other build error is an outcome with error set.
    # Errors: re-raises PlanPaused, ContinuityRefused and a request-limit pause.
    # Side effects: sets documentation.BUILD_CONTRACT for the build; records Build or
    #   BuildAbstained; runs git diff on the repository for the files changed from the base.
    async def build(self, req: BuildRequest) -> BuildOutcome:
        from harness.models import Approach
        from harness.pipeline import Chain

        builders = list(getattr(self.config, "builders", ()))
        if not builders:
            return BuildOutcome(candidate_id="", commit="", agent=req.agent,
                                harness_fault="no builder is configured")
        # The builder is the one make_stages assigned to approach "loop-<i>"
        # (cli: one per configured builder).
        approach = Approach(id=f"loop-{req.builder_index % len(builders)}",
                            summary=req.brief, tradeoffs="(loop step: " + req.state + ")")
        chain = Chain(base_ref=req.base_ref, branch="", families=frozenset(),
                      findings=req.findings) if req.base_ref else None
        from harness.specialists import documentation as docs

        tok = docs.BUILD_CONTRACT.set(req.documentation)
        from harness.agents import chain as chain_mod

        # An agent step builds as its own agent (its slot's chain), held to what the
        # step needs at every chain entry.
        held = ([(chain_mod.CURRENT_AGENT, chain_mod.CURRENT_AGENT.set(req.slot))]
                if req.slot else [])
        if req.needs:
            held.append((chain_mod.EXTRA_NEEDS, chain_mod.EXTRA_NEEDS.set(tuple(req.needs))))
        if req.entry:
            from harness.entries import builder as entry_builder

            held.append((entry_builder.ENTRY_BUILD, entry_builder.ENTRY_BUILD.set(
                entry_builder.EntryBuild(req.entry, req.entry_point))))
        try:
            r = await self.stages.build(self.ticket, approach, req.serial or req.iteration, "", chain)
        except Exception as exc:
            from harness.subscription import plan_role

            if isinstance(exc, plan_role.PlanPaused) or type(exc).__name__ == "ContinuityRefused":
                raise
            from harness.record.budget import find_budget_error
            from harness.subscription import request_limit

            stop = getattr(exc, "stop", None) or find_budget_error(exc)   # BuildStopped's
            if request_limit.is_pause(stop):
                # Paused at the run's request limit, or at a call outside the
                # resume's approved plan: the run pauses on it, as the
                # pipeline's does; never a build without a candidate.
                raise stop from exc
            return BuildOutcome(candidate_id="", commit="", agent=req.agent,
                                error=f"{type(exc).__name__}: {exc}"[:400])
        finally:
            for var, t in reversed(held):
                var.reset(t)
            docs.BUILD_CONTRACT.reset(tok)
        self._record_build(r, req.serial or req.iteration)
        delta = None
        if req.base_ref and r.commit_sha:
            from harness.runtime import host_git

            proc = host_git.run(Path(self.config.repo_path), "diff", "--no-renames", "--name-only",
                                req.base_ref, r.commit_sha)
            if proc.returncode == 0:
                delta = tuple(x for x in proc.stdout.splitlines() if x.strip())
        return BuildOutcome(
            # An abstention commits nothing, whatever commit its branch points at
            # (its base): it is not a candidate.
            # Its loop id names the round its build record names (one builder:
            # taken_up_candidate.loop_id), even with no serial given.
            candidate_id=_loop_id(r.candidate_id or "c",
                                                    req.serial or req.iteration),
            commit="" if r.no_change_needed else r.commit_sha, branch=r.branch,
            worktree=r.worktree_path, patch=r.gate_diff.patch, files=tuple(r.gate_diff.files),
            delta_files=delta if delta is not None else tuple(r.diff.files),
            tests_passed=bool(r.test_results.passed and not r.test_results.collected_nothing),
            tests_summary=r.test_results.summary[-2000:], agent=req.agent, model=r.model,
            route="", family=r.family, completion={}, text=r.incomplete or "",
            build=r, abstain_reason=(r.abstain_reason or "no change was needed")
            if r.no_change_needed else "", round=req.serial or req.iteration)

    # Records the build as a build round records it (events.Build or events.BuildAbstained);
    # the run page, Review and the integrity check read these.
    def _record_build(self, b, round_no: int) -> None:
        from harness import pipeline
        from harness.record import events

        if b.no_change_needed:
            self.audit.record(events.BuildAbstained(
                ts=b.finished_at, ticket_id=self.ticket.id, round=round_no, branch=b.branch,
                candidate_id=b.candidate_id, builder_id=b.builder_id, model=b.model,
                family=b.family, approach=b.approach_id, abstain_reason=b.abstain_reason,
                unrelated_observations=list(b.unrelated_observations),
                injection_attempt_reported=b.injection_attempt_reported))
            return
        checks = pipeline.automated_checks(b, self.config.gate,
                                           tuple(self.ticket.requirement_changes or ()))
        self.audit.record(events.Build(
            ts=b.finished_at, ticket_id=self.ticket.id, round=round_no, branch=b.branch,
            candidate_id=b.candidate_id, builder_id=b.builder_id, model=b.model, family=b.family,
            approach=b.approach_id, files=list(b.diff.files), lines_changed=b.diff.lines_changed,
            diff_sha256=b.diff.sha256, tests_passed=b.test_results.passed,
            failing_tests=list(b.test_results.failing_tests),
            flaky_suspected=b.test_results.flaky_suspected, base_ref=b.base_ref,
            base_is_root=b.base_is_root, base_has_no_suite=b.base_has_no_suite,
            production_deletes_only=b.production_deletes_only,
            secret_findings=[x.kind for x in checks["_secret_findings"]],
            dependency_changes=[d.name for d in checks["_dependency_changes"]],
            efficacy_outcome=b.efficacy_outcome, efficacy_detail=b.efficacy_detail,
            efficacy_already_failing=list(b.efficacy_already_failing),
            efficacy_rule=b.efficacy_rule,
            unrelated_observations=list(b.unrelated_observations),
            injection_attempt_reported=b.injection_attempt_reported,
            changed_tests=[t.id for t in b.changed_tests], parent_ref=b.parent_ref,
            incomplete=b.incomplete, parent_family=b.parent_family, lineage=list(b.lineage),
            helpers=[{"node": n, "model": m, "family": f, "commit": c} for n, m, f, c in b.helpers],
            contributors=[{"role": r, "model": m, "family": f, "route": rt}
                          for r, m, f, rt in b.contributors],
            ran=list(b.ran), snapshot=b.snapshot,
            set_aside=[{"path": p, "reason": r} for p, r in b.set_aside],
            flagged_files=[{"path": p, "reason": r} for p, r in b.flagged_files],
            set_aside_dir=b.set_aside_dir, stopped_by=b.stopped_by, launch=b.launch,
            environment=dict(b.environment)))

    # Tells whether the run's repository has commit (git cat-file -e).
    def has_commit(self, commit: str) -> bool:
        from harness.runtime import host_git

        proc = host_git.run(Path(self.config.repo_path), "cat-file", "-e", f"{commit}^{{commit}}")
        return proc.returncode == 0


# The stage each loop role's calls are charged to (the run's stage ceilings).
_STAGE = {"evaluator": "evaluate", "builder": "build", "test_engineer": "test_design",
          "helper": "compare", "rnd_compare": "compare"}


# Returns the model's family for the record, or the unknown family when it cannot be named.
# Never "": a reviewer's producer-family set drops "", which would let a same-family
# Evaluator through, so an error here is recorded as the unknown (fail-closed) family, not as
# "no family".
def _family(model: str) -> str:
    from harness.review.families import UNKNOWN_FAMILY, model_family

    try:
        return model_family(model)
    except Exception:  # noqa: BLE001
        return UNKNOWN_FAMILY


# Returns the answering conversation's identity: the last call id the call noted, else the
# conversation's own id.
def _conversation_id(sink: list, conv) -> str:
    if sink:
        return str(sink[-1])
    cid = getattr(conv, "id", "")
    return str(getattr(cid, "hex", cid) or "")


# Returns the model requests one loop call of role may make, reserved before it starts: the
# bound a plan call of the role has plus its answer-only nudge
# (plan_role.request_bound), or the pipeline's default step limit plus one when no bound is
# configured.
def request_bound(config, role: str) -> int:
    from harness.config import PipelineConfig
    from harness.subscription import plan_role

    bound, nudge, _ = plan_role.request_bound(config, role)
    if bound is None:
        bound, nudge = PipelineConfig.model_fields["max_iterations_per_agent"].default, 1
    return int(bound) + int(nudge)


# Returns the approaches make_stages is built with for a loop run: one per configured
# builder (at least one), so each loop builder index has its own builder.
def loop_approaches(config):
    from harness.models import Approach

    return [Approach(id=f"loop-{i}", summary="", tradeoffs="")
            for i in range(max(1, len(getattr(config, "builders", ()) or ())))]
