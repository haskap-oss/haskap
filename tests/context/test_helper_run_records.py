# tests/context/test_helper_run_records.py
# Purpose: Checks that a helper of an agent that reads its run's records (run_records) gets
#   the same tool, scoped to the same run and lineage: it reads its run's state and is
#   refused another run's.
# Used by: pytest (scripts/run_tests.py collects it).
# The call runs through the production path (run_traced_role with the run's delegation tree,
#   the egress proxy, the ledger) against the Anthropic stand-in; the builder asks for a
#   helper with Haskap's delegate tool.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from harness import delegation as dlg
from harness.context import records_tool
from tests.delegation.test_delegation_routes import (
    ASSIGN,
    BUILDER_DONE,
    HELPER_DONE,
    _acted,
    _needs_confined_shell,
    _worktree,
    tools_of,
    who_asked,
)

ROOT = Path(__file__).resolve().parents[2]


# Returns: the tool results (as text) in an Anthropic request body's messages.
def _results(body: dict) -> list[str]:
    out = []
    for m in body.get("messages") or []:
        for b in m.get("content") or [] if isinstance(m.get("content"), list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                c = b.get("content")
                out.append(c if isinstance(c, str) else json.dumps(c))
    return out


# Checks that both the builder and its helper are offered run_records, and that the helper's
#   read of another run's state is refused while its read of its own run's state succeeds.
def test_a_helper_reads_its_runs_records_and_is_refused_another_runs(tmp_path, config, monkeypatch):
    _needs_confined_shell()
    from harness.agents import sdk_stages
    from harness.agents.schemas import BuilderOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.record import prices
    from harness.record.audit import AuditLog
    from harness.record.budget import Ledger
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import provider_standin

    runs = tmp_path / "runs"
    run_id = "run-loop"
    (runs / run_id / "state").mkdir(parents=True)
    (runs / run_id / "state" / "v000001.json").write_text(json.dumps({"goal": "OWN-RUN-GOAL"}))
    (runs / "run-other" / "state").mkdir(parents=True)
    (runs / "run-other" / "state" / "v000001.json").write_text(json.dumps({"goal": "OTHER-GOAL"}))
    handle = records_tool.register(runs / run_id, runs)

    helper_steps = [("run_records", {"command": "read", "ref": "rec:run-other/state/v000001.json"}),
                    ("run_records", {"command": "read", "ref": "rec:state/v000001.json"}),
                    ("finish", HELPER_DONE)]

    # Stand-in provider script: the builder delegates once and then finishes; the helper
    #   reads another run's state, then its own, then finishes.
    # Returns: the tool call to answer with.
    def script(provider, body, n):
        if who_asked(body) == "builder":
            name, args = ("finish", BUILDER_DONE) if _acted(body) else ("delegate", ASSIGN)
        else:
            name, args = helper_steps[min(len(_results(body)), 2)]
        return {"tool": name, "args": args}

    srv = provider_standin.start()
    srv.script = script
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", srv.upstream()["anthropic"])
    monkeypatch.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY", provider_standin.GOOD["anthropic"])
    repo, wt = _worktree(tmp_path)
    config = config.model_copy(update={"repo_path": repo, "runs_root": runs})
    spec = ModelSpec(model="anthropic/claude-sonnet-5", api_key_env="ANTHROPIC_API_KEY",
                     temperature=1.0, max_output_tokens=4000, num_retries=0)
    ledger = Ledger(run_usd_ceiling=3.0, envelope_usd=3.0,
                    stage_usd_ceilings={"build": 3.0}, prices=prices.snapshot_for([spec.model]))
    audit = AuditLog(runs, run_id)

    # Runs the builder role through run_traced_role inside the egress proxy with a
    #   delegation tree set.
    # Returns: run_traced_role's result.
    async def go():
        from tests.support.delegation_world import lead_of

        tok = dlg.TREE.set(dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=1, max_children=2, concurrency=1),
            run_dir=runs / run_id, audit=audit, agents=lead_of("builder-a", spec.model)))
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="build", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", builder_id="builder-a", round=1, role=Role.BUILDER,
                    spec=spec, message="Look around, then report.", response_schema=BuilderOut,
                    config=config, config_path=ROOT / "config/pipeline.yaml",
                    workspace=wt.path, hook_log=(runs / run_id / "hooks.jsonl").resolve(),
                    records=handle)
        finally:
            dlg.TREE.reset(tok)

    try:
        out, _ = asyncio.run(go())
    finally:
        srv.shutdown()
    assert out is not None and out.implemented
    bodies = [p["body"] for p in srv.posts]
    helper = [b for b in bodies if who_asked(b) == "helper"]
    builder = [b for b in bodies if who_asked(b) == "builder"]
    assert builder and helper
    # Both the agent and its helper are offered the tool.
    assert all("run_records" in {t["name"] for t in tools_of(b)} for b in builder + helper)
    # What the helper's two reads returned: another run's refused, its own read.
    results = _results(helper[-1])
    assert any("Refused" in r and "another run" in r for r in results), results
    assert not any("OTHER-GOAL" in r for r in results)
    assert any("OWN-RUN-GOAL" in r for r in results), results
