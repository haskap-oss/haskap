# tests/planning/test_documentation_empty_profile.py
# Purpose: Checks an empty Documentation profile on a subscription-only installation: what Start
#   says, and that every automatic fill and Apply recommended setup fill it so the person's own
#   builders and reviewers still start.
# Used by: pytest (scripts/run_tests.py collects it).
# The builders and reviewers are the person's own saved choices, on the ChatGPT plan and the
# Claude subscription; Documentation is empty.
# - Start names what is missing (Documentation has no model, with where to choose one), never that
#   Documentation "cannot be removed": its agent is in the team, it has no model yet. A team whose
#   agents leave it out is still refused that way.
# - The fill after a new connection and Apply recommended setup put it on the builders' side,
#   never in the family of the reviewers the person keeps: the team then passes Start's check,
#   with either family building.
# Routes are a stand-in for accounts.routes (tests/support/team_world.py); nothing is sent to any
# provider.

from __future__ import annotations

from harness import providers
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from harness.workflow import v4
from tests.support import team_world as tw
from tests.support.team_world import CHATGPT, CLAUDE_SUB, GPT, sel

SONNET = "anthropic/claude-sonnet-5-5"
STACK = ["prepare", "implement", "independent-review"]
GPT_SIDE = {"builders": sel(CHATGPT, GPT), "reviewers": sel(CLAUDE_SUB, SONNET)}
CLAUDE_SIDE = {"builders": sel(CLAUDE_SUB, SONNET), "reviewers": sel(CHATGPT, GPT)}


# Connects the ChatGPT plan and the Claude subscription and saves every team profile except
# Documentation with the side's builder or reviewer choice (a None side is left unsaved).
# Returns: The routes.
# Side effects: Points XDG_CONFIG_HOME and XDG_STATE_HOME under tmp_path.
def _world(monkeypatch, tmp_path, side):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rts = tw.routes(monkeypatch, connected=("chatgpt", "claude-code"))
    b, r = side["builders"], side["reviewers"]
    for pid, c in {"research": b, "builder": b, "reviewer-security": r,
                   "reviewer-architecture": r, "coordinator": b, "dependency-check": b,
                   "escalation": b}.items():
        if c is not None:
            ap.save(pid, c, [], rts=rts)
    assert ap.get("documentation") is None
    return rts


# Returns: The setup page's new team parameters for STACK from the saved profiles, with the
#   allowance approved, and the config.
def _setup(rts):
    cfg = tw.config()
    p = v4.build_parameters(cfg, list(STACK))
    p["allowance_approved"] = True
    return p, cfg


# Returns: Start's problems for the new team, as (path, message) pairs.
def _problems(rts):
    p, cfg = _setup(rts)
    return [(x.path, x.message) for x in v4.check_parameters(p, cfg, tw.CONFIG)]


# An empty Documentation profile gives exactly one Start problem saying it has no model and where
# to choose one, and the team payload marks it missing and blocking Start.
def test_an_empty_documentation_profile_is_named_as_missing_at_start(monkeypatch, tmp_path):
    rts = _world(monkeypatch, tmp_path, GPT_SIDE)
    p, cfg = _setup(rts)
    assert p["agents"]["documentation"]["chain"] == []
    # One problem, the one that says what to do; nothing says it was removed.
    assert _problems(rts) == [("parameters.agents.documentation.chain",
                               ("Documentation has no model. Choose one in Agents and workflows. "
                                "It runs only when the work needs it, but a run needs a model "
                                "ready for it."))]
    [miss] = v4.team_payload(p, cfg, tw.CONFIG, rts=rts)["missing"]
    assert (miss["profile"], miss["blocks_start"], miss["anchor"]) == (
        "documentation", True, "#agent-profiles/documentation"), miss


# A team whose agents leave Documentation out is refused as "cannot be removed".
def test_a_new_team_without_its_documentation_agent_is_still_refused(monkeypatch, tmp_path):
    rts = _world(monkeypatch, tmp_path, GPT_SIDE)
    p, cfg = _setup(rts)
    del p["agents"]["documentation"]
    found = [(x.path, x.message) for x in v4.check_parameters(p, cfg, tw.CONFIG)]
    assert ("parameters.agents.documentation",
            "Documentation is part of this team and cannot be removed") in found, found


# Returns: The model families of a chain's entries.
def _families(chain) -> set[str]:
    return {providers.family_of(c["model"]) for c in chain}


# Fills the empty profiles one way (the new-connection fill or Apply), asserting it fills
# Documentation and touches no saved profile.
def _fill(rts, how: str) -> None:
    saved = set(ap.saved())
    if how == "new-connection-fill":
        event = pd.fill_new_connections(rts)
        assert "documentation" in event["filled"] and not set(event["filled"]) & saved, event
    else:
        preview = pd.plan(rts)
        assert ("documentation", "fill") in {(c["profile"], c["action"]) for c in preview["changes"]}
        assert not {c["profile"] for c in preview["changes"]} & saved, preview["changes"]
        pd.apply(rts, expected=preview["digest"])


# Whichever side was saved and however the empty profiles are filled, Documentation goes with
# the builders, reviewers begin outside every builder's family, no saved profile changes and
# Start's check passes.
def test_every_fill_puts_documentation_with_the_builders_and_keeps_the_team_independent(
        monkeypatch, tmp_path):
    sides = {"both-chatgpt": GPT_SIDE, "both-claude": CLAUDE_SIDE,
             "builders-only": {"builders": sel(CHATGPT, GPT), "reviewers": None},
             "reviewers-only": {"builders": None, "reviewers": sel(CLAUDE_SUB, SONNET)}}
    failed = []
    for name, side in sides.items():
        for how in ("new-connection-fill", "apply"):
            rts = _world(monkeypatch, tmp_path / f"{name}-{how}", side)
            before = {pid: ap.get(pid).chain() for pid in ap.saved()}
            try:
                _fill(rts, how)
                assert {pid: ap.get(pid).chain() for pid in before} == before, "a saved profile changed"
                built = _families(ap.get("builder").chain()[:1])
                # With both sides saved, its whole chain; beside one side, its primary.
                doc = ap.get("documentation").chain()
                assert _families(doc if name.startswith("both") else doc[:1]) <= built, doc
                for pid in ("reviewer-security", "reviewer-architecture"):
                    assert not _families(ap.get(pid).chain()[:1]) & built, (pid, ap.get(pid).chain())
                assert _problems(rts) == []
            except AssertionError as exc:
                failed.append((name, how, str(exc)[:300]))
    assert not failed, failed
