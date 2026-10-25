# tests/support/delegation_world.py
# Purpose: A hierarchy of agents on several connections, each a local stand-in, run through the production path.
# Used by: tests/delegation/test_delegation_hierarchy.py, tests/planning/test_delegation_hierarchy_plan.py,
#   tests/providers/test_connection_switch_helpers.py, tests/providers/test_disconnect_in_run.py,
#   tests/support/glm_delegation_scenario.py, tests/support/demo_scenarios.py,
#   tests/delegation/test_delegation_routes.py, tests/subscriptions (builder_document_tools).
# Hierarchy is one run's worth of what delegation needs: a working copy and a builder's worktree (or
# a reviewer's snapshot), the run's ledger, audit and spans; a Plan scripts each agent by its
# opening message, and Connections starts the stand-ins the agents use:
# * the OpenAI and Anthropic APIs (tests/support/provider_standin.py), through the egress proxy,
#   with the keys the stand-in accepts;
# * the Kimi Platform (tests/support/kimi_standin.py), through the egress proxy;
# * the GLM Coding Plan, the pinned Claude Code against tests/support/zai_coding_world.py (the
#   glm_coding fixture of tests/support/glm_coding_fixture.py).
# A lead is run with `run`, as the pipeline runs it (run_traced_role inside the run's egress proxy,
# its delegation tree built from the definition's `parameters.agents`), and the tree is closed after
# it, as a run's end does. Nothing here reaches a real provider: every endpoint is on 127.0.0.1.
# ScriptedRun in tests/support/glm_delegation_scenario.py builds on it.

from __future__ import annotations

import asyncio
import json
import subprocess
import threading
from pathlib import Path

from harness import delegation as dlg

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"

# What a lead's own request offers beside the harness's tools: nothing of the
# SDK's, the runtime's or the provider's (tests/delegation/test_delegation_routes.py).
SDK_OWN = frozenset({"task", "task_tool_set", "workflow", "workflow_tool_set", "tom_consult",
                     "sleeptime_compute", "invoke_skill", "switch_llm",
                     "inspect_image_with_vision", "Agent", "Task", "spawn_agent"})
HASKAP_TOOLS = frozenset({"terminal", "file_editor", "task_tracker", "delegate", "think",
                          "finish", "inspect_archive", "run_tests", "code_search",
                          "git_history", "read_document", "query_data", "make_chart"})


# Returns: The Builder's document, data and chart tools on this computer, by the names a model
#   sees (harness.agents.roles.builtin_document_tools): data queries and charts always, the
#   document reader only where the document readers are installed.
def builder_document_tools() -> frozenset[str]:
    from harness.agents import document_tools, roles
    from harness.models import Role

    names = {"read_documents": document_tools.READ_NAME, "query_data": document_tools.QUERY_NAME,
             "make_charts": document_tools.CHART_NAME}
    return frozenset(names[c] for c in roles.builtin_document_tools(Role.BUILDER)[0])


# Runs git in `cwd` and returns its stripped stdout.
# Errors: subprocess.CalledProcessError on failure.
def git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# The run's audit events named `name`; [] without an audit log.
def events(run_dir: Path, name: str) -> list[dict]:
    path = run_dir / "audit.jsonl"
    rows = [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r.get("event") == name]


# A SHA-256 digest of every file under `root` with its relative path (__pycache__ left out, the
# bytecode its own test runs leave).
def tree_digest(root: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes())
    return h.hexdigest()


# The run's proxy.jsonl rows; [] without the file.
def proxy_rows(run_dir: Path) -> list[dict]:
    path = run_dir / "proxy.jsonl"
    return [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []


# ------------------------------------------------------------------ reading a request

# The text of a message content (a string or a list of text parts).
def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


# The opening message of the conversation a request belongs to, whatever the protocol (Chat
# Completions, Messages, Responses): what names the agent.
def first_user(body: dict) -> str:
    for m in body.get("messages") or []:
        if m.get("role") == "user":
            return _text(m.get("content"))
    for it in body.get("input") or []:
        if isinstance(it, dict) and it.get("role") == "user":
            return _text(it.get("content"))
    return ""


# The names of the tools a request offers (either protocol's shape).
def tool_names(body: dict) -> set[str]:
    out = set()
    for t in body.get("tools") or []:
        name = t.get("name") or (t.get("function") or {}).get("name")
        if name:
            out.add(name)
    return out


# Asserts that a request offers Haskap's tools and nothing else: none of the SDK's, the runtime's
# or the provider's own sub-agent or task tools, and `delegate` exactly when the agent may ask.
# Errors: AssertionError otherwise.
def assert_haskap_tools(body: dict, *, may_delegate: bool) -> None:
    names = {n.removeprefix("mcp__haskap__") for n in tool_names(body)} - {"StructuredOutput"}
    assert names <= HASKAP_TOOLS, sorted(names)
    assert not names & SDK_OWN
    assert ("delegate" in names) == may_delegate, sorted(names)


# ------------------------------------------------------------------ scripting agents

# A scripted tool call step.
def call(name: str, **args) -> tuple[str, dict]:
    return (name, args)


# A scripted finish step with `fields`.
def finish(**fields) -> tuple[str, dict]:
    return ("finish", {"message": "done", **fields})


BUILT = finish(implemented=True, no_change_needed=False, abstain_reason="", blocked_reason="",
               what_changed="from helpers", test_added="", unrelated_observations=[])


# Research's finish step with `n` approaches.
def approaches(n: int = 3) -> tuple[str, dict]:
    return finish(approaches=[{"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t",
                               "risks": ""} for i in range(1, n + 1)])


# A reviewer's finish step with verdict `kind` and the review's other fields.
def verdict(kind: str = "pass", **kw) -> tuple[str, dict]:
    return finish(verdict=kind, reasoning=kw.pop("reasoning", "I read it and ran its tests."),
                  findings=[], checked=["src/paginate.py"], evidence_claim="",
                  evidence_test_path="", evidence_command="", evidence_observed="",
                  evidence_test_source="", test_changes=[], injection_attempt_detected=False,
                  **kw)


# A step an agent answers every request with, from then on (a runtime retries a refusal itself,
# so a limit is not one request's answer).
class Always:
    # Keeps the step.
    def __init__(self, step) -> None:
        self.step = step


# What each agent does, by its opening message (a helper's is `ASSIGNMENT d<n>`), one step per
# request it makes (or an Always, which answers every request after the steps before it). `seen`
# records which route each agent's requests arrived on; `errors` the requests no script answered
# (a test asserts there are none). Guarded by `lock`: stand-ins answer from several threads.
class Plan:
    # No agents scripted yet.
    def __init__(self) -> None:
        self.steps: dict[str, list] = {}
        self.lock = threading.Lock()
        self.seen: list[tuple[str, str]] = []
        self.errors: list[str] = []

    # Scripts the agent opening with `marker`: all its requests, or with `on` only those that reach
    # that route (an agent that moves down its chain is answered by each connection in turn).
    def agent(self, marker: str, *steps, on: str | None = None) -> None:
        self.steps[(marker, on)] = list(steps)

    # The next step for a request on `route`, preferring a route-specific script.
    # Returns: the step; a placeholder finish (with an entry in `errors`) when no script answers.
    def pop(self, route: str, body: dict):
        text = first_user(body)
        with self.lock:
            mine = [k for k in self.steps if text.startswith(k[0]) and k[1] in (None, route)]
            for marker, on in sorted(mine, key=lambda k: k[1] is None):
                steps = self.steps[(marker, on)]
                if not steps:
                    self.errors.append(f"{marker!r} asked for more than its script on {route}")
                    break
                self.seen.append((marker, route))
                if isinstance(steps[0], Always):
                    return steps[0].step
                return steps.pop(0)
        self.errors.append(f"no script for {text[:120]!r} on {route}")
        return ("finish", {"message": "unscripted"})

    # The routes the agent opening with `marker` was answered on.
    def routes_of(self, marker: str) -> set[str]:
        return {r for m, r in self.seen if m == marker}

    # The shapes each stand-in answers in

    # A step may also be the stand-in's own raw answer (a dict): a provider's
    # refusal, for example, which the agent's script cannot spell as a tool call.

    # The Anthropic/OpenAI stand-in's answer, in its shape.
    def provider(self, provider: str, body: dict, n: int) -> dict:
        step = self.pop(provider, body)
        if isinstance(step, dict):
            return step
        return {"tool": step[0], "args": step[1]}

    # The GLM API stand-in's answer, in its shape.
    def zai(self, body: dict) -> dict:
        step = self.pop("glm", body)
        return step if isinstance(step, dict) else {"tool_call": step}

    # The Kimi Platform stand-in's answer (a raw dict step is its own reply, for example
    # `{"status": 429, "error": {...}}`).
    def kimi(self, body: dict) -> dict:
        step = self.pop("kimi", body)
        return step if isinstance(step, dict) else {"tool_call": step}

    # The Claude Code stand-in's answer for the GLM Coding Plan: a finish becomes the structured answer
    # filled to the request's schema, any other tool an mcp__haskap__ call.
    def coding(self, body: dict, n: int) -> dict:
        from tests.support.claude_standin import answer_schema, minimal

        step = self.pop("glm-coding", body)
        if isinstance(step, dict):
            return step
        name, args = step
        if name == "finish":
            schema = answer_schema(body)
            return {"structured": minimal(schema, value={k: v for k, v in args.items()
                                                         if k != "message"})}
        return {"tool": f"mcp__haskap__{name}", "input": args}


# ------------------------------------------------------------------ the connections

# The API stand-ins a hierarchy reaches through the egress proxy, started as the test asks.
class Connections:
    # Starts the requested stand-ins, points the proxy's routes at them and puts their keys in the
    # process's credential store; with `home`, also saves the keys as a person would.
    # Side effects: monkeypatches the proxy upstreams and credential store for the test.
    def __init__(self, monkeypatch, plan: Plan, *, providers: bool = True, glm: bool = False,
                 kimi: bool = True, home: Path | None = None):
        from harness.runtime import credentials, provider_keys
        from harness.runtime import proxy as proxy_mod
        from tests.support import (
            glm_fixture,
            kimi_standin,
            provider_standin,
            zai_standin,
        )

        self.plan = plan
        self.providers = self.glm = self.kimi = None
        if providers:
            self.providers = provider_standin.start()
            self.providers.script = plan.provider
            monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", self.providers.upstream()["openai"])
            monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic",
                                self.providers.upstream()["anthropic"])
            monkeypatch.setitem(credentials._SECRETS, "OPENAI_API_KEY",
                                provider_standin.GOOD["openai"])
            monkeypatch.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY",
                                provider_standin.GOOD["anthropic"])
            if home is not None:
                provider_keys.save("openai", provider_standin.GOOD["openai"])
                provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
        if glm:
            # The GLM API is not supported: its stand-in only shows that
            # nothing reaches it (no key can be saved for it).
            self.glm = glm_fixture.attach(monkeypatch, zai_standin.start())
            self.glm.script = plan.zai
        if kimi:
            self.kimi = kimi_standin.start()
            self.kimi.script = plan.kimi
            monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", self.kimi.base + "/v1")
            monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
            if home is not None:
                provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)

    # The requests that reached `route`'s stand-in, as {"body", "headers"}.
    def posts(self, route: str) -> list[dict]:
        if route == "glm":
            return [{"body": p["body"], "headers": p["headers"]} for p in self.glm.posts
                    if isinstance(p["body"], dict) and p["path"].endswith("/chat/completions")]
        if route == "kimi":
            return [{"body": p["body"], "headers": p["headers"]} for p in self.kimi.seen
                    if p["method"] == "POST" and p["path"] == "/v1/chat/completions"]
        return [{"body": p["body"], "headers": p["headers"]} for p in self.providers.posts
                if p["provider"] == route and p["path"] in ("/v1/messages", "/v1/responses")]

    # The agents (by opening message, its first line to 40 characters) whose requests reached
    # `route`, in order.
    def who(self, route: str) -> list[str]:
        return [first_user(p["body"]).split("\n", 1)[0][:40] for p in self.posts(route)]

    # Stops every stand-in started.
    def close(self) -> None:
        if self.providers is not None:
            self.providers.shutdown()
        if self.glm is not None:
            self.glm.release.set()
            self.glm.shutdown()
            self.glm.server_close()
        if self.kimi is not None:
            self.kimi.shutdown()
            self.kimi.server_close()

    # The Authorization values of Kimi Platform requests that were not the one key saved for it.
    def wrong_keys(self, route: str = "kimi") -> list[str]:
        from tests.support import kimi_standin

        want = "Bearer " + kimi_standin.PLATFORM_KEY
        return [p["headers"].get("Authorization", "") for p in self.posts(route)
                if p["headers"].get("Authorization", "") != want]


# ------------------------------------------------------------------ a declared team

# Returns: The team slot of a lead declared by declared_for for `model` (a model reference, or a
#   (route, model) pair).
def agent_for(model) -> str:
    route, ref = model if isinstance(model, tuple) else (model.split("/", 1)[0], model)
    return f"lead-{route}-{ref.replace('/', '-')}"


# Returns: A parameters.agents declaration with, for each model (a model reference whose prefix
#   is its route, or a (route, model) pair), a top-level Lead Builder (agent_for) with one helper
#   of each kind under it (".reader": Research helper, ".builder": Builder helper, ".reviewer":
#   Review helper), all on that one route and model: a tree whose helpers run as their asker does.
def declared_for(*models) -> dict:
    out: dict = {}
    for m in models:
        out.update(lead_of(agent_for(m), m))
    return out


# Returns: The parameters.agents entries of one top-level lead `agent_id` (profile `profile`) on
#   `model` with one helper of each kind under it on `helpers` (default: the lead's own chain;
#   as declared_for). A chain is a model reference, a (route, model) pair or a list of them.
#   With nested, the ".builder" helper is itself a Lead Builder with one Builder helper
#   (".builder.builder") of its own.
def lead_of(agent_id: str, model, profile: str = "lead-builder", *, helpers=None,
            nested: bool = False) -> dict:
    # Returns: the chain entries of a model reference, a pair or a list of them.
    def chain_of(m) -> list[dict]:
        if isinstance(m, list):
            return [e for x in m for e in chain_of(x)]
        route, ref = m if isinstance(m, tuple) else (m.split("/", 1)[0], m)
        return [{"route": route, "model": ref}]

    chain = chain_of(model)
    below = chain_of(helpers) if helpers is not None else chain
    out = {agent_id: {"profile": profile, "parent": None, "chain": chain}}
    for kind, helper in (("reader", "research-helper"), ("builder", "builder-helper"),
                         ("reviewer", "reviewer-helper")):
        out[f"{agent_id}.{kind}"] = {"profile": helper, "parent": agent_id, "chain": list(below)}
    if nested:
        out[f"{agent_id}.builder"]["profile"] = "lead-builder"
        out[f"{agent_id}.builder.builder"] = {"profile": "builder-helper",
                                              "parent": f"{agent_id}.builder", "chain": list(below)}
    return out


# Returns: The declaration a role call's tree needs (lead_of): its agent (builder_id, else the
#   role's team slot) as a lead of the role's profile, on the role's chain in billing (a
#   RunBilling with chains) and its helpers on the helper chain there, else both on spec's model.
def lead_for_call(role, builder_id: str, spec, billing=None, *, nested: bool = False) -> dict:
    from harness.delegation.agents import ROLE_SLOTS

    rv = str(getattr(role, "value", role))
    aid = builder_id or ROLE_SLOTS.get(rv, (rv,))[0]
    profile = {"builder": "lead-builder", "rnd_compare": "lead-researcher"}.get(rv, "lead-reviewer")
    chains = getattr(billing, "chains", None) or {}
    entries = lambda r: next(([(e.route, e.model) for e in c.entries]
                              for c in chains.values() if c.role == r), None)
    own = entries(rv) or spec.model
    return lead_of(aid, own, profile, helpers=entries("helper") or own, nested=nested)


# ------------------------------------------------------------------ the run

# Model settings for a stand-in: the route's credential, one try (a failure is the point of some
# tests, and must not wait out a backoff).
def fast_spec(model: str, role: str = "helper"):
    from harness import providers
    from harness.config import ModelSpec

    a = providers.adapter_of(model)
    return ModelSpec(model=model, api_key_env=a.env if a else "LLM_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)


# One run: a repository with a builder's worktree, the ledger, the audit and the spans; `run` runs
# a lead in it. After a run, `tree` and `checkpoint` hold its delegation tree and closing checkpoint.
class Hierarchy:
    PRICED = ("kimi/kimi-k3", "openai/gpt-5.6-terra", "anthropic/claude-sonnet-5")

    # Makes the repository with one commit and the worktree, and the run's ledger (priced for
    # `models`), audit and tracer.
    def __init__(self, tmp_path: Path, config, *, run_id: str = "run-h", ceiling: float = 3.0,
                 models=PRICED):
        from harness.record import prices
        from harness.record.audit import AuditLog
        from harness.record.budget import Ledger
        from harness.record.observability import TraceLog, Tracer
        from harness.runtime import git_ops

        self.repo = tmp_path / "copy"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "app.py").write_text("print('hi')\n")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "paginate.py").write_text("def total(xs):\n    return sum(xs)\n")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
        self.wt = git_ops.create_worktree(repo=self.repo, root=self.repo / ".haskap-worktrees",
                                          branch=f"harness/{run_id}/aaaaaaaaaa", base_ref="HEAD")
        self.run_id, self.runs = run_id, tmp_path / "runs"
        self.run_dir = self.runs / run_id
        self.tmp_path = tmp_path
        self.config = config.model_copy(update={"repo_path": self.repo, "runs_root": self.runs})
        self.ledger = Ledger(
            run_usd_ceiling=ceiling, envelope_usd=ceiling,
            stage_usd_ceilings={"build": ceiling, "compare": ceiling, "review": ceiling},
            prices=prices.snapshot_for(list(models)))
        self.audit = AuditLog(self.runs, run_id)
        self.tracer = Tracer(TraceLog(self.runs, run_id))
        self.tree: dlg.DelegationTree | None = None
        self.checkpoint = None

    # Records the run's start as a run records it: the mode the run's config (and so its saved
    # definition) was resolved for, which a resume checks the definition against. A run's
    # conversations are persisted under `conversations` (pass it as a call's resume_dir).
    def record_start(self, *, objective: str, workflow_sha256: str, ticket_path: str = "") -> None:
        from harness.record import events
        from harness.runtime import confine

        self.audit.record(events.RunStart(
            objective=objective, ticket_path=ticket_path, config="config/pipeline.yaml",
            mode=self.config.mode, resumed_from="", tool_confinement=confine.abi(),
            workflow_sha256=workflow_sha256, role_instructions=events.ROLE_INSTRUCTIONS))

    # Where the run's conversations are persisted, as a run keeps them.
    @property
    def conversations(self) -> Path:
        return self.run_dir / "conversations"

    # A reviewer's snapshot of the candidate: its files only, no history, no author.
    def snapshot(self, name: str = "candidate-a-security") -> Path:
        snap = self.tmp_path / "snapshots" / name
        snap.mkdir(parents=True)
        (snap / "src").mkdir()
        (snap / "src" / "paginate.py").write_text(
            "def total(xs):\n    return sum(xs)\n")
        return snap

    # The run's spans so far.
    def spans(self) -> list:
        return self.tracer.log.read()

    # The run's billing as a definition that declares these agents makes it (RunBilling.adopt_chains):
    # every call runs on the entry of its agent's chain, whichever connection that is, and the API
    # entries are paid from the approved allowance.
    def billing(self, agents: dict, *, allowance: float = 3.0, run_id: str | None = None):
        from harness.subscription import policy

        b = policy.RunBilling(run_dir=self.runs / (run_id or self.run_id), audit=self.audit)
        b.adopt_chains({"agents": agents, "run_usd": allowance, "allowance_approved": allowance})
        return b

    # Makes one role call with a delegation tree, as a run makes it; the tree is closed after it
    # (reason "ended"). A run that declares agents has its billing from them unless one is given.
    # Returns: run_traced_role's result.
    # Errors: whatever the call raises is left to the test.
    def run(self, *, agents: dict | None, limits: dlg.Limits, billing=None, spec_for=fast_spec,
            replay_from: Path | None = None, run_id: str | None = None, **call):
        from harness.agents import sdk_stages
        from harness.runtime import proxy as proxy_mod
        from harness.subscription import policy

        rid = run_id or self.run_id
        if billing is None and agents:
            billing = self.billing(agents, run_id=rid)
        self.tree = dlg.DelegationTree(
            limits, run_dir=self.runs / rid, audit=self.audit, agents=agents,
            spec_for=spec_for, replay_from=replay_from)

        # Runs the traced role with the tree and billing context set, inside the egress proxy.
        async def go():
            tok = dlg.TREE.set(self.tree)
            btok = policy.BILLING.set(billing) if billing is not None else None
            try:
                with proxy_mod.egress(runs_root=self.runs, run_id=rid, ledger=self.ledger):
                    try:
                        return await sdk_stages.run_traced_role(
                            tracer=self.tracer, ledger=self.ledger, run_id=rid,
                            audit=self.audit, ticket_id="T-1", round=1, config=self.config,
                            config_path=CONFIG, hook_log=(self.runs / rid / "hooks.jsonl").resolve(),
                            **call)
                    finally:
                        self.checkpoint = await self.tree.close(reason="ended",
                                                                ledger=self.ledger)
            finally:
                if btok is not None:
                    policy.BILLING.reset(btok)
                dlg.TREE.reset(tok)

        return asyncio.run(go())
