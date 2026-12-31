# tests/host/test_extracted.py
# Purpose: Offline checks of extracted agents as host workflow steps (harness.host.extracted,
#   the `extracted` node of harness.host.workflow): the node's shape and the settings Haskap
#   keeps; Haskap's checks (list_agents, check_plan, workflow_problems, a plan made into a
#   workflow) accepting mini-swe-agent's extracted agent and refusing what the host cannot
#   run; Agent Spec export and import; the Runner's launch (the entry's own plan, its own
#   Python, the reference executor's files staged unchanged, the model client the spec
#   names); the in-jail client's cache marks against mini-swe-agent's own; and the host
#   driving an extracted node through run_in with the stand-in world (tests/host/host_world):
#   its runner, its budget admission and pause, its connection (re-hosted on the Claude
#   plan), its typed outputs, credit and host_extracted record.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import install, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.haskap_agents import catalog_view, planner
from harness.host import agentspec as host_spec
from harness.host import extracted as hx
from harness.host import extracted_injail as inj
from harness.host import workflow as hw
from harness.paths import harness_root
from harness.record import events
from tests.host import host_world
from tests.host.host_world import World, act

AGENT = "mini-swe-agent.solve"
NODE = {"id": "fix", "type": "extracted", "entry": "mini-swe-agent", "agent": AGENT,
        "task": "Fix greet.", "settings": {"step_limit": 5}}


def _wf(nodes: list[dict], edges: list[dict]) -> dict:
    return {"format": hw.FORMAT, "name": "t", "start": nodes[0]["id"], "nodes": nodes,
            "edges": edges}


ONE = _wf([NODE, {"id": "bad", "type": "end", "outcome": "external_blocker"}],
          [{"from": "fix", "to": "end", "when": ["completed"]}, {"from": "fix", "to": "bad"}])


# ------------------------------------------------------------------ the format, the checks

def test_an_extracted_node_parses_and_haskaps_settings_are_refused():
    wf = hw.parse(ONE)
    assert wf.node("fix").type == "extracted" and wf.node("fix").settings == {"step_limit": 5}
    for bad in ({"cwd": "/"}, {"env": {"A": "1"}}):
        with pytest.raises(hw.HostWorkflowError):
            hw.parse(_wf([{**NODE, "settings": bad}], [{"from": "fix", "to": "end"}]))


def test_haskap_lists_and_accepts_the_extracted_agent_and_refuses_what_cannot_run():
    rows = {r["id"]: r for r in catalog_view.extracted_agents()}
    assert rows[AGENT]["entry"] == "mini-swe-agent" and rows[AGENT]["runs_on_host"] == "yes"
    assert rows["codex.change"]["runs_on_host"] == "yes"
    assert catalog_view.workflow_problems(hw.parse(ONE)) == []

    def problems(**changes) -> str:
        data = _wf([{**NODE, **changes}], [{"from": "fix", "to": "end"}])
        return "; ".join(catalog_view.workflow_problems(hw.parse(data)))

    assert problems(entry="codex", agent="codex.change", settings={}) == ""
    assert "is Haskap's" in problems(entry="codex", agent="codex.change",
                                     settings={"model": "openai/gpt-x"})
    assert "has no extracted agent 'mini-swe-agent.nope'" in problems(agent=AGENT[:-5] + "nope")
    assert "no catalog entry" in problems(entry="nope")
    assert "has no setting 'colour'" in problems(settings={"colour": "red"})
    assert "must be integer" in problems(settings={"step_limit": "5"})
    assert "must be integer" in problems(settings={"step_limit": True})


def test_a_plan_step_naming_an_extracted_agent_becomes_an_extracted_node():
    steps, problems = catalog_view.check_plan(
        [{"entry": "mini-swe-agent", "agent": AGENT, "does": "Fix greet."}], "claude_sub")
    assert problems == [] and steps[0]["agent"] == AGENT and steps[0]["entry_point"] == "solve"
    assert steps[0]["credit"]["extracted"]["prompts"] == "extracted, unmodified"
    codex, bad = catalog_view.check_plan([{"entry": "codex", "agent": "codex.change",
                                           "does": "x"}])
    assert bad == [] and codex[0]["agent"] == "codex.change"
    wf = planner.plan_to_workflow({"title": "Fix", "goal": "Fix greet.",
                                    "kill_criteria": ["tests fail"]}, steps)
    node = wf["nodes"][0]
    assert node["type"] == "extracted" and node["agent"] == AGENT and "entry_point" not in node


def test_an_extracted_node_exports_to_agent_spec_and_imports_back():
    wf = hw.parse(ONE)
    data, notes = host_spec.import_text(host_spec.export(wf))
    assert hw.parse(data).dump() == wf.dump() and notes == []


# ------------------------------------------------------------------ the runner

def _ctx(tmp_path: Path, model: str = "openai/gpt-x") -> RunContext:
    e = registry.get("mini-swe-agent")
    inst = tmp_path / "inst"
    # (Its environment's Python where this computer's venv has it: Scripts\python.exe on Windows.)
    python = install.venv_python(inst / "venv")
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    folder = tmp_path / "node"
    for d in ("workspace", "outputs", "scratch", "inputs"):
        (folder / d).mkdir(parents=True)
    (folder / "inputs" / "task.md").write_text("Fix greet.", encoding="utf-8")
    point = next(p for p in e.manifest.entry_points if p.id == "solve")
    return RunContext(entry=e, entry_point=point, install_dir=inst,
                      workspace=folder / "workspace", outputs_dir=folder / "outputs",
                      scratch=folder / "scratch", inputs={"task": folder / "inputs" / "task.md"},
                      connection="api_key", model=model, proxy_port=18080,
                      proxy_token="hx-" + "a" * 32, risk_socket="/run/haskap-risk.sock")


def test_the_runner_launches_the_entrys_own_plan_with_the_staged_reference_executor(tmp_path):
    ctx = _ctx(tmp_path)
    agent = hx.find("mini-swe-agent", AGENT)
    own = entry_run.load_runner(ctx.entry).prepare(ctx)
    plan = hx.Runner(agent, {"step_limit": 5}).prepare(ctx)
    staged = tmp_path / "node" / hx.STAGED
    assert plan.argv == (str(install.venv_python(ctx.install_dir / "venv")), "-I",
                         str(staged / hx.MAIN_NAME), str(staged))
    # The entry's own environment (its grant token, its settings), working directory and
    # binds, plus the staged folder and the in-jail helpers, read-only. On Windows the proxy's
    # address is in its environment too (hx.BASE_ENV), as Windows' jail puts the way out's real
    # port there and never in a file, and the staged request names that variable.
    base = "http://127.0.0.1:18080"
    windows = sys.platform == "win32"
    assert plan.env == {**own.env, **({hx.BASE_ENV: base} if windows else {})}
    assert plan.chdir == own.chdir and plan.rw == own.rw
    assert set(own.ro) <= set(plan.ro) and staged in plan.ro
    root = harness_root()
    for rel in hx.RUNTIME_FILES:
        assert (staged / rel).read_bytes() == (root / rel).read_bytes()
    assert (staged / hx.MAIN_NAME).read_bytes() == hx.MAIN.read_bytes()
    assert hashlib.sha256((staged / "spec.json").read_bytes()).hexdigest() == agent.sha256
    req = json.loads((staged / "request.json").read_text(encoding="utf-8"))
    assert req["inputs"] == {"task": "Fix greet."}
    assert req["settings"] == {"step_limit": 5, "cwd": str(ctx.workspace)}
    assert req["client"] == {"kind": "litellm", "model": "openai/gpt-x",
                             "api_base": "{env:" + hx.BASE_ENV + "}" if windows else base,
                             "cache_control": ["anthropic", "claude", "opus", "sonnet"]}
    assert req["trajectory"] == str(ctx.outputs_dir / "trajectory.traj.json")
    assert req["credit"]["commit"] == agent.meta["provenance"]["commit"]
    with pytest.raises(ValueError, match="Haskap's"):
        hx.Runner(agent, {"cwd": "/"}).prepare(ctx)


def test_the_in_jail_client_marks_the_cache_as_mini_swe_agents_client_does(monkeypatch):
    # (No bytecode is written into the upstream copy, whose tree hash would then differ.)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    # (From its source where Haskap keeps it, which need not be this checkout's catalog_upstream.)
    path = (registry.get("mini-swe-agent").source_dir / "src" / "minisweagent" / "models"
            / "utils" / "cache_control.py")
    spec = importlib.util.spec_from_file_location("mswea_cache_control", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    convs = [
        [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
        [{"role": "user", "content": "u"}, {"role": "assistant", "content": None,
                                             "tool_calls": [{"id": "1"}]}],
        [{"role": "user", "content": [{"type": "text", "text": "u",
                                       "cache_control": {"type": "ephemeral"}}]},
         {"role": "tool", "tool_call_id": "1", "content": "out"}],
    ]
    for msgs in convs:
        assert inj.default_end(copy.deepcopy(msgs)) == mod.set_cache_control(
            copy.deepcopy(msgs), mode="default_end")


def test_an_agent_the_host_cannot_run_is_not_offered_to_it():
    codex = hx.find("codex", "codex.change")
    assert hx.problem(codex) == ""
    other = hx.Agent(entry=codex.entry, id="x", path=codex.path,
                     doc={**codex.doc, "metadata": {"haskap": {**codex.meta,
                                                               "protocol": "acp"}}},
                     sha256=codex.sha256, report=codex.report)
    assert "speaks acp, whose loop the host does not run" in hx.problem(other)
    broken = hx.Agent(entry=codex.entry, id="x", path=codex.path, doc=codex.doc,
                      sha256=codex.sha256, report={"ok": False})
    assert "not shown complete" in hx.problem(broken)


# ------------------------------------------------------------------ on the host

def _catalog(monkeypatch, connections: dict | None = None) -> None:
    point = host_world._point("solve", ("change", "files", True, ""),
                              ("trajectory", "data", False, "trajectory.traj.json"))
    m = SimpleNamespace(id="mini-swe-agent", name="mini-swe-agent", kind="own-client",
                        summary="a coding agent", entry_points=[point],
                        models=SimpleNamespace(connections=connections or {
                            "api_key": "proxy", "claude_sub": "rehost"}))
    entry = SimpleNamespace(id="mini-swe-agent", manifest=m, adapter_dir=harness_root() / "adapters" / "mini_swe_agent_adapter")
    monkeypatch.setitem(host_world.CATALOG, "mini-swe-agent", entry)


def _traj(exit_status: str = "Submitted", submission="greet fixed\n") -> str:
    return json.dumps({"info": {"exit_status": exit_status, "submission": submission},
                       "messages": []})


def _spy(w: World, monkeypatch) -> list[dict]:
    seen: list[dict] = []

    def run_entry(entry_id, entry_point_id, **kw):
        seen.append({"entry": entry_id, "entry_point": entry_point_id, **kw})
        return w._run_entry(entry_id, entry_point_id, **kw)

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    return seen


def test_the_host_runs_an_extracted_node_through_run_in_with_its_runner(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    _catalog(monkeypatch)
    seen = _spy(w, monkeypatch)
    w.script = {"mini-swe-agent": lambda _n: act(
        outputs={"trajectory": ("data", "trajectory.traj.json", _traj())},
        workspace={"app.py": "print('hello, world')\n"})}
    host = w.host(ONE)
    status = host.start()
    assert status["outcome"] == "completed"
    assert [s["entry_point"] for s in seen] == ["solve"]
    runner = seen[0]["runner"]
    assert isinstance(runner, hx.Runner) and runner.agent.id == AGENT
    assert runner.settings == {"step_limit": 5} and seen[0]["connection"] == "api_key"
    # Admitted on the run's ledger as a call, like any entry.
    assert seen[0]["call_id"].startswith("entry-mini-swe-agent-")
    r = host.results()["fix"]
    assert r["agent"] == AGENT and r["shared"] is True and r["rehosted"] is False
    assert r["agent_outputs"] == {"exit_status": "Submitted", "submission": "greet fixed\n"}
    assert r["credit"]["prompts"] == "extracted, unmodified"
    assert r["credit"]["repo"] == "https://github.com/SWE-agent/mini-swe-agent"
    evs = w.events()
    kinds = [type(e).__name__ for e in evs]
    assert kinds.index("HostExtracted") < kinds.index("AdapterStarted")
    prov = next(e for e in evs if isinstance(e, events.HostExtracted))
    assert prov.node == "fix" and prov.agent == AGENT and prov.licence == "MIT"
    assert prov.spec_sha256 == hx.find("mini-swe-agent", AGENT).sha256
    assert set(prov.staged) == {*hx.RUNTIME_FILES, "harness/__init__.py", hx.MAIN_NAME,
                                "spec.json"}
    assert next(e for e in evs if isinstance(e, events.HostStep)).node_type == "extracted"


def test_on_the_claude_plan_the_extracted_agent_is_re_hosted_as_its_entry_is(tmp_path,
                                                                              monkeypatch):
    w = World(tmp_path, monkeypatch)
    _catalog(monkeypatch)
    seen = _spy(w, monkeypatch)
    w.script = {"mini-swe-agent": lambda _n: act(
        outputs={"trajectory": ("data", "trajectory.traj.json", _traj())})}
    data = copy.deepcopy(ONE)
    data["nodes"][0]["model"] = "claude-code/claude-haiku-5-5"
    host = w.host(data)
    assert host.start()["outcome"] == "completed"
    assert seen[0]["connection"] == "claude_sub" and seen[0]["provider"] == "claude-code"
    assert host.results()["fix"]["rehosted"] is True


def test_a_budget_refusal_pauses_before_the_extracted_agent_starts(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, ceiling=0.000001)
    _catalog(monkeypatch)
    status = w.host(ONE).start()
    assert status["status"] == "paused" and status["reason"] == "budget"
    assert status["node"] == "fix" and w.calls == []


# Its own jail writes its trajectory: a link there, or in the place of its folder, says nothing of the file it names.
def test_a_trajectory_behind_a_link_is_not_read(tmp_path):
    agent, theirs, run = hx.find("mini-swe-agent", AGENT), tmp_path / "theirs", tmp_path / "run"
    theirs.mkdir()
    run.mkdir()
    name = hx.trajectory_path(agent, run, theirs)
    name.write_text(_traj(submission="private"))
    (run / "outputs").symlink_to(theirs)
    made = [{"name": "trajectory", "kind": "data", "path": f"outputs/{name.name}"}]
    assert hx.typed_outputs(agent, made, run) == ({}, [])
    (run / "outputs").unlink()
    (run / "outputs").mkdir()
    (run / "outputs" / name.name).symlink_to(name)
    assert hx.typed_outputs(agent, made, run) == ({}, [])
    (run / "outputs" / name.name).unlink()
    name.rename(run / "outputs" / name.name)
    assert hx.typed_outputs(agent, made, run)[0]["submission"] == "private"


def test_a_failed_or_mistyped_run_and_an_agent_it_cannot_run_end_failed(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    _catalog(monkeypatch)
    w.script = {"mini-swe-agent": lambda _n: act(
        outputs={"trajectory": ("data", "trajectory.traj.json",
                                _traj(submission=["not", "text"]))})}
    host = w.host(ONE)
    assert host.start()["outcome"] == "external_blocker"
    assert "not of their declared types" in host.results()["fix"]["detail"]
    data = _wf([{**NODE, "agent": "mini-swe-agent.nope"},
                {"id": "bad", "type": "end", "outcome": "external_blocker"}],
               [{"from": "fix", "to": "end", "when": ["completed"]},
                {"from": "fix", "to": "bad"}])
    w2 = World(tmp_path / "two", monkeypatch)
    _catalog(monkeypatch)
    host = w2.host(data)
    assert host.start()["outcome"] == "external_blocker" and w2.calls == []
    assert "has no extracted agent" in host.results()["fix"]["detail"]
