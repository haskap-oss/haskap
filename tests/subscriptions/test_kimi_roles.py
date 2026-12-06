# tests/subscriptions/test_kimi_roles.py
# Purpose: Checks a role on Kimi Code reached with its membership key through the
#   production path: counted in requests, a confirmed limit continuing on an approved
#   Kimi Platform model, and pauses otherwise.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_limit_kimi_key_run.py imports FINISH and _run.
# The research role runs as it does in a run: run_traced_role builds the agent, the SDK
# runs the conversation, litellm formats the request (through the OpenAI-compatible
# client), and the egress proxy forwards it by the grant's adapter. Only the upstream is
# a stand-in, in the shapes Kimi documents (tests/support/kimi_standin.py). On Kimi Code
# the call is counted in requests and tokens, never in dollars, and recorded as a plan
# call. A limit Kimi Code confirmed continues on the Kimi Platform model the role's
# chain holds behind it, inside the run's approved allowance. Without that allowance, a
# limit, an undocumented limit, a rejected key or an unclear refusal pauses the run and
# nothing is spent on Kimi Platform.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import CompareOut
from harness.config import ModelSpec
from harness.models import Role
from harness.record import prices
from harness.record.audit import AuditLog
from harness.record.budget import Ledger
from harness.runtime import credentials, provider_keys
from harness.runtime import proxy as proxy_mod
from harness.subscription import classify, plan_role, policy
from tests.support import chain_billing, kimi_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401
from tests.support.product import USER_AGENT

ROOT = Path(__file__).resolve().parents[2]
APPROACHES = [{"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "some", "risks": ""}
              for i in (1, 2, 3)]
FINISH = {"tool_call": ("finish", {"message": "three approaches", "approaches": APPROACHES})}


# Function-scoped fixture: starts the Kimi stand-in, points both Kimi upstreams and keys
# at it and saves both connections; yields the stand-in and shuts it down afterwards.
@pytest.fixture
def kimi(monkeypatch):
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_CODE_API_KEY", kimi_standin.CODE_KEY)
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    # Both connections saved the way a person saves them: a chain entry runs
    # only on a connection that is connected.
    provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
    provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
    yield srv
    srv.shutdown()


# Runs the research role on its chain: Kimi Code with its key, then, with backup, the
# Kimi Platform model chosen before Start, inside allowance.
# Returns: The role's result, the ledger, the billing state and the run folder.
# Errors: plan_role.PlanPaused through the role when the run pauses.
def _run(tmp_path, config, *, backup: bool = False, allowance: float = 3.0):
    run_id = "run-kimi"
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"compare": 3.0},
                    prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(tmp_path / "runs", run_id)
    billing = chain_billing.billing(
        ("rnd_compare", "kimi-code", "kimi-code/kimi-for-coding"),
        *([("rnd_compare", "kimi", "kimi/kimi-k3")] if backup else []),
        allowance=allowance, run_dir=tmp_path / "runs" / run_id, audit=audit, kimi_via="key")
    spec = ModelSpec(model="kimi-code/kimi-for-coding", api_key_env="KIMI_CODE_API_KEY",
                     temperature=1.0, max_output_tokens=8000, num_retries=0)

    # Runs the traced role under the billing context and the egress proxy.
    async def go():
        tok = policy.BILLING.set(billing)
        try:
            with proxy_mod.egress(runs_root=tmp_path / "runs", run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="compare", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    role=Role.RND_COMPARE, spec=spec, message="Produce three approaches.",
                    response_schema=CompareOut, config=config, config_path=ROOT / "config/pipeline.yaml")
        finally:
            policy.BILLING.reset(tok)

    return asyncio.run(go()), ledger, billing, tmp_path / "runs" / run_id


# Returns the run's audit events with the given name.
def _events(run_dir: Path, name: str) -> list[dict]:
    return [json.loads(ln) for ln in (run_dir / "audit.jsonl").read_text().splitlines()
            if json.loads(ln).get("event") == name]


# Returns the run's egress proxy records.
def _proxy_rows(run_dir: Path) -> list[dict]:
    return [json.loads(ln) for ln in (run_dir / "proxy.jsonl").read_text().splitlines()]


# Checks that a role on Kimi Code answers, costs no dollars, is one subscription request
# and sends the expected path, model, User-Agent and finish tool.
def test_a_role_on_kimi_code_answers_and_spends_no_dollars(kimi, tmp_path, config):
    kimi.replies = [FINISH]
    (out, _conv), ledger, _billing, run_dir = _run(tmp_path, config)
    assert [a.id for a in out.approaches] == ["A1", "A2", "A3"]
    assert ledger.usd == 0.0
    call = _events(run_dir, "plan_call")[0]
    assert call["provider"] == "kimi-code" and call["requests"] == 1 and call["outcome"] == "ok"
    rows = _proxy_rows(run_dir)
    assert [r["billing"] for r in rows] == ["subscription"]
    sent = [s for s in kimi.seen if s["method"] == "POST"]
    assert sent[0]["path"] == "/coding/v1/chat/completions"
    assert sent[0]["body"]["model"] == "kimi-for-coding"
    assert sent[0]["headers"]["User-Agent"] == USER_AGENT
    assert any(t.get("function", {}).get("name") == "finish" for t in sent[0]["body"]["tools"])


# Checks that a confirmed 5-hour limit moves the role to the approved Kimi Platform
# model, records the transition and charges only the platform request.
def test_a_confirmed_limit_continues_on_the_approved_api_model(kimi, tmp_path, config):
    kimi.code_mode = "5h"
    kimi.replies = [FINISH]
    (out, _conv), ledger, billing, run_dir = _run(tmp_path, config, backup=True)
    assert len(out.approaches) == 3
    assert billing.state == "api_fallback"
    t = _events(run_dir, "billing_transition")
    assert t and t[-1]["billed_to"] == "api_fallback" and t[-1]["reason"] == classify.EXHAUSTED
    rows = _proxy_rows(run_dir)
    assert [(r["provider"], r["billing"]) for r in rows] == [("kimi-code", "subscription"),
                                                             ("kimi", "api")]
    assert rows[0]["failure"]["kind"] == classify.EXHAUSTED
    assert rows[1]["model"] == "kimi/kimi-k3" and rows[1]["calculated_usd"] > 0
    assert ledger.usd == pytest.approx(rows[1]["calculated_usd"], rel=1e-6)
    platform = [s for s in kimi.seen if s["method"] == "POST" and s["path"] == "/v1/chat/completions"]
    assert platform[0]["headers"]["Authorization"] == "Bearer " + kimi_standin.PLATFORM_KEY


# Checks that with no allowance each kind of refusal pauses the role on kimi-code and
# sends nothing to Kimi Platform.
@pytest.mark.parametrize("mode,kind", [
    ("5h", classify.EXHAUSTED),
    ("undocumented", classify.RATE_UNKNOWN),
    ("bad_key", classify.AUTH),
    ("membership", classify.AMBIGUOUS),
])
def test_without_the_approved_allowance_anything_pauses_and_spends_nothing(
        kimi, tmp_path, config, mode, kind):
    kimi.code_mode = mode
    with pytest.raises(plan_role.PlanPaused) as stop:
        _run(tmp_path, config, backup=True, allowance=0.0)
    assert stop.value.failure.kind == kind and stop.value.provider == "kimi-code"
    platform = [s for s in kimi.seen if s["path"] == "/v1/chat/completions"]
    assert platform == [], "a paused role reached the per-token route"


# Checks that without an approved API model a monthly limit pauses: nothing switches to
# a model that was not chosen and validated before Start.
def test_without_an_approved_api_model_a_covered_limit_still_pauses(kimi, tmp_path, config):
    kimi.code_mode = "monthly"
    with pytest.raises(plan_role.PlanPaused):
        _run(tmp_path, config)
    assert [s for s in kimi.seen if s["path"] == "/v1/chat/completions"] == []
