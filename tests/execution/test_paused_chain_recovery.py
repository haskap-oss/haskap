# tests/execution/test_paused_chain_recovery.py
# Purpose: Checks recovery of a run paused along the paused agent's own chain: a refused
#   credential pauses the run instead of failing it, and the recovery actions (retry, wait,
#   approve more paid work, end) follow that agent's routes and the one approved allowance.
# Used by: pytest (scripts/run_tests.py collects it).
# Held on what the records, the real server and the stand-ins say, not on wording. When
# every route of an agent's chain was refused its key (or is signed out, or its plan
# expired), the run stops through the plan-limit lifecycle with its work saved and a reason
# per route, never as a harness fault. The run names the agent and each connection (by the
# name on its card), lets the person update that connection's credentials, and resumes the
# same run from its checkpoint only when a route of that agent's chain is available. The
# actions derive from the routes, their availability and reset times, and the approved
# allowance: Retry now (the connections it will use), Wait for the reset (the connection and
# the time, never a promise without one), Approve more paid work (the amount and the
# connection it pays) and End. One allowance per run, ledger admission and no spend without
# approval hold, and each allowance figure has one meaning wherever it is shown.
# The paused runs are the demo scenarios' (tests/support/demo_scenarios.py): the production
# path with the pinned Claude Code as the GLM Coding Plan against the stand-in Z.ai coding
# endpoint, and the Kimi Platform API (the Builder's saved backup) against its stand-in.
# They need the pinned Claude Code and are marked `toolchain`.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.agents import chain
from harness.record import checkpoints
from harness.subscription import continuation
from harness.ui import reader
from tests.support import glm_coding_fixture
from tests.support import recovery_world as rw
from tests.support.browser import CHROME  # noqa: F401

pytestmark = [pytest.mark.toolchain, pytest.mark.slow, glm_coding_fixture.needs_claude()]

# What a person must never read on a run page, in the pause panel or in its actions: the
# identifiers the records carry (route ids, agent slots, billing states).
INTERNAL = ("glm-coding", "builder-a", "api_fallback", "plan -> paused", "allowance_exhausted",
            "auth_expired", "chain_exhausted", "paused_limit", "security-reviewer")


# Provides the run directories of the chain-failed and chain-blocked demo scenarios, each
# run once in a process of its own; module-scoped.
@pytest.fixture(scope="module")
def scenarios(tmp_path_factory):
    base = tmp_path_factory.mktemp("scenarios")
    return {kind: rw.scenario(kind, base / kind) for kind in ("chain-failed", "chain-blocked")}


# Provides the run directory of the chain-exhausted demo scenario; module-scoped.
@pytest.fixture(scope="module")
def exhausted(tmp_path_factory):
    base = tmp_path_factory.mktemp("exhausted")
    return rw.scenario("chain-exhausted", base / "exhausted")


# Provides isolated provider state (XDG dirs and the GLM Coding Plan home under tmp_path),
# Claude Code declared installed (these tests are about what the records and connections
# say, not about running them), the openai and anthropic connections saved, and an empty
# runs directory to install a paused run into.
# Returns: that runs directory; function scope.
@pytest.fixture
def home(tmp_path, monkeypatch):
    from harness.subscription import claude_code

    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setattr(claude_code, "installed", lambda: {
        "version": "2.1.285", "home": tmp_path, "binary": tmp_path / "claude"})
    rw.connections("openai", "anthropic")
    runs = tmp_path / "runs"
    runs.mkdir()
    return runs


# Sends a request to the real server as the page does: GET without `body`, POST with it.
# Returns: the JSON it answers.
def api(ui, path: str, body: dict | None = None) -> dict:
    from tests.support import github_world as gw

    return gw.get(ui, path) if body is None else gw.post(ui, path, body)[1]


# Copies the `kind` scenario's paused run into `world_runs` (as `run_id` when given).
# Returns: the copied run directory.
def paused(world_runs, scenarios, kind="chain-failed", run_id=None) -> Path:
    return rw.install(scenarios[kind], world_runs, run_id)


# Returns: every non-empty sentence-bearing field of a recovery view, that is what a
#   person reads (agent name, route texts and fix labels, action reasons, problems, order,
#   and the connections retry uses).
def texts(rec: dict) -> list[str]:
    out = [rec["agent_name"]]
    for r in rec["routes"]:
        out += [r["connection"], r["model_name"], r["what"], (r.get("fix") or {}).get("label", "")]
    acts = rec["actions"]
    out += [acts["retry"].get("reason", ""), acts["wait"].get("reason", ""),
            acts["approve"].get("reason", ""), *rec["problems"], *rec["order"],
            *(acts["retry"].get("uses") or [])]
    return [t for t in out if t]


# ------------------------------------------------------------------ the pause

# A chain whose every route refused its key pauses the run through the plan-limit lifecycle
# (paused_limit, a credentials checkpoint, a billing transition) instead of failing it.
def test_every_route_refused_its_key_pauses_the_run_instead_of_failing_it(scenarios):
    run = scenarios["chain-failed"]
    audit = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    names = [e["event"] for e in audit]
    assert "run_failed" not in names, "a refused key is not a harness fault"
    assert [e["status"] for e in audit if e["event"] == "ticket_outcome"] == ["paused_limit"]
    [out] = [e for e in audit if e["event"] == "chain_exhausted"]
    assert out["action"] == "paused" and out["reason"] == "credentials" and out["reset_at"] is None
    assert [(e["route"], e["outcome"], e["problem"]) for e in out["entries"]] == [
        ("glm-coding", "failed", "key_rejected"), (rw.API_ROUTE, "failed", "key_rejected")]
    # Through the plan-limit lifecycle: a checkpoint with the work saved, kind and
    # all, and the billing record says why it paused.
    [cp] = [e for e in audit if e["event"] == "budget_checkpoint"]
    body = json.loads((run / cp["path"]).read_text())
    assert body["kind"] == "plan_limit" and body["reason"] == "credentials"
    assert body["agent"] == "builder-a" and body["failure"]["kind"] == "auth_expired"
    moves = [(e["billed_to"], e["reason"]) for e in audit if e["event"] == "billing_transition"]
    assert ("paused", "credentials_refused") in moves
    # Both stand-ins refused the key the run presented, and nothing else was asked.
    assert [e["route"] for e in audit if e["event"] == "plan_call"] == ["glm-coding"]
    view = reader.live_view(run)
    assert view["state"] != "failed" and view["outcome"]["status"] == "paused_limit"


# The recovery view names the agent and each route's connection in chain order, with an
# update-credentials action per connection and no internal identifier in its text.
def test_the_pause_says_which_agent_and_which_connections_by_name_in_chain_order(
        home, scenarios):
    run = paused(home, scenarios)
    rw.connections("glm-coding", rw.API_ROUTE, key_rejected=("glm-coding", rw.API_ROUTE))
    c = continuation.view(run)
    rec = c["recovery"]
    assert c["reason"] == "credentials" and rec["reason"] == "credentials"
    assert rec["agent_name"] == "Builder"
    assert [(r["connection"], r["state"]) for r in rec["routes"]] == [
        ("GLM Coding Plan", "key_rejected"), (rw.API_CONNECTION, "key_rejected")]
    assert [r["fix"]["label"] for r in rec["routes"]] == [
        "Update GLM Coding Plan credentials", f"Update {rw.API_CONNECTION} credentials"]
    assert [r["fix"]["route"] for r in rec["routes"]] == ["glm-coding", rw.API_ROUTE], \
        "each action opens that connection's own card"
    # What each route did when the run tried it, from the run's record.
    assert [r["was"]["problem"] for r in rec["routes"]] == ["key_rejected", "key_rejected"]
    # No internal identifier in anything a person reads.
    blob = "\n".join(texts(rec))
    for gone in INTERNAL:
        assert gone not in blob, gone


# Retry is disabled, naming the refused connections, while no route of the agent's chain is
# available; the server refuses a retry with the same reason, and wait is not shown.
def test_resume_is_not_offered_while_no_route_of_that_agents_chain_is_available(
        home, scenarios):
    run = paused(home, scenarios)
    rw.connections("glm-coding", rw.API_ROUTE, key_rejected=("glm-coding", rw.API_ROUTE))
    acts = continuation.view(run)["recovery"]["actions"]
    assert acts["retry"]["enabled"] is False and acts["retry"]["uses"] == []
    assert "GLM Coding Plan" in acts["retry"]["reason"] and rw.API_CONNECTION in acts["retry"]["reason"]
    assert acts["wait"]["shown"] is False, "no route is at a limit: there is no reset to wait for"
    # Nothing refuses a request the page would not have made: the server asks again.
    assert continuation.refusal_for(run, "retry") == acts["retry"]["reason"]


# Saving a corrected key for one route makes that route available, enables retry on it
# alone, and orders the resume to start on the entry the run was last on.
def test_a_corrected_key_makes_its_route_available_and_resume_starts_there(home, scenarios):
    run = paused(home, scenarios)
    rw.connections("glm-coding", rw.API_ROUTE, key_rejected=("glm-coding", rw.API_ROUTE))
    # The person updates only the Kimi Platform key: the plan's is still refused.
    from harness.runtime import provider_keys

    provider_keys.save(rw.API_ROUTE, "sk-kimi-platform-corrected-api-key-0011")
    rec = continuation.view(run)["recovery"]
    assert [(r["connection"], r["state"]) for r in rec["routes"]] == [
        ("GLM Coding Plan", "key_rejected"), (rw.API_CONNECTION, "available")]
    retry = rec["actions"]["retry"]
    assert retry["enabled"] is True and retry["uses"] == [rw.API_CONNECTION]
    assert retry["starts_on"]["connection"] == rw.API_CONNECTION and retry["spends"] is True
    # Where the resumed run starts: the entry the run was last on, then the others in order.
    assert rec["order"] == [rw.API_CONNECTION, "GLM Coding Plan"]
    assert continuation.refusal_for(run, "retry") is None


# Through the real server: the continuation endpoint refuses a retry while nothing is
# available, starts `harness resume` of the same run with one plan approval once a key is
# corrected through the provider-keys endpoint, and answers a repeated request as a duplicate.
def test_the_resume_endpoint_starts_the_same_run_only_when_it_can_and_never_twice(
        ui, scenarios, monkeypatch):
    from harness.subscription import claude_code

    monkeypatch.setenv("XDG_DATA_HOME", str(Path(ui["config"].runs_root).parent / "data"))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(Path(ui["config"].runs_root).parent / "glm"))
    monkeypatch.setattr(claude_code, "installed", lambda: {
        "version": "2.1.285", "home": Path("/nonexistent"), "binary": Path("/nonexistent/claude")})
    rw.connections("openai", "anthropic", "glm-coding", rw.API_ROUTE,
                   key_rejected=("glm-coding", rw.API_ROUTE))
    state = ui["state"]
    run = rw.install(scenarios["chain-failed"], Path(state.runs_root))
    spawned: list[list[str]] = []

    # Stand-in for the spawned resume process: a fixed pid that never exits.
    class Started:
        pid = 4242

        # Returns: None (still running).
        def poll(self):
            return None

    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(argv) or Started())

    # Refused while nothing in the chain is available: no process, no approval.
    refused = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "k-1"})
    assert refused["ok"] is False and "GLM Coding Plan" in refused["error"]
    assert spawned == [] and checkpoints.records(run) == []
    live = api(ui, f"/api/run/{run.name}/live")["continuation"]
    assert live["recovery"]["actions"]["retry"]["enabled"] is False

    # The corrected key through the real provider-keys endpoint.
    saved = api(ui, f"/api/providers/{rw.API_ROUTE}/key",
                {"key": "sk-kimi-platform-corrected-api-key-0022"})
    assert saved["ok"] is True, saved
    live = api(ui, f"/api/run/{run.name}/live")["continuation"]
    assert live["recovery"]["actions"]["retry"]["enabled"] is True

    done = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "k-2"})
    assert done["ok"] is True and done["resumed_from"] == run.name and done["run_id"]
    [argv] = spawned
    assert argv[1:3] == ["-m", "harness.cli"] and "resume" in argv
    assert argv[argv.index("--") + 1] == run.name, "the same run, from its checkpoint"
    [approval] = checkpoints.records(run)
    assert approval["state"] == "approved" and approval["how"] == "plan" and approval["amount_usd"] == 0.0
    assert argv[argv.index("--budget-approval") + 1] == approval["approval_id"]
    # Once: another tab, or the same request again, gets the first answer and starts nothing.
    again = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "k-3"})
    assert again.get("duplicate") is True and again["run_id"] == done["run_id"] and len(spawned) == 1
    assert len(checkpoints.records(run)) == 1, "one decision per checkpoint"


# ------------------------------------------------------------------ recovery follows the chain

# After a chain-exhausted pause, retry names both connections it will use in order, says it
# spends, and the figures show the approved allowance.
def test_retry_names_the_connections_it_will_use_and_the_spending_boundary(
        home, exhausted):
    run = rw.install(exhausted, home)
    rw.connections("glm-coding", rw.API_ROUTE)
    rec = continuation.view(run)["recovery"]
    # Both routes were used up when the run paused; Haskap cannot tell, without a request it
    # does not send, whether they have recovered, so each says what stopped it.
    assert [(r["connection"], r["state"]) for r in rec["routes"]] == [
        ("GLM Coding Plan", "available"), (rw.API_CONNECTION, "available")]
    assert "balance used up" in rec["routes"][1]["what"]
    retry = rec["actions"]["retry"]
    assert retry["enabled"] is True and retry["uses"] == [rw.API_CONNECTION, "GLM Coding Plan"]
    assert retry["spends"] is True and rec["figures"]["approved_usd"] == 0.5


# Wait for the reset names the limited connection and its reset time (plus the margin);
# with no reset time reported it is shown but disabled and promises nothing; with no route
# at a limit it is not shown.
def test_wait_for_the_reset_names_the_connection_and_the_time_or_promises_nothing(
        home, exhausted):
    run = rw.install(exhausted, home)
    rw.connections("glm-coding", rw.API_ROUTE)
    reset = time.time() + 3 * 3600
    rw.limited("glm-coding", reset)
    rec = continuation.view(run)["recovery"]
    wait = rec["actions"]["wait"]
    assert rec["routes"][0]["state"] == "limited" and rec["routes"][0]["reset_at"] == pytest.approx(reset, abs=1)
    assert wait["shown"] and wait["enabled"] and wait["connection"] == "GLM Coding Plan"
    assert wait["at"] == pytest.approx(reset, abs=1)
    assert wait["resume_at"] == pytest.approx(reset + continuation.MARGIN_SECONDS, abs=1)
    # The same limit with no reset time reported: nothing is promised.
    rw.limited("glm-coding", None)
    wait = continuation.view(run)["recovery"]["actions"]["wait"]
    assert wait["shown"] is True and wait["enabled"] is False and wait["at"] is None
    assert "did not say when" in wait["reason"] and "GLM Coding Plan" in wait["reason"]
    assert continuation.refusal_for(run, "wait") == wait["reason"]
    # And with no route at a limit there is nothing to wait for.
    rw.connections("glm-coding")
    from harness.subscription import glm_coding

    glm_coding.update_account(limit=None)
    assert continuation.view(run)["recovery"]["actions"]["wait"]["shown"] is False


# An automatic-mode run is due only after the checkpoint's reset time plus the margin, and
# not while the team it would start cannot start (here a deleted openai key).
def test_waiting_resumes_by_itself_only_once_the_reset_has_passed_and_the_team_can_start(
        home, exhausted, monkeypatch):
    run = rw.install(exhausted, home)
    rw.connections("glm-coding", rw.API_ROUTE)
    c = continuation.view(run)
    cp = continuation.checkpoint(run)
    reset = cp["content"]["reset_at"]
    assert reset, "the pause carries the earliest reset the provider gave"
    continuation.set_mode(run, "automatic")
    ok, why = continuation.due(run, reset - 60, "connected")
    assert (ok, why) == (False, "before the reset time") and c["recovery"]
    ok, why = continuation.due(run, reset + continuation.MARGIN_SECONDS + 1, "connected")
    assert ok is True, why
    # A team the run itself would refuse to start is not resumed: it would only leave a
    # refused run behind.
    from harness.runtime import provider_keys

    provider_keys.delete("openai")
    ok, why = continuation.due(run, reset + continuation.MARGIN_SECONDS + 1, "connected")
    assert ok is False and why.startswith("the team cannot start yet")


# A run set to wait whose refusal named no reset is due once the reset carried by the
# connection's kept limit (taken from the provider's usage reading, accounts.record_limit)
# has passed, and not while that limit has no reset either.
def test_waiting_takes_the_kept_limits_reset_where_the_refusal_named_none(
        home, exhausted, monkeypatch):
    run = rw.install(exhausted, home)
    rw.connections("glm-coding", rw.API_ROUTE)
    real = continuation.checkpoint

    # Wraps continuation.checkpoint so the checkpoint's content carries no reset_at.
    def refusal_named_no_reset(run_dir):
        cp = real(run_dir)
        return cp and {**cp, "content": {**cp["content"], "reset_at": None}}

    monkeypatch.setattr(continuation, "checkpoint", refusal_named_no_reset)
    continuation.set_mode(run, "automatic")
    rw.limited("glm-coding", None)
    assert continuation.due(run, time.time(), "connected") == (
        False, "the provider did not say when the limit resets")
    # The connection's limit took its reset from Z.ai's usage reading.
    reset = time.time() + 3600
    rw.limited("glm-coding", reset)
    assert continuation.due(run, reset - 60, "connected") == (False, "before the reset time")
    ok, why = continuation.due(run, reset + continuation.MARGIN_SECONDS + 1, "connected")
    assert ok is True, why


# Approve more paid work names the paid connection and its company, suggests an amount
# within the maximum, and retry does not offer the paid route the allowance cannot cover.
def test_approve_more_paid_work_names_the_amount_and_the_connection_it_pays(home, scenarios):
    run = paused(home, scenarios, "chain-blocked")
    rw.connections("glm-coding", rw.API_ROUTE)
    rec = continuation.view(run)["recovery"]
    approve = rec["actions"]["approve"]
    assert approve["shown"] and approve["enabled"], approve
    assert [(c["connection"], c["company"]) for c in approve["connections"]] == [
        (rw.API_CONNECTION, "Kimi")]
    assert 0 < approve["suggested_usd"] <= approve["max_usd"]
    api = rec["routes"][1]
    assert api["state"] == "needs_more_allowance" and api["needed_usd"] > rec["figures"]["left_usd"]
    # Nothing paid happens without it: the retry does not offer the paid route.
    assert api["connection"] not in rec["actions"]["retry"]["uses"]


# Every allowance figure comes from the one approval: the saved definition, the checkpoint,
# the pause panel, the page's spend and billing agree, and the paused step's need comes from
# the ledger's admission rule.
def test_the_allowance_figures_mean_one_thing_wherever_they_are_shown(home, scenarios):
    run = paused(home, scenarios, "chain-blocked")
    rw.connections("glm-coding", rw.API_ROUTE)
    definition = json.loads((run / "workflow.json").read_text())["parameters"]
    cp = continuation.checkpoint(run)
    fig = continuation.view(run)["recovery"]["figures"]
    spend = reader.live_view(run)["spend"]
    assert definition["run_usd"] == cp["content"]["envelope_usd"] == fig["approved_usd"]
    assert fig["spent_usd"] == 0.0 and fig["left_usd"] == pytest.approx(
        fig["approved_usd"] - fig["spent_usd"] - fig["reserve_usd"])
    assert chain.approved_allowance(definition) == fig["approved_usd"]
    assert spend["recorded_usd"] == fig["spent_usd"]
    billing = reader.live_view(run)["billing"]
    assert billing["api_limit_usd"] == fig["approved_usd"]
    # What one call of the paused step needs, from the ledger's own admission rule.
    needed = {k: v for k, v in fig["needed_usd"].items()}
    assert list(needed) == ["kimi|kimi/kimi-k3"] and needed["kimi|kimi/kimi-k3"] > fig["left_usd"]


# Through the real server: an approve_paid amount of zero, negative, over the maximum or
# not a number is refused with nothing started; a valid one resumes the run with one
# approval, and RunBilling applies it by raising the run's allowance.
def test_approving_raises_the_one_allowance_and_the_resumed_run_admits_what_it_now_covers(
        ui, scenarios, monkeypatch):
    from harness.subscription import claude_code, policy

    monkeypatch.setenv("XDG_DATA_HOME", str(Path(ui["config"].runs_root).parent / "data"))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(Path(ui["config"].runs_root).parent / "glm"))
    monkeypatch.setattr(claude_code, "installed", lambda: {
        "version": "2.1.285", "home": Path("/nonexistent"), "binary": Path("/nonexistent/claude")})
    rw.connections("openai", "anthropic", "glm-coding", rw.API_ROUTE)
    state = ui["state"]
    run = rw.install(scenarios["chain-blocked"], Path(state.runs_root))
    spawned: list[list[str]] = []

    # Stand-in for the spawned resume process: a fixed pid that never exits.
    class Started:
        pid = 4343

        # Returns: None (still running).
        def poll(self):
            return None

    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(argv) or Started())
    rec = continuation.view(run)["recovery"]
    base = rec["figures"]["approved_usd"]
    max_add = rec["actions"]["approve"]["max_usd"]

    # More than one approval may add, or nothing: refused, nothing started.
    for bad in (0, -1, max_add + 0.5, "x", None):
        no = api(ui, f"/api/run/{run.name}/continuation",
                  {"action": "approve_paid", "amount_usd": bad, "key": f"bad-{bad}"})
        assert no["ok"] is False, bad
    assert spawned == [] and checkpoints.records(run) == []
    # Retry now would not spend: the paid route is not admitted, so it offers only the plan.
    assert rec["actions"]["retry"]["uses"] == [] or rw.API_CONNECTION not in rec["actions"]["retry"]["uses"]

    done = api(ui, f"/api/run/{run.name}/continuation",
                {"action": "approve_paid", "amount_usd": max_add, "key": "ok-1"})
    assert done["ok"] is True and done["resumed_from"] == run.name, done
    [approval] = checkpoints.records(run)
    assert (approval["how"], approval["amount_usd"]) == ("plan", max_add)
    assert approval["envelope_before"] == base and approval["envelope_after"] == pytest.approx(base + max_add)
    # The run that applies it: the allowance is the envelope as raised, never the one it began with.
    definition = json.loads((run / "workflow.json").read_text())
    b = policy.RunBilling.from_definition(definition, None)
    assert b.allowance_usd == base
    assert b.apply_approval({**approval, "kind": "plan_resume"}) == pytest.approx(base + max_add)
    assert b.allowance_usd == pytest.approx(base + max_add)
    # A spent-nothing approval (a plain retry) leaves it alone.
    b2 = policy.RunBilling.from_definition(definition, None)
    assert b2.apply_approval({"envelope_after": base}) == base


# There is no resume_with_api action: paid work goes with the chain (approve_paid), never
# around it.
def test_a_chain_run_cannot_be_continued_on_api_keys_by_the_removed_action(home, scenarios):
    run = paused(home, scenarios, "chain-blocked")
    rw.connections("glm-coding", rw.API_ROUTE)
    assert continuation.refusal_for(run, "resume_with_api") == "no action 'resume_with_api'"


# ------------------------------------------------------------------ keeping a refusal

# The sandboxed run cannot write the provider records, so remember_run_refusals (run by
# the supervisor) marks a refused API key as rejected from the run's record, unless the key
# was saved after the run began; a corrected key is judged afresh.
def test_a_key_refused_in_a_sandboxed_run_is_kept_by_its_supervisor_from_the_runs_record(
        home, scenarios, monkeypatch):
    from datetime import datetime

    from harness.agents import chain as chain_mod
    from harness.runtime import provider_keys

    run = paused(home, scenarios)
    began = datetime.fromisoformat(json.loads(
        (run / "audit.jsonl").read_text().splitlines()[0])["ts"]).timestamp()
    # A key saved after the run began is not blamed for what the run met.
    rw.connections("glm-coding", rw.API_ROUTE)
    chain_mod.remember_run_refusals(run)
    assert provider_keys.status(rw.API_ROUTE)["state"] != "rejected"
    # The key that was in place when the run began is the one the provider refused.
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: began - 100)
        provider_keys.save(rw.API_ROUTE, "sk-kimi-platform-key-before-the-run-0033")
    assert chain_mod.remember_run_refusals(run) == [rw.API_ROUTE], \
        "only an API key route: the plan's refusal is the broker's to keep"
    assert provider_keys.status(rw.API_ROUTE)["state"] == "rejected"
    rec = continuation.view(run)["recovery"]
    assert rec["routes"][1]["state"] == "key_rejected"
    # A corrected key is judged afresh.
    provider_keys.save(rw.API_ROUTE, "sk-kimi-platform-corrected-afterwards-0044")
    assert provider_keys.status(rw.API_ROUTE)["state"] != "rejected"
