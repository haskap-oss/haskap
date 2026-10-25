# tests/review_gate/test_review_takeup_after_turn.py
# Purpose: Checks that a review made on the candidate's own tree is taken up on resume
#   when the resume's browser correction turn settled only the checker's own
#   assertions, and is asked again when a corrected assertion fails or the turn sends
#   anything to the builder.
# Used by: pytest (scripts/run_tests.py collects it); its helpers _after, _hooks and
#   _stages are imported by tests/review_gate/test_unsettled_takeup.py.
#
# The evidence shown to a reviewer reads differently after such a turn although the
# candidate did not change, so the review stays the same call. Runs on the real
# make_stages (only the model call is a stand-in) and the real Hooks.

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import harness.agents.sdk_stages as stages_mod
from harness.agents import resume_lineage, roles
from harness.agents.schemas import VerdictOut
from harness.models import Approach, Role
from harness.record.observability import TraceLog, Tracer
from harness.specialists import selector_fix
from harness.specialists.engine import Hooks
from harness.specialists.runners import SpecialistResult
from harness.subscription import plan_role
from tests.review_gate import test_correction_turn_takeup as ct
from tests.review_gate import test_review_tree_binding as tb

REV = "193f20b9d1f5ad516221e7f9048ac5f41480daab"


# Returns the browser result as the resumed run's origin recorded it: incomplete,
# with A6's selector matching nothing and its correction turn offered in round 7.
def _before() -> dict:
    return {"stage": "acceptance", "role": "browser_acceptance", "profile": "browser-acceptance@1",
            "candidate_id": "candidate-a", "revision": REV, "outcome": "incomplete",
            "authority": "blocking", "blocking": False, "reproduced": True,
            "classification": selector_fix.CLASSIFICATION, "label": "Browser acceptance",
            "summary": "1 of 2 assertions failed only because their selectors matched nothing on "
                       "the page (A6); they are tied to no criterion and their author did not "
                       "correct them. Not shown to be the change's, and not a pass.",
            "assertions": [dict(a, offered={"round": 7}) for a in ct.NEVER_OFFERED[:2]]}


# Returns the browser result after the correction turn. Inputs: held sets whether
# corrected A6 passed; route, when given, is set on A6 (for example the builder route).
def _after(*, held: bool = True, route: str = "") -> SpecialistResult:
    a6 = dict(ct.NEVER_OFFERED[1], passed=held, matches=1 if held else 0,
              selector="button[aria-label='Show notes tagged work']",
              offered={"round": 7, "answered": "asked"},
              corrected={"from": ct.NEVER_OFFERED[1]["selector"], "reason": "its name"})
    for k in ("uncorrected", "route"):
        a6.pop(k, None)
    if route:
        a6["route"] = route
    return SpecialistResult(
        stage="acceptance", role="browser_acceptance", profile="browser-acceptance@1",
        candidate_id="candidate-a", revision=REV, outcome="passed" if held else "failed",
        authority="blocking", blocking=not held, summary="", label="Browser acceptance",
        assertions=[dict(ct.NEVER_OFFERED[0]), a6],
        corrections=[{"assertion": "A6", "result": "passed" if held else "failed"}])


# Builds real Hooks for run-x with diff d1 mapped to candidate-a-b7 and sharing
# disabled.
def _hooks(tmp_path: Path) -> Hooks:
    team = SimpleNamespace(specialists=[], app=None, viewports=None,
                           get=lambda role: None)
    cfg = SimpleNamespace(runs_root=tmp_path / "runs")
    h = Hooks(team=team, traced=None, config=cfg, config_path=tmp_path / "c.yaml", run_id="run-x",
              audit=None, repo=tmp_path, worktree_root=tmp_path / "wt", create_worktree=None,
              commit_all=None)
    h.by_diff["d1"] = "candidate-a-b7"
    h._shares = lambda *_a: False
    return h


# Checks review_brief_taken_up: None without a turn in this run; the pre-turn brief
# (INCOMPLETE, differing from the current PASSED one) after a checker-only turn; None
# again when the corrected assertion fails or is routed to the builder.
def test_the_brief_as_the_resumed_run_s_reviewers_saw_it_is_named_only_after_a_checker_turn(
        tmp_path):
    h = _hooks(tmp_path)
    h.results["candidate-a-b7"] = [_after()]
    # No turn in this run: nothing to name.
    assert h.review_brief_taken_up("d1", "security_reviewer") is None
    h.__dict__["before_turn"] = {"candidate-a-b7": _before()}
    was, now = h.review_brief_taken_up("d1", "security_reviewer"), h.review_brief("d1", "security_reviewer")
    assert was and now and was != now
    assert "Outcome: INCOMPLETE" in was and "Outcome: PASSED" in now
    # A corrected assertion that then fails on the candidate: asked again.
    h.results["candidate-a-b7"] = [_after(held=False)]
    assert h.review_brief_taken_up("d1", "security_reviewer") is None
    # Anything the turn leaves to the builder: asked again.
    h.results["candidate-a-b7"] = [_after(held=False, route=selector_fix.BUILDER)]
    assert h.review_brief_taken_up("d1", "security_reviewer") is None


# Builds real stages for `run_id` with the reviewer model call, review_brief and
# review_brief_taken_up replaced. Inputs: seen collects each reviewer call; brief is
# the current browser evidence; was is the pre-turn evidence (None for no turn).
# Returns: (config, stages, audit). Side effects: monkeypatches sdk_stages and Hooks.
def _stages(config, tmp_path, monkeypatch, repo, seen, run_id, *, resumed_from="", brief="B0",
            was=None):
    # Stand-in reviewer call: records role, message, identity and replay origin,
    # adds one terminal tool call, and answers pass.
    async def reviewer(*, stage, role, message, identity=None, workspace=None, tool_sink=None,
                       response_schema=None, **kw):
        seen.append({"role": role.value, "message": message, "identity": identity,
                     "replay_from": kw.get("replay_from")})
        if tool_sink is not None:
            tool_sink.append({"tool_name": "terminal", "outcome": "ok", "attributes": {},
                              "tool_input": json.dumps({"command": "cat README.md app.py"}),
                              "tool_output": "ok"})
        return VerdictOut(verdict="pass", checked=["README.md", "app.py"],
                          reasoning="Read README.md and app.py: the tags are stored."), None

    monkeypatch.setattr(stages_mod, "run_traced_role", reviewer)
    monkeypatch.setattr(Hooks, "review_brief", lambda self, d, r, **k: f"\n\nBROWSER: {brief}")
    monkeypatch.setattr(Hooks, "review_brief_taken_up",
                        lambda self, d, r: None if was is None else f"\n\nBROWSER: {was}")
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs",
                                    "worktree_root": tmp_path / "wt",
                                    "snapshot_root": Path(f"bfix2-{tmp_path.name}")})
    (tmp_path / "runs").mkdir(exist_ok=True)
    from tests.support import loop_world as lw

    audit = lw.audit_for(tmp_path / "runs", run_id, resumed_from=resumed_from)
    team = SimpleNamespace(specialists=[SimpleNamespace(role="browser_acceptance")], app=None,
                           viewports=None, workflow="build", get=lambda role: None)
    stages = stages_mod.make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id=run_id, audit=audit,
        approaches=[Approach(id="A1", summary="s", tradeoffs="t")], ticket_id="T-1",
        tracer=Tracer(TraceLog(tmp_path / "traces", run_id)), resumed_from=resumed_from,
        team=team)
    return cfg, stages, audit


# Checks that after a checker-only turn the resumed security review keeps the
# origin's identity, finds the origin's stored answer and notes the take-up, and that
# without the pre-turn brief it becomes a different call.
def test_a_review_on_the_candidate_s_tree_is_the_same_call_after_a_checker_only_turn(
        config, tmp_path, monkeypatch):
    repo, base, c1, _c2 = tb._repo(tmp_path)
    build = tb._build(repo, "candidate-a-b7", c1, base)
    # The run being resumed: its reviewers shown the browser evidence "B0".
    seen0: list = []
    cfg, stages, audit = _stages(config, tmp_path, monkeypatch, repo, seen0, "run-o", brief="B0")
    tb._review(cfg, stages, audit, build)
    sec0 = next(s for s in seen0 if s["role"] == "security_reviewer")
    told = roles.role_instructions(Role.SECURITY_REVIEWER, cfg)
    from harness.review.blind import select_reviewer_models

    model = select_reviewer_models(build=build, config=cfg)[Role.SECURITY_REVIEWER].model
    key = roles.conversation_key(Role.SECURITY_REVIEWER, model, VerdictOut, sec0["identity"],
                                 instructions=told)
    store = tmp_path / "runs" / "run-o" / "conversations"
    (store / key.hex).mkdir(parents=True)
    (store / key.hex / "plan.json").write_text(json.dumps(
        {"key": key.hex, "status": "completed", "role": "security_reviewer",
         "answer": {"verdict": "pass", "reasoning": "the origin's review", "checked": ["app.py"]}}))
    # The resume: the turn turned "B0" into "B1", only the checker's own.
    seen1: list = []
    cfg1, stages1, audit1 = _stages(config, tmp_path, monkeypatch, repo, seen1, "run-r",
                                    resumed_from="run-o", brief="B1", was="B0")
    tb._review(cfg1, stages1, audit1, build)
    sec1 = next(s for s in seen1 if s["role"] == "security_reviewer")
    assert "BROWSER: B1" in sec1["message"]                     # told what holds now, if asked
    assert sec1["identity"] == sec0["identity"]                 # the same call as the origin's
    assert sec1["replay_from"] == store
    found = roles.origin_key(store, Role.SECURITY_REVIEWER, model, VerdictOut, sec1["identity"],
                             instructions=told)
    got = plan_role.replayed_answer(VerdictOut, store, None, found)
    assert got is not None and got.reasoning == "the origin's review"   # taken up, not asked
    assert stages_mod.BEFORE_TURN_NOTE in resume_lineage.notes_for(store, key.hex)
    # Without that rule the evidence makes it another call: asked again.
    seen2: list = []
    cfg2, stages2, audit2 = _stages(config, tmp_path, monkeypatch, repo, seen2, "run-r2",
                                    resumed_from="run-o", brief="B1", was=None)
    tb._review(cfg2, stages2, audit2, build)
    sec2 = next(s for s in seen2 if s["role"] == "security_reviewer")
    assert sec2["identity"] != sec0["identity"]
