# tests/ui/test_resume_from_page.py
# Purpose: Checks resuming a paused run from the run page: the run's own repository, a
#   child that exits early, and an approved resume that never began.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every resume or continuation the page starts targets the repository the run was made
# from (its working_copy record), not the UI's current target: a UI restarted on another
# repository still resumes the run against its own.
# A child that exits before writing its record has what it printed on stderr kept (in a
# file beside its control record, bounded and redacted) and shown on the run page.
# An approved continuation that never began (its child exited first, or the UI
# restarted) is not a dead end: the page offers to start the approved resume again, one
# at a time, with the approval still applied only once by compare-and-set, or to
# withdraw it, which leaves the checkpoint undecided.
# The records are simulated (tests/support/fix_world.py) and the child is a stand-in
# that prints the supervisor's refusal and exits 2; no run, model or provider.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled STAND-IN).

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.record import checkpoints
from tests.support import fix_world as fw
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

RUN = "run-fix-planlim"
SECRET = "Authorization: Bearer abcd1234efgh5678ijkl9012"
SHOTS = shots_folder("resume-from-page")
browser = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# Creates an empty git repository at `path`.
# Returns: the path.
def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


# A UI server in this process over a simulated plan-limit run made from one repository,
# targeting another repository as if restarted on it, with its child spawn replaced by a
# stand-in; shuts the server down afterwards.
# Returns: a dict with the base URL, runs root, server state, spawned argv list, both
# repositories, the stand-in's `behaviour` (exit code, hold seconds) and a signed-in
# session.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    made_from = _repo(tmp_path / "practice" / "notes-webapp")
    current = _repo(tmp_path / "practice" / "another-app")
    data = tmp_path / "ui"
    root = data / "runs"
    fw.plan_limit_run(root, RUN, made_from)
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    # The UI as restarted on another repository than the run's.
    state.target_override = current
    spawned: list[list[str]] = []
    behaviour = {"exit": 2, "hold": 0.0}

    # Stand-in child spawn: records argv, then runs a Python child that waits `hold`
    # seconds, prints SECRET and the supervisor's wrong-repository refusal on stderr,
    # and exits with `exit`.
    def spawn(argv, **kw):
        # SECRET is printed so the tests can check the page never shows it.
        spawned.append(list(argv))
        code = (f"import sys, time; time.sleep({behaviour['hold']});"
                f" sys.stderr.write({SECRET!r} + '\\n');"
                " sys.stderr.write('run " + RUN + " was made from X; resume it with that repository"
                " as the target\\n');"
                f" sys.exit({behaviour['exit']})")
        return subprocess.Popen([sys.executable, "-c", code], **kw)

    state.spawn = spawn
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "root": root, "state": state, "spawned": spawned, "made_from": made_from,
               "current": current, "behaviour": behaviour, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# POSTs `body` as JSON to `path` with the signed-in session.
# Returns: the decoded JSON reply.
def _post(served, path, body):
    from tests.support import github_world as gw

    return gw.post({"base": served["base"], "session": served["session"]}, path, body)[1]


# GETs `path` with the signed-in session.
# Returns: (status, decoded JSON), including for HTTP errors.
def _get(served, path):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(served["base"] + path, headers={"X-Haskap-Session": served["session"]})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# Waits up to about 5 seconds for the started run's process to have exited.
# Errors: AssertionError when it has not.
def _exited(served, run_id: str) -> None:
    for _ in range(100):
        st = served["state"].process_state(run_id)
        if st.get("exited"):
            return
        time.sleep(0.05)
    raise AssertionError("the stand-in child did not exit")


# Returns the value after --repo in `argv`, or "" when there is none.
def _repo_of(argv: list[str]) -> str:
    return argv[argv.index("--repo") + 1] if "--repo" in argv else ""


# A plain resume and an approved continuation both pass the run's own repository as
# --repo, never the UI's current target; the continuation carries its approval and
# approves the checkpoint.
def test_page_resumes_target_the_runs_own_repository(served):
    run = served["root"] / RUN
    got = served["state"].resume_run(RUN, request_id="req-plain-resume-1")
    assert got["started"], got
    assert _repo_of(served["spawned"][-1]) == str(served["made_from"]), served["spawned"][-1]
    assert str(served["current"]) not in served["spawned"][-1]
    _exited(served, got["run_id"])
    done = _post(served, f"/api/run/{RUN}/continuation", {"action": "retry", "key": "k-approve-0001"})
    assert done["ok"] and done["started"], done
    argv = served["spawned"][-1]
    assert _repo_of(argv) == str(served["made_from"])
    assert argv[argv.index("--budget-approval") + 1] == done["decision"]["approval_id"]
    assert checkpoints.state_of(run, done["decision"]["checkpoint_id"])["state"] == "approved"


# A child that exits before writing its record shows its exit code and what it printed,
# redacted, on its own page and on the paused run's page.
def test_a_child_that_exits_first_says_what_it_printed(served):
    done = _post(served, f"/api/run/{RUN}/continuation", {"action": "retry", "key": "k-approve-0002"})
    new = done["run_id"]
    _exited(served, new)
    status, page = _get(served, f"/api/run/{new}/live")
    assert status == 404 and "exited (code 2) before writing its record" in page["error"], page
    assert "resume it with that repository as the target" in page["printed"]
    assert "abcd1234efgh5678ijkl9012" not in json.dumps(page), "redacted"
    # The paused run's own page says it too, beside the approved resume.
    status, lv = _get(served, f"/api/run/{RUN}/live")
    child = lv["continuation"]["resume_child"]
    assert child["state"] == "exited" and child["exit_code"] == 2 and child["run_id"] == new
    assert "resume it with that repository" in child["stderr"] and "abcd1234efgh" not in child["stderr"]


# After a simulated UI restart, an approved resume that never began starts again under
# the same approval, once at a time; it can be withdrawn only when not running, which
# leaves the checkpoint undecided, and an approval never applies twice.
def test_an_approved_resume_that_never_began_starts_again_once_or_is_withdrawn(served):
    run = served["root"] / RUN
    first = _post(served, f"/api/run/{RUN}/continuation", {"action": "retry", "key": "k-approve-0003"})
    approval = first["decision"]["approval_id"]
    _exited(served, first["run_id"])
    # The UI restarted: nothing of the first child is known here any more.
    with served["state"]._lock:
        served["state"]._requests.clear()
        served["state"].started.clear()
    _status, lv = _get(served, f"/api/run/{RUN}/live")
    assert lv["continuation"]["next"] == "resuming" and lv["continuation"]["resume_child"] == {"state": "none"}
    # Started again: the same approval, a new run; while it runs, a second press gets that one.
    served["behaviour"]["hold"] = 3.0
    again = _post(served, f"/api/run/{RUN}/continuation", {"action": "retry", "key": "k-again-0004"})
    assert again["ok"] and again["started"] and again["already"], again
    assert again["decision"]["approval_id"] == approval and again["run_id"] != first["run_id"]
    dup = _post(served, f"/api/run/{RUN}/continuation", {"action": "retry", "key": "k-again-0005"})
    assert dup.get("duplicate") and dup["run_id"] == again["run_id"], dup
    # Not withdrawn while it runs.
    refused = _post(served, f"/api/run/{RUN}/continuation",
                    {"action": "withdraw", "approval_id": approval, "key": "k-withdraw-0006"})
    assert refused["ok"] is False and "running" in refused["error"]
    _exited(served, again["run_id"])
    # Ended without applying it: withdrawn now, and the checkpoint is undecided again.
    out = _post(served, f"/api/run/{RUN}/continuation",
                {"action": "withdraw", "approval_id": approval, "key": "k-withdraw-0007"})
    assert out["ok"] and out["decision"]["state"] == "withdrawn", out
    cp = checkpoints.latest(run)
    assert checkpoints.state_of(run, cp["checkpoint_id"]) is None
    _status, lv = _get(served, f"/api/run/{RUN}/live")
    assert lv["continuation"]["next"] == "your_choice"
    # The withdrawn approval never applies; a new decision can be made and applies once.
    with pytest.raises(checkpoints.AuthorisationError):
        checkpoints.apply(run, approval_id=approval, new_run_id="run-x")
    fresh = _post(served, f"/api/run/{RUN}/continuation", {"action": "retry", "key": "k-fresh-0008"})
    assert fresh["ok"] and fresh["decision"]["approval_id"] != approval
    checkpoints.apply(run, approval_id=fresh["decision"]["approval_id"], new_run_id=fresh["run_id"])
    with pytest.raises(checkpoints.AuthorisationError):
        checkpoints.apply(run, approval_id=fresh["decision"]["approval_id"], new_run_id="run-y")
    with pytest.raises(checkpoints.AuthorisationError):
        checkpoints.withdraw(run, approval_id=fresh["decision"]["approval_id"], key="k-late")


# In Chrome at 1280x900, the run page shows the stalled resume with the child's redacted
# output, starts it again with one click, and withdraws it, leaving the checkpoint
# undecided.
@pytest.mark.parametrize("_", [pytest.param(0, marks=browser)])
def test_the_page_offers_the_approved_resume_again_and_to_withdraw_it(served, tmp_path, _):
    first = _post(served, f"/api/run/{RUN}/continuation", {"action": "retry", "key": "k-approve-0009"})
    _exited(served, first["run_id"])
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=900)
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{RUN}", session=served["session"])
        page.js("await until(() => document.querySelector('[data-part=stalled-resume]'), 20000); return 1")
        shown = page.js("""const b = document.querySelector('[data-part=stalled-resume]');
            return {child: b.dataset.child, text: b.innerText,
              again: !!document.getElementById('resume-again'), withdraw: !!document.getElementById('resume-withdraw')}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.querySelector('[data-part=stalled-resume]').scrollIntoView({block: 'center'}); return 1")
            page.shot(SHOTS / "resume-stalled-STAND-IN.png")
        n = len(served["spawned"])
        page.js("document.getElementById('resume-again').click(); return 1")
        page.js("await until(() => /^#run\\/run-/.test(location.hash) && !location.hash.includes('" + RUN + "'), 20000); return 1")
        restarted = len(served["spawned"]) == n + 1
        _exited(served, page.js("return location.hash.split('/')[1]"))
        page.js(f"location.hash = '#run/{RUN}'; await until(() => document.getElementById('resume-withdraw'), 20000); return 1")
        page.js("document.getElementById('resume-withdraw').click();"
                " await until(() => !document.querySelector('[data-part=stalled-resume]'), 20000); return 1")
        after = page.js("return document.getElementById('continuation').innerText")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert shown["child"] == "exited" and shown["again"] and shown["withdraw"], shown
    assert "ended (code 2) before writing its record" in shown["text"]
    assert "resume it with that repository as the target" in shown["text"]
    assert "abcd1234efgh" not in shown["text"]
    assert restarted
    assert "Resuming" not in after.split("\n")[1] if "\n" in after else True
    assert checkpoints.state_of(served["root"] / RUN, checkpoints.latest(served["root"] / RUN)["checkpoint_id"]) is None
