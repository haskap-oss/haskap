# tests/support/search_switch_journeys.py
# Purpose: Changing the search connection when resuming a composed run, as real runs on local stand-ins.
# Used by: tests/journeys/test_search_switch_journey.py; also runnable as
#   `python -m tests.support.search_switch_journeys NAME ROOT [--hold]`.
# The world is tests/support/loop_compose_journeys.py's (the counter page, the person's preferred
# stack: Plan a change, Build in milestones, Refine against a rubric, Test in a browser,
# Review independently), with web search enabled for the run's researcher and the GLM Coding Plan
# connected (its key saved; nothing is sent to Z.ai). The run starts with each agent's own
# subscription search; the person resumes it on the GLM Coding Plan's search.
# * `restart_after_kill`: the run's process is killed as the hand-off is recorded (an interrupted
#   composition), the UI server is replaced by a new one on the same data (an application
#   restart), and the run is resumed from the new server with the search connection changed.
# * `stop_then_switch`: the person stops the run (a cancel: interrupted) once Refine against a rubric
#   has started, and resumes it with the search connection changed.
# * `stopped`: the stop only, for the screenshots of the Resume choice.
# NAME is a key of JOURNEYS.

from __future__ import annotations

import signal
import sys
import threading
import time
from pathlib import Path

from tests.support import loop_compose_journeys as lcj
from tests.support import loop_journeys as lj
from tests.support import testroot
from tests.support.journey_world import JourneyWorld

REASON = "the researcher's own subscription cannot search; use the GLM Coding Plan"
TO = "glm-coding"


# Builds the world: keys saved (GLM Coding Plan included), the counter repository seeded, the task
# and the team with reviewers elsewhere and search enabled.
# Returns: (world, definition, builds, browser worker).
def _world(root: Path):
    script, builds, worker = lcj._script()
    w = JourneyWorld(root, script=script, kimi=True)
    w.connect("openai", "anthropic", "kimi", TO)
    # The person turned Web search on in Settings > Web search (it is off until then).
    from harness.runtime import search_settings

    assert search_settings.save({"enabled": True})["ok"]
    lj.seed(w, lcj.COUNTER)
    sid = lj.task(w, lcj.TICKET, "Fix the counter and its README")

    # Puts the reviewers on other routes and enables search for the run's researcher.
    def edit(p):
        lj.reviewers_elsewhere(p)
        p["search_mode"] = "enable"          # the run's researcher may search

    d = lj.team(w, sid, lcj.STACK, edit=edit)
    return w, d, builds, worker


# Restarts the application: the UI server is replaced by a new one on the same configuration and
# data, which knows nothing the old one had in memory (the runs it started, its requests).
# Side effects: updates the world's ui, state and base and reroutes its children.
def restart(w: JourneyWorld) -> None:
    from harness.config import load_config
    from harness.ui import server

    old = w.ui["httpd"]
    old.shutdown()
    # Only the old UI's socket: the provider stand-in serves the resumed run too.
    getattr(old, "close_ui_only", old.server_close)()
    cfg = w.state.config_path
    httpd = server.serve(config=load_config(cfg), config_path=cfg,
                         tickets_root=Path(w.state.tickets_root), port=0)
    if hasattr(old, "close_ui_only"):
        # The new UI takes over closing the stand-in at the world's teardown.
        own_close = httpd.server_close
        httpd.close_ui_only = own_close

        def server_close():
            try:
                own_close()
            finally:
                old.server_close()

        httpd.server_close = server_close
    st = httpd.RequestHandlerClass.state
    st.github_api, st.github_git = w.state.github_api, w.state.github_git
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    w.ui = {**w.ui, "httpd": httpd, "state": st,
            "base": f"http://127.0.0.1:{httpd.server_address[1]}"}
    w.state, w.base = st, w.ui["base"]
    w._reroute()


# The SHA-256 digests of the earlier run's records a resume must not touch (audit, research and
# workflow files that exist).
def kept(run_dir: Path) -> dict[str, str]:
    import hashlib

    return {n: hashlib.sha256((run_dir / n).read_bytes()).hexdigest()
            for n in ("audit.jsonl", "research.jsonl", "workflow.json") if (run_dir / n).exists()}


# Resumes `first` on the GLM Coding Plan's search and waits for it to end.
# Returns: (run id, run directory).
# Errors: AssertionError when the resume does not start.
def _resume(w: JourneyWorld, first: str) -> tuple[str, Path]:
    res = w.state.resume_run(first, search={"connection": TO, "reason": REASON})
    assert res.get("started"), res
    return res["run_id"], w.wait_end(res["run_id"], timeout=1500)


# Runs the restart_after_kill journey (see the module comment).
# Returns: the world, both runs, the builds, the build states before the kill and the first run's
#   record digests.
def restart_after_kill(root: Path) -> dict:
    w, d, builds, _worker = _world(root)
    try:
        first = w.start(d)
        first_dir = w.run_dir(first)
        lcj._wait_for(first_dir, "loop_handoff", outcome="handed",
                      to_blueprint="quality-refinement")
        proc = w.state.started[first].process
        testroot.signal_child(proc, signal.SIGKILL)   # its pidfd: never a reused number
        proc.wait(timeout=60)
        states_before = list(builds.states)
        restart(w)
        before = kept(first_dir)
        run_id, run_dir = _resume(w, first)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "first_run_id": first,
                "first_run_dir": first_dir, "builds": builds, "states_before": states_before,
                "first_kept": before}
    except BaseException:
        w.close()
        raise


# Runs the stop_then_switch journey (see the module comment).
# Returns: the world, both runs, the builds, the build states before the stop and the first run's
#   record digests.
def stop_then_switch(root: Path) -> dict:
    w, d, builds, _worker = _world(root)
    try:
        first = w.start(d)
        first_dir = w.run_dir(first)
        lcj._wait_for(first_dir, "loop_started", blueprint="quality-refinement")
        assert w.state.stop_run(first).get("stopped")
        w.wait_end(first, timeout=600)
        states_before = list(builds.states)
        before = kept(first_dir)
        run_id, run_dir = _resume(w, first)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "first_run_id": first,
                "first_run_dir": first_dir, "builds": builds, "states_before": states_before,
                "first_kept": before}
    except BaseException:
        w.close()
        raise


# Stops the run once Refine against a rubric has started and does not resume it: the run page offers
# Resume with the search connection choice (for the screenshots).
# Returns: the world and the stopped run (as both run entries).
def stopped(root: Path) -> dict:
    w, d, builds, _worker = _world(root)
    try:
        first = w.start(d)
        first_dir = w.run_dir(first)
        lcj._wait_for(first_dir, "loop_started", blueprint="quality-refinement")
        assert w.state.stop_run(first).get("stopped")
        w.wait_end(first, timeout=600)
        w.freeze_env()
        return {"world": w, "run_id": first, "run_dir": first_dir, "first_run_id": first,
                "first_run_dir": first_dir, "builds": builds}
    except BaseException:
        w.close()
        raise


JOURNEYS = {"restart-after-kill": restart_after_kill, "stop-then-switch": stop_then_switch,
            "stopped": stopped}


# Runs journey NAME under ROOT, prints the runs and the UI address, and with --hold keeps it open.
# Returns: 0.
def main(argv: list[str]) -> int:
    name, root = argv[0], Path(argv[1])
    out = JOURNEYS[name](root)
    w = out["world"]
    print(f"first run: {out['first_run_id']}\nrun id: {out['run_id']}\nui: {w.base}", flush=True)
    try:
        if "--hold" in argv:
            print("holding; Ctrl-C ends", flush=True)
            while True:
                time.sleep(3600)
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
