# tests/execution/test_candidate_environments.py
# Purpose: Checks that each candidate gets its own Python environment (harness.runtime.run_python)
#   that concurrent builders, reviewers, checks, resumes and the browser broker's launches keep apart.
# Used by: pytest (scripts/run_tests.py collects it).
# Uses real uv, the real confinement and a package index stand-in that serves two versions
# of one package (tests/support/pypi_standin.py), so nothing reaches PyPI. Candidates are
# built at the same time, so one builder pinning `vpkg==2.0` must not replace the
# `vpkg==1.0` another candidate's running suite uses. Held here:
#
# * each candidate's environment is made from the run's (what the test engineer installed
#   is in both), and its scripts run its own interpreter;
# * two builders pinning conflicting versions at the same time, one reinstalling while
#   the other's suite runs, each see their own version in their terminal and checks;
# * a reviewer's terminal uses the reviewed candidate's environment and cannot change it;
# * every check records the environment it ran on; an install after that marks it as from
#   an earlier package set (and one during it says so at once);
# * a resume finds the candidate's environment as it was, keeps a taken-up check's
#   recorded environment, and says when the set has changed since;
# * the application's launch, through the run's browser broker, starts on the candidate's
#   environment, and the broker refuses one the run does not have.

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.record import events
from harness.record.audit import AuditLog
from harness.record.checks import checking
from harness.runtime import confine, run_python, sandbox, toolchains, untrusted
from tests.support.pypi_standin import Index

pytestmark = pytest.mark.skipif(confine.abi() < 1 or toolchains.uv() is None,
                                reason="no Landlock or uv here")

VERSION = "import vpkg, sys; print(vpkg.__version__, sys.prefix)"


# Provides the run's Python environment for run `run-cenv` under tmp_path, made with
# run_python.ensure against an index stand-in serving vpkg 1.0 and 2.0 and tinypkg.
# Returns: dict with the environment folder (`place`), the run's AuditLog and tmp_path (`tmp`).
@pytest.fixture
def env(tmp_path, monkeypatch):
    place = tmp_path / "run-envs" / "run-cenv"
    for sub in ("venv", "cache", "scratch", "browsers"):
        (place / sub).mkdir(parents=True)
    monkeypatch.setenv(run_python.ENV, str(place))
    with Index(tmp_path / "index", ["vpkg==1.0", "vpkg==2.0", "tinypkg"]) as idx:
        monkeypatch.setenv("HASKAP_PYTHON_INDEX", idx.url)
        audit = AuditLog(tmp_path / "runs", "run-cenv")
        assert run_python.ensure(audit) is not None
        yield {"place": place, "audit": audit, "tmp": tmp_path}


# Returns: the audit log's decoded records, only those whose `event` is `name` when given.
def _events(audit, name=None) -> list[dict]:
    rows = [json.loads(x) for x in Path(audit.path).read_text().splitlines() if x.strip()]
    return [e for e in rows if name is None or e["event"] == name]


# Runs shell `cmd` confined as an agent's terminal is (confined_tools.terminal_env, as
# roles.build_agent configures it), for the environment currently in use.
# Returns: the CompletedProcess (5 minute timeout).
def _agent(cmd: str, work: Path, home: Path) -> subprocess.CompletedProcess:
    from harness.agents.confined_tools import terminal_env

    work.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    tenv = terminal_env([work], home)
    allowed = [Path(p) for p in tenv[confine.ENV_WRITE].split(os.pathsep) if p]
    # As the terminal's shell starts it: its places and network from tenv.
    argv = [sys.executable, *confine.PYTHON_FLAGS, str(confine.CONFINE_PY), "--from-env", "--",
            "/bin/sh", "-c", cmd]
    assert allowed
    return subprocess.run(argv, env={**os.environ, **tenv}, cwd=work, capture_output=True, text=True,
                          check=False, timeout=300)


# Runs `cmd` as a check runs the target's code (untrusted.run, kind TESTS, cwd read-only).
# Returns: the CompletedProcess.
def _check(cmd, cwd: Path) -> subprocess.CompletedProcess:
    return untrusted.run(cmd, kind=untrusted.TESTS, cwd=cwd, cwd_writable=False, timeout=300)


# Each candidate's environment is created from the run's, keeps the test engineer's install,
# holds its own vpkg version and runs its scripts on its own interpreter; the run's is unchanged.
def test_each_candidate_gets_its_own_environment_made_from_the_runs(env):
    tmp, audit, place = env["tmp"], env["audit"], env["place"]
    base = run_python.base()
    # What the test engineer installed, before any builder: in the run's own.
    got = _agent("pip install tinypkg", tmp / "te", tmp / "te-home")
    assert got.returncode == 0, got.stderr
    # A console script of the run's environment names its interpreter by path.
    tool = base.bin / "whereami"
    tool.write_text(f"#!{base.python}\nimport sys\nprint(sys.prefix)\n")
    tool.chmod(0o755)
    made_from = run_python.identity(base)

    for cid, version in (("candidate-a", "1.0"), ("candidate-b", "2.0")):
        rp = run_python.ensure_candidate(cid, audit)
        assert rp is not None and rp.place == place / "candidates" / cid
        with run_python.use(cid, writable=True):
            assert run_python.current() == rp
            got = _agent(f"pip install vpkg=={version}", tmp / cid, tmp / f"{cid}-home")
            assert got.returncode == 0, got.stderr
    seen = {}
    for cid in ("candidate-a", "candidate-b", None):
        with run_python.use(cid):
            r = _check(["python", "-c", VERSION + "; import tinypkg"], tmp)
            seen[cid] = (r.returncode, r.stdout.split()[:1])
            if cid:
                own = run_python.current()
                w = subprocess.run([str(own.bin / "whereami")], capture_output=True, text=True,
                                   check=False)
                assert w.stdout.strip() == str(own.venv), "its scripts run its own interpreter"
    assert seen["candidate-a"] == (0, ["1.0"]) and seen["candidate-b"] == (0, ["2.0"]), seen
    assert seen[None][0] != 0, "the run's own environment was not changed by either"

    made = [e for e in _events(audit, "run_python") if e["candidate_id"]]
    assert [(e["candidate_id"], e["outcome"]) for e in made] == [
        ("candidate-a", "created"), ("candidate-b", "created")]
    assert all(e["made_from"] == made_from for e in made)
    assert all(e["environment"]["packages"] == made_from["packages"] for e in made)
    assert made[0]["environment"]["env"] == "run-cenv/candidate-a"
    ids = {cid: run_python.identity(run_python.RunPython(place).candidate(cid))
           for cid in ("candidate-a", "candidate-b")}
    assert ids["candidate-a"]["packages"] != ids["candidate-b"]["packages"]


SUITE = '''import importlib.metadata as md
import time

import vpkg


def test_its_own_version_throughout():
    assert vpkg.__version__ == {want!r}
    time.sleep(3)          # the other candidate's builder installs meanwhile
    assert md.version("vpkg") == {want!r}
'''


# Two builders install conflicting vpkg versions at once and B reinstalls during A's suite:
# each terminal and suite sees its own version, and each check names its environment.
def test_two_builders_pinning_other_versions_at_once_each_check_their_own(env):
    tmp, audit = env["tmp"], env["audit"]
    trees = {}
    for cid, want in (("candidate-a", "1.0"), ("candidate-b", "2.0")):
        trees[cid] = tmp / f"{cid}-tree"
        trees[cid].mkdir()
        (trees[cid] / "test_version.py").write_text(SUITE.format(want=want))

    # Runs both builders concurrently. Returns: what each saw and when B reinstalled and each ended.
    async def main():
        installed = {c: asyncio.Event() for c in trees}
        suite_running = asyncio.Event()
        out = {}

        # One builder: installs its version, waits for the other's install, reads its version in its
        # terminal, (B only) reinstalls while A's suite runs, then runs its suite as a recorded check.
        async def builder(cid, version, other):
            with run_python.use(cid, writable=True):
                await asyncio.to_thread(run_python.ensure_candidate, cid, audit)
                got = await asyncio.to_thread(_agent, f"pip install vpkg=={version}",
                                              tmp / cid, tmp / f"{cid}-home")
                assert got.returncode == 0, got.stderr
                installed[cid].set()
                await installed[other].wait()
                seen = await asyncio.to_thread(_agent, "python -c '" + VERSION + "'",
                                               tmp / cid, tmp / f"{cid}-home")
                out[cid + ":terminal"] = seen.stdout.split()[:1]
                if cid == "candidate-b":
                    await suite_running.wait()
                    await asyncio.sleep(0.5)
                    again = await asyncio.to_thread(
                        _agent, f"pip install --reinstall vpkg=={version}", tmp / cid,
                        tmp / f"{cid}-home")
                    assert again.returncode == 0, again.stderr
                    out["b-reinstalled-at"] = time.monotonic()
                with checking(audit, "tests", ticket_id="T-1", round=1, candidate_id=cid) as c:
                    if cid == "candidate-a":
                        suite_running.set()
                    r = await asyncio.to_thread(
                        _check, "python -m pytest -q -p no:cacheprovider test_version.py",
                        trees[cid])
                    c.outcome = "passed" if r.returncode == 0 else "failed"
                    c.detail = (r.stdout + r.stderr)[-1500:]
                out[cid + ":suite"] = (c.outcome, c.detail)
                out[cid + ":ended-at"] = time.monotonic()

        await asyncio.gather(builder("candidate-a", "1.0", "candidate-b"),
                             builder("candidate-b", "2.0", "candidate-a"))
        return out

    out = asyncio.run(main())
    assert out["candidate-a:terminal"] == ["1.0"] and out["candidate-b:terminal"] == ["2.0"], out
    assert out["candidate-a:suite"][0] == "passed", out["candidate-a:suite"][1]
    assert out["candidate-b:suite"][0] == "passed", out["candidate-b:suite"][1]
    assert out["b-reinstalled-at"] < out["candidate-a:ended-at"], "B installed during A's suite"
    ended = {e["candidate_id"]: e for e in _events(audit, "check_ended")}
    assert ended["candidate-a"]["environment"]["env"] == "run-cenv/candidate-a"
    assert ended["candidate-b"]["environment"]["env"] == "run-cenv/candidate-b"
    assert ended["candidate-a"]["environment_after"] == {}, "A's set did not change under it"
    assert not _events(audit, "run_python_superseded")


# Editing an installed module in place in one candidate's environment leaves the other's copy
# unchanged: installs copy from the shared cache and never hard-link (UV_LINK_MODE).
def test_a_file_changed_in_place_in_one_environment_is_not_changed_in_another(env):
    tmp = env["tmp"]
    for cid in ("candidate-a", "candidate-b"):
        run_python.ensure_candidate(cid, env["audit"])
        with run_python.use(cid, writable=True):
            got = _agent("uv pip install tinypkg", tmp / cid, tmp / f"{cid}-home")
            assert got.returncode == 0, got.stderr
    with run_python.use("candidate-a", writable=True):
        got = _agent("printf 'VALUE = \"patched\"\\n' > \"$(python -c 'import tinypkg; "
                     "print(tinypkg.__file__)')\"", tmp / "candidate-a", tmp / "a-home")
        assert got.returncode == 0, got.stderr
    values = {}
    for cid in ("candidate-a", "candidate-b"):
        with run_python.use(cid):
            r = _check(["python", "-c", "import tinypkg; print(tinypkg.VALUE)"], tmp)
            values[cid] = r.stdout.strip()
    assert values == {"candidate-a": "patched", "candidate-b": "tinypkg-ok"}, values


# A reviewer's terminal sees the candidate's installed version, and its installs and writes
# leave the candidate's environment unchanged.
def test_a_reviewer_uses_the_candidates_environment_and_cannot_change_it(env):
    tmp = env["tmp"]
    run_python.ensure_candidate("candidate-a", env["audit"])
    with run_python.use("candidate-a", writable=True):
        assert _agent("pip install vpkg==1.0", tmp / "b", tmp / "b-home").returncode == 0
        before = run_python.identity()
    with run_python.use("candidate-a", writable=False):
        seen = _agent("python -c '" + VERSION + "'", tmp / "rev", tmp / "rev-home")
        assert seen.stdout.split()[:1] == ["1.0"], seen.stderr
        tried = _agent("pip install --reinstall vpkg==2.0; uv pip install vpkg==2.0; "
                       "touch \"$VIRTUAL_ENV/planted\"", tmp / "rev", tmp / "rev-home")
        assert run_python.identity() == before, tried.stdout + tried.stderr
        assert not (run_python.current().venv / "planted").exists()


# An install after a check records run_python_superseded once for that candidate's checks only,
# an install during a check marks it at once, and the run page reads both.
def test_a_later_install_marks_what_was_checked_on_the_earlier_package_set(env):
    from harness.ui import story

    tmp, audit = env["tmp"], env["audit"]
    for cid in ("candidate-a", "candidate-b"):
        run_python.ensure_candidate(cid, audit)
        with run_python.use(cid, writable=True):
            _agent("pip install vpkg==1.0", tmp / cid, tmp / f"{cid}-home")
            run_python.note_changes(audit, by=f"builder {cid}")
            with checking(audit, "tests", ticket_id="T-1", round=1, candidate_id=cid) as c:
                c.outcome = "passed"
    [a1] = [e for e in _events(audit, "check_ended") if e["candidate_id"] == "candidate-a"]
    # Round 2's builder of A changes A's environment.
    with run_python.use("candidate-a", writable=True):
        _agent("pip install vpkg==2.0", tmp / "candidate-a", tmp / "a-home")
        run_python.note_changes(audit, by="builder-a r2", stage="build")
    [said] = _events(audit, "run_python_superseded")
    assert said["by"] == "builder-a r2"
    assert said["environment"]["env"] == "run-cenv/candidate-a"
    assert said["environment"]["packages"] != a1["environment"]["packages"]
    assert [(x["check"], x["round"], x["candidate_id"], x["packages"]) for x in said["evidence"]] \
        == [("tests", 1, "candidate-a", a1["environment"]["packages"])], "B's is not touched"
    # Said once.
    with run_python.use("candidate-a"):
        run_python.note_changes(audit, by="again")
    assert len(_events(audit, "run_python_superseded")) == 1
    # A check during which its environment changes says so at once.
    with run_python.use("candidate-a", writable=True), \
            checking(audit, "efficacy", ticket_id="T-1", round=2, candidate_id="candidate-a") as c:
        _agent("pip install vpkg==1.0", tmp / "candidate-a", tmp / "a-home")
        c.outcome = "verified"
    eff = next(e for e in _events(audit, "check_ended") if e["check"] == "efficacy")
    assert eff["environment_after"] and \
        eff["environment_after"]["packages"] != eff["environment"]["packages"]
    later = _events(audit, "run_python_superseded")[-1]
    assert later["by"] == "the efficacy check, while it ran"
    assert [x["check"] for x in later["evidence"]] == ["efficacy"]
    # The run page reads it: those checks are from an earlier package set.
    typed = [events.parse(e) for e in _events(audit)
             if e["event"] in ("check_started", "check_ended", "run_python_superseded")]
    checks = story._checks(typed)
    assert checks[("tests", 1, "candidate-a", "")]["earlier_package_set"] is True
    from harness.ui import reader

    feed = [r for r in reader.activity(typed, []) if r["event"] == "run_python_superseded"]
    assert len(feed) == 2 and not any(r["mechanics"] for r in feed), feed
    assert checks[("tests", 1, "candidate-b", "")]["earlier_package_set"] is False
    assert checks[("efficacy", 2, "candidate-a", "")]["environment_changed"] is True


# A resume in a fresh process finds the candidate's environment as it was, a taken-up check
# keeps its recorded environment, and a later change marks it as from the earlier set.
def test_a_resume_finds_the_candidates_environment_and_keeps_what_its_checks_ran_on(env):
    from harness.record import taken_up

    tmp, audit = env["tmp"], env["audit"]
    run_python.ensure_candidate("candidate-a", audit)
    with run_python.use("candidate-a", writable=True):
        _agent("pip install vpkg==1.0", tmp / "a", tmp / "a-home")
        with checking(audit, "tests", ticket_id="T-1", round=1, candidate_id="candidate-a") as c:
            c.outcome = "passed"
        then = run_python.identity()
    origin = taken_up.Origin(Path(audit.path).parent)

    # Another process: nothing remembered but the folders.
    run_python._seen.clear()
    run_python._evidence.clear()
    resumed = AuditLog(tmp / "runs", "run-cenv-resumed")
    assert run_python.ensure(resumed) is not None
    run_python.ensure_candidate("candidate-a", resumed)
    [found] = [e for e in _events(resumed, "run_python") if e["candidate_id"]]
    assert found["outcome"] == "continued" and found["environment"] == then
    assert found["made_from"] == {}
    with run_python.use("candidate-a"):
        r = _check(["python", "-c", VERSION], tmp)
        assert r.stdout.split()[:1] == ["1.0"]
        ids = {"ticket_id": "T-1", "round": 1, "candidate_id": "candidate-a", "builder_id": None}
        taken_up.record(resumed, origin=origin, check="tests", outcome="passed", detail="",
                        ids=ids)
    [kept] = _events(resumed, "check_ended")
    assert kept["taken_up_from"] == "run-cenv" and kept["environment"] == then
    assert not _events(resumed, "run_python_superseded")

    # Had its environment changed since, the kept result is said to be from
    # the earlier package set (not attributed to the environment as it is).
    with run_python.use("candidate-a", writable=True):
        _agent("pip install vpkg==2.0", tmp / "a", tmp / "a-home")
        taken_up.record(resumed, origin=origin, check="tests", outcome="passed", detail="",
                        ids=ids)
    [said] = _events(resumed, "run_python_superseded")
    assert said["evidence"][0]["taken_up_from"] == "run-cenv"
    assert said["evidence"][0]["packages"] == then["packages"]


APP = '''import http.server, os, sys
import vpkg

SAID = f"vpkg {vpkg.__version__} {sys.prefix}"
print(SAID, flush=True)


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(SAID.encode())


http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
'''


# The browser broker, given the run's environment folder, starts each candidate's application
# on that candidate's environment from a launch naming the candidate (never a path), and
# refuses a candidate the run has no environment for.
@pytest.mark.skipif(not sandbox.available()[0], reason="no sandbox here")
def test_the_launch_starts_on_the_candidates_environment_through_the_broker(env, monkeypatch):
    import tempfile

    from harness.specialists import browser, launch

    tmp, audit = env["tmp"], env["audit"]
    own = Path(tempfile.mkdtemp(prefix="hx-"))
    monkeypatch.setenv("TMPDIR", str(own))
    monkeypatch.setattr(tempfile, "tempdir", None)
    for cid, version in (("candidate-a", "1.0"), ("candidate-b", "2.0")):
        run_python.ensure_candidate(cid, audit)
        with run_python.use(cid, writable=True):
            assert _agent(f"pip install vpkg=={version}", tmp / cid, tmp / f"{cid}-home") \
                .returncode == 0
    work = tmp / "work"
    trees = {}
    for cid in ("candidate-a", "candidate-b"):
        trees[cid] = work / cid
        trees[cid].mkdir(parents=True)
        (trees[cid] / "server.py").write_text(APP)
    broker = browser.Broker(own / "b.sock", [work], tmp / "runs" / "run-cenv",
                            python=env["place"])
    monkeypatch.setenv(browser.SOCKET_ENV, str(own / "b.sock"))
    try:
        said = {}
        for cid, tree in trees.items():
            with run_python.use(cid):
                app = launch.bind(launch.resolve(tree, {"services": [{
                    "name": "web", "runtime": "python", "argv": ["python", "server.py"],
                    "readiness_path": "/"}]}), revision="c" * 40, candidate_id=cid, round_no=1)
            assert app["environment"]["python"]["scope"] == cid
            # Started from a thread with no candidate of its own: the launch says which.
            got = browser.check_launch(tree, work / f"art-{cid}", app)
            assert got["ready"], got
            said[cid] = (work / f"art-{cid}" / "app-web.log").read_text().split()[:3]
        venvs = {c: str(run_python.base().candidate(c).venv) for c in trees}
        assert said == {"candidate-a": ["vpkg", "1.0", venvs["candidate-a"]],
                        "candidate-b": ["vpkg", "2.0", venvs["candidate-b"]]}, said
        bogus = {**app, "environment": {"python": {"env": "x", "scope": "candidate-z"}}}
        refused = browser.check_launch(trees["candidate-a"], work / "art-z", bogus)
        assert not refused["ready"] and "no environment for 'candidate-z'" in refused["error"]
    finally:
        broker.stop()
        import shutil

        shutil.rmtree(own, ignore_errors=True)


# A launch recorded on the run's environment (`<tree>`) still binds for a candidate's
# environment (`<tree>/<candidate>`) at the same revision; another candidate's, another
# tree's or another revision's never does.
def test_a_launch_recorded_on_the_run_s_environment_binds_for_its_candidates_on_resume():
    from harness.specialists import launch

    # Builds a recorded launch for environment `env` (with `scope` when given) at revision `rev`.
    def rec(env, scope="", rev="a" * 40):
        return {"revision": rev, "environment": {"python": {
            "env": env, **({"scope": scope} if scope else {})}}}

    here = rec("run-1/candidate-a", "candidate-a")
    assert launch.same_binding(rec("run-1"), here)
    assert launch.same_binding(rec("run-1/candidate-a", "candidate-a"), here)
    assert not launch.same_binding(rec("run-1/candidate-b", "candidate-b"), here)
    assert not launch.same_binding(rec("run-2"), here)
    assert not launch.same_binding(rec("run-1", rev="b" * 40), here)
