# tests/execution/test_dep_files_handoff.py
# Purpose: Checks how a hand-off rebuilds a candidate's environment from its dependency
#   files: a lockfile that does not lock a declared requirement blocks the hand-off, agreeing
#   files rebuild with pnpm files digested, and a composed run checks only the declared
#   dependency.
# Used by: pytest (scripts/run_tests.py collects it).
# Uses real uv, the package index stand-in on 127.0.0.1 (tests/support/pypi_standin.py),
# real run environments under a scratch folder and confined installs; nothing reaches
# PyPI. pnpm is not a pinned toolchain, so nothing here runs it: its lockfile is only
# read and digested, and its install command is checked at unit level
# (tests/review_gate/test_dependency_files.py).

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness.loop import dep_handoff
from harness.record.audit import AuditLog
from harness.runtime import confine, run_python, toolchains
from tests.execution.test_dep_handoff import _built, _events, _reconstruct, _repo
from tests.support.pypi_standin import Index

pytestmark = pytest.mark.skipif(confine.abi() < 1 or toolchains.uv() is None,
                                reason="no Landlock or uv here")

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "dependency_files"
LOCK = ('version = 1\nrequires-python = ">=3.11"\n\n[[package]]\nname = "app"\nversion = "0.2.0"\n'
        'source = {{ virtual = "." }}\ndependencies = [\n    {{ name = "vpkg" }},\n]\n\n'
        '[[package]]\nname = "vpkg"\nversion = "{v}"\nsource = {{ registry = "x" }}\n')


# Provides a run environment folder (named by run_python.ENV) with a ready interpreter, a
# package index stand-in serving vpkg 1.0/2.0, libpkg and helperpkg (set as
# HASKAP_PYTHON_INDEX) and the run's audit log.
# Returns: a dict with place, audit, tmp and index.
@pytest.fixture
def env(tmp_path, monkeypatch):
    place = tmp_path / "run-envs" / "run-deps"
    for sub in ("venv", "cache", "scratch", "browsers"):
        (place / sub).mkdir(parents=True)
    monkeypatch.setenv(run_python.ENV, str(place))
    with Index(tmp_path / "index", ["vpkg==1.0", "vpkg==2.0", "libpkg", "helperpkg"],
               requires={"libpkg": ["helperpkg"]}) as idx:
        monkeypatch.setenv("HASKAP_PYTHON_INDEX", idx.url)
        audit = AuditLog(tmp_path / "runs", "run-deps")
        assert run_python.ensure(audit) is not None
        yield {"place": place, "audit": audit, "tmp": tmp_path, "index": idx}


# A pyproject.toml requirement that uv.lock does not lock is reported in words, the
# environment is rebuilt from the lockfile's pins only, and the finding blocks the candidate.
def test_a_requirement_its_lockfile_does_not_lock_blocks_the_hand_off(env):
    pyproject = ('[project]\nname = "app"\nversion = "0.2.0"\n'
                 'dependencies = ["vpkg", "libpkg>=1"]\n')
    repo, sha = _repo(env["tmp"], {"pyproject.toml": pyproject, "uv.lock": LOCK.format(v="1.0"),
                                   "app.py": "import vpkg, libpkg\n"})
    _built(env, repo, sha)
    deps = _reconstruct(env, repo, sha)
    said = ("pyproject.toml declares libpkg, which uv.lock does not lock: the lockfile is out of "
            "date with pyproject.toml, and an environment rebuilt from it would not have it")
    assert deps["problems"] == [said] and deps["lock"] == "uv.lock"
    # Rebuilt from the lockfile's pins alone: libpkg was not resolved by guessing.
    [h] = _events(env["audit"], "dependency_handoff")
    assert h["problems"] == [said] and h["reconstructed"]["installed"] == {"vpkg": "1.0"}
    assert "cannot be rebuilt from its files: " + said in h["words"]
    sets = [e for e in _events(env["audit"], "dependency_set") if e["point"] == "handoff"]
    assert sets[-1]["problems"] == [said]
    found = dep_handoff.findings(deps)
    assert ("dependency_files", True) in [(d, b) for d, _s, b in found]
    detail = next(s for d, s, _b in found if d == "dependency_files")
    assert said in detail and "does not guess" in detail


# Dependency files that agree rebuild with no problem or finding, and the recorded set
# lists the pnpm lockfile, workspace file and package manifests.
def test_files_that_agree_rebuild_as_before_with_the_pnpm_files_digested(env):
    tree = {"pyproject.toml": ('[project]\nname = "app"\nversion = "0.3.0"\n'
                               'dependencies = ["vpkg"]\n'),
            "uv.lock": LOCK.format(v="2.0")}
    root = FIX / "pnpm" / "v9-workspace"
    tree |= {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file()}
    repo, sha = _repo(env["tmp"], tree)
    _built(env, repo, sha)
    deps = _reconstruct(env, repo, sha)
    assert (deps["problems"], deps["hidden"], deps["missing"]) == ([], [], [])
    assert not [d for d, _s, _b in dep_handoff.findings(deps)]
    [h] = [e for e in _events(env["audit"], "dependency_set") if e["point"] == "handoff"]
    assert h["installed"] == {"vpkg": "2.0"} and h["problems"] == []
    assert {"pnpm-lock.yaml", "pnpm-workspace.yaml", "apps/site/package.json",
            "packages/ui/package.json", "uv.lock", "pyproject.toml"} <= set(h["manifests"])


# In a composed run (long-horizon, quality-refinement, independent-review) whose last
# increment bumps the version and declares vpkg pinned in uv.lock, every dependency check
# is asked about vpkg alone, the hand-off rebuilds it with no problem, and the run reaches
# awaiting approval. Stand-in agents, real run environment.
def test_a_composed_run_asks_about_the_declared_dependency_never_the_version(env):
    import asyncio
    from types import SimpleNamespace

    from harness.decide import ticket_doc
    from harness.decide.checks import deps as deps_mod
    from harness.loop import engine as le
    from harness.pipeline import DependencyAssessment
    from tests.support import handoff_world as hw
    from tests.support import loop_world as lw

    ids = ["long-horizon", "quality-refinement", "independent-review"]
    tmp = env["tmp"]
    repo = lw.make_repo(tmp, hw.repo_files())
    asked: list = []

    # Builds the last increment: the milestone's change plus README v2, a version bump, vpkg
    # declared in pyproject.toml and a uv.lock pinning vpkg 1.0.
    def last_increment(wt, req):
        hw.by_milestone(wt, req)
        (wt / "README.md").write_text(hw.README_V2)
        py = wt / "pyproject.toml"
        py.write_text(py.read_text().replace('version = "0.1.0"', 'version = "0.2.0"')
                      .replace("dependencies = []", 'dependencies = ["vpkg==1.0"]'))
        (wt / "uv.lock").write_text(LOCK.format(v="1.0").replace('"app"', '"notes-cli"'))

    # Stand-in dependency check: records the dependency changes it was asked about and
    # approves them.
    async def dependency_check(diff):
        asked.append(sorted((c.name, c.spec, c.added)
                            for c in deps_mod.extract_dependency_changes(diff.patch)))
        return DependencyAssessment(approved=True, risk="low")

    agents = lw.Standin(repo, calls={"plan": [hw.milestones()], "score": [hw.evaluation(8)],
                                     "confirm": [hw.evaluation(8.5)]},
                        builds={"increment": [hw.by_milestone, hw.by_milestone, last_increment],
                                "revise": [lambda wt, req: (wt / "README.md").write_text(
                                    hw.README_V2 + "\n")]})
    runs = tmp / "runs"
    log = lw.audit_for(runs, "run-df1")
    agents.run_dir = runs / "run-df1"

    from harness.loop import judge as judge_mod

    stages = SimpleNamespace(review=object(), dependency_check=dependency_check)

    # Wraps the real judge: on the final call it also runs the judge's dependency check on
    # the loop's candidate, then marks the gate passed.
    async def judge(**kw):
        v = await judge_mod.judge(**{**kw, "final": False})
        if kw["final"]:
            # The final checks' dependency check, on the loop's own candidate
            # (its recorded change and its committed tree), as the judge runs it.
            await judge_mod._dependency_check(judge_mod.as_build(kw["outcome"]), kw["ticket"],
                                              stages, {"_details": {}}, kw["audit"],
                                              kw["round_no"])
            v.gate_passed = True
        return v

    t, _ = ticket_doc.parse(hw.TICKET.replace(
        "- C1: No third-party dependencies: pyproject.toml's dependencies stay empty.\n", ""))
    out = asyncio.run(le.run(
        ticket=t, config=lw.Config(repo), config_path=tmp / "c.yaml",
        stages=stages, audit=log,
        run_id="run-df1", agents=agents, phases=hw.phases(ids), run_limits=hw.run_bounds(ids),
        judge_fn=judge))
    assert out.status == "awaiting_approval", out
    rows = _events(log)
    [h] = [e for e in rows if e["event"] == "dependency_handoff"]
    assert (h["problems"], h["hidden"], h["missing"]) == ([], [], [])
    assert h["reconstructed"]["lock"] == "uv.lock"
    assert h["reconstructed"]["installed"] == {"vpkg": "1.0"}
    assert asked and all(a == [("vpkg", "==1.0", True)] for a in asked if a), asked
    checks = [e for e in rows if e["event"] == "dependency_check"]
    assert checks and all(c["specs"] == ["added vpkg ==1.0 (pyproject.toml)"] for c in checks)
    assert not [e for e in rows if e["event"] == "ledger_finding"
                and e["detector"] in ("dependency_files", "hidden_dependency")]
    shutil.rmtree(tmp / "trees", ignore_errors=True)
