# tests/execution/test_dep_handoff.py
# Purpose: Checks how Python dependencies cross from one workflow of a run to the next: the handed
#   candidate's environment is rebuilt from its tree, and hidden dependencies, version drift and
#   missing packages are named; also lockfile pin parsing.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_dep_files_handoff.py
#   imports _built, _events, _reconstruct and _repo.
# Uses real uv, real environments under a scratch run folder, confined installs and the package
# index stand-in on 127.0.0.1 (tests/support/pypi_standin.py: vpkg 1.0 and 2.0, libpkg which
# requires helperpkg). Nothing reaches PyPI. A later workflow's environment is made from the
# run's base environment and the handed tree's manifests and lockfiles, never copied from the
# earlier workflow's, so a package an earlier builder installed without declaring it is not there.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.loop import dep_handoff
from harness.record.audit import AuditLog
from harness.runtime import confine, dep_set, run_python, toolchains, untrusted
from tests.support.pypi_standin import Index

# The whole module needs Landlock and uv.
pytestmark = pytest.mark.skipif(confine.abi() < 1 or toolchains.uv() is None,
                                reason="no Landlock or uv here")

# Program that prints the importable vpkg version.
VERSION = "import vpkg; print(vpkg.__version__)"


# Provides a run's Python environment folder (set as HASKAP_RUN_PYTHON), a running package
#   index stand-in (HASKAP_PYTHON_INDEX) and an AuditLog for run-deps, with the run's base
#   environment made. Yields {place, audit, tmp, index}.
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


# Returns the audit log's records, only those of event name when name is given.
def _events(audit, name=None) -> list[dict]:
    rows = [json.loads(x) for x in Path(audit.path).read_text().splitlines() if x.strip()]
    return [e for e in rows if name is None or e["event"] == name]


# Creates a git repository at tmp/repo with files committed on main.
# Returns: (repo path, commit sha).
def _repo(tmp: Path, files: dict[str, str]) -> tuple[Path, str]:
    repo = tmp / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.org", "-c", "user.name=t",
                    "commit", "-q", "-m", "c"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                         text=True, check=True).stdout.strip()
    return repo, sha


# Installs spec into candidate cid's environment the way a builder's terminal `pip install`
#   does (uv pip, confined as an install), without declaring it anywhere.
def _install_by_hand(cid: str, spec: str) -> None:
    rp = run_python.ensure_candidate(cid)
    uv = toolchains.uv()
    from harness.runtime import python_index

    index = python_index.settings().index
    got = untrusted.run([str(uv), "pip", "install", "--python", str(rp.python), "--cache-dir",
                         str(rp.cache), "--default-index", index, spec],
                        kind=untrusted.INSTALLS, cwd=rp.place, writable=rp.writable(),
                        cwd_writable=False, timeout=300)
    assert got.returncode == 0, got.stderr


# Simulates an upstream build of sha in cid's environment: installs what the exported tree
#   declares, then each by_hand spec, and records the build's dependency set.
# Returns: the dep_handoff.note_build record.
def _built(env, repo, sha, cid="candidate-a", by_hand=()):
    tree = env["tmp"] / "trees" / sha[:12]
    if not tree.exists():
        from harness.runtime import git_ops

        git_ops.export_tree(repo / ".git", sha, tree)
    run_python.ensure_candidate(cid, env["audit"])
    with run_python.use(cid, writable=True):
        run_python.install_declared(tree, env["audit"], tree_kind="candidate", candidate_id=cid)
        for spec in by_hand:
            _install_by_hand(cid, spec)
        return dep_handoff.note_build(tree, env["audit"], ticket_id="T-1", round_no=1,
                                      candidate_id=cid, commit=sha)


# Returns a hand-off record from the long-horizon workflow naming candidate cid at sha.
def _handed(sha, cid="c1-increment"):
    return {"from": {"blueprint": "long-horizon", "index": 0, "name": "Long-horizon project"},
            "candidate": {"candidate_id": cid, "commit": sha}}


# Runs dep_handoff.reconstruct for the hand-off of sha into phase (a quality-refinement
#   workflow), inside that phase's environment namespace.
# Returns: the reconstruct result.
def _reconstruct(env, repo, sha, *, phase=1, cid="c1-increment"):
    with run_python.namespace(dep_handoff.namespace_of(phase)):
        return dep_handoff.reconstruct(_handed(sha, cid), run_dir=env["tmp"] / "runs" / "run-deps",
                                       repo=repo, dirs=[env["tmp"] / "runs" / "run-deps"],
                                       audit=env["audit"], ticket_id="T-1", to_phase=phase,
                                       to_blueprint="quality-refinement")


# Runs VERSION in candidate cid's environment of phase, confined as a test run.
# Returns: the completed process.
def _imports(cid: str, phase: int) -> subprocess.CompletedProcess:
    with run_python.namespace(dep_handoff.namespace_of(phase)), run_python.use(cid):
        return untrusted.run(["python", "-c", VERSION], kind=untrusted.TESTS, cwd=Path("/"),
                             cwd_writable=False,
                             timeout=120)


# A package installed by hand upstream and declared nowhere is missing from the rebuilt
#   environment, is recorded as a hidden dependency, and blocks the handed candidate.
def test_an_undeclared_package_installed_upstream_is_a_hidden_dependency_downstream(env):
    repo, sha = _repo(env["tmp"], {"app.py": "import vpkg\n"})
    built = _built(env, repo, sha, by_hand=["vpkg==1.0"])
    # The build's own record says it: installed for it, declared nowhere.
    assert built["undeclared"] == ["vpkg==1.0"] and built["declared"] == []
    deps = _reconstruct(env, repo, sha)
    assert deps["hidden"] == ["vpkg==1.0"] and deps["upstream_known"]
    assert "hidden dependency vpkg==1.0" in deps["words"]
    # Rebuilt from the tree, in the later workflow's own environment (made
    # from the run's own, never copied from the upstream builder's): the
    # import fails visibly there, where upstream it worked by accident.
    assert _imports("candidate-a", 0).returncode == 0
    assert _imports("c1-increment", 1).returncode != 0
    made = [e for e in _events(env["audit"], "run_python") if e.get("candidate_id") == "c1-increment"]
    assert made and made[0]["environment"]["env"].endswith("/c1-increment.p1")
    assert made[0]["made_from"]["packages"] == run_python.identity(run_python.base())["packages"]
    [h] = _events(env["audit"], "dependency_handoff")
    assert (h["hidden"], h["to_blueprint"], h["commit"]) == (["vpkg==1.0"], "quality-refinement", sha)
    assert h["upstream"]["installed"] == {"vpkg": "1.0"} and h["reconstructed"]["installed"] == {}
    # A hidden dependency blocks the handed candidate until a version declares it.
    [(det, said, blocking)] = dep_handoff.findings(deps)
    assert det == "hidden_dependency" and blocking and "vpkg==1.0" in said


# The same candidate id in a later namespace gets a fresh environment without the earlier
#   workflow's installs.
def test_a_later_builder_never_gets_the_earlier_workflows_environment(env):
    repo, sha = _repo(env["tmp"], {"app.py": "import vpkg\n"})
    _built(env, repo, sha, by_hand=["vpkg==2.0"])
    with run_python.namespace("p1"):
        rp = run_python.ensure_candidate("candidate-a", env["audit"])
        assert rp.place.name == "candidate-a.p1"
    assert "vpkg" not in run_python.packages(rp)
    assert run_python.packages(run_python.RunPython(env["place"]).candidate("candidate-a")) == {
        "vpkg": "2.0"}


# With pyproject asking for any vpkg and uv.lock pinning 1.0, each rebuild, in a fresh
#   environment, installs the pin rather than the newest version, and both hold the same set.
def test_a_lockfile_rebuilds_the_same_set_every_time(env):
    lock = ('version = 1\n[[package]]\nname = "app"\nversion = "0.1"\nsource = { virtual = "." }\n'
            '[[package]]\nname = "vpkg"\nversion = "1.0"\nsource = { registry = "x" }\n')
    repo, sha = _repo(env["tmp"], {"pyproject.toml": '[project]\nname = "app"\nversion = "0.1"\n'
                                                    'dependencies = ["vpkg"]\n',
                                   "uv.lock": lock, "app.py": "import vpkg\n"})
    _built(env, repo, sha, by_hand=[])
    first = _reconstruct(env, repo, sha, phase=1)
    second = _reconstruct(env, repo, sha, phase=2)
    assert first["lock"] == second["lock"] == "uv.lock"
    assert (first["hidden"], first["drift"], first["missing"]) == ([], [], [])
    sets = [e for e in _events(env["audit"], "dependency_set") if e["point"] == "handoff"]
    assert [s["installed"] for s in sets] == [{"vpkg": "1.0"}, {"vpkg": "1.0"}]
    assert sets[0]["sha256"] == sets[1]["sha256"] and set(sets[0]["manifests"]) == {
        "pyproject.toml", "uv.lock"}
    ids = [e["reconstructed"]["environment"]["packages"]
           for e in _events(env["audit"], "dependency_handoff")]
    assert ids[0] == ids[1], "the same tree rebuilds the same package set"
    assert _imports("c1-increment", 1).stdout.strip() == "1.0"
    installs = [e for e in _events(env["audit"], "run_python_install") if e["tree"] == "handoff"]
    assert installs and all("uv.lock" in e["manifests"] for e in installs)


# An unpinned requirement that rebuilds at another version is non-blocking version drift.
def test_an_unpinned_requirement_that_moves_is_version_drift(env):
    repo, sha = _repo(env["tmp"], {"requirements.txt": "vpkg\n", "app.py": "import vpkg\n"})
    # Upstream had 1.0 (installed when the index had only that, say); the
    # tree pins nothing, so the rebuild resolves the newest.
    _built(env, repo, sha, by_hand=["vpkg==1.0"])
    deps = _reconstruct(env, repo, sha)
    assert deps["drift"] == ["vpkg 1.0->2.0"] and deps["hidden"] == [] and deps["missing"] == []
    [(det, said, blocking)] = dep_handoff.findings(deps)
    assert det == "dependency_drift" and not blocking and "pin it in a lockfile" in said


# A declared package the index does not have is reported missing and blocks the candidate.
def test_a_declared_package_that_cannot_be_installed_is_missing(env):
    repo, sha = _repo(env["tmp"], {"requirements.txt": "nosuchpkg\n"})
    deps = _reconstruct(env, repo, sha)
    assert deps["outcome"] == "failed" and deps["missing"] == ["nosuchpkg"]
    assert not deps["upstream_known"]
    assert any(d == "hidden_dependency" and b for d, _s, b in dep_handoff.findings(deps))


# A declared package's own requirements count as declared, so nothing is undeclared or hidden.
def test_what_a_declared_package_requires_is_not_undeclared(env):
    repo, sha = _repo(env["tmp"], {"requirements.txt": "libpkg\n"})
    built = _built(env, repo, sha)
    assert set(built["installed"]) == {"libpkg", "helperpkg"} and built["undeclared"] == []
    deps = _reconstruct(env, repo, sha)
    assert (deps["hidden"], deps["drift"], deps["missing"]) == ([], [], [])
    assert "the same set it was built with" in deps["words"]


# A second reconstruct with nothing cached in memory continues the rebuilt environment with
#   the same packages instead of creating a new one.
def test_a_resume_finds_the_rebuilt_environment_as_it_was(env):
    repo, sha = _repo(env["tmp"], {"requirements.txt": "vpkg==1.0\n"})
    _built(env, repo, sha)
    _reconstruct(env, repo, sha)
    before = [e["reconstructed"]["environment"] for e in _events(env["audit"], "dependency_handoff")]
    run_python._installed.clear()            # a new process: nothing known in memory
    _reconstruct(env, repo, sha)
    after = [e["reconstructed"]["environment"] for e in _events(env["audit"], "dependency_handoff")]
    assert after[0]["packages"] == after[1]["packages"] == before[0]["packages"]
    outcomes = [e["outcome"] for e in _events(env["audit"], "run_python")
                if e.get("candidate_id") == "c1-increment"]
    assert outcomes == ["created", "continued"]


# poetry.lock, Pipfile.lock and pylock.toml each yield their exact pins (names normalised, a
#   local directory package skipped), and count among the dependency files.
@pytest.mark.parametrize("name,text,want", [
    ("poetry.lock", ('[[package]]\nname = "Vpkg"\nversion = "1.0"\n[[package]]\nname = "lib_pkg"\n'
                     'version = "2.1"\n'), ["lib-pkg==2.1", "vpkg==1.0"]),
    ("Pipfile.lock", json.dumps({"default": {"vpkg": {"version": "==1.0"}},
                                 "develop": {"pytest": {"version": "==8.0"}}}),
     ["pytest==8.0", "vpkg==1.0"]),
    ("pylock.toml", ('lock-version = "1.0"\n[[packages]]\nname = "vpkg"\nversion = "2.0"\n'
                     '[[packages]]\nname = "me"\nversion = "0"\n[packages.directory]\npath = "."\n'),
     ["vpkg==2.0"]),
])
def test_each_python_lockfile_gives_its_exact_pins(tmp_path, name, text, want):
    (tmp_path / name).write_text(text)
    assert dep_set.lock_pins(tmp_path) == (name, want)
    assert dep_set.files(tmp_path)[name] and dep_set.digest(dep_set.files(tmp_path))


# A locked package name that looks like an option, or a version with extra text, gives no
# pins.
def test_a_pin_that_could_be_an_option_is_never_passed(tmp_path):
    (tmp_path / "poetry.lock").write_text('[[package]]\nname = "--index-url"\nversion = "1"\n'
                                          '[[package]]\nname = "ok"\nversion = "1; rm -rf"\n')
    assert dep_set.lock_pins(tmp_path) == ("", [])


# ------------------------------------------------------------------ a composed run

# In a composed [long-horizon, quality-refinement] run on stand-in agents, the hand-off rebuild
#   names the hidden vpkg, the adopted version fails, the producer is told, and the revision
#   that declares vpkg is verified; with by_hand_first, a revision that installs it by hand again
#   is blocked as well.
@pytest.mark.parametrize("by_hand_first", [False, True])
def test_a_composed_run_blocks_the_hidden_dependency_until_a_version_declares_it(env, by_hand_first):
    import asyncio
    from types import SimpleNamespace

    from harness.decide import ticket_doc
    from harness.loop import engine as le
    from harness.loop import state
    from harness.runtime import git_ops
    from tests.support import handoff_world as hw
    from tests.support import loop_world as lw

    ids = ["long-horizon", "quality-refinement", "independent-review"]
    tmp = env["tmp"]
    repo = lw.make_repo(tmp, hw.repo_files())
    briefs: list[str] = []

    # Stand-in agents whose builder installs vpkg by hand and declares it nowhere, recording each
    #   build's dependency set.
    class Upstream(lw.Standin):
        # Builds as the stand-in does; after an increment build installs vpkg by hand when absent, and
        #   with by_hand_first does so again in the p1 namespace on the first revision.
        # Returns: the stand-in's build output.
        async def build(self, req):
            out = await super().build(req)
            if req.state == "revise" and out.commit and by_hand_first and len(briefs) == 1:
                # The first revision installs it by hand again, declaring nothing:
                # its build's set says so (as sdk_stages records it).
                tree = tmp / "trees" / out.commit[:12]
                git_ops.export_tree(repo / ".git", out.commit, tree)
                with run_python.namespace("p1"), run_python.use("candidate-a", writable=True):
                    run_python.ensure_candidate("candidate-a", log)
                    _install_by_hand("candidate-a", "vpkg==1.0")
                    dep_handoff.note_build(tree, log, ticket_id="T-NOTES", round_no=out.round or 1,
                                           candidate_id="candidate-a", commit=out.commit)
            if req.state == "increment" and out.commit:
                tree = tmp / "trees" / out.commit[:12]
                git_ops.export_tree(repo / ".git", out.commit, tree)
                run_python.ensure_candidate("candidate-a", log)
                with run_python.use("candidate-a", writable=True):
                    if "vpkg" not in run_python.packages(run_python.current()):
                        _install_by_hand("candidate-a", "vpkg==1.0")
                    dep_handoff.note_build(tree, log, ticket_id="T-NOTES", round_no=out.round or 1,
                                           candidate_id="candidate-a", commit=out.commit)
            return out

    # Final increment build: the milestone's files plus the README that already documents them.
    def last_increment(wt, req):
        hw.by_milestone(wt, req)
        (wt / "README.md").write_text(hw.README_V2)      # the README already documents it

    # Revision that declares vpkg==1.0 in requirements.txt; records the brief it was given.
    def declares(wt, req):
        briefs.append(req.brief)
        (wt / "requirements.txt").write_text("vpkg==1.0\n")

    # Revision that changes only the README, declaring nothing; records the brief it was given.
    def by_hand(wt, req):
        briefs.append(req.brief)
        (wt / "README.md").write_text(hw.README_V2 + "\n")      # a change, declaring nothing

    agents = Upstream(repo, calls={"plan": [hw.milestones()],
                                   "score": [hw.evaluation(8)], "confirm": [hw.evaluation(8.5)]},
                      builds={"increment": [hw.by_milestone, hw.by_milestone, last_increment],
                              "revise": [by_hand, declares] if by_hand_first else [declares]})
    runs = tmp / "runs"
    log = lw.audit_for(runs, "run-dc1")
    agents.run_dir = runs / "run-dc1"
    seen: list = []

    from harness.loop.judge import judge as real

    # Records (candidate, final) and judges with the real judge as non-final; a final judgement
    #   is then marked gate-passed.
    async def judge(**kw):
        seen.append((kw["outcome"].candidate_id, kw["final"]))
        v = await real(**{**kw, "final": False})
        if kw["final"]:
            v.gate_passed = True
        return v

    # The fixture's "no third-party dependencies" constraint would refuse the
    # declaration itself (it does: the change adds to requirements.txt).
    t, _ = ticket_doc.parse(hw.TICKET.replace(
        "- C1: No third-party dependencies: pyproject.toml's dependencies stay empty.\n", ""))
    out = asyncio.run(le.run(
        ticket=t, config=lw.Config(repo), config_path=tmp / "c.yaml",
        stages=SimpleNamespace(review=object()), audit=log, run_id="run-dc1", agents=agents,
        phases=hw.phases(ids), run_limits=hw.run_bounds(ids), judge_fn=judge))
    assert out.status == "awaiting_approval", out
    rows = _events(log)
    names = [e["event"] for e in rows]
    # Rebuilt and compared at the hand-off, before the later loop starts.
    assert names.index("dependency_handoff") < [i for i, n in enumerate(names)
                                                if n == "loop_started"][1]
    [h] = [e for e in rows if e["event"] == "dependency_handoff"]
    handed = next(e for e in rows if e["event"] == "loop_handoff")
    assert h["hidden"] == ["vpkg==1.0"] and h["candidate_id"] == handed["candidate_id"]
    assert h["reconstructed"]["environment"]["env"].endswith(f"/{handed['candidate_id']}.p1")
    builds = [e for e in rows if e["event"] == "dependency_set" and e["point"] == "build"]
    assert builds and all(b["undeclared"] == ["vpkg==1.0"] for b in builds)
    # The adopted version is blocked by it, and goes back with the words.
    f = [e for e in rows if e["event"] == "ledger_finding" and e["detector"] == "hidden_dependency"]
    assert f and f[0]["blocking"] and "vpkg==1.0" in f[0]["detail"]
    assert any("Hidden dependency: vpkg==1.0" in b for b in briefs), briefs
    down = None
    for v in reversed(state.versions(runs / "run-dc1")):
        doc = state.read(runs / "run-dc1", v["version"])
        if doc["workflow"]["blueprint"] == "quality-refinement":
            down = doc
            break
    adopted, declared = down["candidates"][0], down["candidates"][-1]
    assert adopted["adopted_from"]["candidate_id"] == handed["candidate_id"]
    middle = down["candidates"][1:-1]
    assert [c for c, final in seen if final] == [adopted["candidate_id"],
                                                 *[c["candidate_id"] for c in middle],
                                                 declared["candidate_id"]]
    assert adopted["outcome"] == "failed" and declared["outcome"] == "verified"
    if by_hand_first:
        # Installed by hand again and still declared nowhere: blocked as well.
        [again] = middle
        assert again["outcome"] == "failed"
        still = [e for e in rows if e["event"] == "ledger_finding"
                 and e["detail"].startswith("Hidden dependency still not declared: vpkg==1.0")]
        assert still and still[0]["blocking"]
    assert down["handoff"]["dependencies"]["hidden"] == ["vpkg==1.0"]
