# tests/entries/test_spec_kit_adapter.py
# Purpose: Runs the real, pinned spec-kit (its specify command, built from the pinned source
#   into its hash-locked environment) through its adapter and Haskap's entry runner in its
#   own bubblewrap jail, no network, every program it starts checked at the kernel: it sets
#   up the working copy for spec-driven development for Claude Code, Codex or OpenCode
#   (.specify/ with spec-kit's templates, scripts and constitution, and its nine /speckit
#   commands as the agent's skills or commands), keeps the person's own files, and starts
#   no program of its own. Also checks its manifest, lockfile and pinned upstream copy, and
#   the runner's reading of the task and its launch.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where spec-kit
#   is not installed (`harness entries install spec-kit`), bubblewrap cannot start a
#   sandbox, or the kernel-level exec check cannot run.

from __future__ import annotations

import importlib.util
import json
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
def _ctx(tmp_path: Path, task: str | None, installed: Path | None = None) -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    inputs = {}
    if task is not None:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=installed or install.installed(e) or tmp_path / "install",
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
                      model="", proxy_port=broker.PROXY_PORT, proxy_token="")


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

def test_its_manifest_calls_no_model_and_checks_every_program_it_starts():
    e = _entry()
    assert e is not None, "spec-kit is not listed in adapters/index.yaml"
    m = e.manifest
    assert e.source_refusal() == ""
    assert m.kind == "own-client" and m.pack is None
    assert m.upstream.licence == "MIT" and m.upstream.tag == "v1.4.0"
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "execve-audit"
    assert m.controls["search_cap"] == "blocked" and m.network.hosts == ()
    assert m.sandbox.workspace == "rw" and m.risk.tier == "R1"
    assert m.install.method == "pip-venv" and m.install.source_use == "package"
    (point,) = m.entry_points
    assert [(o.name, o.kind) for o in point.outputs] == [("change", "files")]


def test_its_lockfile_is_hash_pinned_and_holds_its_declared_dependencies_and_build_backend():
    e = _entry()
    text = (e.adapter_dir / e.manifest.install.lockfile).read_text()
    pins = dict(re.findall(r"^([a-z0-9._-]+)==(\S+) \\$", text, re.MULTILINE))
    blocks = re.split(r"^(?=[a-z0-9._-]+==)", text, flags=re.MULTILINE)[1:]
    assert blocks and all("--hash=sha256:" in b for b in blocks)
    declared = {"typer", "click", "rich", "readchar", "pyyaml", "packaging", "pathspec",
                "json5", "mcp", "pydantic", "lark", "hatchling"}
    assert declared <= set(pins)
    # Its pyproject's declared dependencies are the ones the lockfile was compiled from.
    pyproject = (e.source_dir / "pyproject.toml").read_text()
    for name in declared - {"hatchling"}:
        assert f'"{name}' in pyproject, name
    assert 'build-backend = "hatchling.build"' in pyproject


def test_it_works_on_every_connection_because_it_calls_no_model():
    m = _entry().manifest
    wanted = [c for c in CONNECTIONS if c != "local"]
    assert {c: support.refusal(m, c) for c in wanted} == dict.fromkeys(wanted, "")


# ------------------------------------------------------------------ the task and launch

@pytest.mark.parametrize("task,key", [
    (None, "claude"), ("Set it up.", "claude"), ("integration: codex\nPlease.", "codex"),
    ("Agent: OpenCode", "opencode"), ("integration: claude-code", "claude")])
def test_the_task_names_the_agent_it_sets_up_for(tmp_path, task, key):
    runner = _runner_module()
    path = None
    if task is not None:
        path = tmp_path / "task.md"
        path.write_text(task)
    assert runner.integration_of(path) == key


def test_an_agent_haskap_does_not_run_is_refused(tmp_path):
    with pytest.raises(ValueError, match="not 'copilot'"):
        _runner().prepare(_ctx(tmp_path, "integration: copilot"))


def test_its_launch_is_specify_init_with_its_documented_options_only(tmp_path):
    installed = tmp_path / "install"
    (installed / "venv" / "bin").mkdir(parents=True)
    (installed / "venv" / "bin" / "specify").write_text("")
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

    (run_dir / "task.md").write_text(task)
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
])
def test_it_sets_up_the_working_copy_for_spec_driven_development(tmp_path, integration, made):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# My project\n")
    outcome, checker = _run(tmp_path, ws, f"Set it up.\nintegration: {integration}\n")
    assert outcome.status == "completed", outcome.detail
    assert f"for {integration}" in outcome.detail
    files = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_file())
    agent = sorted(f for f in files if not f.startswith(".specify/") and f != "README.md")
    assert agent == sorted(made)
    for wanted in (".specify/memory/constitution.md", ".specify/templates/spec-template.md",
                   ".specify/templates/plan-template.md", ".specify/templates/tasks-template.md",
                   ".specify/scripts/bash/create-new-feature.sh"):
        assert wanted in files, wanted
    assert json.loads((ws / ".specify" / "integration.json").read_text())
    assert (ws / "README.md").read_text() == "# My project\n"
    # Its POSIX scripts are executable, as specify makes them.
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
    (ws / ".claude" / "skills" / "mine" / "SKILL.md").write_text("---\nname: mine\n---\nMine.\n")
    (ws / "src").mkdir()
    (ws / "src" / "app.py").write_text("print('hi')\n")
    outcome, _ = _run(tmp_path, ws, "Set up spec-driven development.")
    assert outcome.status == "completed", outcome.detail
    assert (ws / ".claude/skills/mine/SKILL.md").read_text() == "---\nname: mine\n---\nMine.\n"
    assert (ws / "src" / "app.py").read_text() == "print('hi')\n"
    assert (ws / ".claude/skills/speckit-plan/SKILL.md").is_file()
