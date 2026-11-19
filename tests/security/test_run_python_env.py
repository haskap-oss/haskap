# tests/security/test_run_python_env.py
# Purpose: Checks the run's own Python environment with the real bubblewrap
#   sandbox, the real agent tools and a package index stand-in.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No real package index is reached (tests/support/pypi_standin.py). Run A is
# started in a sandbox made the way harness.cli makes one for `harness run`
# (tests/support/run_sandbox.py, binds_for). Inside, its
# orchestrator makes the environment; a test engineer's terminal (the real SDK
# agent loop, only the model scripted, its terminal network decided as a run decides
# it for an Auto agent) runs `uv pip install tinypkg` and
# `pip install tinypkg2`; a builder's terminal, a later call with a scratch
# directory of its own, imports both; Haskap installs what the candidate
# declares (tinypkg3 in its requirements.txt) and the final check
# (`pytest -q`, as the gate runs it) imports all three. Everything installed is
# in A's own folder; nothing is written in the checkout's environment, the
# home directory or the data root elsewhere; the run's records name each
# package. Run B, in its own sandbox, can neither see A's environment nor
# import from it.

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import paths
from harness.runtime import confine, record_scope, sandbox, toolchains
from tests.support import run_sandbox
from tests.support.pypi_standin import Index

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6 or toolchains.uv() is None,
                                reason=f"no sandbox, Landlock ABI 6 or uv here: {WHY}")
ROOT = Path(__file__).resolve().parents[2]
PACKAGES = ["tinypkg", "tinypkg2", "tinypkg3"]


# Runs git in `cwd`, raising CalledProcessError on failure.
def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Creates a git repository at `path` with the given files in one commit and
# returns the path.
def _repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    for name, text in files.items():
        (path / name).write_text(text)
    _git(path, "add", "-A")
    _git(path, "-c", "user.email=t@example.org", "-c", "user.name=t", "commit", "-qm", "init")
    return path


# Provides a Haskap home under .pytest_cache with two managed clones, a tickets
# folder and a running index stand-in named in HASKAP_PYTHON_INDEX; yields
# them with a config namespace. Function scope.
@pytest.fixture
def world(monkeypatch, tmp_path):
    from tests.support import testroot

    home = ROOT / ".pytest_cache" / f"haskap-test-runpy-{uuid.uuid4().hex[:10]}"
    home.mkdir(parents=True)
    testroot.own_external(home)
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                 "XDG_DATA_HOME", "XDG_CACHE_HOME", "HASKAP_ARCHIVE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))
    clones = paths.clones_root() / "owner"
    r1 = _repo(clones / "shapes", {"README.md": "shapes\n"})
    r2 = _repo(clones / "ledger", {"README.md": "ledger\n"})
    cfg = SimpleNamespace(
        repo_path=str(r1), runs_root=paths.resolve("runs"),
        worktree_root=paths.resolve("worktrees"), resolved_archive_root=paths.resolve("archive"),
        resolved_copy_root=paths.resolve("copies"),
        resolved_snapshot_root=paths.resolve("copies") / ".snapshots",
        resolved_project_root=paths.resolve("projects"))
    tickets = paths.resolve("tickets")
    tickets.mkdir(parents=True)
    with Index(tmp_path / "index", PACKAGES) as idx:
        monkeypatch.setenv("HASKAP_PYTHON_INDEX", idx.url)
        yield {"cfg": cfg, "r1": r1, "r2": r2, "tickets": tickets, "home": home, "index": idx}


PROBE = r"""
import asyncio, json, os, shutil, subprocess, sys
from pathlib import Path
from pydantic import BaseModel

args = json.loads(sys.argv[1])
os.environ["AK"] = "test-key"
from harness.record.audit import AuditLog
from harness.runtime import repo_copy, run_python, sandbox
out = {"verify": sandbox.verify(), "place_env": os.environ.get(run_python.ENV, "")}
audit = AuditLog(Path(args["runs_root"]), args["run_id"])
rp = run_python.ensure(audit)
out["ready"] = rp is not None
try:
    out["envs_listing"] = sorted(os.listdir(args["envs_root"]))
except OSError as e:
    out["envs_listing"] = type(e).__name__
for name, p in args.get("read", {}).items():
    try:
        out.setdefault("reads", {})[name] = sorted(os.listdir(p))
    except OSError as e:
        out.setdefault("reads", {})[name] = type(e).__name__
if args["mode"] == "b":
    p = subprocess.run([str(rp.python), "-c", "import tinypkg"], capture_output=True, text=True)
    out["b_import"] = p.returncode
    Path(args["report"]).write_text(json.dumps(out))
    sys.exit(0)

copy = repo_copy.prepare(origin=Path(args["repo"]), copy_root=Path(args["copy_root"]),
                         run_id=args["run_id"])
work = copy.path

import openhands.sdk.llm.llm as llm_mod
from tests.support import scripted_model
from harness.agents import roles
from harness.agents.prompts import RUN_PYTHON_DIRECTIVE
from harness.config import BuilderSpec, GateConfig, ModelSpec, PipelineConfig
from harness.models import Role

script, systems = [], []
def fake(**kw):
    msgs = kw.get("messages") or []
    def text(c):
        return c if isinstance(c, str) else " ".join(
            str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in c or [])
    systems.append(" ".join(text(m.get("content")) for m in msgs
                            if isinstance(m, dict) and m.get("role") == "system"))
    kind, value = script.pop(0)
    if kind == "finish":
        return scripted_model.tool_call("finish", {"message": "done", "answer": value})
    return scripted_model.tool_call("terminal", {"command": value})
async def afake(**kw):
    return fake(**kw)
llm_mod.litellm_completion, llm_mod.litellm_acompletion = fake, afake

class Out(BaseModel):
    answer: str

spec = ModelSpec(model="anthropic/claude-sonnet-4-6", api_key_env="AK")
config = PipelineConfig(
    repo_path=work, test_command="pytest -q",
    roles={r: spec for r in (Role.PLANNER, Role.RND_COMPARE, Role.SYNTHESIZER, Role.ESCALATION,
                             Role.DEPENDENCY_CHECK)},
    builders=(BuilderSpec(id="builder-a", llm=spec),), security_reviewers=(spec,),
    architecture_reviewers=(spec,), gate=GateConfig(required_checks=("tests",)))

# The terminal network each call gets, decided as sdk_stages.run_traced_role decides it
# (terminal_net.decide) for agents with Network in commands: the stand-in index is on
# loopback by address, which a registry-only terminal does not reach.
from harness.runtime import terminal_net

def call(role, commands, tag):
    script[:] = [("tool", c) for c in commands] + [("finish", tag)]
    net = terminal_net.MODE.set(terminal_net.decide(role.value, True))
    try:
        # In its call's scope, as sdk_stages makes every call.
        with terminal_net.recording(Path(args["runs_dir"]) / "call-run", role.value):
            asyncio.run(roles.run_role(role=role, spec=spec, message=f"task {tag}",
                                       response_schema=Out, config=config,
                                       config_path=Path(args["config_path"]), workspace=work,
                                       hook_log=Path(args["runs_dir"]) / "hooks.jsonl"))
    finally:
        terminal_net.MODE.reset(net)
    run_python.note_changes(audit, by=tag, stage="build")

marker = "TERMINAL-" + args["run_id"]
call(Role.TEST_ENGINEER, [
    f"echo {marker}-1; command -v python pip uv; uv pip install tinypkg 2>&1 | tail -3; "
    "pip install tinypkg2 2>&1 | tail -3; echo $HOME > home_of_te.txt",
    # Tries elsewhere: the home directory, the checkout's environment.
    f"touch {args['harness_venv']}/_wtest 2>&1; echo planted > $HOME/kept.txt",
], "test_engineer")
call(Role.BUILDER, [
    "python -c 'import tinypkg, tinypkg2; print(tinypkg.VALUE, tinypkg2.VALUE)' > seen.txt 2>&1; "
    "echo $HOME > home_of_builder.txt",
], "builder-a")
out["seen"] = (work / "seen.txt").read_text()
out["homes"] = [(work / "home_of_te.txt").read_text().strip(),
                (work / "home_of_builder.txt").read_text().strip()]
out["told"] = [RUN_PYTHON_DIRECTIVE in s for s in systems]

# The final checks: a candidate's exported tree, its declared dependency
# installed by Haskap, its suite run as the gate runs it.
check = copy.worktree_root / "c1.check"
check.mkdir(parents=True)
(check / "requirements.txt").write_text("tinypkg3\n")
(check / "test_uses_packages.py").write_text(
    "import tinypkg, tinypkg2, tinypkg3\n"
    "def test_installed():\n"
    "    assert (tinypkg.VALUE, tinypkg2.VALUE, tinypkg3.VALUE) == "
    "('tinypkg-ok', 'tinypkg2-ok', 'tinypkg3-ok')\n")
out["install"] = run_python.install_declared(check, audit, tree_kind="candidate", candidate_id="c1")
from harness.runtime.testing import run_tests
res = run_tests(command=config.test_command, cwd=check, timeout=300)
out["check_passed"], out["check_summary"] = res.passed, res.summary
repo_copy.release(copy.path)
Path(args["report"]).write_text(json.dumps(out))
"""


# Runs PROBE in mode "a" (agents, install and check) or "b" (another run) in a
# supervised sandbox built as for `harness run` on `repo`, with the run's
# Python place; returns the report with the place and the run's audit records.
def _run(world, repo: Path, mode: str, run_id: str, *, extra_read: dict | None = None) -> dict:

    cfg = world["cfg"]
    cfg.repo_path = str(repo)
    records = record_scope.View(run_sandbox.scope(cfg, world["tickets"], run_id))
    place = run_sandbox.python_place(run_id)
    assert place, "the run's folder was not made"
    binds = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT,
                              tickets_root=world["tickets"], run_id=run_id, records=records,
                              own=[*run_sandbox.own(cfg, run_id), *place])
    runs_dir = Path(cfg.runs_root) / run_id
    report = runs_dir / "probe.json"
    probe = {"mode": mode, "run_id": run_id, "runs_root": str(cfg.runs_root),
             "runs_dir": str(runs_dir), "report": str(report), "repo": str(repo),
             "copy_root": str(cfg.resolved_copy_root), "envs_root": str(paths.resolve("envs")),
             "config_path": str(ROOT / "config" / "pipeline.yaml"),
             "harness_venv": str(Path(sys.prefix)), "read": extra_read or {}}
    from harness.runtime import run_python

    try:
        code = sandbox.run_supervised(
            [sys.executable, "-c", PROBE, json.dumps(probe)], binds, cwd=repo,
            services=record_scope.with_service(records),
            env_extra={run_python.ENV: str(place[0])})
    finally:
        records.close()
    assert code == 0, code
    out = json.loads(report.read_text())
    out["place"] = str(place[0])
    out["audit"] = [json.loads(line) for line in (runs_dir / "audit.jsonl").read_text().splitlines()
                    if line.strip()]
    return out


# Returns every file path under `root`, relative to it.
def _files(root: Path) -> set[str]:
    out = set()
    for here, dirs, names in os.walk(root):
        for n in names:
            out.add(str(Path(here, n).relative_to(root)))
    return out


# Boundary: the run's Python environment. In run A both installers and Haskap's
# declared install put packages only in A's folder (uv's cache too), each call
# gets its own scratch home there, both agents are told how to install, the
# checkout's environment and the rest of the data root are untouched, the
# index is asked only for the three packages, and the audit names each
# package. Run B sees only its own environment, cannot read A's folder, and
# cannot import A's package.
@pytest.mark.usefixtures("web_search_on")
def test_agents_and_checks_share_the_runs_environment_and_another_run_cannot_see_it(world):
    venv_site = min(Path(sys.prefix).glob("lib/python3*/site-packages"))
    venv_before = sorted(os.listdir(venv_site))
    data = paths.data_dir()
    run_a = "run-a" + uuid.uuid4().hex[:6]
    out = _run(world, world["r1"], "a", run_a)
    place = Path(out["place"])

    assert out["verify"] == [], out["verify"]
    assert out["ready"], out["audit"]
    # The terminal installed both ways, and a later call imported them.
    assert out["seen"].split() == ["tinypkg-ok", "tinypkg2-ok"], out["seen"]
    # Haskap installed what the candidate declared, and the final check
    # imported all three.
    assert out["install"] == {"outcome": "installed", "detail": ""}, out["install"]
    assert out["check_passed"], out["check_summary"]
    # Each call had its own scratch home, kept in the run's own place.
    homes = [Path(h) for h in out["homes"]]
    assert homes[0] != homes[1] and all(h.parent == place / "scratch" for h in homes), homes
    assert (homes[0] / "kept.txt").read_text() == "planted\n"
    # Both agents were told how to install.
    assert out["told"] and all(out["told"]), out["told"]
    # What was installed is A's: in its folder, uv's cache there too, and
    # nowhere else: not Haskap's environment, not elsewhere in the data root.
    site = min((place / "venv").glob("lib/python3*/site-packages"))
    assert {f"{p}-1.0.dist-info" for p in PACKAGES} <= set(os.listdir(site))
    assert any((place / "cache").iterdir())
    assert sorted(os.listdir(venv_site)) == venv_before
    assert not (Path(sys.prefix) / "_wtest").exists()
    elsewhere = [f for f in _files(data) if "tinypkg" in f and not
                 (data / f).is_relative_to(place)]
    assert elsewhere == [], elsewhere
    # The index stand-in was asked, and only for what was installed.
    asked = {p.strip("/").split("/")[1] for p in world["index"].requests
             if p.startswith("/simple/")}
    assert asked == set(PACKAGES), world["index"].requests
    # On the record, by name: the environment, each call's packages, Haskap's install.
    ev = out["audit"]
    made = [e for e in ev if e["event"] == "run_python"]
    assert [e["outcome"] for e in made] == ["created"]
    changed = {e["by"]: e["added"] for e in ev if e["event"] == "run_python_changed"}
    assert changed["test_engineer"] == ["tinypkg2==1.0", "tinypkg==1.0"], changed
    assert "builder-a" not in changed        # it installed nothing
    assert changed["harness: declared dependencies"] == ["tinypkg3==1.0"], changed
    inst = [e for e in ev if e["event"] == "run_python_install"]
    assert [(e["tree"], e["requested"], e["outcome"]) for e in inst] == [
        ("candidate", ["tinypkg3"], "installed")]

    # Run B: its own environment, and nothing of A's.
    run_b = "run-b" + uuid.uuid4().hex[:6]
    out_b = _run(world, world["r2"], "b", run_b, extra_read={"a_env": str(place)})
    assert out_b["verify"] == [], out_b["verify"]
    assert out_b["envs_listing"] == [run_b], out_b["envs_listing"]
    assert out_b["reads"]["a_env"] == "FileNotFoundError"
    assert out_b["b_import"] != 0
    assert {f"{p}-1.0.dist-info" for p in PACKAGES} <= set(os.listdir(site)), "A's untouched"


# With no Python place (a spec turn, preflight, a run whose folder could not be
# made) nothing is made, the check and terminal environments are unchanged,
# and a call's scratch is a temporary folder removed on cleanup.
def test_without_a_place_a_run_has_no_environment_and_its_checks_run_as_before(monkeypatch,
                                                                              tmp_path):
    from harness.runtime import run_python

    monkeypatch.delenv(run_python.ENV, raising=False)
    assert run_python.ensure(None) is None
    env = {"PATH": "/usr/bin:/bin"}
    assert run_python.for_checks(env, tmp_path) == env
    assert run_python.terminal(env) == env
    scratch = run_python.call_scratch("ab" * 16)
    try:
        assert Path(scratch.name).is_dir() and not Path(scratch.name).is_relative_to(tmp_path)
    finally:
        scratch.cleanup()
    assert not Path(scratch.name).exists()


# confine.untrusted_environment drops a uv index URL that carries a password
# and keeps one that does not.
def test_an_index_url_carrying_a_password_never_reaches_untrusted_code():
    env = {"UV_DEFAULT_INDEX": "https://user:secret@mirror.example/simple", "PATH": "/bin"}
    assert "UV_DEFAULT_INDEX" not in confine.untrusted_environment(env)
    env["UV_DEFAULT_INDEX"] = "https://mirror.example/simple"
    assert confine.untrusted_environment(env)["UV_DEFAULT_INDEX"] == env["UV_DEFAULT_INDEX"]
