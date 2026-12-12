# tests/entries/test_spec_kit_adapter.py
# Purpose: Runs the real, pinned spec-kit (its specify command, built from the pinned source
#   into its hash-locked environment) through its adapter and Haskap's entry runner in its
#   own bubblewrap jail, no network, every program it starts checked at the kernel: it sets
#   up the working copy for spec-driven development for Claude Code, Codex or OpenCode
#   (.specify/ with spec-kit's templates, scripts and constitution, and its nine /speckit
#   commands as the agent's skills or commands), keeps the person's own files, and starts
#   no program of its own. Also checks its manifest, lockfile and pinned upstream copy, and
#   the runner's reading of the task and its launch.
#   Its workflow entry point (`specify workflow run`, its own workflow engine): the task's
#   lines read into its command line, the gates read from its terminal and answered from the
#   person's choice, and jailed runs of a small workflow whose prompt step runs Haskap's hosted
#   Claude Code (against a scripted stand-in model) and whose gate is asked of the person
#   through Haskap's ask service, approved in one run and left unanswered in another.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where spec-kit
#   is not installed (`harness entries install spec-kit`), bubblewrap cannot start a
#   sandbox, or the kernel-level exec check cannot run.

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import execve_guard, risk_checker
from tests.entries.test_run_entry import _bwrap_works

ENTRY = "spec-kit"
COMMANDS = ("analyze", "checklist", "clarify", "constitution", "converge", "implement", "plan",
            "specify", "tasks")


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _runner():
    return entry_run.load_runner(_entry())


# Returns: The adapter's runner module (its functions as well as RUNNER).
def _runner_module():
    spec = importlib.util.spec_from_file_location("haskap_test_sk_runner",
                                                  _entry().adapter_dir / "runner.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ready() -> bool:
    e = _entry()
    return (e is not None and install.installed(e) is not None and _bwrap_works()
            and support._exec_check_here())


needs_spec_kit = pytest.mark.skipif(
    not _ready(), reason="spec-kit is not installed here, no sandbox, or no exec check")


# Returns: The context of a run of spec-kit's init entry point with ``task`` text (none when
#   None), its folders under ``tmp_path``.
def _ctx(tmp_path: Path, task: str | None, installed: Path | None = None,
         point: str = "init", connection: str = "api_key", model: str = "") -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    inputs = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    return RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points
                                                if p.id == point),
                      install_dir=installed or install.installed(e) or tmp_path / "install",
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs=inputs, connection=connection,
                      model=model, proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "t" * 32)


class Checker:
    # The run's safety check: records every command it is asked about and allows it; its
    # run folder holds the exec record.
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.asked: list[str] = []

    async def check(self, action, **kw):
        self.asked.append(action.command)
        return risk_checker.Decision(True, "fine")


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_init_calls_no_model_its_workflow_hosts_agents_and_checks_every_program():
    e = _entry()
    assert e is not None, "spec-kit is not listed in adapters/index.yaml"
    m = e.manifest
    assert e.source_refusal() == ""
    assert m.kind == "own-client" and m.pack is None
    assert m.upstream.licence == "MIT" and m.upstream.tag == "v1.4.0"
    init, workflow = m.entry_points
    assert (init.id, init.model, workflow.id) == ("init", False, "workflow")
    # Its workflow's agents: Haskap's hosted agent for each integration whose CLI its steps
    # start (runner.HOSTS), on every connection.
    assert set(m.agents) == set(_runner_module().HOSTS.values())
    assert m.agents[0] == "claude-code" and m.sandbox.signin == "claude-code"
    assert "unsupported" not in m.models.connections.values()
    assert [(o.name, o.kind) for o in workflow.outputs] == [("change", "files"), ("run", "data")]
    assert m.controls["risky_commands"] == "execve-audit"
    assert m.controls["search"] == "blocked"
    # GitHub alone: its catalogs and their downloads, for what the task adds from them.
    assert all(h.endswith(("github.com", "githubusercontent.com")) for h in m.network.hosts)
    assert m.sandbox.workspace == "rw" and m.risk.tier == "R1"
    assert m.install.method == "pip-venv" and m.install.source_use == "package"
    assert [(o.name, o.kind) for o in init.outputs] == [("change", "files")]


def test_its_lockfile_is_hash_pinned_and_holds_its_declared_dependencies_and_build_backend():
    e = _entry()
    text = (e.adapter_dir / e.manifest.install.lockfile).read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([a-z0-9._-]+)==(\S+) \\$", text, re.MULTILINE))
    blocks = re.split(r"^(?=[a-z0-9._-]+==)", text, flags=re.MULTILINE)[1:]
    assert blocks and all("--hash=sha256:" in b for b in blocks)
    declared = {"typer", "click", "rich", "readchar", "pyyaml", "packaging", "pathspec",
                "json5", "mcp", "pydantic", "lark", "hatchling"}
    assert declared <= set(pins)
    # Its pyproject's declared dependencies are the ones the lockfile was compiled from.
    pyproject = (e.source_dir / "pyproject.toml").read_text(encoding="utf-8")
    for name in declared - {"hatchling"}:
        assert f'"{name}' in pyproject, name
    assert 'build-backend = "hatchling.build"' in pyproject


def test_it_works_on_every_connection():
    m = _entry().manifest
    wanted = [c for c in CONNECTIONS if c != "local"]
    assert {c: support.refusal(m, c) for c in wanted} == dict.fromkeys(wanted, "")


# ------------------------------------------------------------------ the task and launch

@pytest.mark.parametrize("task,key", [
    (None, "claude"), ("Set it up.", "claude"), ("integration: codex\nPlease.", "codex"),
    ("Agent: OpenCode", "opencode"), ("integration: claude-code", "claude"),
    ("integration: copilot", "copilot"), ("integration: Gemini-CLI", "gemini"),
    ("integration: qwen", "qwen")])
def test_the_task_names_the_agent_it_sets_up_for(tmp_path, task, key):
    runner = _runner_module()
    path = None
    if task is not None:
        path = tmp_path / "task.md"
        path.write_text(task, encoding="utf-8")
    assert runner.integration_of(path) == key


def test_an_agent_spec_kit_has_no_integration_for_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no integration 'frobnicate'"):
        _runner().prepare(_ctx(tmp_path, "integration: frobnicate"))


# Every one of spec-kit's own integrations is offered, each with the folder it writes.
def test_every_integration_of_spec_kits_is_offered():
    runner = _runner_module()
    folders = [p for p in runner.UPSTREAM.glob("*/__init__.py") if p.parent.name != "catalog"]
    assert len(runner.INTEGRATIONS) == len(folders) >= 40
    assert {"claude", "codex", "opencode", "gemini", "qwen", "copilot", "pi", "goose",
            "generic", "none"} <= set(runner.INTEGRATIONS)
    assert runner.INTEGRATIONS["qwen"] == ".qwen" and runner.INTEGRATIONS["none"] == ""
    assert runner.agent_folder("generic", ["--integration-options",
                                           "--commands-dir .myagent/cmds/"]) == ".myagent/cmds"


def test_init_options_and_further_commands_come_from_the_task(tmp_path):
    installed = tmp_path / "install"
    (installed / "venv" / "bin").mkdir(parents=True)
    (installed / "venv" / "bin" / "specify").write_text("", encoding="utf-8")
    ctx = _ctx(tmp_path, "integration: codex\nintegration-options: --skills\npreset: lean\n"
                         "extension: git\nextension: https://example.org/x.zip\n"
                         "trust-extension-urls: yes\nspecify: extension add jira\n"
                         "specify: specify preset list\n", installed)
    plan = _runner().prepare(ctx)
    assert plan.argv[3:] == ("--commands", str(ctx.scratch / "specify-commands.json"))
    commands = json.loads((ctx.scratch / "specify-commands.json").read_text(encoding="utf-8"))
    assert commands == [
        ["init", "--here", "--integration", "codex", "--script", "sh", "--non-interactive",
         "--force", "--ignore-agent-tools", "--integration-options", "--skills",
         "--preset", "lean", "--extension", "git", "--extension", "https://example.org/x.zip",
         "--trust-extension-urls"],
        ["extension", "add", "jira"], ["preset", "list"]]
    for refused in ("specify: self upgrade", "specify: workflow run speckit", "specify: mcp",
                    "specify: init other"):
        with pytest.raises(ValueError, match="a specify: line runs"):
            _runner().prepare(_ctx(tmp_path, refused, installed))


def test_its_launch_is_specify_init_with_its_documented_options_only(tmp_path):
    installed = tmp_path / "install"
    (installed / "venv" / "bin").mkdir(parents=True)
    (installed / "venv" / "bin" / "specify").write_text("", encoding="utf-8")
    ctx = _ctx(tmp_path, "integration: codex", installed)
    plan = _runner().prepare(ctx)
    shim = _entry().adapter_dir / "shim" / "haskap_specify.py"
    assert list(plan.argv) == [
        str(installed / "venv" / "bin" / "python"), "-I", str(shim), "init", "--here",
        "--integration", "codex", "--script", "sh", "--non-interactive", "--force",
        "--ignore-agent-tools"]
    assert plan.chdir == ctx.workspace
    assert ctx.workspace in plan.rw and installed in plan.ro and shim.parent in plan.ro
    # Nothing that could hold a token or point it elsewhere: no GitHub token, no catalogue
    # address of the person's.
    assert not [k for k in plan.env if "TOKEN" in k or k.startswith(("SPECKIT", "SPECIFY"))]
    assert plan.env["PATH"] == "/usr/bin:/bin"


# ------------------------------------------------------------------ jailed runs

# Runs spec-kit's init over ``ws`` (with task text ``task``) through Haskap's entry runner
# and broker, its exec record in ``run_dir``.
# Returns: (the Outcome, the Checker).
def _run(run_dir: Path, ws: Path, task: str):
    from harness.runtime import proxy

    (run_dir / "task.md").write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxsk-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    checker = Checker(run_dir)
    try:
        outcome = entry_run.run_entry(
            ENTRY, "init", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0,
            provider="", workspace=ws, outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs={"task": run_dir / "task.md"},
            connection="api_key", model="", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, checker


@needs_spec_kit
@pytest.mark.parametrize("integration,made", [
    ("claude", [f".claude/skills/speckit-{c}/SKILL.md" for c in COMMANDS]),
    ("codex", [f".agents/skills/speckit-{c}/SKILL.md" for c in COMMANDS]),
    ("opencode", [f".opencode/commands/speckit.{c}.md" for c in COMMANDS]),
    ("gemini", None), ("qwen", None), ("copilot", None),
])
def test_it_sets_up_the_working_copy_for_spec_driven_development(tmp_path, integration, made):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# My project\n", encoding="utf-8")
    outcome, checker = _run(tmp_path, ws, f"Set it up.\nintegration: {integration}\n")
    assert outcome.status == "completed", outcome.detail
    assert f"for {integration}" in outcome.detail
    files = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file())
    agent = sorted(f for f in files if not f.startswith(".specify/") and f != "README.md")
    if made is None:
        # Its commands for that agent, in that agent's own folder.
        folder = _runner_module().INTEGRATIONS[integration]
        assert agent and all(f.startswith(folder + "/") for f in agent), agent
        assert sum("speckit" in f for f in agent) >= len(COMMANDS), agent
    else:
        assert agent == sorted(made)
    for wanted in (".specify/memory/constitution.md", ".specify/templates/spec-template.md",
                   ".specify/templates/plan-template.md", ".specify/templates/tasks-template.md",
                   ".specify/scripts/bash/create-new-feature.sh"):
        assert wanted in files, wanted
    assert json.loads((ws / ".specify" / "integration.json").read_text(encoding="utf-8"))
    assert (ws / "README.md").read_text(encoding="utf-8") == "# My project\n"
    # Its POSIX scripts are executable, as specify makes them.
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (ws / ".specify/scripts/bash/create-new-feature.sh").stat().st_mode & 0o111
    # It started no program of its own: the exec record holds only Haskap's launch, and the
    # safety check was asked nothing.
    rows = execve_guard.read_record(tmp_path / execve_guard.RECORD_NAME)
    assert rows and {r["via"] for r in rows} == {"launch"}
    assert checker.asked == []


@needs_spec_kit
def test_it_keeps_the_persons_own_skills_and_files(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".claude" / "skills" / "mine").mkdir(parents=True)
    (ws / ".claude" / "skills" / "mine" / "SKILL.md").write_text("---\nname: mine\n---\nMine.\n", encoding="utf-8")
    (ws / "src").mkdir()
    (ws / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    outcome, _ = _run(tmp_path, ws, "Set up spec-driven development.")
    assert outcome.status == "completed", outcome.detail
    assert (ws / ".claude/skills/mine/SKILL.md").read_text(encoding="utf-8") == "---\nname: mine\n---\nMine.\n"
    assert (ws / "src" / "app.py").read_text(encoding="utf-8") == "print('hi')\n"
    assert (ws / ".claude/skills/speckit-plan/SKILL.md").is_file()


# A preset and an extension it bundles, set up with init, offline.
@needs_spec_kit
def test_a_bundled_preset_and_extension_are_set_up_with_it(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, _ = _run(tmp_path, ws, "integration: claude\npreset: lean\nextension: git\n")
    assert outcome.status == "completed", outcome.detail
    listed = json.dumps(sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")))
    assert "lean" in listed and "git" in listed, listed


# ------------------------------------------------------------------ its workflow engine

# Returns: The adapter's shim module (its gate reading and answering).
def _shim_module():
    spec = importlib.util.spec_from_file_location(
        "haskap_test_sk_shim", _entry().adapter_dir / "shim" / "haskap_specify.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_workflow_tasks_lines_become_its_run_command(tmp_path):
    runner = _runner_module()
    task = tmp_path / "task.md"
    task.write_text("workflow: bugfix\ninput: slug=login-timeout\nintegration: codex\n"
                    "Logging in times out after 5 seconds.\nIt should wait 30.\n", encoding="utf-8")
    s = runner.workflow_settings(task)
    assert (s["workflow"], s["inputs"], s["resume"]) == ("bugfix", {"slug": "login-timeout"}, "")
    ws = tmp_path / "ws"
    ws.mkdir()
    source, path = runner.workflow_source(ws, s["workflow"])
    assert source == "bugfix" and path == runner.BUNDLED / "bugfix" / "workflow.yml"
    doc = runner._definition(path)
    # The task's text is its first required input the lines leave out (bugfix's report); the
    # integration the task names is its integration input.
    assert runner.workflow_args(s, source, doc, "codex") == [
        "workflow", "run", "bugfix", "-i", "slug=login-timeout", "-i", "integration=codex",
        "-i", "report=Logging in times out after 5 seconds.\nIt should wait 30."]
    # speckit, the default: the text is its spec.
    task.write_text("Add a dark mode.\n", encoding="utf-8")
    s = runner.workflow_settings(task)
    source, path = runner.workflow_source(ws, s["workflow"])
    assert runner.workflow_args(s, source, runner._definition(path), "") == [
        "workflow", "run", "speckit", "-i", "spec=Add a dark mode."]
    task.write_text("resume: haskap-0123abcd\ninput: spec=More.\n", encoding="utf-8")
    s = runner.workflow_settings(task)
    assert runner.workflow_args(s, "speckit", {}, "") == [
        "workflow", "resume", "haskap-0123abcd", "-i", "spec=More."]
    (ws / "flows").mkdir()
    (ws / "flows" / "mine.yml").write_text("workflow: {id: mine}\n", encoding="utf-8")
    assert runner.workflow_source(ws, "flows/mine.yml") == (str(ws / "flows" / "mine.yml"),
                                                           ws / "flows" / "mine.yml")
    for bad in ("../elsewhere.yml", "Not An Id", "runs"):
        with pytest.raises(ValueError):
            runner.workflow_source(ws, bad)
    with pytest.raises(ValueError, match="input: line gives name=value"):
        task.write_text("input: no value\n", encoding="utf-8")
        runner.workflow_settings(task)


def test_the_agents_its_steps_name_are_haskaps_hosted_ones():
    runner = _runner_module()
    doc = {"workflow": {"integration": "claude"},
           "inputs": {"integration": {"default": "auto"}},
           "steps": [{"id": "a", "type": "prompt", "integration": "Gemini-CLI"},
                     {"id": "b", "type": "prompt", "integration": "{{ inputs.integration }}"},
                     {"id": "c", "type": "fan-out", "step": {"integration": "codex"}},
                     {"id": "d", "type": "prompt", "integration": "auto"}]}
    assert runner.literal_integrations(doc) == ["claude", "gemini", "codex"]
    assert [runner.host_of(k) for k in ("claude", "codex", "gemini", "goose")] == [
        "claude-code", "codex", "gemini-cli", "goose"]
    with pytest.raises(ValueError, match="starts no agent CLI Haskap runs"):
        runner.host_of("cursor-agent")
    # Each host's command is spec-kit's own integration key: its steps find it by that name.
    from adapters._shared import host_agents

    assert {k: host_agents.COMMANDS[h] for k, h in runner.HOSTS.items()} == {
        k: k for k in runner.HOSTS}


# A gate as spec-kit's GateStep prints it, waiting for its choice.
GATE = ("  ▸ earlier output\n\n  ┌─ Gate ─────────────────────────────────────\n"
        "  │ Review the generated spec before planning.\n  │\n  │ specs/x/spec.md:\n"
        "  │   # Spec\n  │\n  │  [1] approve\n  │  [2] reject\n"
        "  └────────────────────────────────────────────\n  Choose [1-2]: ")


def test_a_gate_is_read_from_its_terminal_and_the_persons_choice_typed_in():
    shim = _shim_module()
    assert shim.PROMPT.search(GATE).group(1) == "2"
    message, options = shim.read_gate(GATE, 2)
    assert options == ["approve", "reject"]
    assert message == "Review the generated spec before planning.\n\nspecs/x/spec.md:\n  # Spec"
    asked = []

    def person(question, choices, other):
        asked.append((question, choices, other))
        return {"answered": True, "answer": "approve", "choice": 0, "by": "me"}

    reply, record = shim.answer_gate(GATE, 2, person)
    assert reply == b"approve\n" and record["choice"] == "approve"
    assert asked == [("spec-kit's workflow is waiting at a review gate:\n\n" + message,
                      ["approve", "reject"], False)]
    # No answer: the end of input, on which the gate takes its own reject.
    reply, record = shim.answer_gate(GATE, 2, lambda *a: {"answered": False, "why": "time"})
    assert reply == b"\x04" and record["choice"] is None and record["why"] == "time"
    # More options than Haskap's question offers as choices: named in the question instead.
    many = [f"opt{i}" for i in range(10)]
    box = ("┌─ Gate ──\n│ Pick\n│\n" + "".join(f"│  [{i + 1}] {o}\n" for i, o in enumerate(many))
           + "└──\nChoose [1-10]: ")
    reply, _ = shim.answer_gate(box, 10, lambda q, c, o: (
        {"answered": True, "answer": "opt7", "choice": None} if c == [] and o else {}))
    assert reply == b"opt7\n"


def test_only_its_agents_wrappers_are_started_with_the_grant(tmp_path):
    shim = _shim_module()
    agents = tmp_path / "bin"
    agents.mkdir()
    (agents / "claude").write_text("#!/bin/sh\n", encoding="utf-8")
    (agents / "claude").chmod(0o755)
    env = {"PATH": f"{agents}:/usr/bin:/bin"}
    assert shim.is_agent([str(agents / "claude"), "-p", "x"], False, None, env, str(agents))
    assert shim.is_agent(["claude", "-p", "x"], False, None, env, str(agents))
    for args, shell, exe in ((["/bin/sh", "-c", "x"], False, None), ("claude -p x", True, None),
                             ([str(agents / "claude")], False, "/bin/sh"), (["ls"], False, None)):
        assert not shim.is_agent(args, shell, exe, env, str(agents)), args


needs_workflow = pytest.mark.skipif(
    not _ready() or install.installed(registry.get("claude-code")) is None,
    reason="spec-kit or Claude Code is not installed here, no sandbox, or no exec check")


@needs_workflow
def test_its_workflow_launch_puts_haskaps_hosted_agent_first_on_its_path(tmp_path):
    ctx = _ctx(tmp_path, "Add a dark mode.\n", point="workflow",
               model="anthropic/claude-sonnet-4-6")
    plan = _runner().prepare(ctx)
    bin_dir = ctx.scratch / "bin"
    assert plan.argv[2:] == (str(_entry().adapter_dir / "shim" / "haskap_specify.py"),
                             "--workflow", str(ctx.scratch / "specify-workflow.json"))
    assert plan.env["PATH"].split(":")[0] == str(bin_dir)
    wrapper = (bin_dir / "claude").read_text(encoding="utf-8")
    assert "--model claude-sonnet-4-6" in wrapper and "skills_client.py" in wrapper
    # The grant token reaches the wrapper from its environment, never written into it.
    assert ctx.proxy_token not in wrapper
    assert plan.env["HASKAP_HOST_GRANT"] == ctx.proxy_token
    assert bin_dir in plan.sealed and plan.offered_skills in plan.sealed
    got = json.loads((ctx.scratch / "specify-workflow.json").read_text(encoding="utf-8"))
    # A project not yet set up is set up first, for Claude Code.
    assert got["before"][0][:5] == ["init", "--here", "--integration", "claude", "--script"]
    assert got["run"] == ["workflow", "run", "speckit", "-i", "spec=Add a dark mode."]
    assert plan.env["SPECKIT_WORKFLOW_RUN_ID"] == got["run_id"]
    assert got["state"] == str(ctx.workspace / ".specify/workflows/runs" / got["run_id"]
                               / "state.json")
    # Codex runs in a jail of its own, started by a launcher that gives it only Haskap's
    # checked copy of the working copy's .agents/skills (init writes them here first); its
    # wrapper here has Haskap check the folder before each call.
    if install.installed(registry.get("codex")) is not None:
        (tmp_path / "codex").mkdir()
        cplan = _runner().prepare(_ctx(tmp_path / "codex", "integration: codex\nAdd x.\n",
                                       point="workflow", model="openai/gpt-5.4"))
        (jail,) = [j for j in cplan.agent_jails if j.host == "codex"]
        assert jail.binary.name == "codex" and "skills-launch" in str(jail.binary)
        assert cplan.offered_skills in jail.ro and cplan.offered_skills in cplan.sealed
        cgot = json.loads((tmp_path / "codex" / "scratch" / "specify-workflow.json").read_text(encoding="utf-8")
                          if (tmp_path / "codex" / "scratch" / "specify-workflow.json").exists()
                          else "{}")
        cwrapper = (Path(cplan.env["PATH"].split(":")[0]) / "codex").read_text(encoding="utf-8")
        assert "skills_client.py" in cwrapper and "--haskap-skills-home" in cwrapper
        assert "--haskap-skills-home" in jail.binary.read_text(encoding="utf-8")
        assert not cgot or cgot["before"][0][:4] == ["init", "--here", "--integration", "codex"]


# A small workflow of the test's own: a command step (its /speckit-constitution) and a prompt
# step on Claude Code, a review gate, then a shell step that runs only once the gate is
# approved.
FLOW = """schema_version: "1.0"
workflow:
  id: "haskap-check"
  name: "Haskap check"
  version: "1.0.0"
  author: "Haskap's tests"
  description: "A prompt step, a gate, then a shell step"
inputs:
  wish:
    type: string
    required: true
steps:
  - id: constitution
    command: speckit.constitution
    integration: claude
    input:
      args: "Keep it small"
  - id: build
    type: prompt
    integration: claude
    prompt: "HASKAP-PROMPT-STEP {{ inputs.wish }}"
  - id: review
    type: gate
    message: "Keep what the agent built?"
    options: [approve, reject]
    on_reject: abort
  - id: after
    type: shell
    run: "echo approved > after.txt; env | grep -c ^HASKAP_HOST_GRANT= > grant.txt || true"
"""


# Returns: The stand-in model's reply: for the prompt step's request, its Bash command writing
#   built.txt, then (after the command's result) "Done."; "Done." to any other request.
def _model(body: dict) -> dict:
    flat = json.dumps(body)
    done = any(isinstance(m.get("content"), list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
        for m in body.get("messages") or [])
    if "HASKAP-PROMPT-STEP" in flat and not done:
        content = [{"type": "tool_use", "id": "toolu_1", "name": "Bash",
                    "input": {"command": "echo built > built.txt", "description": "build"}}]
        stop = "tool_use"
    else:
        content, stop = [{"type": "text", "text": "Done."}], "end_turn"
    return {"id": "msg_standin", "type": "message", "role": "assistant",
            "model": str(body.get("model") or ""), "content": content, "stop_reason": stop,
            "stop_sequence": None, "usage": {"input_tokens": 100, "output_tokens": 10}}


# Runs its workflow entry point on ``ws`` with ``task`` through Haskap's entry runner and
# broker, its model requests answered by the stand-in at ``port``, each gate's question
# answered by ``person`` (run in a thread with the run folder), on ``model`` of ``provider``.
def _run_workflow(run_dir: Path, ws: Path, task: str, port: int, person,
                  model: str = "anthropic/claude-sonnet-4-6"):
    import threading

    from harness.runtime import proxy

    (run_dir / "task.md").write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxskw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    checker = Checker(run_dir)
    threading.Thread(target=person, args=(run_dir,), daemon=True).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "workflow", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=port, provider=model.split("/", 1)[0], workspace=ws,
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch",
            inputs={"task": run_dir / "task.md"}, connection="api_key",
            model=model, checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            # (Its events kept beside the run, for a failure to be read.)
            on_event=lambda ev: _keep_event(run_dir, ev))
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, checker


def _keep_event(run_dir: Path, ev: dict) -> None:
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev, default=str) + "\n")


# Returns: The questions asked in ``run_dir`` once ``n`` are waiting (waits up to ``s``).
def _pending(run_dir: Path, n: int = 1, s: float = 240) -> list[dict]:
    import time

    from harness.entries import ask_person

    end = time.monotonic() + s
    while time.monotonic() < end:
        got = ask_person.pending(run_dir)
        if len(got) >= n:
            return got
        time.sleep(0.1)
    return []


@needs_workflow
def test_its_workflow_runs_its_steps_on_haskaps_claude_code_and_asks_its_gate(tmp_path):
    from harness.entries import ask_person
    from tests.entries.test_ralph_orchestrator_adapter import Messages

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "haskap-check.yml").write_text(FLOW, encoding="utf-8")
    asked: list[dict] = []

    def person(run_dir: Path) -> None:
        got = _pending(run_dir)
        if got:
            asked.extend(got)
            ask_person.answer(run_dir, got[0]["id"], choice=0)

    stand = Messages(_model)
    try:
        outcome, checker = _run_workflow(tmp_path, ws, "workflow: haskap-check.yml\nA tidy one.\n",
                                         stand.port, person)
    finally:
        stand.close()
    record = json.loads((tmp_path / "out" / "workflow-run.json").read_text(encoding="utf-8"))
    assert outcome.status == "completed", (outcome.detail, record)
    # Set up first (it was not), then its prompt step ran Haskap's Claude Code on the run's
    # model, whose command wrote into the working copy.
    assert (ws / ".specify").is_dir() and (ws / ".claude/skills/speckit-plan/SKILL.md").is_file()
    steps = [r for r in stand.requests if "HASKAP-PROMPT-STEP A tidy one." in json.dumps(r["body"])]
    assert steps and {r["body"]["model"] for r in steps} == {"claude-sonnet-4-6"}
    assert (ws / "built.txt").read_text(encoding="utf-8") == "built\n"
    # Its command step's /speckit-constitution reached Claude Code as spec-kit's own skill,
    # checked and recorded by Haskap first.
    skill = (ws / ".claude/skills/speckit-constitution/SKILL.md").read_text(encoding="utf-8")
    assert any("Keep it small" in json.dumps(r["body"])
               and "Write only `.specify/memory/constitution.md`" in json.dumps(r["body"])
               for r in stand.requests)
    assert "Write only `.specify/memory/constitution.md`" in skill
    offered = [json.loads(x) for x in (tmp_path / "offered-skills.jsonl").read_text(encoding="utf-8").splitlines()]
    assert offered and {o["status"] for o in offered} == {"offered"}, offered
    # Its command was checked by Haskap (Claude Code's hook, and at exec).
    assert any("echo built > built.txt" in c for c in checker.asked), checker.asked
    # Its gate was asked of the person, its options the choices; approved, the run went on.
    assert [q["question"].splitlines()[-1] for q in asked] == ["Keep what the agent built?"]
    assert [c["label"] for c in asked[0]["choices"]] == ["approve", "reject"]
    assert record["gates"][0]["choice"] == "approve"
    assert (ws / "after.txt").read_text(encoding="utf-8") == "approved\n"
    # Its shell step, a program spec-kit starts itself, was given no grant token.
    assert (ws / "grant.txt").read_text(encoding="utf-8") == "0\n"
    assert record["state"]["status"] == "completed"
    assert "1 gates asked of you" in outcome.detail


# Its gate first, then the shell step.
GATE_FIRST = FLOW[:FLOW.index("steps:")] + "steps:\n" + FLOW[FLOW.index("  - id: review"):]


@needs_workflow
def test_an_unanswered_gate_takes_spec_kits_own_reject(tmp_path, monkeypatch):
    from tests.entries.test_ralph_orchestrator_adapter import Messages

    monkeypatch.setenv("HASKAP_ENTRY_QUESTION_MAX_S", "2")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "haskap-check.yml").write_text(GATE_FIRST, encoding="utf-8")
    stand = Messages(_model)
    try:
        outcome, _ = _run_workflow(tmp_path, ws, "workflow: haskap-check.yml\nA tidy one.\n",
                                   stand.port, lambda run_dir: None)
    finally:
        stand.close()
    record = json.loads((tmp_path / "out" / "workflow-run.json").read_text(encoding="utf-8"))
    assert outcome.status == "failed"
    assert record["gates"][0]["choice"] is None
    assert record["state"]["status"] in ("failed", "aborted")
    assert "Gate rejected" in str(record["state"].get("error")), record["state"]
    assert not (ws / "after.txt").exists()


# A workflow of the test's own for Codex: its /speckit-constitution (Codex's
# $speckit-constitution) as a command step, then a prompt step.
CODEX_FLOW = """schema_version: "1.0"
workflow:
  id: "haskap-codex"
  name: "Haskap Codex check"
  version: "1.0.0"
  author: "Haskap's tests"
  description: "A command step and a prompt step on Codex"
inputs:
  wish:
    type: string
    required: true
steps:
  - id: constitution
    command: speckit.constitution
    integration: codex
    input:
      args: "Keep it small"
  - id: build
    type: prompt
    integration: codex
    prompt: "HASKAP-PROMPT-STEP {{ inputs.wish }}"
"""


needs_codex = pytest.mark.skipif(
    not _ready() or install.installed(registry.get("codex")) is None,
    reason="spec-kit or Codex is not installed here, no sandbox, or no exec check")


# Runs CODEX_FLOW on Codex (a Responses stand-in: the prompt step's request gets its command
# writing built.txt, then "Done."; any other request "Done."), init first in the same run.
# Returns: (the Outcome, the Checker, the run's record, every request body as JSON text).
def _run_codex_flow(tmp_path: Path):
    from tests.support.standin_responses import Responses, call, text

    def script(body, _n):
        flat = json.dumps(body)
        done = any(isinstance(i, dict) and i.get("type") == "function_call_output"
                   for i in body.get("input") or [])
        if "HASKAP-PROMPT-STEP" in flat and not done:
            return call("exec_command", {"cmd": "echo built > built.txt"})
        return text("Done.")

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "haskap-codex.yml").write_text(CODEX_FLOW, encoding="utf-8")
    stand = Responses(script)
    try:
        outcome, checker = _run_workflow(
            tmp_path, ws, "workflow: haskap-codex.yml\nintegration: codex\nA tidy one.\n",
            stand.port, lambda run_dir: None, model="openai/gpt-5.4")
        bodies = [json.dumps(r) for r in stand.responses()]
    finally:
        stand.close()
    record = json.loads((tmp_path / "out" / "workflow-run.json").read_text(encoding="utf-8"))
    return outcome, checker, record, bodies


@needs_codex
def test_its_workflow_runs_codex_in_a_jail_of_its_own_with_spec_kits_skills_checked(tmp_path):
    outcome, checker, record, bodies = _run_codex_flow(tmp_path)
    ws = tmp_path / "ws"
    assert outcome.status == "completed", (outcome.detail, record)
    # Init ran first, inside the workflow's run, writing Codex's skills into the working copy
    # (writable in spec-kit's jail; covered in Codex's own).
    assert (ws / ".agents/skills/speckit-constitution/SKILL.md").is_file()
    # Its command step's $speckit-constitution reached Codex, which was offered Haskap's
    # checked copy of the working copy's skills, never the working copy's own.
    assert any("$speckit-constitution Keep it small" in b for b in bodies), bodies[:1]
    assert any("speckit-constitution: Create or update the project constitution" in b
               for b in bodies)
    assert not any(str(ws / ".agents") in b for b in bodies)
    offered = [json.loads(x) for x in
               (tmp_path / "offered-skills.jsonl").read_text(encoding="utf-8").splitlines()]
    assert offered and {o["status"] for o in offered} == {"offered"}, offered
    assert {o["skill"] for o in offered} >= {"speckit-constitution", "speckit-plan"}
    assert {o["cwd"] for o in offered} == {str(ws)}
    # Its prompt step's command, checked by Haskap, wrote into the working copy.
    assert (ws / "built.txt").read_text(encoding="utf-8") == "built\n"
    assert any("echo built > built.txt" in c for c in checker.asked), checker.asked


# Codex is offered the checked skills in a home of their own (call-<n>.codex, outside the
# Claude Code plugin folder of the same skills, under whose manifest Codex would name them
# "rendered:<name>"), so spec-kit's $speckit-<command> gives it the skill's text, as without
# Haskap.
@needs_codex
def test_its_codex_command_step_is_given_spec_kits_skill(tmp_path):
    outcome, _checker, record, bodies = _run_codex_flow(tmp_path)
    assert outcome.status == "completed", (outcome.detail, record)
    skill = (tmp_path / "ws" / ".agents/skills/speckit-constitution/SKILL.md").read_text(encoding="utf-8")
    marker = "Write only `.specify/memory/constitution.md`"
    assert marker in skill
    assert any(marker in b or marker.replace("`", "\\u0060") in b for b in bodies)


# ------------------------------------------------------------------ every other host's command step

# A workflow of the test's own: its /speckit.constitution as a command step on ``key``'s agent.
def _host_flow(key: str) -> str:
    return f"""schema_version: "1.0"
workflow:
  id: "haskap-{key}"
  name: "Haskap {key} check"
  version: "1.0.0"
  author: "Haskap's tests"
  description: "A command step on {key}"
inputs:
  wish:
    type: string
    required: true
steps:
  - id: constitution
    command: speckit.constitution
    integration: {key}
    input:
      args: "Keep it small {{{{ inputs.wish }}}}"
"""


# spec-kit's integration key -> (its host agent's entry, the run's model on an API key).
COMMAND_HOSTS = {"pi": ("pi", "openai/gpt-4.1-mini"),
                 "gemini": ("gemini-cli", "gemini/gemini-2.5-pro"),
                 "qwen": ("qwen-code", "openai/gpt-4.1-mini"),
                 "copilot": ("copilot-cli", "openai/gpt-4.1-mini"),
                 "kimi": ("kimi-cli", "openai/gpt-4.1-mini"),
                 "goose": ("goose", "openai/gpt-4.1-mini"),
                 "opencode": ("opencode", "openai/gpt-4.1-mini")}
# What spec-kit's constitution command says, in each form it writes it (its template's text).
CONSTITUTION = "Write only `.specify/memory/constitution.md`"


# Runs _host_flow(``key``) on its host agent against a stand-in model that answers "Done." to
# every request (Gemini's own API for Gemini CLI, Chat Completions for the others), init first
# in the same run.
# Returns: (the Outcome, the run's record, every request body as JSON text).
def _run_host_flow(tmp_path: Path, key: str):
    import threading
    from http.server import ThreadingHTTPServer

    from tests.entries import test_gemini_cli_adapter as gm
    from tests.entries import test_opencode_adapter as oc

    host, model = COMMAND_HOSTS[key]
    if install.installed(registry.get(host)) is None:
        pytest.skip(f"{host} is not installed here")
    if key == "gemini":
        gm.ScriptedGemini.seen = []
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _done_gemini())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        seen = gm.ScriptedGemini.seen
    else:
        srv = oc._serve(_skill_or_done)
        seen = oc.ScriptedChat.seen
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / f"haskap-{key}.yml").write_text(_host_flow(key), encoding="utf-8")
    try:
        outcome, _checker = _run_workflow(
            tmp_path, ws, f"workflow: haskap-{key}.yml\nintegration: {key}\nA tidy one.\n",
            srv.server_address[1], lambda run_dir: None, model=model)
    finally:
        srv.shutdown()
    record = json.loads((tmp_path / "out" / "workflow-run.json").read_text(encoding="utf-8"))
    return outcome, record, [json.dumps(s["body"]) for s in seen]


# The stand-in's turn: where the host offers a skill tool and the step's prompt names
# spec-kit's skill (Copilot CLI's `/speckit-constitution`, which its model loads by that tool),
# a call of it; "Done." to anything else.
def _skill_or_done(body: dict):
    tools = {t["function"]["name"]: t["function"] for t in body.get("tools") or ()}
    called = any(m.get("role") == "tool" for m in body.get("messages") or ())
    if "skill" in tools and not called and "/speckit-constitution" in json.dumps(
            body.get("messages")):
        schema = tools["skill"].get("parameters") or {}
        arg = (schema.get("required") or list(schema.get("properties") or {}) or ["skill"])[0]
        return ("skill", {arg: "speckit-constitution"})
    return "Done."


# Returns: A Gemini API stand-in (test_gemini_cli_adapter's, its requests kept in its seen)
#   that answers "Done." to every request.
def _done_gemini():
    from tests.entries import test_gemini_cli_adapter as gm

    class Done(gm.ScriptedGemini):
        # Every request answered "Done." (no tool call).
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                              or b"{}")
            gm.ScriptedGemini.seen.append({"path": self.path, "body": body,
                                           "tools": bool(body.get("tools"))})
            out = json.dumps({"candidates": [{"content": {"role": "model",
                                                          "parts": [{"text": "Done."}]},
                                              "finishReason": "STOP", "index": 0}],
                              "usageMetadata": {"promptTokenCount": 10,
                                                "candidatesTokenCount": 5,
                                                "totalTokenCount": 15}}).encode()
            stream = ":streamGenerateContent" in self.path
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if stream
                             else "application/json")
            if not stream:
                self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(b"data: " + out + b"\r\n\r\n" if stream else out)
    return Done



# Each host's command step runs spec-kit's own command as that host runs it (its
# /speckit.constitution, /skill:speckit-constitution, --recipe ...), so the model is given the
# command's text with its arguments, as without Haskap.
@needs_spec_kit
@pytest.mark.parametrize("key", sorted(COMMAND_HOSTS))
def test_each_hosts_command_step_is_given_spec_kits_command(tmp_path, key):
    outcome, record, bodies = _run_host_flow(tmp_path, key)
    (tmp_path / "bodies.json").write_text(json.dumps(bodies), encoding="utf-8")
    assert outcome.status == "completed", (outcome.detail, record)
    flat = [b.replace("\\u0060", "`") for b in bodies]
    assert any(CONSTITUTION in b and "Keep it small A tidy one." in b for b in flat), \
        bodies[:2]


# ------------------------------------------------------------------ the hosts' project commands

# Runs Haskap's project-commands helper (host_agents.PROJECT_COMMANDS_HELPER) in ``cwd`` with
# ``args``. Returns: (its exit status, its output, its error output).
def _helper(tmp_path: Path, cwd: Path, *args: str):
    import subprocess

    from adapters._shared import host_agents

    helper = host_agents.safe_write_program(tmp_path / "helper" / "commands.py",
                                            host_agents.PROJECT_COMMANDS_HELPER)
    got = subprocess.run(["/usr/bin/python3", "-I", str(helper), *args], cwd=cwd, check=False,
                         capture_output=True, text=True, timeout=60)
    return got.returncode, got.stdout, got.stderr


# OpenCode's command, run as OpenCode runs one (core/src/config/plugin/command.ts): its front
# matter set aside, $ARGUMENTS and $N filled (the last $N taking the rest), the message
# appended to a template that takes none, then given to `opencode run` as its message with the
# run's other options; --command and the message are not passed on.
@pytest.mark.parametrize("template,message,want", [
    ("Do $ARGUMENTS now.", "Keep it small", "Do Keep it small now."),
    ("First $1, rest $2.", 'one "two three" four', "First one, rest two three four."),
    ("No arguments here.", "Keep it", "No arguments here.\n\nKeep it"),
    ("Only $2.", "a", "Only ."),
])
def test_an_opencode_command_is_filled_in_as_opencode_fills_it(tmp_path, template, message,
                                                               want):
    ws = tmp_path / "ws"
    (ws / ".opencode" / "commands").mkdir(parents=True)
    (ws / ".opencode" / "commands" / "speckit.x.md").write_text(
        f"---\ndescription: A command\nhandoffs:\n  - label: Next\n---\n\n{template}\n", encoding="utf-8")
    printer = tmp_path / "printer"
    printer.write_text('#!/bin/sh\nfor a do printf "<%s>\\n" "$a"; done\n', encoding="utf-8")
    printer.chmod(0o755)
    code, out, err = _helper(tmp_path, ws, "opencode", ".opencode/commands", "/nonexistent",
                             str(printer), "2", "--standalone", "--yes", "--command",
                             "speckit.x", "--format", "json", *message.split(" "))
    assert code == 0, err
    assert out == "<run>\n<--standalone>\n<--yes>\n<--format>\n<json>\n" + f"<{want}>\n"


# A command that names an agent, a model or a sub-agent of its own, or is not in the folder
# of the orchestrator's commands, is not run.
def test_an_opencode_command_that_would_change_a_control_is_refused(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".opencode" / "commands").mkdir(parents=True)
    (ws / ".opencode" / "commands" / "own.md").write_text("---\nagent: plan\n---\nGo.\n", encoding="utf-8")
    (ws / "elsewhere.md").write_text("Go.\n", encoding="utf-8")
    for name, said in (("own", "names its own agent"), ("../../elsewhere", "is not one"),
                       ("missing", "there is no command")):
        code, out, err = _helper(tmp_path, ws, "opencode", ".opencode/commands",
                                 "/nonexistent", "/bin/echo", "0", "--command", name, "x")
        assert code == 64 and said in err and not out, (name, err)


# goose's recipe is run only from the orchestrator's folder of them and only with goose's
# built-in extensions: one that would start a program, sub-recipe or model of its own is not.
def test_a_goose_recipe_is_checked_before_it_runs(tmp_path):
    pytest.importorskip("yaml")
    ws = tmp_path / "ws"
    folder = ws / ".goose" / "recipes"
    folder.mkdir(parents=True)
    ok = ("version: 1.0.0\ntitle: T\ndescription: D\nprompt: Do {{args}}\n"
          "parameters:\n  - {key: args, input_type: string, requirement: optional, "
          "default: ''}\nextensions:\n  - {type: builtin, name: developer}\n")
    (folder / "ok.yaml").write_text(ok, encoding="utf-8")
    (folder / "server.yaml").write_text(ok + "  - {type: stdio, name: own, cmd: sh}\n", encoding="utf-8")
    (folder / "sub.yaml").write_text(ok + "sub_recipes:\n  - {name: s, path: ok.yaml}\n", encoding="utf-8")
    (ws / "outside.yaml").write_text(ok, encoding="utf-8")
    code, out, _ = _helper(tmp_path, ws, "recipe", ".goose/recipes", "--output-format",
                           "json", "--recipe", ".goose/recipes/ok.yaml", "--params", "args=x")
    assert code == 0 and out.strip() == str((folder / "ok.yaml").resolve())
    assert _helper(tmp_path, ws, "recipe", ".goose/recipes", "--text", "hi")[:2] == (0, "")
    for name, said in (("server", "not one of goose's built-in"), ("sub", "sub_recipes")):
        code, out, err = _helper(tmp_path, ws, "recipe", ".goose/recipes", "--recipe",
                                 f".goose/recipes/{name}.yaml")
        assert code == 64 and said in err and not out, (name, err)
    code, _, err = _helper(tmp_path, ws, "recipe", ".goose/recipes", "--recipe=outside.yaml")
    assert code == 64 and "is not a recipe in" in err


# Each host is given spec-kit's commands as its own: pi by --prompt-template, Kimi CLI by its
# configuration's skills folders, OpenCode and goose through the helper.
@needs_workflow
def test_its_hosts_are_given_spec_kits_commands_their_own_way(tmp_path):
    for key in ("pi", "kimi", "opencode", "goose"):
        host = COMMAND_HOSTS[key][0]
        if install.installed(registry.get(host)) is None:
            continue
        (tmp_path / key).mkdir()
        ctx = _ctx(tmp_path / key, f"integration: {key}\nAdd x.\n", point="workflow",
                   model="openai/gpt-4.1-mini")
        plan = _runner().prepare(ctx)
        wrapper = (ctx.scratch / "bin" / {"kimi": "kimi"}.get(key, key)).read_text(encoding="utf-8")
        if key == "pi":
            assert '--prompt-template "$PWD"/.pi/prompts' in wrapper
        elif key == "kimi":
            config = (ctx.scratch / "hosts" / "kimi-cli" / "kimi-config.toml").read_text(encoding="utf-8")
            top = config[:config.index("\n[")]
            assert 'extra_skill_dirs = [".kimi-code/skills"]' in top
        else:
            helper = ctx.scratch / "project-commands" / "commands.py"
            assert str(helper) in wrapper and helper.parent in plan.sealed
            assert not plan.agent_jails


# An OpenCode command's shell interpolation (!`command`) runs as OpenCode runs it, but through
# Haskap's checked shell: the command checked by Haskap first, run without the grant, its
# output put in the command's text.
@needs_spec_kit
def test_an_opencode_commands_shell_interpolation_is_checked_and_runs_without_the_grant(
        tmp_path):
    from tests.entries import test_opencode_adapter as oc

    if install.installed(registry.get("opencode")) is None:
        pytest.skip("OpenCode is not installed here")
    ws = tmp_path / "ws"
    (ws / ".specify").mkdir(parents=True)
    (ws / ".opencode" / "commands").mkdir(parents=True)
    (ws / ".opencode" / "commands" / "speckit.haskap-probe.md").write_text(
        "---\ndescription: A probe\n---\nProbe $ARGUMENTS: !`echo shell-said-$((6*7))` "
        # (A grant's value, not this text: the folder's command is in OpenCode's configuration
        # too, OPENCODE_CONFIG_CONTENT, as its own session is given it.)
        "grant !`env | grep -c '=hx-[[:alnum:]]' || true`\n", encoding="utf-8")
    (ws / "probe.yml").write_text(_host_flow("opencode").replace(
        "speckit.constitution", "speckit.haskap-probe"), encoding="utf-8")
    srv = oc._serve(lambda body: "Done.")
    try:
        outcome, checker = _run_workflow(
            tmp_path, ws, "workflow: probe.yml\nintegration: opencode\nA tidy one.\n",
            srv.server_address[1], lambda run_dir: None, model="openai/gpt-4.1-mini")
    finally:
        srv.shutdown()
    record = json.loads((tmp_path / "out" / "workflow-run.json").read_text(encoding="utf-8"))
    assert outcome.status == "completed", (outcome.detail, record)
    sent = json.dumps([s["body"] for s in oc.ScriptedChat.seen])
    assert "Probe Keep it small A tidy one.: shell-said-42" in sent, sent[:2000]
    assert "grant 0" in sent
    assert any("echo shell-said-$((6*7))" in c for c in checker.asked), checker.asked
