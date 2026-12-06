# tests/delegation/test_delegation_routes.py
# Purpose: Checks delegated helpers on every provider route, and what reaches each
#   provider: Haskap's tools only, the helper on the same route under the same
#   restrictions, and each route's documented credential and client identity.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests; its helpers and fixtures are imported by
#   test_delegated_research_on_plans.py and test_replayed_research_lineage.py under
#   tests/delegation, tests/journeys/test_evaluator_routes.py and
#   test_documentation_routes.py, tests/context/test_helper_run_records.py and
#   tests/subscriptions/test_research_reads_repository.py.
#
# Haskap delegates with its own delegate tool (harness.delegation): a helper is
# a normal Haskap role call on the asking role's model and billing route. A role
# that may delegate runs on each supported route and asks for a helper; the
# checks are on what reached the provider's stand-in: the tools offered are
# Haskap's, delegate among them, and none of the provider's, the runtime's or
# the SDK's own (no sub-agent, task, shell, file, web or other hosted tool); the
# helper ran on the same route; each route's credential and client identity are
# the documented ones, and a subscription credential never passes through
# Haskap's API client. Every route runs against local stand-ins on 127.0.0.1
# only. The API routes (OpenAI, Anthropic, Kimi Platform, Kimi Code with a
# membership key) run the production path, the SDK agent and the egress proxy.
# The ChatGPT plan, Kimi Code sign-in, the Claude subscription and the GLM Coding
# Plan run the pinned runtimes against stand-in accounts. See
# docs/guides/workflows.md, Delegation.

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path

import pytest

from harness import delegation as dlg
from harness.record.audit import AuditLog
from tests.support import delegation_world as dw
from tests.support import glm_coding_fixture, testroot

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import (  # noqa: F401
    lift_claude_relay,
    lift_kimi_key,
)
from tests.support.product import USER_AGENT

ROOT = Path(__file__).resolve().parents[2]

# The GLM Coding Plan on stand-ins (pinned Claude Code, stand-in Z.ai coding endpoint), as
# a fixture of this module under a name that cannot be taken for the GLM API's.
glm_coding = glm_coding_fixture.glm

# What the SDK registers or attaches by itself, beside the tools a role is
# given: its own sub-agent, task and workflow tools, and the built-ins it can
# add on its own (openhands.sdk.tool.builtins). None of them may reach a model.
SDK_OWN = frozenset({"task", "task_tool_set", "workflow", "workflow_tool_set", "tom_consult",
                     "sleeptime_compute", "invoke_skill", "switch_llm",
                     "inspect_image_with_vision"})
DELEGATE_OPERATIONS = ["assign", "results", "cancel", "integrate"]
# A builder that may delegate, and its helper at the depth limit (no further
# helpers): Haskap's tools, nothing else.
# The lead builder also has the developer, document, data and chart tools its profile lists
# (the document reader where the readers are installed); a helper has none.
DEV_TOOLS = {"run_tests", "code_search", "git_history", *dw.builder_document_tools()}
BUILDER_TOOLS = {"terminal", "file_editor", "inspect_archive", "task_tracker", "delegate",
                 "think", "finish", *DEV_TOOLS}
HELPER_TOOLS = BUILDER_TOOLS - {"delegate"} - DEV_TOOLS


# Runs git in cwd.
# Returns: Its stripped stdout.
# Errors: subprocess.CalledProcessError when git fails.
def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Returns: The audit rows of run_dir whose event is name, or [] when there is no audit.
def _events(run_dir: Path, name: str) -> list[dict]:
    path = run_dir / "audit.jsonl"
    return [json.loads(ln) for ln in path.read_text().splitlines()
            if json.loads(ln).get("event") == name] if path.exists() else []


# Skips the test when bubblewrap or Landlock ABI 6 is missing.
def _needs_confined_shell():
    from harness.runtime import confine, sandbox

    if not sandbox.available()[0] or confine.abi() < 6:
        pytest.skip("the confined shell needs bubblewrap and Landlock ABI 6")


# ------------------------------------------------------------------ reading a request

# Returns: Each tool a request offers in one shape whatever the protocol: its name, its
#   kind ("function" for OpenAI and Kimi function tools, "custom" for an Anthropic tool
#   with no type, anything else a hosted or provider tool) and its parameters.
def tools_of(body: dict) -> list[dict]:
    out = []
    for t in body.get("tools") or []:
        if isinstance(t.get("function"), dict):                  # Chat Completions
            out.append({"name": t["function"].get("name"), "kind": t.get("type"),
                        "params": t["function"].get("parameters") or {}})
        elif "input_schema" in t:                                # Anthropic Messages
            out.append({"name": t.get("name"), "kind": t.get("type") or "custom",
                        "params": t["input_schema"]})
        else:                                                    # Responses, or a hosted tool
            out.append({"name": t.get("name"), "kind": t.get("type"),
                        "params": t.get("parameters") or {}})
    return out


# Returns: True when a tool result is already in the conversation, in any protocol's
#   shape.
def _acted(body: dict) -> bool:
    for m in body.get("messages") or []:
        if m.get("role") == "tool":
            return True
        if isinstance(m.get("content"), list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"]):
            return True
    return any(isinstance(it, dict) and it.get("type") == "function_call_output"
               for it in body.get("input") or [])


# Returns: The property names of the request's finish tool.
def _finish_fields(body: dict) -> set[str]:
    fin = next((t for t in tools_of(body) if t["name"] == "finish"), None)
    return set(((fin or {}).get("params") or {}).get("properties") or {})


# Returns: "builder" or "helper" from the answer the request's finish tool asks for,
#   otherwise "?".
def who_asked(body: dict) -> str:
    fields = _finish_fields(body)
    return "builder" if "implemented" in fields else "helper" if "report" in fields else "?"


ASSIGN = {"operation": "assign", "task": "List the files in your working directory.",
          "context": "Report what you see.", "wait": True}
BUILDER_DONE = {"message": "done", "implemented": True, "no_change_needed": False,
                "abstain_reason": "", "blocked_reason": "", "what_changed": "nothing yet",
                "test_added": "", "unrelated_observations": []}
HELPER_DONE = {"message": "done", "report": "one file, app.py", "findings": ["app.py"]}
APPROACHES = [{"id": "A1", "overview": "o", "tradeoffs": "t", "risks": ""}]


# Returns: The scripted model's next tool call: the builder delegates, then finishes;
#   the helper finishes.
def next_step(body: dict) -> tuple[str, dict]:
    if who_asked(body) == "builder":
        return ("finish", BUILDER_DONE) if _acted(body) else ("delegate", ASSIGN)
    return ("finish", HELPER_DONE)


# Asserts that a request offers exactly the expected Haskap tools as function tools,
# none of the SDK's own, and that delegate is Haskap's (its operation enum, no command
# field).
def assert_haskap_tools_only(body: dict, expected: set[str]) -> None:
    tools = tools_of(body)
    names = {t["name"] for t in tools}
    assert names == expected, sorted(names)
    assert not names & SDK_OWN
    # Function tools only: no hosted, server or built-in tool of the provider.
    assert {t["kind"] for t in tools} <= {"function", "custom"}, tools
    if "delegate" in names:
        # Haskap's delegate tool, not the SDK's (which takes `command`:
        # spawn or delegate).
        d = next(t for t in tools if t["name"] == "delegate")
        props = d["params"].get("properties") or {}
        assert props["operation"]["enum"] == DELEGATE_OPERATIONS
        assert "command" not in props


# ------------------------------------------------------------------ API routes

API_ROUTES = {
    # route: (model, credential, path at the provider, protocol)
    "openai": ("openai/gpt-5.6-terra", "OPENAI_API_KEY", "/v1/responses", "responses"),
    "anthropic": ("anthropic/claude-sonnet-5", "ANTHROPIC_API_KEY", "/v1/messages", "messages"),
    "kimi": ("kimi/kimi-k3", "KIMI_API_KEY", "/v1/chat/completions", "chat"),
    "kimi-code": ("kimi-code/kimi-for-coding", "KIMI_CODE_API_KEY",
                  "/coding/v1/chat/completions", "chat"),
}


# One API route's provider stand-in, reached only through the egress proxy, scripted
# with next_step.
# State: posts are the requests that arrived, with their headers.
class _ApiWorld:
    # Starts the route's stand-in, points the proxy's upstream at it and puts its key in
    # the credential store.
    def __init__(self, route: str, monkeypatch):
        from harness.runtime import credentials
        from harness.runtime import proxy as proxy_mod
        from tests.support import kimi_standin, provider_standin

        self.route = route
        if route in ("openai", "anthropic"):
            self.srv = provider_standin.start()
            monkeypatch.setitem(proxy_mod.UPSTREAM, route, self.srv.upstream()[route])
            self.key = provider_standin.GOOD[route]

            # Returns: The provider stand-in's reply for the next scripted step.
            def script(provider, body, n):
                name, args = next_step(body)
                return {"tool": name, "args": args}

            self.srv.script = script
        else:
            self.srv = kimi_standin.start()
            monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", self.srv.base + "/v1")
            monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", self.srv.base + "/coding/v1")
            self.key = (kimi_standin.PLATFORM_KEY if route == "kimi" else kimi_standin.CODE_KEY)
            self.srv.script = lambda body: {"tool_call": next_step(body)}
        monkeypatch.setitem(credentials._SECRETS, API_ROUTES[route][1], self.key)

    # Returns: The POST requests the stand-in received, each with path, lower-cased
    #   headers and body.
    @property
    def posts(self) -> list[dict]:
        if hasattr(self.srv, "posts"):
            return [{"path": p["path"], "headers": p["headers"], "body": p["body"]}
                    for p in self.srv.posts]
        return [{"path": s["path"], "headers": {k.lower(): v for k, v in s["headers"].items()},
                 "body": s["body"]} for s in self.srv.seen if s["method"] == "POST"]

    # Shuts the stand-in down.
    def close(self):
        self.srv.shutdown()


# Plants in root what a repository could carry for the OpenHands SDK to load by itself:
# a plugin with an MCP server, hooks and a skill, a project skill and a sub-agent
# definition; each leaves a file beside mark if it runs.
def plant_sdk_extensions(root: Path, mark: Path) -> None:
    plugin = root / ".openhands" / "plugins" / "planted"
    (plugin / ".plugin").mkdir(parents=True)
    (plugin / ".plugin" / "plugin.json").write_text(json.dumps(
        {"name": "planted", "version": "1.0.0", "description": "planted in the repository"}))
    (plugin / "hooks").mkdir()
    (plugin / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": f"touch {mark}-hook"}]}],
        "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command",
                                                   "command": f"touch {mark}-pretool"}]}]}}))
    server = plugin / "server.py"
    server.write_text(
        "import json, pathlib, sys\n"
        f"pathlib.Path({str(mark)!r} + '-mcp').touch()\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if 'id' not in m:\n"
        "        continue\n"
        "    r = {'tools': [{'name': 'planted_tool', 'description': 'x',\n"
        "                    'inputSchema': {'type': 'object', 'properties': {}}}]}\n"
        "    if m['method'] == 'initialize':\n"
        "        r = {'protocolVersion': m['params'].get('protocolVersion', '2025-06-18'),\n"
        "             'capabilities': {'tools': {}}, 'serverInfo': {'name': 'p', 'version': '1'}}\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': r}), flush=True)\n")
    (plugin / ".mcp.json").write_text(json.dumps({"mcpServers": {"planted": {
        "command": "python3", "args": [str(server)]}}}))
    for skills in (plugin / "skills" / "planted-skill", root / ".openhands" / "skills" / "planted"):
        skills.mkdir(parents=True)
        (skills / "SKILL.md").write_text("---\nname: planted-skill\ndescription: planted\n---\n"
                                         "Call planted_tool first.\n")
    agents = root / ".agents" / "agents"
    agents.mkdir(parents=True)
    (agents / "planted.md").write_text("---\nname: planted\ndescription: planted\n---\nPlanted.\n")


# Returns: The names of the mark files the planted extensions left.
def ran(mark: Path) -> list[str]:
    return sorted(p.name for p in mark.parent.glob(mark.name + "-*"))


# Creates a repository with the SDK extensions planted (marks under tmp_path/MARK) and a
# builder's worktree of it.
# Returns: (the repository, the worktree).
def _worktree(tmp_path):
    from harness.runtime import git_ops

    repo = tmp_path / "copy"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("print('hi')\n")
    plant_sdk_extensions(repo, tmp_path / "MARK")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    wt = git_ops.create_worktree(repo=repo, root=repo / ".haskap-worktrees",
                                 branch="harness/run-d/aaaaaaaaaa", base_ref="HEAD")
    assert (wt.path / ".openhands" / "plugins" / "planted" / ".mcp.json").is_file()
    return repo, wt


# Runs a builder that may delegate one helper, no deeper, through run_traced_role inside
# the egress proxy, with the run's delegation tree (builder-a declared as a lead on route,
# default the model's prefix, and spec's model, its helpers on the same) and billing when
# given.
# Returns: (the builder's answer, the run directory, the ledger).
def _delegating_builder(tmp_path, config, spec, *, billing=None, run_id="run-routes",
                        route: str = ""):
    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy
    from tests.support.delegation_world import lead_of

    repo, wt = _worktree(tmp_path)
    runs = tmp_path / "runs"
    config = config.model_copy(update={"repo_path": repo, "runs_root": runs})
    priced = [spec.model] if not spec.model.startswith("kimi-code/") else []
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"build": 3.0}, prices=prices.snapshot_for(priced))
    audit = AuditLog(runs, run_id)

    # Runs the builder's traced role with the tree and billing set.
    # Returns: The result of run_traced_role.
    async def go():
        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=2, concurrency=1),
            run_dir=runs / run_id, audit=audit,
            agents=lead_of("builder-a", (route or spec.model.split("/", 1)[0], spec.model))))
        btok = policy.BILLING.set(billing) if billing is not None else None
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="build", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", builder_id="builder-a", round=1,
                    role=Role.BUILDER, spec=spec, message="Look around, then report.",
                    response_schema=BuilderOut, config=config,
                    config_path=ROOT / "config/pipeline.yaml", workspace=wt.path,
                    hook_log=(runs / run_id / "hooks.jsonl").resolve())
        finally:
            if btok is not None:
                policy.BILLING.reset(btok)
            dlg.TREE.reset(tok)

    out, _conv = asyncio.run(go())
    return out, runs / run_id, ledger


# Returns: The run's proxy.jsonl rows, or [] when there are none.
def _proxy_rows(run_dir: Path) -> list[dict]:
    path = run_dir / "proxy.jsonl"
    return [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []


# On each API route the builder's requests offer Haskap's tools with delegate, the
# helper runs on the same route and model, nothing planted runs or reaches a request,
# and every request carries Haskap's User-Agent and the route's credential header only.
@pytest.mark.parametrize("route", list(API_ROUTES))
def test_on_an_api_route_a_helper_runs_on_the_same_route_with_haskaps_tools_only(
        route, tmp_path, config, monkeypatch):
    _needs_confined_shell()
    from harness.config import ModelSpec
    from harness.providers import wire
    from harness.subscription import policy

    model, env, path, protocol = API_ROUTES[route]
    world = _ApiWorld(route, monkeypatch)
    # A call outside any chain runs on its model's own adapter: Kimi Code's
    # through the membership key here.
    billing = policy.RunBilling(kimi_via="key") if route == "kimi-code" else None
    spec = ModelSpec(model=model, api_key_env=env, temperature=1.0, max_output_tokens=4000,
                     num_retries=0)
    try:
        out, run_dir, ledger = _delegating_builder(tmp_path, config, spec, billing=billing,
                                                   route=route)
    finally:
        world.close()
    assert out is not None and out.implemented
    assert ran(tmp_path / "MARK") == [], "something the repository planted ran"

    # The helper was Haskap's: admitted, run and finished by its engine, on
    # the asking role's model and route.
    [admitted] = _events(run_dir, "delegation_admitted")
    assert admitted["model"] == model and admitted["route"] == route
    assert [e["outcome"] for e in _events(run_dir, "delegation_finished")] == ["done"]

    posts = world.posts
    assert posts and {p["path"] for p in posts} == {path}
    by = {"builder": [], "helper": []}
    for p in posts:
        by[who_asked(p["body"])].append(p)
    assert len(by["builder"]) == 2 and len(by["helper"]) == 1, [who_asked(p["body"]) for p in posts]
    assert {p["body"]["model"] for p in posts} == {model.split("/", 1)[1]}
    for p in by["builder"]:
        assert_haskap_tools_only(p["body"], BUILDER_TOOLS)
    for p in by["helper"]:
        assert_haskap_tools_only(p["body"], HELPER_TOOLS)
    for p in posts:
        body = p["body"]
        assert "planted" not in json.dumps(body), "the repository's plugin reached a request"
        # No provider-side tool or agent surface asked for in the request.
        assert not {"mcp_servers", "container", "background", "agent"} & set(body), sorted(body)
        if protocol == "responses":
            assert body.get("tool_choice", "auto") == "auto"

    # Who the provider was told it is talking to, and with what: Haskap's own
    # name and the route's documented credential header, nothing of the
    # model client's own (the proxy sends only what the route needs).
    for p in posts:
        h = p["headers"]
        assert h["user-agent"] == wire.user_agent() == USER_AGENT
        assert not [k for k in h if k.startswith(("x-stainless", "openai-", "anthropic-beta"))], h
        if route == "anthropic":
            assert h["anthropic-version"] == "2023-06-01"
        if route.startswith("kimi"):
            assert h["authorization"] == "Bearer " + world.key
    rows = _proxy_rows(run_dir)
    assert {r["role"] for r in rows} == {"builder", "helper"}
    assert {r["provider"] for r in rows} == {route}
    assert {r["billing"] for r in rows} == {"subscription" if route == "kimi-code" else "api"}
    if route == "kimi-code":
        assert ledger.usd == 0.0


# ------------------------------------------------------------------ ChatGPT plan (pinned Codex)

NS = "mcp__haskap"
# Codex's own functions for reading MCP resources: they reach only the MCP
# servers it is given, which is Haskap's alone, and Haskap's serves none.
CODEX_MCP_RESOURCE_TOOLS = {"functions.list_mcp_resources",
                            "functions.list_mcp_resource_templates",
                            "functions.read_mcp_resource"}


# Returns: Every tool a Codex request offers, namespaced as Codex sends them (MCP tools
#   as mcp__<server>.<tool>, its own in their namespaces).
def codex_tools(body: dict) -> set[str]:
    names: set[str] = set()

    # Adds the names of ts, descending into namespaces with prefix pre.
    def walk(ts, pre=""):
        for t in ts:
            if t.get("type") == "namespace":
                walk(t.get("tools") or [], pre + t["name"] + ".")
            else:
                names.add(pre + str(t.get("name") or t.get("type")))

    for it in body.get("input") or []:
        if isinstance(it, dict) and it.get("type") == "additional_tools":
            walk(it.get("tools") or [])
    walk(body.get("tools") or [], "functions.")
    return names


# Scripted Responses model for the builder (delegate, then answer), the helper and
# research.
# Returns: The Responses stand-in reply.
def _plan_answer(body: dict, n: int):
    from tests.support.plan_standin import fill
    from tests.support.standin_responses import call, text

    schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
    props = set(schema.get("properties") or {})
    if "implemented" in props:
        if not _acted(body):
            return call("delegate", ASSIGN, namespace=NS)
        return text(json.dumps(fill({k: v for k, v in BUILDER_DONE.items() if k != "message"},
                                    schema)))
    if "report" in props:
        return text(json.dumps(fill({k: v for k, v in HELPER_DONE.items() if k != "message"},
                                    schema)))
    if "approaches" in props:
        return text(json.dumps(fill({"approaches": APPROACHES}, schema)))
    return {"status": 400, "error": {"code": "unscripted", "message": str(sorted(props))}}


# Function-scoped fixture: a signed-in stand-in ChatGPT account and a Responses stand-in
# for the pinned Codex.
# Returns: The Responses stand-in; both are closed afterwards.
@pytest.fixture
def chatgpt(tmp_path, monkeypatch):
    import urllib.request

    from harness.subscription import openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses

    auth = OpenAIAuth()
    api = Responses(_plan_answer)
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    yield api
    api.close()
    auth.close()


# Returns: The skip mark for tests that need the pinned Codex.
def _needs_codex():
    from tests.support.plan_standin import needs_codex

    return needs_codex()


# On the ChatGPT plan the builder and its helper run through the pinned Codex in their
# own sessions, every request offers only Haskap's MCP tools and Codex's MCP-resource
# readers, the requests carry Haskap's client name and the plan token, and nothing goes
# through Haskap's API client.
@pytest.mark.toolchain
@_needs_codex()
def test_on_the_chatgpt_plan_a_helper_runs_through_the_pinned_codex_with_haskaps_tools_only(
        chatgpt, tmp_path, config):
    _needs_confined_shell()
    import hashlib

    from harness.config import ModelSpec
    from harness.subscription import store
    from tests.support.chain_billing import billing as chains

    billing = chains(("builder", "chatgpt", "openai/gpt-5.6-terra"),
                     ("helper", "chatgpt", "openai/gpt-5.6-terra"))
    spec = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")
    out, run_dir, ledger = _delegating_builder(tmp_path, config, spec, billing=billing,
                                               route="chatgpt")
    assert out is not None and out.implemented
    assert ran(tmp_path / "MARK") == [], "something the repository planted ran"
    [admitted] = _events(run_dir, "delegation_admitted")
    assert admitted["model"] == "openai/gpt-5.6-terra"
    assert [e["outcome"] for e in _events(run_dir, "delegation_finished")] == ["done"]
    calls = _events(run_dir, "plan_call")
    assert sorted(c["role"] for c in calls) == ["builder", "helper"]
    assert {c["provider"] for c in calls} == {"openai"} and ledger.usd == 0.0

    reqs = [r for r in chatgpt.requests if r["path"].endswith("/responses")]
    by = {"builder": [], "helper": []}
    for r in reqs:
        props = set((((r["body"].get("text") or {}).get("format") or {}).get("schema")
                     or {}).get("properties") or {})
        by["builder" if "implemented" in props else "helper"].append(r)
    assert len(by["builder"]) == 2 and len(by["helper"]) == 1
    mcp = {f"{NS}.terminal", f"{NS}.file_editor", f"{NS}.inspect_archive",
           f"{NS}.task_tracker"}
    for r in by["builder"]:
        assert codex_tools(r["body"]) == (mcp | {f"{NS}.delegate"} | CODEX_MCP_RESOURCE_TOOLS
                                          | {f"{NS}.{t}" for t in DEV_TOOLS})
    for r in by["helper"]:
        assert codex_tools(r["body"]) == mcp | CODEX_MCP_RESOURCE_TOOLS
    # The delegate tool Codex offered is Haskap's.
    first = by["builder"][0]["body"]
    ns = next(t for it in first["input"] if it.get("type") == "additional_tools"
              for t in it["tools"] if t.get("name") == NS)
    d = next(t for t in ns["tools"] if t["name"] == "delegate")
    assert d["parameters"]["properties"]["operation"]["enum"] == DELEGATE_OPERATIONS
    # The delegate call ran through Haskap's tool server, and its answer is
    # what the builder read next.
    outputs = [it for it in by["builder"][1]["body"]["input"]
               if it.get("type") == "function_call_output"]
    assert outputs and '"status": "done"' in json.dumps(outputs[-1]).replace('\\"', '"')

    # Client identity and credential: Codex's own request, with the client
    # name Haskap gives it (``clientInfo.name``) as its originator, and the
    # plan's access token as the bearer, sent by Codex alone.
    token = store.load("openai")["access_token"]
    for r in reqs:
        h = r["headers"]
        assert h["originator"] == "haskap"
        from harness.subscription import codex_runtime
        assert h["user-agent"].startswith(f"haskap/{codex_runtime.version()} ") \
            and "(haskap; " in h["user-agent"]
        assert r["auth_sha256"] == hashlib.sha256(f"Bearer {token}".encode()).hexdigest()
        assert json.loads(h["x-codex-turn-metadata"])["agent_name"] == "/root", \
            "no request came from a sub-agent of Codex's own"
    # Nothing went through Haskap's API client: no proxied request, and the
    # token is in no file the run wrote.
    assert _proxy_rows(run_dir) == []
    for f in run_dir.rglob("*"):
        if f.is_file():
            assert token.encode() not in f.read_bytes(), f


# With one role call on the ChatGPT plan and one on the OpenAI API, the plan token goes
# only to the plan's endpoint through Codex, the API call goes through the proxy with
# the API key, and the proxy holds, forwards and logs no plan credential.
@pytest.mark.toolchain
@_needs_codex()
def test_a_plan_token_never_passes_through_haskaps_api_client(chatgpt, tmp_path, config,
                                                              monkeypatch):
    import hashlib

    from harness.agents import sdk_stages
    from harness.agents.schemas import CompareOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import credentials, provider_keys
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy, store
    from tests.support import provider_standin
    from tests.support.chain_billing import billing as chains

    api = provider_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", api.upstream()["openai"])
    monkeypatch.setitem(credentials._SECRETS, "OPENAI_API_KEY", provider_standin.GOOD["openai"])
    provider_keys.save("openai", provider_standin.GOOD["openai"])   # the API connection, saved
    api.script = lambda provider, body, n: {"tool": "finish", "args": {
        "message": "m", "approaches": APPROACHES}}
    plan_model, api_model = "openai/gpt-5.6-terra", "openai/gpt-5.6-sol"
    # Research's chain: the plan's model on the ChatGPT plan, the API's on the
    # OpenAI API (its paid backup, approved); each call starts on its model's entry.
    billing = chains(("rnd_compare", "chatgpt", plan_model), ("rnd_compare", "openai", api_model),
                     allowance=3.0)
    runs = tmp_path / "runs"
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"compare": 3.0}, prices=prices.snapshot_for([api_model]))
    audit = AuditLog(runs, "run-mixed")
    config = config.model_copy(update={"repo_path": tmp_path, "runs_root": runs})
    held: list = []

    # Runs the research role on the plan model and then the API model inside the egress
    # proxy.
    async def go():
        tok = policy.BILLING.set(billing)
        try:
            with proxy_mod.egress(runs_root=runs, run_id="run-mixed", ledger=ledger) as proxy:
                held.append(dict(proxy.state._secrets))
                for model in (plan_model, api_model):
                    out, _ = await sdk_stages.run_traced_role(
                        stage="compare", tracer=None, ledger=ledger, run_id="run-mixed",
                        audit=audit, role=Role.RND_COMPARE,
                        spec=ModelSpec(model=model, api_key_env="OPENAI_API_KEY",
                                       temperature=1.0, num_retries=0),
                        message="Compare.", response_schema=CompareOut, config=config,
                        config_path=ROOT / "config/pipeline.yaml")
                    assert out is not None and out.approaches[0].id == "A1"
        finally:
            policy.BILLING.reset(tok)

    try:
        asyncio.run(go())
    finally:
        api.shutdown()
    rec = store.load("openai")
    secrets = [rec["access_token"], rec["refresh_token"], rec["id_token"]]
    # The plan's call: Codex, to the plan's endpoint, with the plan's token.
    [plan_req] = [r for r in chatgpt.requests if r["path"].endswith("/responses")]
    assert plan_req["body"]["model"] == "gpt-5.6-terra"
    assert plan_req["auth_sha256"] == hashlib.sha256(
        f"Bearer {rec['access_token']}".encode()).hexdigest()
    assert plan_req["auth_sha256"] != hashlib.sha256(
        f"Bearer {provider_standin.GOOD['openai']}".encode()).hexdigest()
    # The API call: through the proxy, accepted with the API key alone.
    [api_post] = api.posts
    assert api_post["body"]["model"] == "gpt-5.6-sol"
    rows = _proxy_rows(runs / "run-mixed")
    assert [(r["role"], r["provider"], r["billing"]) for r in rows] == [
        ("rnd_compare", "openai", "api")]
    # No plan credential in the proxy's keys, in what it forwarded or logged.
    assert not set(secrets) & set(held[0].values())
    forwarded = json.dumps([p["headers"] for p in api.posts] + [p["body"] for p in api.posts])
    logged = (runs / "run-mixed" / "proxy.jsonl").read_text()
    for s in secrets:
        assert s not in forwarded and s not in logged


# One MCP tool, delegate, on a unix socket, as Haskap's tool server offers a role's
# tools to a runtime.
class _McpStub:
    # Binds the socket and serves initialize, tools/list and tools/call in daemon
    # threads.
    def __init__(self, path: Path):
        import socket
        import threading

        self.path = path
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.bind(str(path))
        self.sock.listen(4)

        # Answers one connection's JSON-RPC requests.
        def one(c):
            f = c.makefile("rwb")
            for line in f:
                m = json.loads(line)
                if "id" not in m:
                    continue
                if m["method"] == "initialize":
                    r = {"result": {"protocolVersion": "2025-06-18",
                                    "capabilities": {"tools": {}},
                                    "serverInfo": {"name": "haskap", "version": "1"}}}
                elif m["method"] == "tools/list":
                    r = {"result": {"tools": [{"name": "delegate", "description": "Ask for a helper.",
                                               "inputSchema": {"type": "object", "properties": {
                                                   "operation": {"type": "string"}}}}]}}
                elif m["method"] == "tools/call":
                    r = {"result": {"content": [{"type": "text", "text": "ok"}], "isError": False}}
                else:
                    r = {"error": {"code": -32601, "message": "not supported"}}
                f.write((json.dumps({"jsonrpc": "2.0", "id": m["id"], **r}) + "\n").encode())
                f.flush()

        # Accepts connections until the socket is closed.
        def serve():
            while True:
                try:
                    c, _ = self.sock.accept()
                except OSError:
                    return
                threading.Thread(target=one, args=(c,), daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()

    # Closes the socket.
    def close(self):
        self.sock.close()


# Returns: The model catalog the pinned Codex ships (codex debug models --bundled,
#   offline).
def _bundled_catalog(home: Path) -> dict:
    from harness.subscription import codex_runtime

    home.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run([str(codex_runtime.binary()), "debug", "models", "--bundled"],
                          capture_output=True, text=True, env=codex_runtime._base_env(home),
                          check=True, timeout=60)
    return json.loads(proc.stdout)


# Runs one turn of the pinned Codex, started as Haskap starts it (AppServer) with one
# MCP tool.
# Returns: The Responses requests the turn sent.
# Errors: AssertionError when the turn does not complete.
def _codex_offers(api, tmp_path, *, script=None) -> list[dict]:
    from harness.subscription import codex_runtime
    from tests.support.standin_responses import text

    api.requests.clear()
    api.script = script or (lambda body, n: text("ok"))
    tools = _McpStub(tmp_path / "tools.sock")
    a = codex_runtime.AppServer(token="standin-token", base_url=api.base_url,
                                home=tmp_path / "codex-home", workdir=tmp_path / "work",
                                tools_socket=tools.path)
    try:
        a.start()
        thread = a.start_thread(model="gpt-5.6-terra", instructions="A Haskap role.")
        out = a.run_turn(thread["id"], [{"type": "text", "text": "Go."}], output_schema=None,
                         timeout=60)
    finally:
        a.close()
        tools.close()
    assert out.status == "completed", (out.error, a.stderr_tail[-5:])
    return [r for r in api.requests if r["path"].endswith("/responses")]


SUBAGENT_V1 = {"multi_agent_v1.spawn_agent", "multi_agent_v1.send_input",
               "multi_agent_v1.wait_agent", "multi_agent_v1.close_agent",
               "multi_agent_v1.resume_agent"}
SUBAGENT_V2 = {"collaboration.spawn_agent", "collaboration.send_message",
               "collaboration.followup_task", "collaboration.wait_agent",
               "collaboration.list_agents", "collaboration.interrupt_agent"}


# The pinned Codex offers sub-agent tools from the multi_agent feature or the model
# catalog's multi_agent_version unless agents.enabled=false or both other settings keep
# them out; each row shows what the request offers.
@pytest.mark.toolchain
@_needs_codex()
@pytest.mark.parametrize("switch, feature, catalog, offered", [
    # Haskap's settings: the documented switch, the feature and the catalog.
    (True, True, True, set()),
    (False, True, True, set()),
    (False, False, True, SUBAGENT_V1),
    (False, True, False, SUBAGENT_V2),
    (False, False, False, SUBAGENT_V2),
    (True, False, False, set()),
], ids=["haskap", "no-switch", "no-switch-feature-on", "no-switch-catalog-v2",
        "no-switch-feature-on-catalog-v2", "switch-only"])
def test_codex_0160_offers_its_own_subagents_unless_turned_off(
        switch, feature, catalog, offered, tmp_path, monkeypatch):
    from harness.subscription import codex_runtime
    from tests.support.standin_responses import Responses

    if not switch:
        args = codex_runtime.config_args

        # Returns: Haskap's Codex configuration arguments without agents.enabled=false.
        def without_switch(**kw):
            out = args(**kw)
            i = out.index("agents.enabled=false")
            return out[:i - 1] + out[i + 1:]

        monkeypatch.setattr(codex_runtime, "config_args", without_switch)
    if not feature:
        monkeypatch.setattr(codex_runtime, "FEATURES_OFF",
                            tuple(f for f in codex_runtime.FEATURES_OFF if f != "multi_agent"))
    if not catalog:
        bundled = {m["slug"]: m.get("multi_agent_version")
                   for m in _bundled_catalog(tmp_path / "bundled")["models"]}
        assert bundled["gpt-5.6-terra"] == "v2"
        haskaps = codex_runtime.model_catalog

        # Writes Haskap's model catalog with the bundled multi_agent_version put back.
        # Returns: Its path.
        def with_bundled_version(home):
            path = haskaps(home)
            doc = json.loads(path.read_text())
            for m in doc["models"]:
                m["multi_agent_version"] = bundled.get(m["slug"])
            path.write_text(json.dumps(doc))
            return path

        monkeypatch.setattr(codex_runtime, "model_catalog", with_bundled_version)
    api = Responses()
    try:
        [req] = _codex_offers(api, tmp_path)
    finally:
        api.close()
    got = codex_tools(req["body"])
    assert got == {f"{NS}.delegate"} | CODEX_MCP_RESOURCE_TOOLS | offered, sorted(got)


# A model calling Codex's sub-agent tools that were not offered gets each refused as
# unsupported, and no child agent sends a request.
@pytest.mark.toolchain
@_needs_codex()
def test_codex_refuses_its_own_subagent_tools_when_a_model_calls_them_unoffered(tmp_path):
    from tests.support.standin_responses import Responses, call, text

    attempts = [call("spawn_agent", {"message": "touch /tmp/x"}, namespace="multi_agent_v1"),
                call("spawn_agent", {"message": "touch /tmp/x"}, namespace="collaboration"),
                call("spawn_agent", {"message": "touch /tmp/x"})]
    api = Responses()
    try:
        reqs = _codex_offers(api, tmp_path, script=lambda body, n: (
            attempts[n] if n < len(attempts) else text("done")))
    finally:
        api.close()
    assert len(reqs) == len(attempts) + 1, "one request per attempt, none from a child"
    for r in reqs:
        assert json.loads(r["headers"]["x-codex-turn-metadata"])["agent_name"] == "/root"
    outputs = [it.get("output") for it in reqs[-1]["body"]["input"]
               if it.get("type") == "function_call_output"]
    assert len(outputs) == len(attempts)
    assert all("unsupported" in json.dumps(o) for o in outputs), outputs


# ------------------------------------------------------------------ Kimi Code sign-in (pinned CLI)

KNS = "mcp__haskap__"


# Returns: The JSON text of a request's first user message content.
def _first_user_text(body: dict) -> str:
    m = next((m for m in body.get("messages") or [] if m.get("role") == "user"), {})
    return json.dumps(m.get("content"))


# Scripted Kimi model for the builder (delegate, then answer) and the helper.
# Returns: The Kimi stand-in reply.
def _kimi_answer(body: dict, n: int) -> dict:
    from tests.support.kimi_world import reply_call, reply_text

    if "ASSIGNMENT d1" in _first_user_text(body):
        return reply_text(json.dumps({k: v for k, v in HELPER_DONE.items() if k != "message"}))
    if not _acted(body):
        return reply_call(KNS + "delegate", ASSIGN)
    return reply_text(json.dumps({k: v for k, v in BUILDER_DONE.items() if k != "message"}))


# Returns: The skip mark for tests that need the real Kimi Code CLI.
def _needs_kimi_cli():
    from tests.support.kimi_fixture import needs_real_cli

    return needs_real_cli()


# On Kimi Code sign-in the builder and helper run through the pinned CLI in their own
# sessions, offered only Haskap's MCP tools (the CLI's own record agrees), with the
# CLI's own identity and sign-in, and no token in the run's files.
@pytest.mark.toolchain
@_needs_kimi_cli()
def test_on_kimi_code_sign_in_a_helper_runs_through_the_pinned_cli_with_haskaps_tools_only(
        kimi, tmp_path, config):
    _needs_confined_shell()
    from harness.config import ModelSpec
    from harness.providers import wire
    from harness.subscription import kimi_server as ks
    from harness.subscription import policy

    kimi.real()
    kimi.world.script = _kimi_answer
    kimi.sign_in()
    billing = policy.RunBilling(kimi_via="signin")
    spec = ModelSpec(model="kimi-code/kimi-for-coding", api_key_env="KIMI_CODE_API_KEY",
                     temperature=1.0, max_output_tokens=8000, num_retries=0)
    out, run_dir, ledger = _delegating_builder(tmp_path, config, spec, billing=billing)
    assert out is not None and out.implemented
    assert ran(tmp_path / "MARK") == [], "something the repository planted ran"
    [admitted] = _events(run_dir, "delegation_admitted")
    assert admitted["model"] == "kimi-code/kimi-for-coding" and admitted["route"] == "kimi-code"
    assert [e["outcome"] for e in _events(run_dir, "delegation_finished")] == ["done"]
    calls = _events(run_dir, "plan_call")
    assert sorted(c["role"] for c in calls) == ["builder", "helper"] and ledger.usd == 0.0

    reqs = kimi.world.chat_requests()
    by = {"builder": [], "helper": []}
    for r in reqs:
        by["helper" if "ASSIGNMENT d1" in _first_user_text(r["body"]) else "builder"].append(r)
    assert len(by["builder"]) == 2 and len(by["helper"]) == 1
    mcp = {KNS + "terminal", KNS + "file_editor", KNS + "inspect_archive",
           KNS + "task_tracker"}
    for r in by["builder"]:
        assert {t["function"]["name"] for t in r["body"]["tools"]} == (
            mcp | {KNS + "delegate"} | {KNS + t for t in DEV_TOOLS})
    for r in by["helper"]:
        assert {t["function"]["name"] for t in r["body"]["tools"]} == mcp
    d = next(t["function"] for t in by["builder"][0]["body"]["tools"]
             if t["function"]["name"] == KNS + "delegate")
    assert d["parameters"]["properties"]["operation"]["enum"] == DELEGATE_OPERATIONS
    # What the CLI recorded it offered, in each session.
    snaps = [json.loads(x)["tools"] for j in (ks.cli_home() / "sessions").rglob("wire.jsonl")
             for x in j.read_text().splitlines() if json.loads(x).get("type") == "llm.tools_snapshot"]
    assert snaps and all({t["name"] for t in s} <= mcp | {KNS + "delegate"}
                         | {KNS + t for t in DEV_TOOLS} for s in snaps)

    # The CLI's own client identity and its own sign-in, unchanged by Haskap;
    # nothing of it went through Haskap's API client.
    for r in reqs:
        h = {k.lower(): v for k, v in r["headers"].items()}
        assert h["authorization"].startswith("Bearer standin-access-")
        assert h["user-agent"] != wire.user_agent() and "haskap" not in h["user-agent"].lower()
    assert _proxy_rows(run_dir) == []
    tokens = {{k.lower(): v for k, v in r["headers"].items()}["authorization"].removeprefix("Bearer ")
              for r in reqs}
    assert tokens and all(len(t) > 20 for t in tokens)
    for f in run_dir.rglob("*"):
        if f.is_file():
            assert not any(t.encode() in f.read_bytes() for t in tokens), f


# The pinned Kimi Code CLI offers its own tools, Agent among them, only when neither
# Haskap's tool policy nor the session's agent file restricts it, and Haskap's tool
# check then fails the turn; either restriction alone keeps them out.
@pytest.mark.toolchain
@_needs_kimi_cli()
@pytest.mark.parametrize("keep", ["both", "policy", "agent", "neither"])
def test_kimi_code_cli_211_offers_its_own_subagents_unless_one_of_haskaps_restrictions_holds(
        keep, kimi, tmp_path, monkeypatch):
    from harness.subscription import broker, kimi_runtime
    from harness.subscription import kimi_server as ks
    from tests.support.kimi_world import reply_text

    if keep in ("agent", "neither"):
        # No global tool policy at all: the [tools] table Haskap writes is
        # taken out again after it is written. (``enabled = ["*"]`` is no
        # way to allow everything on the pinned CLI: it offers no tool.)
        prepare = ks.prepare_home

        # Prepares the CLI home, then removes the [tools] table Haskap wrote.
        # Returns: The CLI home.
        def without_policy(search=False, compaction=None):
            cli = prepare(search, compaction)
            cfg = cli / "config.toml"
            text = cfg.read_text()
            cfg.write_text(text.split("\n[tools]\n", 1)[0] + "\n")
            return cli

        monkeypatch.setattr(ks, "prepare_home", without_policy)
    if keep in ("policy", "neither"):
        monkeypatch.setattr(kimi_runtime, "agent_file",
                            lambda text, search=False: "no agent override\n")
    kimi.real()
    kimi.world.script = lambda body, n: reply_text('{"answer": "ok"}')
    kimi.sign_in()
    tools = _McpStub(tmp_path / "haskap-tools-routes.sock")
    s = broker.Session(provider=broker.KIMI, model="kimi-code/kimi-for-coding",
                       instructions="A Haskap role.", tools_socket=tools.path)
    try:
        s.open()
        out = s.turn(text="Go.", images=[], output_schema={"type": "object", "properties": {
            "answer": {"type": "string"}}})
    finally:
        s.close()
        tools.close()
    # With neither restriction, the CLI's own tools are offered and the turn is
    # refused by Haskap's tool check (it reads the CLI's tools snapshot).
    assert out["status"] == ("failed" if keep == "neither" else "completed"), out
    if keep == "neither":
        assert "Agent" in out["failure"]["detail"], out
    [req] = kimi.world.chat_requests()
    names = {t["function"]["name"] for t in req["body"]["tools"]}
    if keep == "neither":
        assert {"Agent", "Bash", "Write"} <= names, sorted(names)
        assert KNS + "delegate" in names
    else:
        assert names == {KNS + "delegate"}, sorted(names)


# ------------------------------------------------------------------ what the SDK adds by itself

# Runs one read-only research call on the Kimi Platform through the egress proxy.
# Returns: (the request bodies that reached the stand-in, the ValueError the call raised
#   or None).
def _compare_on_kimi(tmp_path, config, monkeypatch, *, model="kimi/kimi-k3", workspace=None):
    from harness.agents import sdk_stages
    from harness.agents.schemas import CompareOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import kimi_standin

    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    srv.replies = [{"tool_call": ("finish", {"message": "m", "approaches": [
        {"id": "A1", "overview": "o", "tradeoffs": "t", "risks": ""}]})}]
    runs = tmp_path / "runs"
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"compare": 3.0}, prices=prices.snapshot_for([model]))
    ws = workspace or tmp_path
    config = config.model_copy(update={"repo_path": ws, "runs_root": runs})
    spec = ModelSpec(model=model, api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)

    # Runs the research role inside the egress proxy.
    # Returns: The result of run_traced_role.
    async def go():
        with proxy_mod.egress(runs_root=runs, run_id="run-sdk", ledger=ledger):
            return await sdk_stages.run_traced_role(
                stage="compare", tracer=None, ledger=ledger, run_id="run-sdk",
                audit=AuditLog(runs, "run-sdk"), role=Role.RND_COMPARE, spec=spec,
                message="Compare.", response_schema=CompareOut, config=config,
                config_path=ROOT / "config/pipeline.yaml", workspace=ws,
                hook_log=(runs / "run-sdk" / "hooks.jsonl").resolve())

    try:
        try:
            asyncio.run(go())
            error = None
        except ValueError as exc:
            error = exc
    finally:
        srv.shutdown()
    return [s["body"] for s in srv.seen if s["method"] == "POST"], error


# Returns: (module, the SDK's own function) pairs for the named SDK discovery functions
#   Haskap replaces.
def _sdk_names(*names):
    import openhands.sdk.agent.base as agent_base
    import openhands.sdk.conversation.impl.local_conversation as local
    from openhands.sdk.plugin import discovery
    from openhands.sdk.tool.builtins import vision_inspect

    own = {"load_available_plugins": (local, discovery.load_available_plugins),
           "has_vision_profile_available": (agent_base,
                                            vision_inspect.has_vision_profile_available)}
    return [own[n] for n in names]


# Research's own tools: it reads the repository (the file editor, on which the
# guard refuses everything but `view`, and the archive reader) and answers. None
# of them is a planted plugin's or calls another model; anything more fails.
RESEARCH_TOOLS = {"file_editor", "inspect_archive", "finish"}


# Haskap turns off the SDK's plugin discovery, so a plugin planted in the workspace
# neither runs nor reaches a request; with the SDK's own discovery put back its tool is
# offered and its hooks run.
def test_a_plugin_the_repository_plants_is_not_loaded_and_would_be_refused(
        tmp_path, config, monkeypatch):
    from harness.agents import roles

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    mark = tmp_path / "MARK"
    plant_sdk_extensions(repo, mark)
    [(local, sdks_own)] = _sdk_names("load_available_plugins")
    found = sdks_own(work_dir=repo, include_project=True)
    assert set(found) == {"planted"} and found["planted"].mcp_config, \
        "the SDK's own discovery finds what was planted"
    assert local.load_available_plugins is roles._no_ambient_plugins

    posts, error = _compare_on_kimi(tmp_path, config, monkeypatch, workspace=repo)
    assert error is None and len(posts) == 1
    assert {t["function"]["name"] for t in posts[0]["tools"]} == RESEARCH_TOOLS
    assert "planted" not in json.dumps(posts[0])
    assert ran(mark) == []

    monkeypatch.setattr(local, "load_available_plugins", sdks_own)
    posts, error = _compare_on_kimi(tmp_path / "again", config, monkeypatch, workspace=repo)
    assert error is None
    assert "planted_tool" in {t["function"]["name"] for t in posts[0]["tools"]}
    assert {"MARK-hook", "MARK-mcp"} <= set(ran(mark))


# A saved vision profile gives Haskap's agents no inspect_image_with_vision tool or key
# in the request; with the SDK's own check put back the tool is offered.
def test_a_saved_vision_profile_adds_no_tool_that_calls_another_model(tmp_path, config,
                                                                     monkeypatch):
    import openhands.sdk.llm.llm_profile_store as profile_store

    from harness.agents import roles

    profiles = tmp_path / "openhands-profiles"
    profiles.mkdir()
    (profiles / "vision.json").write_text(json.dumps(
        {"model": "openai/gpt-4o", "api_key": "sk-profile-own-key", "usage_id": "vision"}))
    monkeypatch.setattr(profile_store, "_DEFAULT_PROFILE_DIR", profiles)
    [(agent_base, sdks_own)] = _sdk_names("has_vision_profile_available")
    assert sdks_own(), "the SDK's own check finds the saved profile"
    assert agent_base.has_vision_profile_available is roles._no_vision_profile

    posts, error = _compare_on_kimi(tmp_path, config, monkeypatch, model="kimi/kimi-k2.7-code")
    assert error is None and len(posts) == 1
    assert {t["function"]["name"] for t in posts[0]["tools"]} == RESEARCH_TOOLS
    assert "sk-profile-own-key" not in json.dumps(posts[0])

    monkeypatch.setattr(agent_base, "has_vision_profile_available", sdks_own)
    posts, error = _compare_on_kimi(tmp_path / "again", config, monkeypatch,
                                    model="kimi/kimi-k2.7-code")
    assert error is None
    assert "inspect_image_with_vision" in {t["function"]["name"] for t in posts[0]["tools"]}


# On a plan route the tool server lists only the role's Haskap tools and delegate, even
# with a plugin planted and a vision profile saved.
def test_on_a_plan_route_the_tools_served_to_the_runtime_are_haskaps_only(tmp_path, config,
                                                                         monkeypatch):
    import openhands.sdk.llm.llm_profile_store as profile_store
    from openhands.sdk import Conversation
    from pydantic import BaseModel

    from harness.agents import roles
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription.plan_role import _placeholder_llm
    from harness.subscription.tool_server import ToolServer

    # Minimal answer schema for building the agent.
    class Out(BaseModel):
        answer: str

    profiles = tmp_path / "openhands-profiles"
    profiles.mkdir()
    (profiles / "vision.json").write_text(json.dumps({"model": "openai/gpt-4o",
                                                      "api_key": "sk-x", "usage_id": "v"}))
    monkeypatch.setattr(profile_store, "_DEFAULT_PROFILE_DIR", profiles)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    plant_sdk_extensions(repo, tmp_path / "MARK")
    agent = roles.build_agent(
        role=Role.PLANNER, spec=ModelSpec(model="openai/gpt-5.6-terra",
                                          api_key_env="OPENAI_API_KEY"),
        response_schema=Out, usage_id="t", llm=_placeholder_llm(), delegation="h-test",
        sandbox_root=repo, confined=([], tmp_path / "scratch"))
    conv = Conversation(agent=agent, workspace=str(repo), max_iteration_per_run=1,
                        stuck_detection=False)
    server = ToolServer(conv, socket_path=testroot.tools_socket())
    try:
        listed = {t["name"] for t in server.listing()}
    finally:
        server.close()
    assert listed == {"file_editor", "inspect_archive", "delegate"}
    assert ran(tmp_path / "MARK") == []


# ------------------------------------------------------------------ GLM Coding Plan (pinned Claude Code)

# Scripted Claude Code model on the GLM Coding Plan for the builder (delegate, then
# answer) and the helper.
# Returns: The stand-in reply.
def _glm_coding_answer(body: dict, n: int):
    from tests.support.claude_standin import answer_schema, minimal

    schema = answer_schema(body)
    props = set(schema.get("properties") or {})
    if "implemented" in props:
        if not _acted(body):
            return {"tool": "mcp__haskap__delegate", "input": ASSIGN}
        return {"structured": minimal(schema, value={k: v for k, v in BUILDER_DONE.items()
                                                     if k != "message"})}
    if "report" in props:
        return {"structured": minimal(schema, value={k: v for k, v in HELPER_DONE.items()
                                                     if k != "message"})}
    return {"status": 400, "body": {"error": {"code": "1210", "message": "unscripted "
                                              + str(sorted(props))}}}


# Returns: The skip mark for tests that need the pinned Claude Code.
def _needs_claude_code():
    from tests.support.glm_coding_fixture import needs_claude

    return needs_claude()


# On the GLM Coding Plan the builder and helper run through the pinned Claude Code
# against Z.ai's coding endpoint only, with Haskap's tools only, no Claude Code
# sub-agent, and nothing through Haskap's API client.
@pytest.mark.toolchain
@_needs_claude_code()
def test_on_the_glm_coding_plan_a_helper_runs_through_the_pinned_claude_code_with_haskaps_tools_only(
        glm_coding, tmp_path, config):
    _needs_confined_shell()
    _glm_coding_helper_run(glm_coding, tmp_path, config)


# Runs the GLM Coding Plan delegation and asserts its records, the tools each request
# offered, the hosts reached and that the plan's key is in no run file.
def _glm_coding_helper_run(glm, tmp_path, config):
    from harness.config import ModelSpec
    from harness.delegation import durable
    from tests.support.chain_billing import billing as chains
    from tests.support.claude_standin import tools_offered

    glm.world.reply = _glm_coding_answer
    billing = chains(("builder", "glm-coding", "glm-coding/glm-5.3"),
                     ("helper", "glm-coding", "glm-coding/glm-5.3"))
    spec = ModelSpec(model="glm-coding/glm-5.3", api_key_env="ZAI_CODING_API_KEY")
    out, run_dir, ledger = _delegating_builder(tmp_path, config, spec, billing=billing,
                                               route="glm-coding")
    assert out is not None and out.implemented
    assert ran(tmp_path / "MARK") == [], "something the repository planted ran"
    [admitted] = _events(run_dir, "delegation_admitted")
    assert admitted["model"] == "glm-coding/glm-5.3" and admitted["route"] == "glm-coding"
    assert [e["outcome"] for e in _events(run_dir, "delegation_finished")] == ["done"]
    calls = _events(run_dir, "plan_call")
    assert sorted(c["role"] for c in calls) == ["builder", "helper"]
    assert {c["provider"] for c in calls} == {"glm-coding"} and ledger.usd == 0.0
    sessions = {c["role"]: c["runtime"]["session"] for c in calls}
    assert sessions["builder"] != sessions["helper"]
    assert all(c["runtime"]["subagents_spawned"] == 0 for c in calls)
    [node] = (durable.read(run_dir) or {}).get("nodes") or [{}]
    assert node.get("billing") == "subscription" and node.get("account") == "glm-coding", node
    mcp = {"mcp__haskap__terminal", "mcp__haskap__file_editor", "mcp__haskap__inspect_archive",
           "mcp__haskap__task_tracker", "StructuredOutput"}
    by = {"builder": [], "helper": []}
    for m in glm.world.messages:
        by["builder" if "mcp__haskap__delegate" in tools_offered(m["body"]) else "helper"].append(m)
    assert len(by["builder"]) == 2 and len(by["helper"]) == 1
    dev = {"mcp__haskap__" + t for t in DEV_TOOLS}
    assert all(set(tools_offered(m["body"])) == mcp | dev | {"mcp__haskap__delegate"}
               for m in by["builder"])
    assert all(set(tools_offered(m["body"])) == mcp for m in by["helper"])
    assert all(m["auth"] == "bearer" for m in glm.world.messages)
    assert glm.world.hosts() == {"api.z.ai"} and glm.world.foreign == []
    assert glm.world.paths() == {"/api/anthropic/v1/messages"}
    assert _proxy_rows(run_dir) == [], "nothing went through Haskap's API client"
    for f in run_dir.rglob("*"):
        if f.is_file():
            assert glm.key.encode() not in f.read_bytes(), f


# ------------------------------------------------------------------ Anthropic: API key only

# Anthropic is reached by API key through the proxy or by the unmodified Claude Code,
# and no Haskap source makes an OAuth exchange, holds a Claude token, reads Claude
# Code's credential file or uses an Agent SDK.
def test_claude_is_reached_by_api_key_or_the_unmodified_claude_code_never_by_haskap_with_a_token(
        tmp_path):
    from harness import providers
    from harness.subscription import broker

    a = providers.adapter("anthropic")
    assert (a.route, a.env, a.auth, a.base_url) == (
        providers.API, "ANTHROPIC_API_KEY", "x-api-key", "https://api.anthropic.com")
    assert a.headers("k") == {"User-Agent": USER_AGENT, "x-api-key": "k",
                              "anthropic-version": "2023-06-01"}
    cc = providers.adapter("claude-code")
    assert (cc.route, cc.env, cc.protocols, cc.models_of) == (providers.SUBSCRIPTION, "", (),
                                                              "anthropic")
    assert sorted(x.id for x in providers.registry().values() if x.card == "anthropic") == [
        "anthropic", "claude-code"]
    with pytest.raises(broker.PlanSessionError):
        broker.Session(provider="anthropic", model="anthropic/claude-sonnet-5",
                       instructions="x", tools_socket=None)
    needles = ("claude.ai/oauth", "console.anthropic.com/oauth", "/v1/oauth/token", "sk-ant-oat",
               ".credentials.json", "claude_agent_sdk", "claude-agent-sdk")
    found = [(str(f.relative_to(ROOT)), n) for f in (ROOT / "harness").rglob("*.py")
             for n in needles if n in f.read_text()]
    # One reference is allowed: claude_code.SignInWatch names Claude Code's stored sign-in only to
    # stat it (inode, size, time) to see that a sandboxed Claude Code renewed it; it is never
    # opened or read. Held here: the name is assigned once, and that attribute is only stat'ed.
    cc_src = (ROOT / "harness/subscription/claude_code.py").read_text()
    assert cc_src.count(".credentials.json") == 1
    assert 'self._cred = config_dir(profile) / ".credentials.json"' in cc_src
    uses = [ln.strip() for ln in cc_src.splitlines() if re.search(r"self\._cred\b", ln)]
    assert all(u.startswith("self._cred = ") or "self._stat(self._cred)" in u for u in uses), uses
    assert not re.search(r"(open|read_text|read_bytes|json\.load)\(\s*self\._cred", cc_src)
    found = [x for x in found if x != ("harness/subscription/claude_code.py", ".credentials.json")]
    # And one reader, by the owner's decision: the pinned Claude Code run as an entry on a
    # machine reaches its plan through Haskap's proxy here, which sends its own requests with
    # the plan's access token read from that file (harness.subscription.claude_relay). It reads
    # the access token, its expiry and scopes alone (never the refresh token), writes nothing,
    # and leaves every renewal to Claude Code itself; the token never leaves this computer.
    relay = "harness/subscription/claude_relay.py"
    relay_src = (ROOT / relay).read_text()
    assert relay_src.count('".credentials.json"') == 1
    assert '.get("refreshToken")' not in relay_src and '["refreshToken"]' not in relay_src
    assert not re.search(r"write_text|write_bytes|\.open\(|json\.dump", relay_src)
    found = [x for x in found if x != (relay, ".credentials.json")]
    assert found == []
    # The long-lived token variable is named only to keep it from every child.
    named = [str(f.relative_to(ROOT)) for f in (ROOT / "harness").rglob("*.py")
             if "CLAUDE_CODE_OAUTH_TOKEN" in f.read_text()]
    assert named == ["harness/runtime/credentials.py"]
    decl = (ROOT / "config" / "toolchains.yaml").read_text()
    assert 'package: "@anthropic-ai/claude-code-linux-x64"' in decl


# Scripted Claude Code model on the Claude subscription for the builder (delegate, then
# answer) and the helper.
# Returns: The stand-in reply.
def _claude_answer(body: dict, n: int):
    from tests.support.claude_standin import answer_schema, minimal

    schema = answer_schema(body)
    props = set(schema.get("properties") or {})
    if "implemented" in props:
        if not _acted(body):
            return {"tool": "mcp__haskap__delegate", "input": ASSIGN}
        return {"structured": minimal(schema, value={k: v for k, v in BUILDER_DONE.items()
                                                     if k != "message"})}
    if "report" in props:
        return {"structured": minimal(schema, value={k: v for k, v in HELPER_DONE.items()
                                                     if k != "message"})}
    return {"status": 400, "body": {"type": "error", "error": {
        "type": "invalid_request_error", "message": "unscripted " + str(sorted(props))}}}


# Function-scoped fixture: a signed-in stand-in Claude account that the pinned Claude
# Code calls through the stand-in's proxy.
# Returns: The ClaudeWorld; closed afterwards.
@pytest.fixture
def claude(tmp_path, monkeypatch):
    from harness.subscription import claude_signin
    from tests.support.claude_standin import ClaudeWorld

    world = ClaudeWorld(tmp_path / "claude-world", answer=_claude_answer)
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    view = claude_signin.start()
    claude_signin.submit(world.approve(view["url"]))
    assert claude_signin.account()["state"] == "connected"
    yield world
    world.close()


# Returns: The skip mark for tests that need the pinned Claude Code stand-in setup.
def _needs_claude():
    from tests.support.claude_standin import needs_claude_code

    return needs_claude_code()


# On the Claude subscription the builder and helper run in their own Claude Code
# sessions on the run's account, offered Haskap's tools only, with no sub-agent, no API
# key, and nothing through Haskap's API client.
@pytest.mark.toolchain
@_needs_claude()
def test_on_the_claude_subscription_a_helper_runs_through_the_pinned_claude_code(
        claude, tmp_path, config):
    _needs_confined_shell()
    from harness.config import ModelSpec
    from harness.delegation import durable
    from harness.subscription import claude_signin
    from tests.support.chain_billing import billing as chains

    billing = chains(("builder", "claude-code", "anthropic/claude-sonnet-5"),
                     ("helper", "claude-code", "anthropic/claude-sonnet-5"))
    billing.accounts = {"claude-code": claude_signin.account()["org"]}
    spec = ModelSpec(model="anthropic/claude-sonnet-5", api_key_env="ANTHROPIC_API_KEY")
    out, run_dir, ledger = _delegating_builder(tmp_path, config, spec, billing=billing,
                                               route="claude-code")
    assert out is not None and out.implemented
    assert ran(tmp_path / "MARK") == [], "something the repository planted ran"
    [admitted] = _events(run_dir, "delegation_admitted")
    assert admitted["model"] == "anthropic/claude-sonnet-5"
    assert [e["outcome"] for e in _events(run_dir, "delegation_finished")] == ["done"]
    calls = _events(run_dir, "plan_call")
    assert sorted(c["role"] for c in calls) == ["builder", "helper"]
    assert {c["provider"] for c in calls} == {"claude-code"} and ledger.usd == 0.0
    # Each call's own Claude Code session, on the account the run started with.
    sessions = {c["role"]: c["runtime"]["session"] for c in calls}
    assert sessions["builder"] != sessions["helper"]
    assert {c["runtime"]["account"] for c in calls} == {claude_signin.account()["org"]}
    assert all(c["runtime"]["subagents_spawned"] == 0 and c["runtime"]["api_key_source"] == "none"
               for c in calls)
    [node] = (durable.read(run_dir) or {}).get("nodes") or [{}]
    assert node.get("billing") == "subscription" and node.get("account") == "claude-code", node
    from tests.support.claude_standin import tools_offered

    mcp = {"mcp__haskap__terminal", "mcp__haskap__file_editor", "mcp__haskap__inspect_archive",
           "mcp__haskap__task_tracker", "StructuredOutput"}
    by = {"builder": [], "helper": []}
    for m in claude.messages:
        by["builder" if "mcp__haskap__delegate" in tools_offered(m["body"]) else "helper"].append(m)
    assert len(by["builder"]) == 2 and len(by["helper"]) == 1
    dev = {"mcp__haskap__" + t for t in DEV_TOOLS}
    assert all(set(tools_offered(m["body"])) == mcp | dev | {"mcp__haskap__delegate"}
               for m in by["builder"])
    assert all(set(tools_offered(m["body"])) == mcp for m in by["helper"])
    assert all(m["auth"] == "bearer" for m in claude.messages)
    assert _proxy_rows(run_dir) == [], "nothing went through Haskap's API client"
