# harness/subscription/policy.py
# Purpose: The run's billing frame (``RunBilling``): its agent chains, approved API allowance and recorded billing transitions.
# Used by: harness.subscription (broker, plan_role), harness.agents (chain, roles, sdk_stages, spec), harness.cli,
#   harness.pipeline, harness.delegation (package, runner), harness.loop (calls, judge), harness.github.drafts,
#   harness.providers.accounts, harness.record.escalation_facts, harness.research (helper_search, routes),
#   harness.runtime.dispatch_gate, harness.ui (reader, run_graph), scripts.plan_check,
#   scripts.plan_probe.
# A run routes every call by its agents' frozen chains (``parameters.agents``,
# ``harness.agents.chain``): each entry is a model on the connection that pays for
# it, the primary first, then the person's backups in order. A subscription failure
# never moves work to API keys by itself: the chain moves to its next eligible entry,
# and a paid entry, primary or backup, needs the allowance the person approved
# (checked by ``harness.runtime.dispatch_gate``; a run's budget is never that approval).
# A definition without agents' chains is refused as made by an earlier build
# (``harness.record.run_build``). ``RunBilling``
# carries the chains, the approved allowance and what the run learned, and records
# each move of where work is billed (``billing.jsonl`` beside the run, and the audit
# log). The current run's frame is in the ``BILLING`` context variable.

from __future__ import annotations

import contextlib
import json
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from harness.subscription import classify

# How a plan provider of a record is named.
PLAN_PROVIDERS = {"openai": "ChatGPT plan", "anthropic": "Claude subscription",
                  "kimi-code": "Kimi Code", "glm-coding": "GLM Coding Plan"}
# The policy a run with chains records (``BillingRoutes.policy``).
CHAINS = "chains"


# Each plan session's provider id mapped to the name a person knows its connection
# by, from the adapters (plus ``kimi-code``).
def runtime_names() -> dict[str, str]:
    from harness import providers

    return {**{a.session: a.name for a in providers.registry().values() if a.session},
            "kimi-code": "Kimi Code"}


RUNTIME_NAMES = runtime_names()


# ------------------------------------------------------------------ runtimes

# The id a subscription's runtime is given for a model reference: the model's id
# without its adapter (``openai/gpt-6`` becomes ``gpt-6``), except a Kimi Code
# reference, which its CLI is given whole.
def plan_model(model: str) -> str:
    from harness import providers

    head, mid = providers.split(model)
    return mid if head and head != "kimi-code" and mid else model


# What the page and the validator know of a connected plan, without secrets: the
# stored sign-in's public view plus the pinned runtime's model knowledge (``known``).
@dataclass
class Account:
    provider: str = "openai"
    auth_state: str = "not_connected"
    models: list[str] | None = None
    limit: dict | None = None
    known: dict = field(default_factory=dict)

    # The plan of ``provider`` from its stored sign-in (no secret), with the pinned Codex
    # runtime's model knowledge when connected; ``anthropic`` delegates to ``load_claude``.
    @classmethod
    def load(cls, provider: str = "openai") -> Account:
        from harness.paths import codex_home
        from harness.subscription import codex_runtime, store

        if provider == "anthropic":
            return cls.load_claude()
        pub = store.public(provider)
        known = codex_runtime.known_models(codex_home() / provider) if pub["connected"] else {}
        return cls(provider=provider, auth_state=pub["auth_state"], models=pub.get("models"),
                   limit=pub.get("limit"), known=known)

    # The Claude subscription as Claude Code last reported it (``claude_signin.public``).
    # ``models`` is None (Claude Code lists none); ``known`` comes from the catalogue.
    @classmethod
    def load_claude(cls) -> Account:
        from harness.subscription import claude_signin

        pub = claude_signin.public()
        return cls(provider="anthropic", auth_state=pub["auth_state"], models=None,
                   limit=pub.get("limit"), known=claude_known() if pub["connected"] else {})

    # Whether the plan has a sign-in in any state but ``not_connected``.
    @property
    def connected(self) -> bool:
        return self.auth_state != "not_connected"

    # Whether the recorded usage limit still holds (``accounts.limit_state``, the one rule).
    def limited_now(self, now: float | None = None) -> bool:
        from harness.providers import accounts

        return accounts.limit_state(self.limit, now)["limited"]     # the one rule


# What the catalogue records of each Anthropic model, in the shape of the pinned
# Codex runtime's catalogue: {slug: {display_name, input_modalities}}.
def claude_known() -> dict[str, dict]:
    from harness import providers
    from harness.catalog.enforcement import known_models, model_info

    out = {}
    for ref in known_models():
        head, slug = providers.split(ref)
        if head == "anthropic" and slug:
            caps = set(model_info(ref).get("caps") or ())
            out[slug] = {"display_name": model_info(ref).get("name") or slug,
                         "input_modalities": ["text", *(["image"] if "vision" in caps else [])]}
    return out


ROLE_WORDS = {"builder": "Builder", "planner": "Objective splitter", "spec": "Task Planner",
              "rnd_compare": "Research",
              "synthesizer": "Coordinator", "dependency_check": "Dependency check",
              "escalation": "Escalation summary", "security_reviewer": "Security review",
              "architecture_reviewer": "Architecture review", "test_engineer": "Test engineer",
              "browser_acceptance": "Browser acceptance", "visual_inspector": "Visual inspection",
              "evaluator": "Evaluator",
              "documentation": "Documentation"}



# ------------------------------------------------------------------ in the run

# The run's chains and where its work is billed now. ``state`` is ``plan`` until a
# chain moves a call from a subscription to an API entry (``api_fallback``) or the
# run pauses (``paused``); every change is recorded in ``billing.jsonl`` and the
# audit log. Fields also hold the approved API allowance, what the run found
# unusable (``blocks``), the last subscription failure moved past (for
# ``limit_pause``), the agents required to search, and ``on_limit``.
@dataclass
class RunBilling:
    # How this run's Kimi Code entries reach the model, decided at its start:
    # ``signin`` (the Kimi Code CLI with the Kimi sign-in, on the plan path) or
    # ``key`` (the membership key through the egress proxy, which route_policy
    # restricts except where that restriction is lifted).
    kimi_via: str = ""
    # The subscription accounts the run started with, by route (non-secret
    # identifiers, ``broker.ACCOUNTS_ENV``).
    accounts: dict[str, str] = field(default_factory=dict)
    state: str = "plan"
    run_dir: Path | None = None
    audit: object = None
    # The subscription failure a chain moved past onto an API entry, so a
    # stage that then runs out of the allowance pauses on that limit (and
    # goes on there once it resets): ``limit_pause``.
    last_failure: classify.Failure | None = None
    last_model: str = ""
    last_route: str = ""
    last_role: str = ""
    last_thread: str = ""
    # The per-agent chains the definition froze (``parameters.agents``,
    # harness.agents.chain), by agent id: every call runs on the entry of its
    # agent's chain it is on, whichever route that is.
    chains: dict = field(default_factory=dict)
    # The API allowance the person approved for this run's paid entries,
    # primary or backup, in dollars (0: none; such an entry is then never
    # used in the run, harness.runtime.dispatch_gate).
    allowance_usd: float = 0.0
    # What this run itself found unusable (a route that refused it, a limit it
    # hit), by route or route|model, with until when.
    blocks: dict = field(default_factory=dict)
    # (role, model) -> "subscription" | "api", by the first chain entry that
    # names the pair, and model -> the kinds it runs on: for the callers that
    # ask before any call has chosen its entry.
    pair_kinds: dict = field(default_factory=dict)
    model_kinds: dict = field(default_factory=dict)
    # The agents this run's task requires to search (``search_required``, the
    # research agents allowed to search), and the parameters that say how:
    # an entry whose connection cannot search for them is skipped.
    search_required: frozenset = frozenset()
    search_params: dict | None = None
    # What happens where a chain runs out: ``resume_automatically`` when the
    # run saves its work and resumes by itself at a reset, else ``ask_me``.
    on_limit: str = "ask_me"
    # True for a Task Planner conversation's billing (spec.planner_billing): its paid
    # primary is billed up to the conversation's own limit, not a run's approval
    # (dispatch_gate.for_call).
    conversation: bool = False

    # The run's billing from its definition's chains, with ``state`` as the run's
    # ``billing.jsonl`` last left it (chain events skipped).
    @classmethod
    def from_definition(cls, definition: dict | None, run_dir: Path | None) -> RunBilling:
        b = cls(run_dir=run_dir)
        b.adopt_chains((definition or {}).get("parameters"))
        if run_dir is not None:
            for rec in transitions(run_dir):
                if rec.get("kind") in ("chain_transition", "chain_exhausted"):
                    continue
                b.state = rec.get("to", b.state)
        return b

    # Takes the per-agent chains of a definition's parameters, with the approved
    # allowance, ``on_limit`` (from ``on_chain_exhausted``), the (role, model) and model
    # billing kinds, and the agents required to search. Does nothing without chains.
    def adopt_chains(self, params: dict | None) -> None:
        from harness.agents import chain

        chains = chain.chains_of(params)
        if not chains:
            return
        self.chains = chains
        self.allowance_usd = chain.approved_allowance(params, chains)
        self.on_limit = ("resume_automatically"
                         if (params or {}).get("on_chain_exhausted") == "save_and_resume"
                         else "ask_me")
        for aid in sorted(chains):
            for e in chains[aid].entries:
                kind = chain.kind_of(e.route)
                self.pair_kinds.setdefault((chains[aid].role, e.model), kind)
                self.model_kinds.setdefault(e.model, set()).add(kind)
        from harness.providers.search import search_policy

        self.search_required = search_policy.required_searchers(params)
        self.search_params = dict(params) if self.search_required else None

    # Every (engine role, model) some chain runs on a subscription.
    @property
    def plan_roles(self) -> frozenset[tuple[str, str]]:
        from harness.providers import chain

        return chain.pairs(self.chains, "subscription")

    # Every connection some chain entry names.
    def routes(self) -> set[str]:
        return {e.route for c in self.chains.values() for e in c.entries}

    # Applies more allowance approved for this run's paid entries (at its spending
    # threshold, or when an agent's chain ran out), once, by the run that continues it:
    # the allowance becomes the larger of the current one and ``envelope_after``, never
    # lower. Nothing changes without an approval, chains, or an allowance above 0.
    # Returns: The allowance now in force.
    def apply_approval(self, applied: dict | None) -> float:
        if applied and self.chains and self.allowance_usd > 0:
            after = float(applied.get("envelope_after") or 0.0)
            self.allowance_usd = max(self.allowance_usd, after)
        return self.allowance_usd

    # Every (agent, model, route) some chain entry names, with kind ``plan`` or ``api``,
    # as the run's ``billing_routes`` record carries them.
    def chain_route_rows(self) -> list[dict[str, str]]:
        from harness.providers import chain

        return [{"agent": c.agent_id, "model": e.model, "route": e.route,
                 "kind": "plan" if chain.kind_of(e.route) == "subscription" else "api"}
                for aid in sorted(self.chains) for c in [self.chains[aid]] for e in c.entries]

    # Where a call of ``role`` on ``model`` is billed: ``plan`` or ``api``. Inside a call,
    # the route of the chain entry being run; outside, the kind of the first chain entry
    # naming the pair, or the model's only kind; else the model's own adapter. Never
    # inferred from the model's name.
    def backend_for(self, role: str, model: str) -> str:
        from harness import providers
        from harness.providers import chain

        act = chain.active()
        if act is not None and act.entry.model == model:
            return "plan" if chain.kind_of(act.entry.route) == "subscription" else "api"
        kind = self.pair_kinds.get((role, model))
        if kind is None:
            kinds = self.model_kinds.get(model) or set()
            kind = next(iter(kinds)) if len(kinds) == 1 else None
        if kind is not None:
            return "plan" if kind == "subscription" else "api"
        a = providers.adapter_of(model)
        return "plan" if a is not None and a.route == providers.SUBSCRIPTION else "api"

    # Where calls of these (role, model) pairs will start, asked before they start to size the
    # batch they are admitted in: for a pair with a chain, the entry its chain loop would start
    # on now (chain.dispatch_entry: turned-off, unauthorized and other failing entries passed
    # over); for a pair without one, backend_for.
    # Returns: the (role, model) of each call that starts on an API entry, in order. A call
    #   that no entry can take now is left out.
    def paid_starts(self, pairs) -> list[tuple[str, str]]:
        from harness.agents import chain

        out: list[tuple[str, str]] = []
        rts = chain.routes_now() if self.chains else None
        for role, model in pairs:
            c, e = chain.dispatch_entry(self, role, model, routes=rts) if self.chains \
                else (None, None)
            if c is None:
                if self.backend_for(role, model) == "api":
                    out.append((role, model))
            elif e is not None and chain.kind_of(e.route) == "api":
                out.append((role, e.model))
        return out

    # For a run whose chain moved from a subscription at its limit onto a paid entry and
    # whose allowance then ran out: the pause on that limit, so the run goes on there once
    # it resets. The one place this is decided.
    # Returns: A ``plan_role.PlanPaused`` (not raised here), or None.
    def limit_pause(self, *, stage: str | None):
        if self.state != "api_fallback" or self.last_failure is None:
            return None
        from harness import providers
        from harness.subscription.plan_role import PlanPaused

        a = providers.adapter(self.last_route)
        return PlanPaused(self.last_failure, provider=a.session if a is not None and a.session
                          else self.last_route, model=plan_model(self.last_model),
                          role=self.last_role, thread_id=self.last_thread, stage=stage,
                          note="the API allowance for after the limit is used up")

    # Records a move of where work is billed: ``state`` becomes ``to``.
    # Returns: The row written.
    # Side effects: Appends to the run's ``billing.jsonl`` (when it has a run directory)
    #   and records a ``BillingTransition`` in the audit log (audit errors ignored).
    def record(self, *, to: str, reason: str, role: str, model: str, detail: str = "",
               failure: classify.Failure | None = None, route: str = "") -> dict:
        rec = {"at": time.time(), "from": self.state, "to": to, "reason": reason, "role": role,
               "model": model, "policy": CHAINS, "allowance_usd": self.allowance_usd,
               "detail": detail[:400], "failure": failure.view() if failure else None,
               **({"route": route} if route else {})}
        self.state = to
        if self.run_dir is not None:
            p = Path(self.run_dir) / "billing.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True) + "\n")
        if self.audit is not None:
            from harness.record import events

            with contextlib.suppress(Exception):
                self.audit.record(events.BillingTransition(
                    billed_from=rec["from"], billed_to=to, reason=reason, role=role, model=model,
                    policy=CHAINS, allowance_usd=self.allowance_usd, detail=detail[:400]))
        return rec

    # Appends a chain event (``chain_transition`` or ``chain_exhausted``) to
    # ``billing.jsonl``, beside the billing transitions, in order.
    # Returns: The row written.
    def record_chain(self, row: dict) -> dict:
        rec = {"at": time.time(), **row}
        if self.run_dir is not None:
            p = Path(self.run_dir) / "billing.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
        return rec


# Every row of the run's ``billing.jsonl``, in order (through read_jsonl).
def transitions(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    return list(read_jsonl(Path(run_dir) / "billing.jsonl"))


BILLING: ContextVar[RunBilling | None] = ContextVar("haskap_billing", default=None)


# The run's billing frame, or a fresh empty one outside a run (so nothing outside a
# run shares state).
def current() -> RunBilling:
    return BILLING.get() or RunBilling()
