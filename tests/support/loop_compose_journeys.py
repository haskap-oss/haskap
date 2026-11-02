# tests/support/loop_compose_journeys.py
# Purpose: A composed plan as real runs on local stand-ins, on a small synthetic web application.
# Used by: tests/journeys/test_composed_plan_journey.py, tests/support/approval_path.py,
#   tests/support/search_switch_journeys.py; also runnable as
#   `python -m tests.support.loop_compose_journeys NAME ROOT [--shots DIR] [--hold]`.
# The plan is the person's preferred stack, [prepare, long-horizon, quality-refinement,
# browser-validation, independent-review]. The world is tests/support/loop_journeys.py's
# (JourneyWorld: the real UI server, a team set up on the UI's setup path, the real sandboxed
# `harness run`, the API stand-ins); only the providers' answers are scripted. The repository is a
# counter page (inline below: standard library, a Procfile) whose Add one link adds two and whose
# README says only "A counter.":
# * Plan a change answers with three approaches (the stand-in's default research
#   answer); Haskap hands its plan to Build in milestones's milestone plan.
# * Build in milestones builds two milestones: M1 makes `next_count` add one (AC1), M2 makes the
#   page use it (AC2); each is verified by the protected acceptance tests on its commit. Its
#   verdicts are its own: no review, no browser check, no gate.
# * Haskap hands the verified candidate to Refine against a rubric, which adopts it (no rebuild), scores
#   the README against the protected rubric, revises it once from that commit, confirms it, and its
#   final verdict runs the shared checks on the final candidate only: the acceptance tests again,
#   the browser worker's assertions in Chrome against the application Haskap starts from the
#   Procfile, the independent reviews and the gate.
# NAME: preferred | pause-at-handoff | kill-at-handoff | upstream-blocked.

from __future__ import annotations

import json
import signal
import sys
import time
from pathlib import Path

from tests.support import loop_journeys as lj
from tests.support import loop_stack_journeys as lsj
from tests.support import testroot
from tests.support.journey_world import JourneyWorld, Scripted, Seen, say

STACK = ["prepare", "long-horizon", "quality-refinement", "browser-validation",
         "independent-review"]

COUNTER = {**{k: v for k, v in lsj.COUNTER.items() if k != "tests/test_counter.py"},
           "README.md": "# counter\n\nA counter.\n",
           "tests/test_counter.py": '''from serve import page


def test_the_page_shows_the_count():
    assert '<span id="count">5</span>' in page(5)
''',
           "tests/test_acceptance.py": '''"""Acceptance tests (synthetic): one per criterion."""
from counter import next_count
from serve import page


def test_ac1_next_count_adds_one():
    assert next_count(4) == 5


def test_ac2_the_page_link_adds_one():
    assert 'href="/?n=1"' in page(0)
''',
           "rubric/rubric.yaml": """# The protected rubric for README.md (synthetic).
artifact: document
criteria:
  - id: usage
    description: "README.md says how to start the page (python serve.py, PORT) and what Add one does."
    check: mechanical
    command: "python rubric/usage_documented.py"
    threshold: 10
    weight: 1
  - id: clarity
    description: "A new user can start the counter and knows what each control does."
    check: judged
    threshold: 7
    weight: 2
""",
           "rubric/usage_documented.py": '''"""Mechanical criterion `usage`: README.md names `python serve.py`, `PORT`
and `Add one`. Writes {"usage": 0..10} to $HASKAP_OUT/metrics.json."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
readme = (ROOT / "README.md").read_text()
names = ["python serve.py", "PORT", "Add one"]
done = [n for n in names if n in readme]
out = Path(os.environ.get("HASKAP_OUT") or ".")
out.mkdir(parents=True, exist_ok=True)
(out / "metrics.json").write_text(json.dumps({"usage": round(10 * len(done) / 3, 2)}) + "\\n")
'''}
TICKET = """# T-CTR: Add one adds two on the counter page, and the README says only "A counter."

<!-- haskap-ticket v2 -->

## Problem

On the counter page (`python serve.py`), pressing Add one once shows 2; it should show 1. Fix it in two steps (the counting rule, then the page), then make README.md a page a new user can follow.

## Expected files

- counter.py
- serve.py
- README.md

## Protected files

- tests/test_acceptance.py
- rubric/rubric.yaml
- rubric/usage_documented.py

## Definition of done

1. next_count adds one.
2. Pressing Add one once on the counter page shows 1.

## Acceptance criteria

- AC1: next_count adds one (tests/test_acceptance.py::test_ac1_next_count_adds_one)
- AC2: Pressing Add one once on the counter page shows 1 (tests/test_acceptance.py::test_ac2_the_page_link_adds_one)

## Constraints

- C1: Standard library only: no third-party dependency is added.

## Rubric

rubric/rubric.yaml

## Notes

(none)
"""
MILESTONES = {"milestones": [
    {"id": "M1", "title": "The counting rule adds one", "requirement_ids": ["AC1"],
     "done_when": "test_ac1 passes", "depends_on": []},
    {"id": "M2", "title": "The page uses the rule", "requirement_ids": ["AC2"],
     "done_when": "test_ac2 passes; test_ac1 still passes", "depends_on": ["M1"]}],
    "completion": {"claims_done": [], "evidence": [], "uncertainties": [], "unresolved": []}}
M1 = {"counter.py": lsj.FIXED_COUNTER}
M2 = {"counter.py": lsj.FIXED_COUNTER, "serve.py": lsj.SECOND_REPAIR["serve.py"]}
README_V2 = """# counter

A page that counts presses of its Add one link.

Start it with `python serve.py`; it listens on the port in `PORT` (default 8000).
Open the page and press Add one: the count goes up by one each time.
"""


# An Evaluator answer scoring clarity; failing examples are listed below a score of 7.
def evaluation(clarity: float) -> dict:
    return {"criteria": [{"id": "clarity", "score": clarity,
                          "evidence": [{"ref": "README.md:1", "quote": "counter"}],
                          "failing_examples": [] if clarity >= 7 else ["how to start it is not said"]}],
            "generic_flags": [],
            "completion": {"claims_done": [], "evidence": ["README.md:1"], "uncertainties": [],
                           "unresolved": []}}


# What each build writes: a milestone's cumulative files, or the README in a revision.
# State: `blocked` (every increment changes nothing) and `states`, the loop step of each new build
#   conversation.
class Builds:
    # Keeps the blocked switch; no states yet.
    def __init__(self, blocked: bool = False):
        self.blocked = blocked
        self.states: list[str] = []

    # The build commands for a request: README_V2 in the revise or produce step, nothing useful when
    # blocked, else the brief's milestone's files.
    def __call__(self, s: Seen) -> list[str]:
        import re

        state = (re.search(r"loop step: (\w+)", s.text) or [None, ""])[1]
        if s.results == 0:
            self.states.append(state)
        if state in ("revise", "produce"):
            return [lj.write_files({"README.md": README_V2})]
        if self.blocked:
            # A builder whose every increment changes nothing it was asked to.
            return ["true"]
        m = re.search(r"Milestone: M(\d)", s.text)
        return [lj.write_files(M2 if m and m.group(1) == "2" else M1)]


# The Documentation role (its finish asks for statements), on each build the documentation rule
# applies to (the task names the README): it reads README.md in its copy, then says why it is
# already right for the change. The milestones change no behaviour the README describes
# ("A counter."), and the revision's README already says how to start the page and what Add one
# does; Refine against a rubric, not Documentation, rewrites the README against the rubric.
# Returns: a Step, or None for any other request.
def documentation(s: Seen):
    props = lj.finish_props(s)
    if not {"statements", "unchanged_because"} <= props:
        return None
    if s.results == 0:
        return say("terminal", command="cat README.md")
    revised = "Start it with `python serve.py`" in s.text      # the revised README, as read
    return say("finish", message="done", files=[], statements=[],
               checks=[{"check": "reference", "target": "README.md",
                        "result": "passed", "note": "read in this copy"}],
               unchanged_because=(
                   "README.md already says how to start the page (python serve.py, PORT) and what "
                   "Add one does, as serve.py does" if revised else
                   "README.md says only \"A counter.\": it describes no counting rule or link, so "
                   "nothing in it is wrong after this change"),
               uncertainties=[], outside_docs=[])


# The journey's script: the browser worker, the Documentation role (silent always, or on the
# revision only, when asked) and the loop answers.
# Inputs: on_first_score is called at the Evaluator's first scoring.
# Returns: (script, builds, browser worker).
def _script(blocked: bool = False, on_first_score=None, silent_docs: bool = False,
            silent_revision_docs: bool = False) -> tuple[Scripted, Builds, lsj.BrowserWorker]:
    seen: dict = {}

    # The Evaluator's scores: 4 for the first scoring, 8 after, 8.5 for a fresh evaluation.
    def scored(s: Seen) -> dict:
        if "Score the version afresh" in s.text:
            return evaluation(8.5)
        n = lj._first_requests(seen, "score", s)
        if n == 1 and on_first_score is not None:
            on_first_score()
        return evaluation(4 if n == 1 else 8)

    builds = Builds(blocked)
    worker = lsj.BrowserWorker()
    script = Scripted()
    script.custom.append(worker)
    if silent_revision_docs:
        # The Documentation role never reports on the revision's build (the
        # missing-report case, shown as a failed role); on the milestones it does.
        script.custom.append(lambda s: None if "revise" in builds.states else documentation(s))
    elif not silent_docs:
        # silent_docs: the Documentation role never reports (the missing-report
        # case, shown as a failed role).
        script.custom.append(documentation)
    script.custom.append(lj.LoopScript(build=builds, answers={
        "MilestonesOut": lambda s: MILESTONES, "EvaluationOut": scored}))
    return script, builds, worker


# Builds the journey's world: keys saved, the counter repository seeded, the task and the team.
# Returns: (world, definition, builds, browser worker).
def _world(root: Path, blocked: bool = False, on_first_score=None, silent_docs: bool = False,
           silent_revision_docs: bool = False):
    script, builds, worker = _script(blocked, on_first_score, silent_docs, silent_revision_docs)
    w = JourneyWorld(root, script=script, kimi=True)
    w.connect("openai", "anthropic", "kimi")
    lj.seed(w, COUNTER)
    sid = lj.task(w, TICKET, "Fix the counter and its README")
    d = lj.team(w, sid, STACK, edit=lj.reviewers_elsewhere)
    return w, d, builds, worker


# Waits for an audit event named `event` whose fields match `match` in the run's log.
# Returns: the event.
# Errors: AssertionError after `timeout` seconds.
def _wait_for(run_dir: Path, event: str, timeout: float = 900, **match) -> dict:
    deadline = time.monotonic() + timeout
    audit = run_dir / "audit.jsonl"
    while time.monotonic() < deadline:
        if audit.exists():
            for line in audit.read_text().splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("event") == event and all(e.get(k) == v for k, v in match.items()):
                    return e
        time.sleep(0.2)
    raise AssertionError(f"no {event} {match} in {run_dir}")


# The whole stack to approval; Documentation never reports its work on the revision's build (a
# failed role, and the run goes on).
# Returns: the world, run id and directory, the builds, the browser worker and the definition.
def preferred(root: Path) -> dict:
    w, d, builds, worker = _world(root, silent_revision_docs=True)
    try:
        run_id, run_dir = lj.run(w, d, timeout=1500)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "builds": builds,
                "browser": worker, "definition": d}
    except BaseException:
        w.close()
        raise


# The person presses Pause right after the hand-off, while Refine against a rubric scores the version it
# adopted (its first step after it): the run stops at the next safe point; Resume goes on from
# there, with nothing upstream asked, built or judged again and the finished score taken up.
# Returns: both runs, the builds, the browser worker, the requests before the resume and the build
#   states at the pause.
def pause_at_handoff(root: Path) -> dict:
    import threading

    from harness.loop import engine as le

    where: dict = {}
    ready = threading.Event()

    # Requests the pause through the loop engine (the page's Pause contract) once the run is known.
    def press_pause():
        ready.wait(60)
        le.request_pause(where["dir"])      # the engine's contract for the page's Pause

    w, d, builds, worker = _world(root, on_first_score=press_pause)
    try:
        first = w.start(d)
        first_dir = w.run_dir(first)
        where["dir"] = first_dir
        ready.set()
        w.wait_end(first, timeout=900)
        upstream_requests = len(w.script.log)
        states_at_pause = list(builds.states)
        res = w.state.resume_run(first)
        assert res.get("started"), res
        run_id = res["run_id"]
        run_dir = w.wait_end(run_id, timeout=1500)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "first_run_id": first,
                "first_run_dir": first_dir, "builds": builds, "browser": worker,
                "requests_before_resume": upstream_requests, "states_at_pause": states_at_pause}
    except BaseException:
        w.close()
        raise


# The run's process is killed as the hand-off is recorded; Resume goes on from the hand-off with
# nothing upstream asked again. Its Documentation role never reports its work (silent_docs): each of
# its calls is a failed role on the record, and the run goes on.
# Returns: both runs, the builds, the browser worker and the requests before the resume.
def kill_at_handoff(root: Path) -> dict:
    w, d, builds, worker = _world(root, silent_docs=True)
    try:
        first = w.start(d)
        first_dir = w.run_dir(first)
        _wait_for(first_dir, "loop_handoff", outcome="handed", to_blueprint="quality-refinement")
        proc = w.state.started[first].process
        testroot.signal_child(proc, signal.SIGKILL)   # its pidfd: never a reused number
        proc.wait(timeout=60)
        upstream_requests = len(w.script.log)
        res = w.state.resume_run(first)
        assert res.get("started"), res
        run_id = res["run_id"]
        run_dir = w.wait_end(run_id, timeout=1500)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "first_run_id": first,
                "first_run_dir": first_dir, "builds": builds, "browser": worker,
                "requests_before_resume": upstream_requests}
    except BaseException:
        w.close()
        raise


# Build in milestones's builder never commits its milestone: the loop stops without a verified
# candidate, and the chain stops with it.
# Returns: the world, run id and directory, the builds and the browser worker.
def upstream_blocked(root: Path) -> dict:
    w, d, builds, worker = _world(root, blocked=True)
    try:
        run_id, run_dir = lj.run(w, d, timeout=1200)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "builds": builds,
                "browser": worker}
    except BaseException:
        w.close()
        raise


JOURNEYS = {"preferred": preferred, "pause-at-handoff": pause_at_handoff,
            "kill-at-handoff": kill_at_handoff, "upstream-blocked": upstream_blocked}


# Runs journey NAME under ROOT, prints the run, takes screenshots with --shots and holds with --hold.
# Returns: 0.
def main(argv: list[str]) -> int:
    name, root = argv[0], Path(argv[1])
    out = JOURNEYS[name](root)
    w = out["world"]
    print(f"run id: {out['run_id']}\nrun dir: {out['run_dir']}\nui: {w.base}", flush=True)
    try:
        if "--shots" in argv:
            where = Path(argv[argv.index("--shots") + 1])
            for p in lsj.shots(w, out["run_id"], f"compose-{name}", where):
                print(f"shot: {p}", flush=True)
        if "--hold" in argv:
            print("holding; Ctrl-C ends", flush=True)
            while True:
                time.sleep(3600)
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
