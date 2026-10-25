# tests/support/glm_fixture.py
# Purpose: The unsupported GLM API for the tests: Z.ai's general API as a loopback stand-in behind the egress proxy, to show that nothing reaches it.
# Used by: tests/conftest.py (registers glm_api), tests/support/delegation_world.py,
#   tests/providers/test_glm_api_removed.py.
# The stand-in is tests/support/zai_standin.py, placed where a run would reach it through the
# egress proxy: the proxy's upstream for the `glm` route is the stand-in and the GLM API key in the
# process's credential store (ZAI_API_KEY) is the one the stand-in accepts. The GLM API is not
# supported (Adapter.unsupported): the proxy refuses a request on it unsent, so a test asserts that
# the stand-in saw nothing.
# The `glm_api` fixture ends by asserting that the stand-in saw no break of Z.ai's documented
# contract (`srv.violations`): a test that provokes one on purpose empties the list itself, after
# asserting what it contains.

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support import zai_standin

_ROOT = Path(__file__).resolve().parents[2]


# Points the proxy's `glm` route at `srv` and puts the key it accepts in the process's credential
# store, for the test's lifetime.
# Returns: srv.
def attach(monkeypatch, srv: zai_standin.ZaiStandin) -> zai_standin.ZaiStandin:
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "glm", srv.base)
    monkeypatch.setitem(credentials._SECRETS, "ZAI_API_KEY", srv.key)
    return srv


# Fixture (function scope): a started Z.ai stand-in attached to the proxy.
# Returns: yields the stand-in; at teardown releases held requests and stops it.
# Errors: AssertionError at teardown when the stand-in recorded contract violations.
@pytest.fixture
def glm_api(monkeypatch):
    srv = attach(monkeypatch, zai_standin.start())
    yield srv
    srv.release.set()
    srv.shutdown()
    srv.server_close()
    assert srv.violations == [], srv.violations


# ------------------------------------------------------------------ a role call

APPROACHES = [{"id": "A1", "overview": "o", "tradeoffs": "t", "risks": ""}]
FINISH = {"message": "m", "approaches": APPROACHES}


# One read-only role call (RND_COMPARE) on the GLM API, run in the constructor through the
# production path: run_traced_role builds the agent, the SDK runs the conversation (litellm
# formats the request and retries), the egress proxy decides by the grant's adapter and the
# run's ledger admits and settles the call. The GLM API is unsupported, so the proxy refuses the
# request unsent and `error` holds the route's refusal.
# State: `out` is the structured answer, `error` what the call raised (or None), `draft` the
#   streamed reply when `stream` is set.
class RoleRun:
    # Runs the call. Inputs: model picks the key (ZAI_CODING_API_KEY for glm-coding/, else
    # ZAI_API_KEY); ceiling bounds the ledger; spec overrides ModelSpec fields; billing sets the
    # billing context; stream streams the reply into a Task Planner turn file.
    # Side effects: writes the run's records under tmp_path/runs; exceptions are kept in `error`.
    def __init__(self, tmp_path, config, *, model: str = "glm/glm-5.3", ceiling: float = 3.0,
                 run_id: str = "run-glm", spec: dict | None = None, billing=None,
                 stream: bool = False):
        import asyncio

        from harness.agents import sdk_stages
        from harness.agents.schemas import CompareOut
        from harness.config import ModelSpec
        from harness.models import Role
        from harness.record import prices
        from harness.record.audit import AuditLog
        from harness.record.budget import Ledger
        from harness.runtime import proxy as proxy_mod
        from harness.subscription import policy

        self.root = tmp_path / "runs"
        self.run_dir = self.root / run_id
        self.model = model
        self.ledger = Ledger(run_usd_ceiling=ceiling,
                             envelope_usd=ceiling, stage_usd_ceilings={"compare": ceiling},
                             prices=prices.snapshot_for([model]))
        self.audit = AuditLog(self.root, run_id)
        config = config.model_copy(update={"repo_path": tmp_path, "runs_root": self.root})
        env = "ZAI_CODING_API_KEY" if model.startswith("glm-coding/") else "ZAI_API_KEY"
        kw = {"temperature": 1.0, "max_output_tokens": 4000, "num_retries": 0,
              "retry_min_wait": 1, "retry_max_wait": 1, **(spec or {})}
        self.spec = ModelSpec(model=model, api_key_env=env, **kw)
        self.out = self.error = None
        self.draft = None
        extra: dict = {}
        if stream:
            # The reply streamed as the model writes it (the Task Planner's
            # draft): the SDK's token callback writes into this turn's file.
            from harness.agents.reply_stream import ReplyStream
            from harness.decide import turn_stream

            self.tickets = tmp_path / "tickets"
            extra["reply_stream"] = ReplyStream(
                turn_stream.Writer(self.tickets, "s-1", "turn-1"))

        # Runs the traced role inside the egress proxy, with the billing context set when given.
        async def go():
            tok = policy.BILLING.set(billing) if billing is not None else None
            try:
                with proxy_mod.egress(runs_root=self.root, run_id=run_id, ledger=self.ledger):
                    return await sdk_stages.run_traced_role(
                        stage="compare", tracer=None, ledger=self.ledger, run_id=run_id,
                        audit=self.audit, role=Role.RND_COMPARE, spec=self.spec,
                        message="Compare.", response_schema=CompareOut, config=config,
                        config_path=_ROOT / "config/pipeline.yaml", workspace=tmp_path,
                        hook_log=(self.run_dir / "hooks.jsonl").resolve(), **extra)
            finally:
                if tok is not None:
                    policy.BILLING.reset(tok)

        try:
            self.out = asyncio.run(go())[0]
        except Exception as exc:  # noqa: BLE001 - what the call raised is what a test asserts
            self.error = exc
        if stream:
            from harness.decide import turn_stream

            extra["reply_stream"].close()
            self.draft = turn_stream.read(self.tickets, "s-1", "turn-1")

    # The run's proxy.jsonl rows, or [] when there is none.
    def rows(self) -> list[dict]:
        import json

        path = self.run_dir / "proxy.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    # Every file under the runs root.
    def files(self) -> list:
        return [f for f in self.root.rglob("*") if f.is_file()]
