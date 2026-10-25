# tests/support/chain_world.py
# Purpose: A run's per-agent chains, executed through the production path, for tests.
# Used by: tests/execution/test_chain_execution.py, tests/providers/test_connection_switch.py,
#   tests/planning/test_chain_policy.py, tests/journeys/test_prelive_routes.py,
#   tests/context/test_continuation_paths.py and 22 other test modules.
# ChainWorld is one run's record directory, audit log, ledger and billing, built from a definition
# whose `parameters.agents` carry the chains under test, and the way to make a role call on it:
# run_traced_role builds the agent, the egress proxy forwards by the grant's route, the ledger
# admits each call, and a plan route runs the real pinned Claude Code against its stand-in
# (tests/support/glm_coding_fixture.py). Only the providers are stand-ins:
# * the Kimi Platform: tests/support/kimi_standin.py (KimiApi), answering each request with a
#   reply in its own shape or a Kimi error {"status", "error"} (the GLM API is not supported);
# * the Anthropic and OpenAI APIs: tests/support/provider_standin.py (Apis), whose
#   `script(provider, body, n)` answers with a tool call (the SDK's finish) or an error
#   {"status", "error", "headers"};
# * the GLM Coding Plan: tests/support/zai_coding_world.py, the pinned Claude Code running against it.
# A test saves each connection the way a person saves it (the provider key store, the plan's
# account record), so harness.providers.availability judges what is connected exactly as in a real
# run, and disconnects one by removing its key. Apis and KimiApi only put the keys their stand-ins
# accept in this process's credential store (credentials._SECRETS), which the egress proxy sends.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
APPROACHES = [{"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t", "risks": ""}
              for i in (1, 2, 3)]
FINISH_RESEARCH = {"message": "three approaches", "approaches": APPROACHES}


# The Anthropic and OpenAI APIs on one loopback stand-in, reached through the egress proxy.
# State: `replies` (for each provider, steps answered one per request in order), `fail` (an error
#   answered to every request of a provider or of one of its models, "anthropic/claude-x"), then
#   `default` for every later request.
class Apis:
    # Starts the provider stand-in, points the proxy's anthropic and openai routes at it and puts the
    # keys it accepts in the process's credential store, for the test's lifetime.
    def __init__(self, monkeypatch):
        from harness.runtime import credentials
        from harness.runtime import proxy as proxy_mod
        from tests.support import provider_standin

        self.srv = provider_standin.start()
        for route in ("anthropic", "openai"):
            monkeypatch.setitem(proxy_mod.UPSTREAM, route, self.srv.upstream()[route])
            monkeypatch.setitem(credentials._SECRETS,
                                {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}[route],
                                provider_standin.GOOD[route])
        self.replies: dict[str, list] = {"anthropic": [], "openai": []}
        # An error a provider (or one of its models: `"anthropic/claude-x"`)
        # answers every request with: a client library retries a 429 or a 5xx
        # on its own, so a failure that must persist through those retries is
        # not a one-off reply.
        self.fail: dict[str, dict] = {}
        self.default: dict[str, dict] = {
            "anthropic": {"tool": "finish", "args": FINISH_RESEARCH},
            "openai": {"tool": "finish", "args": FINISH_RESEARCH}}
        self.srv.script = self._script

    # The stand-in's answer for request `n` of `provider`: the next queued reply, else a standing
    # failure for the model or provider, else the default.
    def _script(self, provider, body, n):
        queue = self.replies[provider]
        if queue:
            return queue.pop(0)
        for key in (f"{provider}/{body.get('model')}", provider):
            if key in self.fail:
                return self.fail[key]
        return self.default[provider]

    # The Messages and Responses requests that arrived, optionally for one provider.
    def posts(self, provider: str | None = None) -> list[dict]:
        return [p for p in self.srv.posts if provider in (None, p["provider"])
                and p["path"] in ("/v1/messages", "/v1/responses")]

    # Stops the stand-in.
    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


# The Kimi Platform on a loopback stand-in, reached through the egress proxy: `replies` one per
# request in order, then `default` for every later one (a refusal that must outlast the client
# library's own retries is a `default`). `posts` are the chat requests that arrived.
class KimiApi:
    # Starts the Kimi stand-in, points the proxy's kimi route at it and puts the platform key in the
    # process's credential store, for the test's lifetime.
    def __init__(self, monkeypatch):
        from harness.runtime import credentials
        from harness.runtime import proxy as proxy_mod
        from tests.support import kimi_standin

        self.srv = kimi_standin.start()
        self.key = kimi_standin.PLATFORM_KEY
        monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", self.srv.base + "/v1")
        monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", self.key)
        self.replies: list[dict] = []
        self.default: dict = {"tool_call": ("finish", FINISH_RESEARCH)}
        self.srv.script = self._script

    # The next queued reply, else the default.
    def _script(self, body):
        return self.replies.pop(0) if self.replies else self.default

    # The chat completion requests that arrived.
    @property
    def posts(self) -> list[dict]:
        return [p for p in self.srv.seen
                if p["method"] == "POST" and p["path"] == "/v1/chat/completions"]

    # Stops the stand-in.
    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


# The Kimi Platform's own answer for a balance that is used up (HTTP 429).
def kimi_balance() -> dict:
    return {"status": 429, "error": {"type": "exceeded_current_quota_error",
                                     "message": "Your account is suspended due to insufficient "
                                                "balance"}}


# The Kimi Platform's answer for a refused key (HTTP 401).
def kimi_key_refused() -> dict:
    return {"status": 401, "error": {"type": "invalid_authentication_error",
                                     "message": "Invalid Authentication"}}


# The Anthropic API's own answer for an overloaded service (HTTP 529).
def overloaded() -> dict:
    return {"status": 529, "error": {"type": "error", "error": {
        "type": "overloaded_error", "message": "Overloaded"}}}


# The Anthropic API's answer for a credit balance that is too low (HTTP 400).
def credit_balance_low() -> dict:
    return {"status": 400, "error": {"type": "error", "error": {
        "type": "invalid_request_error",
        "message": "Your credit balance is too low to access the Anthropic API."}}}


# OpenAI's answer for an exceeded quota (HTTP 429).
def insufficient_quota() -> dict:
    return {"status": 429, "error": {"error": {
        "type": "insufficient_quota", "code": "insufficient_quota",
        "message": "You exceeded your current quota"}}}


# One chain entry: a route and a model.
def entry(route: str, model: str) -> dict:
    return {"route": route, "model": model}


# One agent of a definition: its profile, parent and chain.
def agent(profile: str, *chain: dict, parent: str | None = None) -> dict:
    return {"profile": profile, "parent": parent, "chain": list(chain), "edited": False}


# A version 4 definition whose parameters are what the chain executor reads: the frozen agents, the
# approved allowance, the run's allowance in USD and what happens when a chain runs out.
def definition(agents: dict, *, allowance: bool | float = True, run_usd: float = 3.0,
               on_exhausted: str = "pause") -> dict:
    params = {"agents": agents, "run_usd": run_usd, "allowance_approved": allowance,
              "on_chain_exhausted": on_exhausted}
    return {"version": 4, "parameters": params}


# One run on chains. State: the run directory, the config, the chains of the definition, the
# ledger (priced for the API models on the chains), the audit log, the tracer and `billing`, the
# run's RunBilling.
class ChainWorld:
    # Builds the run's records and billing from `definition_` and makes every model spec fail fast.
    # Inputs: ceiling bounds the ledger (run and every stage); api_retries is the client retry count.
    def __init__(self, tmp_path: Path, config, definition_: dict, monkeypatch, *,
                 run_id: str = "run-chain", ceiling: float = 3.0, api_retries: int = 0):
        from harness.agents import chain
        from harness.record import prices
        from harness.record.audit import AuditLog
        from harness.record.budget import Ledger
        from harness.record.observability import TraceLog, Tracer
        from harness.subscription import policy

        self.tmp, self.run_id = Path(tmp_path), run_id
        self.root = self.tmp / "runs"
        self.run_dir = self.root / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.definition = definition_
        self.config = config.model_copy(update={"repo_path": self.tmp, "runs_root": self.root})
        self.chains = chain.chains_of(definition_["parameters"])
        api_models = sorted({e.model for c in self.chains.values() for e in c.entries
                             if chain.kind_of(e.route) == "api"})
        self.ledger = Ledger(run_usd_ceiling=ceiling,
                             envelope_usd=ceiling,
                             stage_usd_ceilings={s: ceiling for s in
                                                 ("compare", "build", "review", "synthesize",
                                                  "dependency_check", "escalate", "plan")},
                             prices=prices.snapshot_for(api_models) if api_models else None)
        self.audit = AuditLog(self.root, run_id)
        self.tracer = Tracer(TraceLog(self.root, run_id))
        self.billing = policy.RunBilling.from_definition(definition_, self.run_dir)
        self.billing.audit = self.audit
        self._patch_specs(monkeypatch, api_retries)

    # Makes every model run with settings that fail fast (one-second retry waits, `retries` retries):
    # the chain is what is under test, not a client's retry wait.
    # Side effects: monkeypatches harness.workflow.v4.spec_for for the test.
    @staticmethod
    def _patch_specs(monkeypatch, retries: int) -> None:
        from harness import providers
        from harness.config import ModelSpec
        from harness.workflow import v4

        # The fast-failing ModelSpec for `model`, on its provider's key variable.
        def spec_for(model, role, config_path):
            a = providers.adapter_of(model)
            return ModelSpec(model=model, api_key_env=a.env if a else "LLM_API_KEY",
                             temperature=1.0, max_output_tokens=4000, num_retries=retries,
                             retry_min_wait=1, retry_max_wait=1)

        monkeypatch.setattr(v4, "spec_for", spec_for)

    # The ModelSpec the run uses for `model`.
    def spec(self, model: str):
        from harness.workflow import v4

        return v4.spec_for(model, "builder", CONFIG)

    # ------------------------------------------------------------ calls

    # Makes one call of `agent_id` from its primary, the way a stage makes it, with the run's billing
    # and current agent set, inside the egress proxy.
    # Returns: run_traced_role's (out, conversation).
    # Errors: whatever the call raises is left to the test.
    def call(self, agent_id: str = "research", *, role=None, schema=None, message="Compare.",
             stage="compare", workspace=None, runtime_env=None, **extra):
        from harness.agents import chain as chain_mod
        from harness.agents import sdk_stages
        from harness.agents.schemas import CompareOut
        from harness.models import Role
        from harness.runtime import proxy as proxy_mod
        from harness.subscription import policy

        tracer = extra.pop("tracer", self.tracer)
        chain = self.chains[agent_id]
        role = role or Role(chain.role)
        schema = schema or CompareOut
        spec = self.spec(chain.entries[0].model)

        # Runs the traced role with the billing and agent context variables set, resetting them after.
        async def go():
            tok = policy.BILLING.set(self.billing)
            ag = chain_mod.CURRENT_AGENT.set(agent_id)
            try:
                with proxy_mod.egress(runs_root=self.root, run_id=self.run_id,
                                      ledger=self.ledger):
                    return await sdk_stages.run_traced_role(
                        stage=stage, tracer=tracer, ledger=self.ledger, run_id=self.run_id,
                        audit=self.audit, role=role, spec=spec, message=message,
                        response_schema=schema, config=self.config, config_path=CONFIG,
                        workspace=workspace or self.tmp,
                        hook_log=(self.run_dir / "hooks.jsonl").resolve(), **extra)
            finally:
                policy.BILLING.reset(tok)
                chain_mod.CURRENT_AGENT.reset(ag)

        return asyncio.run(go())

    # ------------------------------------------------------------ what happened

    # The run's audit events named `name`; [] without an audit log.
    def events(self, name: str) -> list[dict]:
        path = self.run_dir / "audit.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(x) for x in path.read_text().splitlines()]
        return [r for r in rows if r.get("event") == name]

    # The run's chain_transition events.
    def transitions(self) -> list[dict]:
        return self.events("chain_transition")

    # The run's billing.jsonl rows; [] without the file.
    def billing_rows(self) -> list[dict]:
        path = self.run_dir / "billing.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    # (route, model) of every call that ran, in order, from the record (plan calls and dispatched
    # API calls).
    def route_calls(self) -> list[tuple[str, str]]:
        rows = [r for r in (json.loads(x) for x in
                            (self.run_dir / "audit.jsonl").read_text().splitlines())
                if r.get("event") in ("plan_call", "call_dispatched")]
        return [(r.get("route", ""), r["model"]) for r in rows]
