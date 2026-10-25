# tests/loops/test_custom_agent_loop.py
# Purpose: Checks a custom Computational Experimenter as the investigator of Computational
#   scientific research: the same loop machine runs, Haskap still runs every measurement, and
#   the investigator's call runs on the agent's own chain with its own instructions.
# Used by: pytest (scripts/run_tests.py collects it).
# The backend of the journey where a person creates an agent and uses it in a workflow: the
# definition is resolved with the agent in the investigator's slot (harness.workflow.v4), the
# loop phases are read from that definition as a run reads them (harness.loop.engine.phases_of)
# and run on the quicksort study with scripted agents (tests/support/loop_world.py), and one
# design call is made through the real agents (harness.loop.calls.SdkAgents) on the
# Anthropic API stand-in behind the egress proxy (tests/support/chain_world.py). No provider is
# contacted.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.catalog import custom
from harness.config import load_config
from harness.loop import engine as le
from harness.workflow import agents as wf_agents
from harness.workflow import blueprints, v4
from harness.workflow import definition as wf
from tests.loops.test_loop_workflows_run import FIX, _copy, _prereg
from tests.support import loop_world as lw

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
SONNET, GPT = "anthropic/claude-sonnet-5", "openai/gpt-5.6-terra"
EXPERIMENTER = {
    "name": "Computational Experimenter",
    "description": "Runs and records computational experiments.",
    "purpose": "Designs permitted computations and analyses the recorded results.",
    "instructions": "State every seed and keep failed runs in the record.",
    "capabilities": ["read_files", "edit_files", "run_commands", "project_context"],
}
STUDY = "computational-research"


# Provides the trial-mode pipeline config (module-scoped).
@pytest.fixture(scope="module")
def trial():
    return load_config(CONFIG, mode="trial")


# Returns: the saved definition of Computational scientific research whose investigator
#   (builder-a) is profile, on Claude, and whose Evaluator is on GPT.
def _definition(cfg, profile: str) -> dict:
    params = v4.build_parameters(cfg, [STUDY])
    for slot, a in params["agents"].items():
        m = GPT if slot == "evaluator" else SONNET
        a["chain"] = [{"route": m.split("/")[0], "model": m}]
    params["agents"]["builder-a"]["profile"] = profile
    params["allowance_approved"] = True
    params = wf_agents.derive(v4.with_custom_snapshot(params))
    return json.loads(wf.encode(v4.resolve_parameters(params, cfg, CONFIG)))


# The definition with the custom investigator records the very loop machine of the built-in
# one; run from that definition's phases on the quicksort study, the loop completes, every
# measurement is one Haskap ran (recorded with its command, commit and raw output), and the
# investigator was only ever asked to design and to analyse.
def test_a_custom_investigator_runs_the_same_machine_and_haskap_runs_every_measurement(
        trial, tmp_path):
    exp = custom.create(EXPERIMENTER)
    saved = _definition(trial, exp.id)
    plain = _definition(trial, "builder")
    [mine] = le.phases_of(None, saved)
    [theirs] = le.phases_of(None, plain)
    assert mine.spec.sha256() == theirs.spec.sha256() == blueprints.blueprints()[
        STUDY].loop.sha256()
    by = {s["id"]: s for s in saved["slots"]}
    assert by["builder-a"]["profile"] == f"{exp.id}@1"

    qs = FIX / "quicksort-pivot"
    repo = lw.make_repo(tmp_path, {"README.md": "Quicksort pivot study\n"})
    agents = lw.Standin(repo, builds={
        "design": [_copy({"experiment.py": qs / "experiment.py",
                          "analysis.py": qs / "analysis.py"})],
        "analyse": [lw.write({"ANALYSIS.md": "analysis.py over the recorded results\n"})]},
        calls={"design": [lw.described(_prereg("nearly-sorted"), "experiment.py")],
               "critique": [json.loads((qs / "critique-accept.json").read_text())],
               "interpret": [{"hypotheses": [{"id": "H1", "verdict": "supported"}],
                              "limitations": ["one input size"], "claims": []}]})
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-x")
    agents.run_dir = runs / "run-x"
    out = asyncio.run(le.run(ticket=lw.ticket(criteria=()), config=lw.Config(repo),
                             config_path=tmp_path / "c.yaml", stages=None, audit=log,
                             run_id="run-x", agents=agents, phases=[mine]))
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"
    assert out.status == "report_ready"
    measured = lw.lines(log, "measurement")
    assert measured and all(m["command_id"] and m["commit"] and m["raw_ref"] for m in measured)
    assert {m["purpose"] for m in measured} >= {"candidate", "replication"}
    asked = {(kind, state) for kind, state in agents.made}
    assert asked <= {("call", "design"), ("build", "design"), ("call", "critique"),
                     ("build", "analyse"), ("call", "interpret")}, asked


# The investigator's design call, made through the real agents of a loop run, runs on the custom
# agent's own chain (its model and connection answer) and is told the agent's instructions in
# their frame; its conversation is kept under the key those instructions make, so a resume finds
# this call and never the built-in builder's.
def test_the_investigator_call_uses_the_custom_agents_chain_and_instructions(
        trial, tmp_path, monkeypatch, config):
    from harness.agents import roles
    from harness.loop import calls
    from harness.loop.schemas import SCHEMAS
    from harness.models import Role
    from harness.runtime import provider_keys
    from harness.runtime import proxy as proxy_mod
    from harness.subscription import policy
    from tests.support import chain_world as cw
    from tests.support import provider_standin

    exp = custom.create(EXPERIMENTER)
    saved = _definition(trial, exp.id)
    custom.install(saved)
    compiled = wf.compile_config(saved, trial, CONFIG)
    cfg = config.model_copy(update={"variant_instructions": compiled.variant_instructions})
    apis = cw.Apis(monkeypatch)
    try:
        provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
        provider_keys.save("openai", provider_standin.GOOD["openai"])
        apis.default["anthropic"] = {"tool": "finish", "args": {
            "message": "designed", **_prereg("nearly-sorted")}}
        w = cw.ChainWorld(tmp_path, cfg, saved, monkeypatch, run_id="run-study")

        # Stand-in team whose every role uses the investigator's model.
        class Team:
            # Returns a stand-in role spec with the Claude model.
            def get(self, role):
                return type("S", (), {"model": w.spec(SONNET)})()

        agents = calls.SdkAgents(ticket=lw.ticket(), config=w.config, config_path=cw.CONFIG,
                                 run_id=w.run_id, resumed_from="", audit=w.audit, ledger=w.ledger,
                                 tracer=w.tracer, stages=None, team=Team(), roles={})

        # Makes the design call under the run's billing through the egress proxy.
        # Returns: the call result.
        async def go():
            tok = policy.BILLING.set(w.billing)
            try:
                with proxy_mod.egress(runs_root=w.root, run_id=w.run_id, ledger=w.ledger):
                    return await agents.call(calls.CallRequest(
                        agent="investigator", role="builder", schema="PreregistrationOut",
                        message="Design the study.", identity="design-1", state="design",
                        iteration=0, slot="builder-a"))
            finally:
                policy.BILLING.reset(tok)

        res = asyncio.run(go())
        posts = apis.posts("anthropic")
    finally:
        apis.close()
    assert res.output is not None, res.error
    assert (res.model, res.route) == (SONNET, "anthropic")
    system = json.dumps(posts[-1]["body"].get("system"))
    assert "State every seed and keep failed runs in the record." in system
    assert v4.CUSTOM_FRAME.format(name="Computational Experimenter").split(" (")[0] in system
    told = roles.role_instructions(Role.BUILDER, w.config)
    key = roles.conversation_key(Role.BUILDER, SONNET, SCHEMAS["PreregistrationOut"],
                                 "design-1", instructions=told)
    plain_key = roles.conversation_key(Role.BUILDER, SONNET, SCHEMAS["PreregistrationOut"],
                                       "design-1", instructions=roles.system_prompt(Role.BUILDER))
    store = w.run_dir / "conversations"
    assert (store / key.hex).exists(), sorted(p.name for p in store.iterdir())
    assert key != plain_key and not (store / plain_key.hex).exists()
