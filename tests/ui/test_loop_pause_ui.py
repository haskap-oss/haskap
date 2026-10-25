# tests/ui/test_loop_pause_ui.py
# Purpose: Checks pausing and resuming a loop from the run page in Chrome, on a loop the
#   real engine (harness.loop.engine) runs with stand-in agents.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The agents are simulated (tests/support/loop_world.py); the loop records, the
# measurements and the commits are real.
# Pause is pressed while the builder works; the engine lets the build finish, saves a
# checkpoint and ends "Paused by you" at its next safe point. The page then offers
# Resume, which continues from the recorded state without building again. The Graph's
# loop strip of that run shows what its records say.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin). Run with
# HASKAP_BROWSER_TESTS=required where Chrome must be present.

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("loop-pause-ui")
FIRST = "run-loop-pause"


# Writes the run's heartbeat.json as a live run process does, marked ended when `ended`
# is true.
def _beat(run_dir: Path, ended: bool = False) -> None:
    now = datetime.now(UTC).isoformat()
    (run_dir / "heartbeat.json").write_text(json.dumps(
        {"run_id": run_dir.name, "pid": 0, "ended": ended, "started": now, "ts": now}))


# Stands in for the process the server keeps for a resume it started: here a thread
# running the engine in this process, since the stand-in agents cannot cross a process.
# State: thread, a fixed pid and no stderr.
class _Child:
    # Keeps the engine thread.
    def __init__(self, thread: threading.Thread) -> None:
        self.thread, self.pid, self.stderr = thread, 4242, None

    # Returns None while the engine thread runs and 0 once it has ended, like
    # Popen.poll.
    def poll(self):
        return None if self.thread.is_alive() else 0


# Starts the loop engine on `run_id` in a daemon thread, as a run process does:
# run_start, a request ledger and the working copy recorded first, the heartbeat kept
# while it runs, the run's end written after.
# Inputs: agents is the stand-in; resumed_from names the run this one resumes.
# Returns: the started thread.
def _loop(runs: Path, run_id: str, agents, *, resumed_from: str = "") -> threading.Thread:
    from harness.loop import engine as le
    from harness.record.audit import AuditLog
    from tests.loops import test_loop_engine as tle
    from tests.support import loop_world as lw

    run_dir = runs / run_id
    log = AuditLog(runs, run_id)
    from harness.record import events

    log.record(af.run_start(objective="Make unique() fast (simulated loop)", resumed_from=resumed_from))
    # Its request ledger, as every run keeps one (a run with none counts as unknown).
    (run_dir / "request_ledger.jsonl").write_text(json.dumps({"op": "limit", "limit": None}) + "\n")
    # Its working copy: the stand-in's repository, where the candidates are committed.
    log.record(events.WorkingCopy(path=str(agents.repo), origin=str(agents.repo), base_sha=agents.run_base,
                                  reused=bool(resumed_from)))
    ph = lw.phase(tle.OPT, roles=[{"key": "builders", "profile": "builder", "role": "builder",
                                   "builders": 1}], blueprint="measured-optimization")
    done = threading.Event()

    # Rewrites the heartbeat every second until the run is done.
    def beating():
        while not done.wait(1.0):
            _beat(run_dir)

    # Runs the measured-optimization loop to its end, then records run_end and the ended
    # heartbeat.
    def run():
        agents.run_dir = run_dir           # where the stand-in records the work it keeps
        _beat(run_dir)
        threading.Thread(target=beating, daemon=True).start()
        try:
            asyncio.run(le.run(ticket=tle._ticket(), config=lw.Config(agents.repo),
                               config_path=runs.parent / "c.yaml", stages=None, audit=log, run_id=run_id,
                               resumed_from=resumed_from, agents=agents, phases=[ph]))
        finally:
            log.record(af.run_end())
            done.set()
            _beat(run_dir, ended=True)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


# A signed-in UI server on a scratch port whose resume spawns the engine in a thread,
# with the first loop run already started.
# Yields: base, runs, session, agents, first (its thread), resumed (ids started by
# Resume), released and building (events) and threads (resumed runs' threads).
# Cleanup: lets a build still waiting go, joins the first run and stops the server.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server
    from tests.loops import test_loop_engine as tle
    from tests.support import loop_world as lw

    data = tmp_path / "loop-ui"
    runs = data / "runs"
    runs.mkdir(parents=True)
    repo = lw.make_repo(data, tle.REPO)
    released, building = threading.Event(), threading.Event()

    # Stand-in build that holds the builder at work until the run's pause.json exists
    # (at most 90 s), then writes the fast unique.py.
    def build_until_paused(wt, req):
        building.set()
        deadline = time.monotonic() + 90
        while not (runs / FIRST / "pause.json").exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        released.set()
        (wt / "unique.py").write_text(tle.FAST)

    # Stand-in agents whose build also puts each candidate on a harness/ branch of the
    # working copy and in the run's kept work (working-state/index.jsonl), as a
    # builder's is, so the copy holds the run's work for a resume.
    class Kept(lw.Standin):
        # Builds with the base stand-in (without its own run_dir records), then branches
        # and indexes the candidate.
        # Returns: the stand-in's build result, with its branch set.
        async def build(self, req):
            run_dir, self.run_dir = self.run_dir, None
            try:
                out = await super().build(req)
            finally:
                self.run_dir = run_dir
            out.branch = f"harness/{out.candidate_id}"
            lw.git(self.repo, "branch", "-f", out.branch, out.commit)
            ws = Path(run_dir) / "working-state"
            ws.mkdir(parents=True, exist_ok=True)
            line = json.dumps({"kind": "candidate", "commit": out.commit,
                               "candidate_id": out.candidate_id, "branch": out.branch}) + "\n"
            index = ws / "index.jsonl"
            index.write_text((index.read_text() if index.exists() else "") + line)
            return out

    agents = Kept(repo, builds={"propose": [build_until_paused, lw.write({"unique.py": tle.FAST})]})
    root = Path(__file__).resolve().parents[2]
    config = load_config(root / "config/pipeline.yaml").model_copy(update={"runs_root": runs})
    srv = server.serve(config=config, config_path=root / "config/pipeline.yaml",
                       tickets_root=data / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    resumed: list[str] = []
    threads: dict[str, threading.Thread] = {}

    # Replaces the server's spawn of harness resume (argv carries --new-run-id and,
    # after the separator, the run resumed): the engine continues that run in this
    # process from its recorded state.
    # Returns: a _Child for the new run and None.
    def spawn_run(argv):
        new_id = argv[argv.index("--new-run-id") + 1]
        origin = argv[argv.index("--") + 1]
        resumed.append(new_id)
        threads[new_id] = _loop(runs, new_id, agents, resumed_from=origin)
        return _Child(threads[new_id]), None
    state.spawn_run = spawn_run
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    first = _loop(runs, FIRST, agents)
    try:
        yield {"base": base, "runs": runs, "session": signin.owner_session(base), "agents": agents,
               "first": first, "resumed": resumed, "released": released, "building": building,
               "threads": threads}
    finally:
        if (runs / FIRST).exists():          # a build still waiting is let go
            (runs / FIRST / "pause.json").touch(exist_ok=True)
        first.join(30)
        srv.shutdown()
        srv.server_close()


# Returns the signed-in JSON answer of GET `path` on the served UI.
def _api(served, path: str) -> dict:
    req = urllib.request.Request(served["base"] + path, headers=signin.headers(served["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# Takes a screenshot named `name` after a short settle, only when HASKAP_TEST_SHOTS is
# set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)


# Pause pressed while the builder works ends the run "Paused by you" with a pause
# checkpoint; the Graph strip counts the recorded visits; Resume continues from the
# recorded state without a second build.
# Desktop 1440x960; screenshots when HASKAP_TEST_SHOTS is set.
def test_pause_then_resume_from_the_page(served, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=960)
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{FIRST}", session=served["session"])
        page.js("await until(() => document.querySelector('[data-part=run-pause]'), 30000);"
                " document.querySelector('[data-part=run-pause]').scrollIntoView({block: 'center'}); return 1")
        _shot(page, "loop-pause-1-running-desktop-standin.png")
        # Pause is pressed only once the builder works. On a loaded machine the
        # page can be ready before the baseline is measured: a Pause pressed then
        # is taken up before any build (rightly), and the resumed run's build
        # would wait for a Pause already taken.
        assert served["building"].wait(120), "the builder never started"
        page.js("document.querySelector('[data-part=run-pause]').click(); return 1")
        # The engine finishes the build under way, checkpoints and ends at its next safe point.
        page.js("await until(() => /Paused by you/.test((document.querySelector('[data-part=run-headline]') || {}).textContent || ''), 60000);"
                " await until(() => document.querySelector('[data-part=resume-run]'), 10000); return 1")
        paused = page.js("const h = document.querySelector('[data-part=run-headline]');"
                         " return [h.textContent, h.dataset.st, !!document.querySelector('[data-part=run-pause]')]")
        _shot(page, "loop-pause-2-paused-desktop-standin.png")
        page.js("location.hash = '#run/" + FIRST + "/graph'; return 1")
        # The graph as the run's records now stand (its version is the server's).
        version = _api(served, f"/api/run/{FIRST}/graph")["version"]
        page.js("await until(() => (document.querySelector('#panel-graph [data-part=graph]') || {dataset: {}}).dataset.version === "
                + json.dumps(version) + " && document.querySelector('#panel-graph [data-part=graph-loop-strip]'), 20000); return 1")
        strip = page.js("return [...document.querySelectorAll('#panel-graph [data-part=graph-loop-strip] .g-lstate')]"
                        ".map(x => [x.dataset.state, +x.dataset.visits])")
        _shot(page, "loop-pause-3-graph-desktop-standin.png")
        page.js("location.hash = '#run/" + FIRST + "'; return 1")
        page.js("await until(() => document.querySelector('[data-part=resume-run]'), 20000);"
                " document.querySelector('[data-part=resume-run]').click(); return 1")
        page.js("await until(() => /run-/.test(location.hash) && !location.hash.includes('" + FIRST + "'), 20000); return 1")
        new_id = page.js("return location.hash.split('/')[1]")
        # The resumed run measures, verifies and judges (real sandboxed runs): its
        # pace is the machine's. The page is held to showing its end once it has
        # ended, not to how fast a loaded machine runs it.
        engine = served["threads"][new_id]
        engine.join(300)
        assert not engine.is_alive(), (
            "the resumed run did not end within 300 s; its last records: "
            + (served["runs"] / new_id / "audit.jsonl").read_text()[-3000:])
        page.js("await until(() => { const h = document.querySelector('[data-part=run-headline]');"
                " return h && h.dataset.st && h.dataset.st !== 'running'; }, 30000); return 1")
        after = page.js("const h = document.querySelector('[data-part=run-headline]'); return [h.textContent, h.dataset.st]")
        _shot(page, "loop-pause-4-resumed-desktop-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    runs = served["runs"]
    assert paused[0].endswith("Paused by you") and paused[1] == "paused" and paused[2] is False, paused
    first = [json.loads(x) for x in (runs / FIRST / "audit.jsonl").read_text().splitlines()]
    outcome = [e for e in first if e["event"] == "ticket_outcome"]
    assert outcome[-1]["status"] == "paused_by_owner"
    assert [e for e in first if e["event"] == "state_checkpoint"][-1]["reason"] == "pause"
    # The engine took up the page's Pause request when it paused.
    assert json.loads((runs / FIRST / "pause.json.taken").read_text())["by"] == "owner"
    # The strip is the plan's states with the visits its decisions record.
    decided = [e for e in first if e["event"] == "loop_decision"]
    for state_id, visits in strip:
        assert visits == sum(1 for d in decided if d["to_state"] == state_id) + (
            1 if decided and decided[0]["from_state"] == state_id else 0), (state_id, strip)
    # Resumed from the page: the recorded state taken up, nothing built again.
    assert served["resumed"] == [new_id]
    second = [json.loads(x) for x in (runs / new_id / "audit.jsonl").read_text().splitlines()]
    assert next(e for e in second if e["event"] == "run_start")["resumed_from"] == FIRST
    assert next(e for e in second if e["event"] == "loop_decision")["from_state"] == "score"
    assert sum(1 for m in served["agents"].made if m[0] == "build") == 1
    assert [e for e in second if e["event"] == "ticket_outcome"][-1]["status"] == "awaiting_approval"
    assert after[1] != "running", after
