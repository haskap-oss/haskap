# tests/support/team_world.py
# Purpose: A person with some connections and saved agent profiles, for the tests of team setup.
# Used by: tests/planning/test_blueprints.py, tests/delegation/test_delegation_agents.py,
#   tests/installation/test_setup_api.py, tests/journeys/test_default_setup.py,
#   tests/support/demo_records.py and 55 other test modules.
# Team setup is harness.workflow.agents, harness.workflow.v4 and the setup endpoints. The routes are
# a stand-in for accounts.routes() (what a person has connected, permitted, been limited on): the
# tests of setup are about how the team is built from saved profiles and edits, not about how a key
# is accepted. Nothing here touches the network, a credential or the real configuration: profiles
# are written to the test's isolated XDG_CONFIG_HOME.

from __future__ import annotations

from pathlib import Path

from harness import providers
from harness.config import load_config
from harness.providers import accounts
from harness.runtime import agent_profiles as ap

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"

# Models used across these tests, by what they are: GPT (OpenAI family, reads
# images), Claude (Anthropic family, reads images), GLM (Z.ai family, text only).
# GLM and GLM2 are the GLM API's models, which Haskap does not support: only
# for what an old definition or a saved choice recorded; GLM_PLAN is the GLM
# Coding Plan's. KIMI (Moonshot family, reads images) is the third API family.
GPT, GPT2 = "openai/gpt-5.6-terra", "openai/gpt-5.6-sol"
CLAUDE, CLAUDE2 = "anthropic/claude-sonnet-5", "anthropic/claude-opus-5"
GLM, GLM2 = "glm/glm-5.3", "glm/glm-5.2"
GLM_PLAN = "glm-coding/glm-5.3"
KIMI, KIMI2 = "kimi/kimi-k3", "kimi/kimi-k2.6"

OPENAI_API, CHATGPT = "openai", "chatgpt"
ANTHROPIC_API, CLAUDE_SUB = "anthropic", "claude-code"
GLM_API, GLM_CODING = "glm", "glm-coding"
KIMI_API = "kimi"


# A selection: a route and a model.
def sel(route: str, model: str) -> dict:
    return {"route": route, "model": model}


# A Route for adapter `adapter_id` in `state` (connected unless "not_connected").
def route(adapter_id: str, state: str = "ready", reason: str = "", permitted: bool = True,
          offered=None) -> accounts.Route:
    a = providers.adapter(adapter_id)
    if a.unsupported and state != "not_connected":
        # As `accounts.routes` answers for a connection Haskap does not
        # support (the GLM API): a saved key leaves it connected but never
        # usable. Never a fake "ready" GLM API.
        state, reason = "unsupported", a.unsupported
    return accounts.Route(adapter=a, connected=state not in ("not_connected",),
                          permitted=permitted, state=state, reason=reason, offered=offered)


# Makes accounts.routes() answer for these connections: each adapter in `connected` is connected
# and usable, the others are not connected; `overrides` replaces one route's whole state (a Route).
# Returns: the route table.
# Side effects: monkeypatches accounts.routes for the test.
def routes(monkeypatch, connected=("openai", "chatgpt", "anthropic", "claude-code", "kimi",
                                   "glm", "glm-coding"), **overrides) -> dict:
    rts = {}
    for a in providers.registry().values():
        if a.id in overrides:
            rts[a.id] = overrides[a.id]
        elif a.id in connected:
            rts[a.id] = route(a.id)
        else:
            rts[a.id] = route(a.id, "not_connected", f"Connect {a.name}.")
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    return rts


# Saves a profile as the person would on the Agent profiles page.
# Returns: the saved profiles config.
def save(profile: str, primary: dict, *backups: dict, rts=None) -> ap.Config:
    return ap.save(profile, primary, list(backups), rts=rts)


# Saves the profiles of a focused change: every role it uses on the models given, one primary each
# (`builder=(primary, *backups)` and the like by profile id with `_` for `-`).
def save_team(rts=None, *, builder=None, **others) -> None:
    team = {
        "research": [sel(KIMI_API, KIMI)],
        "builder": [sel(OPENAI_API, GPT)],
        "reviewer_security": [sel(ANTHROPIC_API, CLAUDE)],
        "reviewer_architecture": [sel(ANTHROPIC_API, CLAUDE2)],
        "coordinator": [sel(OPENAI_API, GPT2)],
        "dependency_check": [sel(OPENAI_API, GPT2)],
        "escalation": [sel(OPENAI_API, GPT2)],
        # An implementation's team has the Documentation role, of
        # the builders' side (its work is in the candidate).
        "documentation": [sel(OPENAI_API, GPT2)],
    }
    if builder is not None:
        team["builder"] = list(builder)
    team.update({k: list(v) for k, v in others.items()})
    for key, chain in team.items():
        save(key.replace("_", "-"), chain[0], *chain[1:], rts=rts)


# The pipeline config in `mode`.
def config(mode: str = "trial"):
    return load_config(CONFIG, mode=mode)


# Parameters of a definition without agents (the shape of definitions saved before agents
# existed): the structure of the blueprint `stack` (stack.DEFAULT when none is given) and the
# `models` given, nothing chosen for anyone. Validation refuses such a definition as an earlier
# build's; it is for what reads records (estimates, views).
def legacy_parameters(stack: list[str] | None = None, *, models: dict | None = None,
                      builders: int | None = None, usage: dict | None = None,
                      mode: str = "trial") -> dict:
    from harness.workflow import v4

    p = v4.build_parameters(config(mode), stack, builders=builders)
    for k in ("agents", "on_chain_exhausted", "allowance_approved", "usage"):
        p.pop(k, None)
    p["models"] = dict(models or {})
    if usage is not None:
        p["usage"] = usage
    return p


# Legacy parameters with one model per slot: builders GPT, research Kimi, reviewers Claude (a
# pool), the roles of the plan GPT.
def one_each(stack: list[str] | None = None, **kw) -> dict:
    from harness.workflow import resolve
    from harness.workflow import stack as stack_mod

    ids = list(stack_mod.DEFAULT if stack is None else stack)
    t = stack_mod.workflow_team({"stack": ids})
    n = min(max(kw.get("builders") or t.builders.get("default", 1), t.builders.get("min", 1)),
            t.builders.get("max", 1))
    models = {}
    for s in resolve.team_slots(t, n):
        if s.pool:
            models[s.id] = [CLAUDE, CLAUDE2]
        elif s.role == "rnd_compare":
            models[s.id] = KIMI
        else:
            models[s.id] = GPT
    return legacy_parameters(ids, models=models, **kw)
