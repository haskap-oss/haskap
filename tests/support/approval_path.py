# tests/support/approval_path.py
# Purpose: The approval-ready path on the final code, as real sandboxed runs on local stand-ins only.
# Used by: tests/journeys/test_approval_ready_path.py, tests/journeys/test_ui_restart_path.py; also
#   runnable as `python -m tests.support.approval_path NAME ROOT [--hold]`.
# Every record is made fresh here; nothing is read from an earlier run. The world is
# tests/support/journey_world.py's (the real UI server, the real sandboxed `harness spec-turn` and
# `harness run` it starts, the egress proxy, the pinned Claude Code for the Claude subscription);
# only the providers and the package index are stand-ins:
# * The Task Planner (Kimi Platform) writes the counter task of tests/support/loop_compose_journeys.py
#   and its setup: the person's preferred stack, `search_required` and Auto search for the researcher.
# * Research and preparation's researcher, on the Claude subscription (the pinned Claude Code),
#   searches with Claude Code's own WebSearch (the Anthropic stand-in answers its web-search request
#   with one result) and cites that page in its approaches; Haskap hands the plan to Long-horizon
#   project.
# * Long-horizon project builds and verifies two milestones and hands its verified candidate to
#   Quality refinement, which adopts it and revises the README; the revision also pins one new
#   package (requirements.txt, served by the package index stand-in).
# * The shared final verdict on the final candidate: the acceptance tests, the browser worker in
#   Chrome (and Haskap's paced replay of its steps), the independent reviews, the dependency check
#   (satisfied, with a note) and the gate, which fails only on the person's approval. Nothing is
#   approved.
# `kill_after_handoff` is the resume variant: the run's process is killed as the hand-off to
# Quality refinement is recorded; the run page's resume preview gives the work plan, and the
# resume is started with that plan's digest and a request limit, so the scope guard is armed.
# NAME: ready | kill-after-handoff | limited | wider.

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

from tests.support import loop_compose_journeys as lcj
from tests.support import loop_journeys as lj
from tests.support import loop_stack_journeys as lsj
from tests.support import testroot
from tests.support.journey_world import JourneyWorld, Seen, Step, say

STACK = lcj.STACK
CLAUDE_SUB = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
QUERY = "python counter page add one link standard library http.server"
SOURCE = "https://docs.python.org/3/library/http.server.html"
PACKAGE, PINNED = "tinypkg", "tinypkg==1.0"
NOTE = (f"{PINNED} is pinned to an exact version on the run's index; finding no advisory "
        "for it is not proof that there is none")
# The run's model-request limit (`parameters.request_limit`): a hard count,
# set before Start.
REQUEST_LIMIT = 40
# A limit below what the path needs (`limited`): the run pauses before sending.
# (After the research, the milestone plan, two increments, their documentation
# and the first score: the next request is round 3's build.)
LIMITED = 13
OPENING = "Fix the counter page's Add one link and make its README one a new user can follow."

TICKET = {
    "id": "T-CTR",
    "problem": ("On the counter page (`python serve.py`), pressing Add one once shows 2; it "
                "should show 1. Fix it in two steps (the counting rule, then the page), then "
                "make README.md a page a new user can follow. Pin any package you add."),
    "expected_files": ["counter.py", "serve.py", "README.md"],
    "new_files": ["requirements.txt"],
    "protected_files": ["tests/test_acceptance.py", "rubric/rubric.yaml",
                        "rubric/usage_documented.py"],
    "definition_of_done": "1. next_count adds one.\n2. Pressing Add one once on the counter "
                          "page shows 1.",
    "acceptance_criteria": [
        "next_count adds one (tests/test_acceptance.py::test_ac1_next_count_adds_one)",
        ("Pressing Add one once on the counter page shows 1 "
         "(tests/test_acceptance.py::test_ac2_the_page_link_adds_one)")],
    "constraints": ["Every package the change adds is pinned to an exact version."],
    "rubric": "rubric/rubric.yaml",
}
SETUP = {"stack": STACK, "builders": 1, "rounds": 2, "delegation": False,
         "verification": ["the acceptance tests", "pressing Add one in a browser"],
         "search_required": True,
         "search": {"use": True, "why": "How others serve a counter page with the standard "
                                        "library is current outside information.",
                    "members": ["research"]},
         "explanation": "Research first, then two milestones, then the README refined."}
READY = {"ready": True, "reply": "The task is written.", "ticket": TICKET, "setup": SETUP}


# The Task Planner's one turn: the task is ready, with its setup. None for any other role.
def planner(s: Seen):
    if s.role is None or s.role.value != "spec":
        return None
    return say("finish", message="done", **READY)


# Research and preparation's researcher on the Claude subscription: one search with Claude Code's
# own WebSearch, then three approaches, the first citing the page the search returned.
# State: how many web-search requests it answered and the tool lists it was offered.
class Researcher:
    # No searches or offers seen yet.
    def __init__(self):
        self.searches = 0
        self.offered: list[list[str]] = []

    # Answers a Claude Code request: the web-search request with one result, the researcher's first
    # turn with a WebSearch call, its later turn with the approaches; None for anything else.
    def __call__(self, s: Seen):
        if s.route != "claude-code":
            return None
        tools = s.body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            from tests.support.claude_standin import web_search_answer

            self.searches += 1
            return Step(raw=web_search_answer(
                QUERY, [{"title": "http.server -- HTTP servers", "url": SOURCE}],
                "http.server serves a page with the standard library alone.", [SOURCE]))
        if s.role is None or s.role.value != "rnd_compare":
            return None
        self.offered.append(sorted(s.tools))
        if "WebSearch" in s.tools and s.results == 0:
            return Step(raw={"tool": "WebSearch", "input": {"query": QUERY}})
        return say("finish", message="done", approaches=[
            {"id": "A1", "overview": f"Count with next_count and serve with http.server ({SOURCE})",
             "tradeoffs": "standard library only", "risks": "none known"},
            {"id": "A2", "overview": "A small template for the page",
             "tradeoffs": "one more file", "risks": "drift from the code"},
            {"id": "A3", "overview": "Client-side counting in JavaScript",
             "tradeoffs": "no reload", "risks": "the count is lost on reload"}])


# The dependency check's answer: the pinned package is satisfied, with a note. None for other roles.
def dependency_check(s: Seen):
    if s.role is None or s.role.value != "dependency_check":
        return None
    return say("finish", message="done", risk="low", findings=[], unverified=[], notes=[NOTE])


# The browser worker's steps (lsj.BROWSER_STEPS), its answer tying them to the criterion they
# check (AC2 of this task).
class Browser(lsj.BrowserWorker):
    # The parent's step, with the finish step's checks naming AC2.
    def __call__(self, s: Seen):
        step = super().__call__(s)
        if step is not None and step.tool == "finish":
            step.args["checks"] = [
                {"criterion": "AC2: Pressing Add one once on the counter page shows 1",
                 "assertions": ["A1", "A2"], "outcome": "checked",
                 "note": "opened the page, pressed Add one once and read the count"}]
        return step


# lcj's builds; the README revision also pins the new package.
class Builds(lcj.Builds):
    # The build commands for a request; in the revise or produce state, writes README_V2 and
    # requirements.txt instead.
    def __call__(self, s: Seen) -> list[str]:
        cmds = super().__call__(s)
        if self.states and self.states[-1] in ("revise", "produce"):
            return [lj.write_files({"README.md": lcj.README_V2,
                                    "requirements.txt": PINNED + "\n"})]
        return cmds


# lcj's script with this journey's builds, browser worker, planner, researcher and dependency
# check asked first.
# Returns: (script, builds, browser worker, researcher).
def _script():
    script, _builds, _worker = lcj._script()
    builds, worker, research = Builds(), Browser(), Researcher()
    # lcj's script with this journey's builds, browser worker, planner,
    # researcher and dependency check asked first.
    loop = next(f for f in script.custom if isinstance(f, lj.LoopScript))
    loop.build = builds
    script.custom = [planner, research, dependency_check, worker,
                     *[f for f in script.custom if f is not _worker]]
    return script, builds, worker, research


# Starts the package index stand-in with the pinned package and points HASKAP_PYTHON_INDEX at it.
# Returns: the entered Index (close() exits it).
def _index(root: Path):
    from tests.support.pypi_standin import Index

    idx = Index(root / "index", [PINNED])
    idx.__enter__()
    os.environ["HASKAP_PYTHON_INDEX"] = idx.url
    return idx


# Waits for the Task Planner's turn in session `sid` to end.
# Returns: the session.
# Errors: AssertionError after `timeout` seconds.
def _settle(w: JourneyWorld, sid: str, timeout: float = 300):
    from harness.decide import spec_session

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s = spec_session.load(w.state.tickets_root, sid)
        if (s.operation or {}).get("state") not in (None, "running") \
                and not w.state.turn_running_here(sid):
            return s
        time.sleep(0.3)
    raise AssertionError("the Task Planner's turn did not end")


# For fault injection and mutation checks only: makes `code` run in each `harness` child this
# world starts from now on, before the CLI. It is put in the world's own wrapper, which the
# sandboxed child can read; nothing in the checkout is edited.
def patch_child(w: JourneyWorld, code: str) -> None:
    text = w.wrapper.read_text()
    w.wrapper.write_text(text.replace("from harness import cli\n",
                                      code + "\nfrom harness import cli\n"))


# A resume wider than its approved plan: the executor ignores what the lineage
# finished, so Research and preparation's finished call would be asked again.
# The scope guard must pause it before it is sent.
WIDER = """
from harness.loop import journal as _journal
from harness.subscription import plan_role as _plan_role
_journal.Journal.take_up = lambda self, oid: None
_plan_role.replayed_answer = lambda *a, **k: None
"""


# Sets up the person's side up to Start: providers connected, the Claude subscription signed in,
# the profiles saved, the repository seeded, the Task Planner's turn and the setup the page builds
# from it, checked as a workflow with the request `limit`.
# Returns: the world, the index, the session, the setup, the checked definition and the scripted
#   builds, browser worker and researcher.
# Errors: AssertionError when a step does not succeed (the world is closed first).
def world(root: Path, *, limit: int = REQUEST_LIMIT) -> dict:
    script, builds, worker, research = _script()
    root = Path(root)
    idx = None
    w = JourneyWorld(root, plans=True, script=script, kimi=True)
    try:
        idx = _index(root)
        w.connect("openai", "anthropic", "kimi")
        w.sign_in_claude()
        # The person turned Web search on in Settings > Web search (it is off until then).
        from harness.runtime import search_settings

        assert search_settings.save({"enabled": True})["ok"]
        w.save_profiles({"spec": (lj.KIMI, []), "research": (CLAUDE_SUB, [])})
        lj.seed(w, lcj.COUNTER)
        code, opened = w.state.open_conversation(OPENING, "balanced", "req-approval-path")
        assert code == 202, opened
        session = _settle(w, opened["session_id"])
        assert session.status == "ready", (session.status, session.problems, session.operation)
        setup = w.state.setup(session.session_id)
        assert setup.get("ok"), setup.get("error")
        params = setup["parameters"]
        params["allowance_approved"] = True
        params["request_limit"] = limit
        lj.reviewers_elsewhere(params)
        checked = w.state.workflow_check(parameters=params, version=4)
        assert checked["ok"], [(p["path"], p["message"]) for p in checked.get("problems", [])]
        if os.environ.get("HASKAP_E2E_CHILD_PATCH"):
            patch_child(w, Path(os.environ["HASKAP_E2E_CHILD_PATCH"]).read_text())
        w.freeze_env()
        return {"world": w, "index": idx, "session": session, "setup": setup,
                "definition": checked["definition"], "builds": builds, "browser": worker,
                "research": research}
    except BaseException:
        close({"world": w, "index": idx})
        raise


# Closes the world and the package index.
def close(out: dict) -> None:
    out["world"].close()
    if out.get("index") is not None:
        out["index"].__exit__(None, None, None)


# Starts the run from the session's ticket and the checked definition.
# Returns: the run id.
def _start(out: dict) -> str:
    from pathlib import Path as _P

    w, s = out["world"], out["session"]
    run = w.state.start_run(ticket_path=_P(s.ticket_path).name, mode=out["definition"]["mode"],
                            workflow=out["definition"], request_id="approval-path-run")
    assert "run_id" in run, run
    return run["run_id"]


# Runs the whole path to its end (awaiting approval) with request limit `limit`.
# Returns: the world entries plus run_id, run_dir and the planner's and run's request counts.
def ready(root: Path, *, limit: int = REQUEST_LIMIT) -> dict:
    out = world(root, limit=limit)
    try:
        w = out["world"]
        before = len(w.script.log)
        run_id = _start(out)
        run_dir = w.wait_end(run_id, timeout=1800)
        w.freeze_env()
        return {**out, "run_id": run_id, "run_dir": run_dir, "planner_requests": before,
                "run_requests": len(w.script.log) - before}
    except BaseException:
        close(out)
        raise


# Kills the run as the hand-off to Quality refinement is recorded, then starts the resume from
# the run page with its preview's plan and `limit`.
# Inputs: resume_patch is code injected into the resume's process only.
# Returns: the world entries plus both runs' ids and directories, the preview, the plan and the
#   request counts before the kill, of the first run and of the resume.
def kill_after_handoff(root: Path, *, limit: int = REQUEST_LIMIT, resume_patch: str = "") -> dict:
    from harness.record import work_plan
    from harness.ui import resume_words

    out = world(root)
    try:
        w = out["world"]
        planner_requests = len(w.script.log)
        first = _start(out)
        first_dir = w.run_dir(first)
        lcj._wait_for(first_dir, "loop_handoff", outcome="handed",
                      to_blueprint="quality-refinement")
        proc = w.state.started[first].process
        testroot.signal_child(proc, signal.SIGKILL)   # its pidfd: never a reused number
        proc.wait(timeout=60)
        killed_at = len(w.script.log)
        # What the run page shows before Resume (its live payload's
        # `resume_preview`), and the plan the preview computed.
        cfg = Path(w.state.config_path)
        preview = resume_words.summary(first_dir, cfg)
        plan = work_plan.compute(first_dir, config_path=cfg)
        if resume_patch:
            patch_child(w, resume_patch)
        res = w.state.resume_run(first, request_limit=limit,
                                 approved_plan=str((preview.get("plan") or {}).get("sha256") or ""))
        assert res.get("started"), res
        run_id = res["run_id"]
        run_dir = w.wait_end(run_id, timeout=1800)
        w.freeze_env()
        return {**out, "run_id": run_id, "run_dir": run_dir, "first_run_id": first,
                "first_run_dir": first_dir, "preview": preview, "plan": plan,
                "planner_requests": planner_requests,
                "first_requests": killed_at - planner_requests,
                "resume_requests": len(w.script.log) - killed_at, "killed_at": killed_at}
    except BaseException:
        close(out)
        raise


# Resumes the paused run with the run page's "Approve the larger resume" (its preview's plan, no
# limit of the person's own) and waits for it to end.
# Returns: the resume's run id and directory, the preview and its request count.
def approve_larger(out: dict) -> dict:
    from harness.ui import resume_words

    w = out["world"]
    before = len(w.script.log)
    preview = resume_words.summary(out["run_dir"], Path(w.state.config_path))
    res = w.state.resume_run(out["run_id"], approve_larger=True,
                             approved_plan=str((preview.get("plan") or {}).get("sha256") or ""))
    assert res.get("started"), res
    run_dir = w.wait_end(res["run_id"], timeout=1800)
    w.freeze_env()
    return {"run_id": res["run_id"], "run_dir": run_dir, "preview": preview,
            "requests": len(w.script.log) - before}


# The model requests Haskap counted for a run, by role: each request the egress proxy forwarded
# (requests.jsonl, refused ones left out) and each plan turn's reported requests (plan_call).
def requests_counted(run_dir: Path) -> dict[str, int]:
    from collections import Counter

    rows = JourneyWorld.records(run_dir, "requests.jsonl")
    got = Counter(str(r.get("role")) for r in rows if not r.get("refused"))
    for e in JourneyWorld.records(run_dir):
        if e.get("event") == "plan_call":
            got[str(e.get("role"))] += int(e.get("requests") or 0)
    return dict(got)


JOURNEYS = {"ready": ready, "kill-after-handoff": kill_after_handoff,
            "limited": lambda root: ready(root, limit=LIMITED),
            "wider": lambda root: kill_after_handoff(root, resume_patch=WIDER)}


# Runs journey NAME under ROOT, prints the run and the transcript, and with --hold keeps the
# world open until interrupted.
# Returns: 0.
def main(argv: list[str]) -> int:
    name, root = argv[0], Path(argv[1])
    out = JOURNEYS[name](root)
    w = out["world"]
    print(f"run id: {out['run_id']}\nrun dir: {out['run_dir']}\nui: {w.base}", flush=True)
    for line in w.transcript():
        print(line)
    try:
        if "--hold" in argv:
            print("holding; Ctrl-C ends", flush=True)
            while True:
                time.sleep(3600)
    finally:
        close(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
