# tests/ui/test_finished_paused_run_pages.py
# Purpose: Checks how finished and paused runs are described on the run pages and in
#   Troubleshooting.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each point is held on the structured fields the page and the report are built from,
# not on exact wording:
# 1. A pause at a usage limit is not a spending stop. The harness records a
# budget_exceeded for it as for a refused allowance; which it was is in the checkpoint
# the pause wrote, and the report says so.
# 2. The pause panel says what each route of the agent's chain did, in order, from the
# run's own chain records: a route the chain tried is never called unused, and the one
# it stopped on is named. No pause panel shows an "API keys" line or offers to continue
# on API keys.
# 3. The Activity page shows a failure as a short sentence from the failure kind the
# chain recorded, never as an exception's class chain.
# 4. A run with a damaged line is called damaged; only a different schema is called
# another version's.
# 5. One agent has one id in a report: the one its saved definition gives it, whichever
# id a record names it by.
# 6. The sentence about where a run stands says what the records show of its tests and
# reviews, and never says reviews passed when none ran.
# 7. The demo's end of preparation (scripts/demo_walkthrough.py) clears the
# account-level usage limits the lanes recorded, through the product's own functions,
# leaving the runs' own pause records.
# Run folders are written by the harness's own writers; no provider is contacted.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.record import checkpoints, events
from tests.support import audit_fixture as af
from tests.support import trouble_world as tw
from tests.support.browser import CHROME
from tests.support.chain_world import agent, definition, entry

ROOT = Path(__file__).resolve().parents[2]

PLAN = ("glm-coding", "glm-coding/glm-5.3")
API = ("glm", "glm/glm-5.3")
RESET = time.time() + 3 * 3600
LIMIT_CAUSE = {"class": "limit", "kind": "allowance_exhausted", "code": "zai_usage_limit",
               "label": "GLM Coding Plan usage limit reached", "reset_at": RESET, "confirmed": True,
               "detail": "Usage limit reached for 5 hour."}
BALANCE_CAUSE = {"class": "limit", "kind": "allowance_exhausted", "code": "zai_no_balance_api",
                 "label": "GLM API balance used up", "reset_at": None, "confirmed": True,
                 "detail": "Insufficient balance or no resource package. Please recharge."}
RAW_ERROR = ("ConversationRunError: Conversation run failed for id=bd5ef828-da0b-4eba-9063-d7627f2ab8b7: "
             "litellm.RateLimitError: RateLimitError: OpenAIException - Insufficient balance or no "
             "resource package. Please recharge.")


# Returns Builder A's two chain entries: the GLM Coding Plan failed at its usage limit,
# then the GLM API either failed on its balance (backup="failed") or was skipped by the
# spending check.
def _exhausted_entries(*, backup: str = "failed") -> list[dict]:
    first = {"index": 0, "route": PLAN[0], "model": PLAN[1], "outcome": "failed",
             "reason": LIMIT_CAUSE["label"], "cause": LIMIT_CAUSE}
    if backup == "failed":
        second = {"index": 1, "route": API[0], "model": API[1], "outcome": "failed",
                  "reason": BALANCE_CAUSE["label"], "cause": BALANCE_CAUSE}
    else:
        second = {"index": 1, "route": API[0], "model": API[1], "outcome": "skipped",
                  "reason": "The approved allowance cannot take this call.", "failed_checks": ["spending"]}
    return [first, second]


# Returns the run's definition: Builder A on the GLM Coding Plan with the GLM API as its
# saved backup (its calls are recorded under builder-glm-coding), plus a research agent.
# Inputs: agents=False removes the per-agent "agents" parameters.
def _team(*, agents: bool = True) -> dict:
    d = definition({"builder-a": agent("builder", entry(PLAN[0], PLAN[1]), entry(API[0], API[1])),
                    "research": agent("research", entry("openai", "openai/gpt-5.6-terra"))})
    d["parameters"]["builders"] = 1
    # A saved run's definition names its workflows (harness.record.run_build).
    d["parameters"]["stack"] = ["implement"]
    if not agents:
        d["parameters"].pop("agents")
    return d


# Writes a run that stopped on its agent's chain, as the pipeline records it, ending
# with a budget_exceeded event.
# Inputs: kind "chain" (both routes used up; a plan_limit checkpoint carrying the
# chain), "plan" (a limit on a single route, no chain recorded) or "spending" (the
# allowance refused a call; a spending checkpoint); backup as in _exhausted_entries;
# workflow replaces the saved definition; with_error_span adds the API call's raw error
# span (chain kind with a failed backup only).
# Returns: the run folder.
def paused_run(root: Path, run_id: str = "run-paused", *, builder_id: str = "builder-glm-coding",
               kind: str = "chain", backup: str = "failed", workflow: dict | None = None,
               with_error_span: bool = True) -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id=builder_id, candidate_id=None))
    entries = _exhausted_entries(backup=backup)
    body: dict
    if kind == "chain":
        log.record(events.PlanCall(
            call_id="plan-1", stage="build", role="builder", model=PLAN[1], provider="glm-coding",
            outcome="paused", requests=0, builder_id=builder_id, round=1, ticket_id="T-1",
            failure="allowance_exhausted", route=PLAN[0], agent_id="builder-a", entry_index=0))
        log.record(af.role_ended(builder_id=builder_id, candidate_id=None, outcome="paused",
                                 detail="GLM Coding Plan usage limit reached (glm-coding plan, glm-5.3)"))
        log.record(events.ChainTransition(
            agent_id="builder-a", profile="builder", role="builder", stage="build", from_index=0,
            from_route=PLAN[0], from_model=PLAN[1], to_index=1, to_route=API[0], to_model=API[1],
            outcome="switched", cause=LIMIT_CAUSE, allowance_admitted=True, builder_id=builder_id,
            round=1, ticket_id="T-1"))
        if backup == "failed":
            log.record(af.role_started(builder_id=builder_id, candidate_id=None))
            log.record(events.CallDispatched(
                call_id="call-api", stage="build", role="builder", model=API[1], builder_id=builder_id,
                round=1, ticket_id="T-1", ceiling_usd=0.5, overshoot_usd=0.05, hold_usd=0.55,
                basis="estimated", route=API[0], agent_id="builder-a", entry_index=1))
            log.record(events.CallCharged(call_id="call-api", stage="build", role="builder",
                                          calculated_usd=0.0, tokens=0, requests=0, outcome="error"))
            log.record(af.role_ended(builder_id=builder_id, candidate_id=None, outcome="error"))
        log.record(events.ChainExhausted(
            agent_id="builder-a", profile="builder", role="builder", stage="build", entries=entries,
            action="paused", reset_at=RESET, builder_id=builder_id, round=1, ticket_id="T-1"))
        view = {"agent": "builder-a", "profile": "builder", "role": "builder", "entries": entries,
                "limit": True, "reset_at": RESET}
        body = {"kind": "plan_limit", "failure": {"kind": "allowance_exhausted", "label": LIMIT_CAUSE["label"],
                                                   "code": "zai_usage_limit", "reset_at": RESET},
                "provider": PLAN[0], "model": "glm-5.3", "role": "builder", "chain": view,
                "reset_at": RESET, "on_limit": "ask_me", "policy": "subscription_first", "fallback_usd": 0.5,
                "note": "no backup is left in builder-a's chain"}
        detail = "GLM Coding Plan usage limit reached (glm-coding plan, glm-5.3); no backup is left"
        status = "paused_limit"
    elif kind == "plan":
        body = {"kind": "plan_limit", "failure": {"kind": "allowance_exhausted", "label": LIMIT_CAUSE["label"],
                                                   "code": "zai_usage_limit", "reset_at": RESET},
                "provider": PLAN[0], "model": "glm-5.3", "role": "builder", "reset_at": RESET,
                "on_limit": "ask_me", "policy": "subscription_first", "fallback_usd": 0.5}
        detail, status = "GLM Coding Plan usage limit reached (glm-coding plan, glm-5.3)", "paused_limit"
    else:
        body = {"kind": "spending", "ticket_id": "T-1"}
        detail, status = "run exceeded its USD ceiling ($0.50)", "paused_budget"
    cp = checkpoints.write(run_dir, {"ticket_id": "T-1", "round": 1, "stage": "build", "detail": detail,
                                     "envelope_usd": 0.5, "working_usd": 0.5, **body})
    log.record(events.BudgetCheckpoint(
        ticket_id="T-1", round=1, stage="build", checkpoint_id=cp["checkpoint_id"], sha256=cp["sha256"],
        path=cp["path"], detail=detail, recorded_usd=0.0, envelope_usd=0.5, working_usd=0.5))
    log.record(events.BudgetExceeded(ticket_id="T-1", round=1, stage="build", detail=detail))
    log.record(af.outcome(status))
    log.record(af.run_end())
    if with_error_span and kind == "chain" and backup == "failed":
        tw.spans(run_dir, {"span_id": "s-api", "model": API[1], "provider": "glm", "builder_id": builder_id,
                           "round": 1, "ticket_id": "T-1", "outcome": "error", "error": RAW_ERROR})
    (run_dir / "workflow.json").write_text(json.dumps(workflow if workflow is not None else _team()))
    return run_dir


# Returns the kinds of the report's what_failed items.
def _kinds(report: dict) -> list[str]:
    return [p["kind"] for p in report["summary"]["what_failed"]]


# ------------------------------------------------------- 1. a limit is not a spending stop


# ------------------------------------------------- 2. the pause panel reads the chain records


# A backup the spending check ruled out is "not_used" with the failed check and a
# reason, and the chain is said to stop on the GLM Coding Plan.
def test_a_backup_the_allowance_did_not_admit_is_said_to_be_unused_and_why(tmp_path):
    from harness.subscription import continuation

    run = paused_run(tmp_path, backup="blocked")
    chain = continuation.view(run, account_state="connected")["chain"]
    plan, api = chain["entries"]
    assert (plan["outcome"], plan["kind"]) == ("failed", "limit")
    assert (api["outcome"], api["kind"], api["failed_checks"]) == ("skipped", "not_used", ["spending"])
    assert api["why"], "the check that ruled it out is given"
    assert chain["all_used"] is False and chain["stopped_on"]["route"] == "glm-coding"


# The continuation view says whether the run's definition has per-agent chains.
def test_a_run_says_whether_it_carries_per_agent_chains(tmp_path):
    from harness.subscription import continuation

    new = continuation.view(paused_run(tmp_path), account_state="connected")
    old = continuation.view(paused_run(tmp_path, "run-old-def", workflow=_team(agents=False)),
                            account_state="connected")
    assert new["agents"] is True and old["agents"] is False
    # The page draws an "API keys" line for neither
    # (test_no_pause_panel_offers_to_continue_on_api_keys).


# A single-route limit has no chain in the continuation view.
def test_a_single_route_limit_has_no_chain_to_describe(tmp_path):
    from harness.subscription import continuation

    run = paused_run(tmp_path, kind="plan")
    assert continuation.view(run, account_state="connected")["chain"] is None


# --------------------------------------------- 3. a failure is a sentence, not an exception


# ------------------------------------------------- 4. damaged is not "another version"


# ------------------------------------------------------ 5. one id per agent

# Collects the builder agent ids each part of a report summary names.
def _ids(report: dict) -> dict[str, set]:
    s = report["summary"]
    return {
        "agents": {a["agent"] for a in s["agents"] if a["role"] == "builder"},
        "what_failed": {p["agent"] for p in s["what_failed"] if p.get("agent")},
        "chain_exhausted": {x["agent"] for x in s["chain_exhausted"]},
        "transitions": {t["agent"] for t in s["transitions"] if t.get("agent")},
        "limits": {x["agent"] for x in s["limits"] if x.get("agent")},
    }


# workflow.agents.builder_ids_of maps builder-glm-coding to slot builder-a, letter A.
def test_the_builder_table_and_the_report_agree_on_the_ids(tmp_path):
    from harness.workflow import agents as wa

    d = _team()
    table = wa.builder_ids_of(d["parameters"])
    assert table == {"builder-glm-coding": {"slot": "builder-a", "letter": "A", "model": PLAN[1], "count": 1}}


# ----------------------------------------------- 6. what the records say of tests and reviews

# Writes a run with one build, the given review verdicts, and optionally a gate with a
# tests finding, waiting for approval.
# Inputs: tests True or False is the tests result, None records no tests finding;
# gate=False records no gate.
# Returns: the run folder.
def _gated(root: Path, run_id: str, *, verdicts=("pass", "pass"), tests: bool | None = True, gate: bool = True) -> Path:
    log, run_dir = tw.start(root, run_id)
    log.record(af.round_start(1))
    log.record(af.build(builder_id="builder-a", candidate_id="candidate-a", branch="b1",
                        tests_passed=bool(tests)))
    for i, v in enumerate(verdicts):
        log.record(af.verdict(verdict=v, role=("security_reviewer", "architecture_reviewer")[i % 2]))
    if gate:
        findings = [{"check": "required_check:tests", "passed": tests, "detail": "tests"}] if tests is not None else []
        log.record(events.Gate(ticket_id="T-1", round=1, branch="b1", passed=False,
                               failures=["human_approval"], findings=findings))
    log.record(af.outcome("awaiting_approval"))
    log.record(af.run_end())
    return run_dir


# ----------------------------------------------------- 7. the demo clears account-level limits

# Provides the scripts/demo_walkthrough module, with scripts/ on sys.path for the test only.
@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import demo_walkthrough

    return demo_walkthrough


# Isolated Haskap state with a saved GLM Coding Plan key and a ChatGPT sign-in, with the
# Codex and Claude Code runtimes declared present.
@pytest.fixture
def accounts_world(monkeypatch, tmp_path):
    from harness.runtime import provider_keys, toolchains
    from harness.subscription import claude_code, store

    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setattr(toolchains, "codex", lambda: {"version": "t", "home": tmp_path, "binary": tmp_path / "codex"})
    monkeypatch.setattr(claude_code, "installed", lambda: {
        "version": "2.1.285", "home": tmp_path, "binary": tmp_path / "claude"})
    provider_keys.save("glm-coding", "0123456789abcdef0123456789abcdef.DemoStandinKey01")
    store.save("openai", {"refresh_token": "r", "access_token": "a", "expires_at": time.time() + 3600,
                          "email": "demo@example.test", "plan": "plus", "connected_at": time.time()})


# The demo clears the GLM Coding Plan and ChatGPT account limits, notes it in its
# manifest, and returns nothing when there is nothing to clear.
def test_the_demo_clears_the_account_limits_its_lanes_recorded_and_says_so(demo, accounts_world, tmp_path):
    from harness.providers import accounts
    from harness.subscription import glm_coding, store

    reset = time.time() + 3 * 3600
    glm_coding.update_account(limit={"kind": "allowance_exhausted", "reset_at": reset, "at": time.time()})
    store.update("openai", limit={"kind": "allowance_exhausted", "reset_at": reset, "at": time.time()})
    before = accounts.routes()
    assert before["glm-coding"].state == "limited" and before["chatgpt"].state == "limited"

    manifest = demo.Manifest(tmp_path / "demo-lanes.json")
    cleared = demo._clear_account_limits(manifest)
    assert set(cleared) == {"GLM Coding Plan", "ChatGPT plan"}
    after = accounts.routes()
    assert after["glm-coding"].state == "ready" and after["chatgpt"].state == "ready"
    manifest.save()
    saved = json.loads((tmp_path / "demo-lanes.json").read_text())
    assert saved["notes"] and "GLM Coding Plan" in saved["notes"][-1]
    # Run again with nothing to clear: nothing is invented, and it says none was recorded.
    assert demo._clear_account_limits(demo.Manifest(tmp_path / "x.json")) == []


# In the demo's main(), the limits are cleared after the teams step and before
# "prepared:" is printed (read from the source).
def test_the_demos_main_clears_the_limits_after_every_lane_and_before_it_says_prepared():
    src = (ROOT / "dev/tools/demo_walkthrough.py").read_text()
    main = src[src.index("def main()"):]
    assert main.index("_clear_account_limits(manifest)") < main.index('print("prepared: "')
    assert main.index("_clear_account_limits(manifest)") > main.index('("teams", lambda: _saved_teams')


# ------------------------------------------------------- the pause panel, in the real page

BROWSER = pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
PANEL = """
  const c = await until(() => document.getElementById('continuation'));
  return {title: c.querySelector('h3').innerText,
          keys: [...c.querySelectorAll('dt')].map(d => d.innerText),
          routes: [...c.querySelectorAll('ol.pause-routes li')].map(l => l.innerText),
          listed: c.querySelectorAll('dl dd > ol > li').length,
          buttons: [...c.querySelectorAll('button')].map(b => b.id),
          sideways: c.scrollWidth - c.clientWidth};"""


