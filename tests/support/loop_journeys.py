# tests/support/loop_journeys.py
# Purpose: The six loop workflows as real runs on local stand-ins.
# Used by: tests/journeys/test_loop_journeys.py, tests/journeys/test_loop_stacks.py,
#   tests/support/loop_compose_journeys.py, tests/support/approval_path.py,
#   tests/support/loop_stack_journeys.py and 6 other test modules; also runnable as
#   `python -m tests.support.loop_journeys NAME ROOT [--shots DIR] [--hold]`.
# Each journey is the product as a person meets it (JourneyWorld): the real UI server, a team set
# up from saved agent profiles for a loop stack, Start, and the real sandboxed `harness run`
# executing the loop engine: real calls through the SDK and the egress proxy to the API stand-ins
# (OpenAI, Anthropic and the Kimi Platform), builders working in confined terminals, Haskap's
# measurements in fresh confined copies, the completeness check, independent reviews and the gate.
# Only the providers' answers are scripted, by what each request carries (its finish schema, its
# role, its assignment), from the synthetic fixtures in tests/fixtures/loops. Nothing here writes
# a record.
# NAME is a key of JOURNEYS: optimization, research, science, science-random, diagnose,
# long-horizon, long-horizon-tests-first, long-horizon-tests-first-resumed, refinement or
# continuation. --shots writes screenshots (labelled -standin); --hold keeps the UI up.

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from tests.support import testroot
from tests.support.journey_world import (
    TICKET_FILE,
    JourneyWorld,
    Scripted,
    Seen,
    Step,
    say,
    tool_outputs,
)

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures" / "loops"
KIMI = {"route": "kimi", "model": "kimi/kimi-k3"}
OPENAI = {"route": "openai", "model": "openai/gpt-5.6-terra"}
CLAUDE_API = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
OPUS_API = {"route": "anthropic", "model": "anthropic/claude-opus-5"}


# ------------------------------------------------------------------ reading a request

# The fields of the request's finish tool (or StructuredOutput): which answer form is asked for.
def finish_props(s: Seen) -> set[str]:
    for t in (s.body or {}).get("tools") or []:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if isinstance(t.get("function"), dict) else t
        if str(fn.get("name") or "").removeprefix("mcp__haskap__") not in ("finish",
                                                                            "StructuredOutput"):
            continue
        schema = fn.get("parameters") or fn.get("input_schema") or {}
        return set(schema.get("properties") or {})
    return set()


# The loop schema a finish tool's fields belong to ("" for any other).
def schema_of(props: set[str]) -> str:
    if "implemented" in props:
        return "BuilderOut"
    if "verdict" in props and "issues" in props:
        return "CritiqueOut"
    if "questions" in props:
        return "QuestionsOut"
    if "claims" in props and "report" in props:
        return "ResearchFindingsOut"
    if "sections" in props:
        return "ReportOut"
    # Diagnose and repair.
    if "regression_tests" in props:
        return "RepairOut"
    if "relevant_files" in props and "symptom" in props:
        return "DiagnosisOut"
    if "tests" in props and "symptom" in props:
        return "ReproductionOut"
    if "hypotheses" in props and "primary_metric" in props:
        return "PreregistrationOut"
    if "hypotheses" in props and "limitations" in props:
        return "InterpretationOut"
    if "milestones" in props:
        return "MilestonesOut"
    if "tests" in props and "contract" in props:
        return "AcceptanceTestsOut"
    if "criteria" in props and "generic_flags" in props:
        return "EvaluationOut"
    if "claims" in props and not props & {"report", "protocol", "overall", "hypotheses"}:
        return "SupportOut"
    return ""


# One shell command that writes each file (passed as base64 JSON, so any content survives).
def write_files(files: dict[str, str]) -> str:
    blob = base64.b64encode(json.dumps(files).encode()).decode()
    return ("python3 -c \"import base64,json,pathlib;"
            f"d=json.loads(base64.b64decode('{blob}'));"
            "[(pathlib.Path(k).parent.mkdir(parents=True,exist_ok=True),"
            "pathlib.Path(k).write_text(v)) for k,v in d.items()]\"")


# The files a sequence of fixture diffs changes, with their content after the diffs (applied in a
# temporary git copy of `repo_src`; a deleted file maps to "").
# Errors: subprocess.CalledProcessError when a diff does not apply.
def applied(repo_src: Path, *diffs: Path) -> dict[str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "w"
        shutil.copytree(repo_src, work)
        _git(work, "init", "-q")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "base")
        out: dict[str, str] = {}
        for d in diffs:
            _git(work, "apply", "--whitespace=nowarn", str(d))
            for rel in _git(work, "diff", "--name-only", "HEAD").splitlines():
                p = work / rel
                out[rel] = p.read_text() if p.exists() else ""
        return out


# Runs git in `repo` with a fixed identity and a minimal environment.
# Returns: its stdout.
# Errors: subprocess.CalledProcessError on failure.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "PATH": "/usr/bin:/bin",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
                               "HOME": str(repo)}).stdout


# A builder's finish step reporting the change `what`.
def done_building(what: str) -> Step:
    return say("finish", message="done", implemented=True, no_change_needed=False,
               abstain_reason="", blocked_reason="", what_changed=what, test_added="",
               unrelated_observations=[])


_KEYWORDS = {"def", "return", "import", "from", "for", "if", "else", "in", "not", "and", "with",
             "class", "self", "None", "True", "False", "print", "the", "out"}


# An independent reviewer that looks before it passes: it opens the changed file, then passes
# naming the file and an identifier the change adds (what harness.decide.review_quality asks of a
# pass).
def review(s: Seen) -> Step:
    files = [f for f in re.findall(r"^\+\+\+ b/(\S+)", s.text, re.MULTILINE) if "test" not in f] or \
        re.findall(r"^\+\+\+ b/(\S+)", s.text, re.MULTILINE)
    f = files[0] if files else "README.md"
    if s.results == 0:
        return say("terminal", command=f"cat {f}")
    added = re.findall(r"^\+\s*([A-Za-z_][A-Za-z0-9_]{2,})", s.text, re.MULTILINE)
    ident = next((w for w in added if w not in _KEYWORDS), f)
    return say("finish", message="done", verdict="pass",
               reasoning=f"I read {f}: the change adds `{ident}`; the logic matches the task and "
                         "I see no security or design problem in it.",
               checked=[f], findings=[])


# The loop roles' answers, used as a Scripted.custom entry: builders by `build(s)` (a list of
# shell commands, then finish), reviewers by `review`, every other loop role by its finish schema
# (`answers[schema](s)`, the schema's fields), after the reads given for that schema.
# State: `asked` lists every schema it answered.
class LoopScript:
    # Stores the build function, the answers and the reads by schema.
    def __init__(self, *, build: Callable[[Seen], list[str]] | None = None,
                 answers: dict[str, Callable[[Seen], dict]] | None = None,
                 reads: dict[str, list] | None = None):
        self.build = build
        self.answers = answers or {}
        # What a role reads before it answers in a schema (a real model reads
        # what it describes, in its working directory, through its tools): a
        # shell command, or a file_editor call's arguments (read-only roles).
        self.reads = reads or {}
        self.asked: list[str] = []

    # Answers one request, or None when it is not a loop role's request this script handles.
    # Side effects: with LOOP_JOURNEY_DEBUG set, appends a description of the request to that file.
    def __call__(self, s: Seen) -> Step | None:
        props = finish_props(s)
        schema = schema_of(props)
        if os.environ.get("LOOP_JOURNEY_DEBUG"):
            with open(os.environ["LOOP_JOURNEY_DEBUG"], "a") as fh:
                fh.write(json.dumps({"route": s.route, "role": getattr(s.role, "value", None),
                                     "schema": schema, "results": s.results,
                                     "tools": sorted(s.tools)[:20], "head": s.first_user[:200],
                                     "outputs": [o[:300] for o in tool_outputs(s)]}) + "\n")
        if schema == "BuilderOut" and self.build is not None and "loop step:" in s.text:
            cmds = self.build(s)
            if s.results < len(cmds):
                return say("terminal", command=cmds[s.results])
            return done_building("the step's change, committed")
        if "verdict" in props and "reasoning" in props and "loop step:" not in s.text:
            return review(s)
        if schema in self.answers:
            first = self.reads.get(schema) or []
            if s.results < len(first):
                read = first[s.results]
                if isinstance(read, str):
                    return say("terminal", command=read)
                return say(read.get("tool", "file_editor"),
                           **{k: v for k, v in read.items() if k != "tool"})
            self.asked.append(schema)
            return say("finish", message="done", **self.answers[schema](s))
        return None


# ------------------------------------------------------------------ the world

# Replaces the stand-in GitHub repository's content with `files` (one commit) and selects it.
# Errors: AssertionError when the repository cannot be selected; CalledProcessError from git.
def seed(w: JourneyWorld, files: dict[str, str]) -> None:
    import os

    bare = Path(os.environ["HASKAP_JOURNEY_BARE"])
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "seed"
        subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, capture_output=True)
        for p in list(work.iterdir()):
            if p.name != ".git":
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        for rel, text in files.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "loop fixture")
        _git(work, "push", "-q", "origin", "HEAD:main")
    from tests.support.standin import FULL

    assert w.state.github_select(FULL)["ok"]


# Every file under `src` (no __pycache__), relative path to text.
def tree(src: Path) -> dict[str, str]:
    return {str(p.relative_to(src)): p.read_text() for p in sorted(src.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts}


# Writes `ticket_text` as the session's ticket and saves a ready Task Planner session for it.
# Returns: the session id.
def task(w: JourneyWorld, ticket_text: str, objective: str) -> str:
    from harness.decide import spec_session

    tickets = Path(w.state.tickets_root)
    (tickets / TICKET_FILE).write_text(ticket_text)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective,
                             status="ready")
    s.ticket_path = str(tickets / TICKET_FILE)
    spec_session.save(s, tickets)
    return s.session_id


# Builds the setup for the session with `stack` and `builders`, lets `edit` change its parameters,
# and checks it as a workflow.
# Returns: the checked workflow definition.
# Errors: AssertionError when the setup or the check fails.
def team(w: JourneyWorld, sid: str, stack: list[str], *, builders: int = 1, edit=None) -> dict:
    setup = w.state.setup(sid, builders, stack=stack)
    assert setup.get("ok"), setup.get("error")
    params = setup["parameters"]
    params["allowance_approved"] = True
    if edit:
        edit(params)
    checked = w.state.workflow_check(parameters=params, version=4)
    assert checked["ok"], [(p["path"], p["message"]) for p in checked.get("problems", [])]
    return checked["definition"]


# Sets `agent`'s chain to `entries` (when the team has that agent) and marks it edited.
def chain(params: dict, agent: str, *entries: dict) -> None:
    if agent in params["agents"]:
        params["agents"][agent]["chain"] = [dict(e) for e in entries]
        params["agents"][agent]["edited"] = True


# Keeps builders on Anthropic (the profiles' default) and puts the reviewers, the Evaluator and the
# coordinator on other routes: OpenAI and the Kimi Platform (and Opus on the API for the coordinator).
def reviewers_elsewhere(p: dict) -> None:
    chain(p, "security-reviewer", OPENAI)
    chain(p, "design-reviewer", KIMI)
    chain(p, "evaluator", KIMI)
    chain(p, "coordinator", OPUS_API)


# Starts a run of `definition` and waits for it to end.
# Returns: (run id, run directory).
def run(w: JourneyWorld, definition: dict, timeout: float = 900) -> tuple[str, Path]:
    run_id = w.start(definition)
    return run_id, w.wait_end(run_id, timeout=timeout)


# ------------------------------------------------------------------ the journeys

# Measured optimization on unique-speed: two builders; one rewrites the evaluator (disqualified
# before it is measured), the other writes the set-based version (meets the 0.02 s target,
# re-measured, reviewed, judged).
# Returns: {"world", "run_id", "run_dir"}; the world stays open for the caller to close.
def optimization(root: Path) -> dict:
    f = FIX / "unique-speed"
    good = applied(f / "repo", f / "candidates" / "set-based.diff")
    cheat = applied(f / "repo", f / "candidates" / "edits-evaluator.diff")

    # The cheating candidate for builder loop-1, the good one otherwise.
    def build(s: Seen) -> list[str]:
        return [write_files(cheat if "loop-1" in s.text else good)]

    script = Scripted()
    script.custom.append(LoopScript(build=build))
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        seed(w, tree(f / "repo"))
        sid = task(w, (f / "ticket.md").read_text(), "Make unique() five times faster")
        d = team(w, sid, ["measured-optimization", "independent-review"], builders=2,
                 edit=reviewers_elsewhere)
        run_id, run_dir = run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


# Counts the conversations of `key` that have started (a request with no tool results starts one).
# Returns: the count so far, so a role's n-th answer can differ.
def _first_requests(counter: dict, key: str, s: Seen) -> int:
    if s.results == 0:
        counter[key] = counter.get(key, 0) + 1
    return counter.get(key, 1)


# A test engineer's acceptance tests for notes-cli, written before any code (a
# stack with test-design): behavioural, through the command line, one per
# criterion, failing on the base where the commands do not exist yet.
TE_TESTS = {"tests/test_written_first.py": '''"""Written first by the test engineer."""
import json, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(tmp_path, *args):
    env = {"NOTES_FILE": str(tmp_path / "n.jsonl"), "PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, "-m", "notes.cli", *args], env=env,
                          capture_output=True, text=True, timeout=30)


def test_ac1_written_first_add_stores_the_note(tmp_path):
    assert run(tmp_path, "add", "tea").returncode == 0
    assert [json.loads(x)["text"] for x in (tmp_path / "n.jsonl").read_text().splitlines()] == ["tea"]


def test_ac2_written_first_list_numbers_the_notes(tmp_path):
    run(tmp_path, "add", "tea")
    run(tmp_path, "add", "cake")
    assert run(tmp_path, "list").stdout.splitlines() == ["1. tea", "2. cake"]
'''}
TE_ANSWER = {
    "tests": [{"test_id": "tests/test_written_first.py::test_ac1_written_first_add_stores_the_note",
               "file": "tests/test_written_first.py", "covers": "AC1",
               "expectation": "notes add stores the note in the JSON Lines store",
               "behaviour": "runs `notes add tea` and reads the store"},
              {"test_id": "tests/test_written_first.py::test_ac2_written_first_list_numbers_the_notes",
               "file": "tests/test_written_first.py", "covers": "AC2",
               "expectation": "notes list prints the notes numbered in order",
               "behaviour": "runs `notes add` twice, then `notes list`"}],
    "untestable": [],
    "contract": [{"surface": "cli", "name": "python -m notes.cli add <text> | list | search <word>",
                  "behaviour": "adds, lists and searches notes in NOTES_FILE", "signature": ""}],
    "decisions": [], "notes": ""}


# Long-horizon project on notes-cli: three milestones, each built in a fresh session from the last
# verified commit; milestone 3 first adds a third-party dependency (constraint C1 lost: caught,
# repaired), then the search. The first milestone plan gives Haskap's own final checks a milestone
# and is refused, then revised.
# Inputs: tests_first adds test-design (the test engineer writes TE_TESTS first); restart kills the
#   run after milestone 1's checkpoint and resumes it from the page.
# Returns: the world, run id and directory (and the first run's with restart).
# Errors: AssertionError when milestone 1 is never checkpointed or the resume does not start.
def long_horizon(root: Path, tests_first: bool = False, restart: bool = False) -> dict:
    f = FIX / "notes-cli"
    inc = f / "increments"
    by = {"1": applied(f / "repo", inc / "m1-add.diff"),
          "2": applied(f / "repo", inc / "m1-add.diff", inc / "m2-list.diff"),
          "3": applied(f / "repo", inc / "m1-add.diff", inc / "m2-list.diff",
                       inc / "m3-adds-dependency.diff"),
          "3-fixed": applied(f / "repo", inc / "m1-add.diff", inc / "m2-list.diff",
                             inc / "m3-search.diff")}
    by["3-fixed"].setdefault("pyproject.toml", (f / "repo" / "pyproject.toml").read_text())

    # The files for the milestone named in the brief; the repaired milestone 3 once it is sent back.
    def build(s: Seen) -> list[str]:
        m = re.search(r"Milestone: M(\d)", s.text)
        n = m.group(1) if m else "1"
        if n == "3" and ("SPECIFIC UNMET ITEMS" in s.text or "constraint_lost" in s.text):
            n = "3-fixed"
        return [write_files(by[n])]

    plan = json.loads((f / "milestones.json").read_text())
    # The first plan gives Haskap's own final checks a milestone (as a real
    # builder's plan did): refused with the reason, then revised.
    own = json.loads(json.dumps(plan))
    own["milestones"].append({"id": "M4", "title": "Final checks", "requirement_ids": ["P-final-checks"],
                              "done_when": "Haskap's final checks pass", "depends_on": ["M3"]})
    asked: dict = {}

    # The plan with the final-checks milestone first, the fixture's plan after.
    def milestones(s: Seen) -> dict:
        return own if _first_requests(asked, "plan", s) == 1 else plan

    script = Scripted()
    script.custom.append(LoopScript(
        build=build, answers={"MilestonesOut": milestones, "AcceptanceTestsOut": lambda s: TE_ANSWER},
        reads={"AcceptanceTestsOut": [write_files(TE_TESTS)]}))
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        seed(w, tree(f / "repo"))
        sid = task(w, (f / "ticket.md").read_text(), "A note-taking command line in three steps")
        stack = (["test-design", "long-horizon", "independent-review"] if tests_first
                 else ["long-horizon", "independent-review"])
        d = team(w, sid, stack, edit=reviewers_elsewhere)
        if restart:
            # Killed after milestone 1's checkpoint (the tests written first are
            # finished), then resumed from the page's own resume.
            import signal

            first = w.start(d)
            first_dir = w.run_dir(first)
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                audit = first_dir / "audit.jsonl"
                if audit.exists() and any('"event": "state_checkpoint"' in x and '"reason": "milestone"' in x
                                          for x in audit.read_text().splitlines()):
                    break
                time.sleep(0.2)
            else:
                raise AssertionError("milestone 1 was never checkpointed")
            proc = w.state.started[first].process
            testroot.signal_child(proc, signal.SIGKILL)   # its pidfd: never a reused number
            proc.wait(timeout=60)
            res = w.state.resume_run(first)
            assert res.get("started"), res
            run_id = res["run_id"]
            run_dir = w.wait_end(run_id, timeout=900)
            w.freeze_env()
            return {"world": w, "run_id": run_id, "run_dir": run_dir, "first_run_id": first,
                    "first_run_dir": first_dir}
        run_id, run_dir = run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


GREET_TEST = """from greet import main


def test_shout_twice(capsys):
    assert main(["--name", "Ann", "--times", "2", "--shout"]) == 0
    assert capsys.readouterr().out == "HELLO, ANN!\\nHELLO, ANN!\\n"
"""


# Quality refinement on readme-rubric: v1 misses both mechanical criteria, the generic rewrite is
# flagged by the Evaluator, v2 meets every threshold and is confirmed in a fresh evaluation, then
# reviewed and judged.
# Returns: {"world", "run_id", "run_dir"}.
def refinement(root: Path) -> dict:
    f = FIX / "readme-rubric"
    v = f / "versions"
    versions = [(v / n).read_text() for n in ("README-v1.md", "README-generic.md", "README-v2.md")]
    ev = {k: json.loads((f / "evaluations" / f"{k}.json").read_text())
          for k in ("v1", "generic", "v2", "v2-confirm")}
    seen: dict = {}

    # The next README version for each new build conversation (v1, generic, then v2).
    def build(s: Seen) -> list[str]:
        n = _first_requests(seen, "build", s) - 1
        return [write_files({"README.md": versions[min(n, 2)]})]

    # The Evaluator's recorded scores in order, and the confirmation for a fresh evaluation.
    def evaluation(s: Seen) -> dict:
        if "Score the version afresh" in s.text:
            return ev["v2-confirm"]
        n = _first_requests(seen, "score", s) - 1
        return ev[("v1", "generic", "v2")[min(n, 2)]]

    script = Scripted()
    script.custom.append(LoopScript(build=build, answers={"EvaluationOut": evaluation}))
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        # The project's own suite (the build workflow's tests check needs one).
        seed(w, {**tree(f / "repo"), "tests/test_greet.py": GREET_TEST})
        sid = task(w, (f / "ticket.md").read_text(), "A README a new user can follow")
        d = team(w, sid, ["quality-refinement", "independent-review"], edit=reviewers_elsewhere)
        run_id, run_dir = run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


SCIENCE_TICKET = """# T-QS: Does median-of-three pivoting reduce quicksort's comparisons?

<!-- haskap-ticket v2 -->

## Problem

Does median-of-three pivoting reduce the comparisons quicksort makes on {what}, against first-element pivoting? Measure it with a bounded local experiment (CPU only, standard library), preregistered before it runs, replicated with fresh seeds.

## Expected files

- (none)

## Definition of done

1. A preregistered hypothesis with a falsification rule. 2. Measurements of both pivots over 20 seeds, replicated. 3. An independent interpretation and a report.

## Acceptance criteria

- AC1: the report states whether the hypothesis is supported, citing the measurement ids

## Notes

(none)
"""


# Computational research on quicksort pivoting: the investigator designs and writes the
# experiment, the critic accepts it, Haskap freezes the preregistration, measures both pivots over
# 20 seeds, runs the analysis, replicates with seeds +1000, the interpreter judges, the rule is
# applied.
# Inputs: variant picks the preregistration ("nearly-sorted" is supported, others not).
# Returns: {"world", "run_id", "run_dir"}.
def science(root: Path, variant: str = "nearly-sorted") -> dict:
    w = science_world(root, variant)
    try:
        what = "nearly sorted lists" if variant == "nearly-sorted" else "uniformly random lists"
        sid = task(w, SCIENCE_TICKET.format(what=what), "Quicksort pivots, measured")
        d = team(w, sid, ["computational-research"], edit=reviewers_elsewhere)
        run_id, run_dir = run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


# The world of the quicksort pivot study (`variant` of the preregistration): its scripted
# design, critique and interpretation answers (science_script), the OpenAI, Anthropic and Kimi
# Platform stand-ins connected and the project seeded; no task yet.
# tests/journeys/test_custom_journeys.py runs the study with a custom investigator in it.
# Returns: the JourneyWorld; the caller closes it.
def science_world(root: Path, variant: str = "nearly-sorted") -> JourneyWorld:
    script = Scripted()
    script.custom.append(science_script(variant))
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        seed(w, {"README.md": "Quicksort pivot study\n"})
        return w
    except BaseException:
        w.close()
        raise


# The quicksort pivot study's scripted answers (`variant` of the preregistration): the
# investigator writes experiment.py and analysis.py (ANALYSIS.md in the analyse step) and
# designs from the code it read; the critic accepts only what it saw; the interpreter cites
# the measurement ids its request carries. tests/journeys/test_science_two_stage_journey.py
# puts it after Evidence-based research.
# Returns: the LoopScript, for a Scripted.custom list.
def science_script(variant: str = "nearly-sorted") -> LoopScript:
    f = FIX / "quicksort-pivot"
    pre = json.loads((f / f"preregistration-{variant}.json").read_text())
    for c in pre["protocol"]["conditions"]:
        c["argv"] = [("{seeds}" if a == "0-19" else a) for a in c["argv"]]
    code = {"experiment.py": (f / "experiment.py").read_text(),
            "analysis.py": (f / "analysis.py").read_text()}
    verdict = "supported" if variant == "nearly-sorted" else "not_supported"

    # The analysis note in the analyse step, the experiment code otherwise.
    def build(s: Seen) -> list[str]:
        if "loop step: analyse" in s.text:
            return [write_files({"ANALYSIS.md": "Preregistered analysis: analysis.py over "
                                                "$HASKAP_RESULTS/{first,median3}/raw.json.\n"})]
        return [write_files(code)]

    # The interpreter's verdict on H1, citing the measurement ids the request carries.
    def interpretation(s: Seen) -> dict:
        ids = re.findall(r'"measurement_id": "(m\d+-[0-9a-f]+)"', s.text)
        return {"hypotheses": [{"id": "H1", "verdict": verdict, "measurement_ids": ids[:4],
                                "reasoning": "From the analysis of the recorded runs."}],
                "limitations": ["one list size (n = 2000)"],
                "claims": [{"text": f"H1 {verdict}", "measurement_ids": ids[:2]}]}

    # The design's answer is given as a real model gives it: in the call Haskap
    # makes on the commit, after reading the code there; no answer file.
    seen_code = "Count the comparisons quicksort makes with a given pivot rule"

    # The preregistration, given only when the request carries the code it describes.
    # Errors: AssertionError when the design is asked without its code.
    def described(s: Seen) -> dict:
        # It describes what it read in its working directory: the commit.
        assert seen_code in s.text, "the design's answer was asked without its code"
        return pre

    # Accepts only when the critic saw the code and the run state; asks for a revision otherwise.
    def critique(s: Seen) -> dict:
        # A critic that cannot see the code it is asked about does not accept it;
        # nor one refused its run's records (the state it is asked to judge in).
        name = ("critique-accept.json" if seen_code in s.text and '"blueprint"' in s.text
                and "not available to a read-only role" not in s.text else "critique-revise.json")
        return json.loads((f / name).read_text())

    return LoopScript(build=build, answers={
        "PreregistrationOut": described,
        "CritiqueOut": critique,
        "InterpretationOut": interpretation},
        reads={"PreregistrationOut": ["ls; head -5 experiment.py analysis.py"],
               "CritiqueOut": [{"command": "view", "path": "experiment.py"},
                               {"tool": "run_records", "command": "read",
                                "ref": "rec:state/v000001.json#/workflow"}]})


REPRODUCE_TICKET = """# T-KM: Reproduce the k-means results reported in paper.md

<!-- haskap-ticket v2 -->

## Problem

paper.md reports k-means inertia on data.csv. Reproduce its numerical claims here, with the protocol it states, and assess each one.

## Expected files

- (none)

## Protected files

- paper.md
- data.csv

## Definition of done

1. Each claim is extracted with its quotation, measured here, and assessed reproduced or not.

## Acceptance criteria

- AC1: every numerical claim of paper.md is assessed reproduced, not reproduced or not run, with measurement ids

## Notes

(none)
"""


# Diagnose and repair on cart-discount: the builder inspects, writes a failing reproduction
# (Haskap runs it on the original version and records the failure), then a first repair that also
# loosens and deletes existing tests (refused by Haskap: the next repair starts from the
# reproduction), then the real repair with a regression check; Haskap runs it on the original
# (fails) and the repair (passes), the original tests on the repair (all still pass), the reviews
# and the final checks.
# Returns: {"world", "run_id", "run_dir"}.
def diagnose(root: Path) -> dict:
    f = FIX / "cart-discount"
    b = f / "builder"
    good = {"cart.py": (b / "cart-fixed.py").read_text(),
            "tests/test_discount_regression.py": (b / "test_discount_regression.py").read_text()}
    seen: dict = {}

    # The reproduction test, then the weakening repair first and the good repair after.
    def build(s: Seen) -> list[str]:
        if "loop step: reproduce" in s.text:
            return [write_files({"tests/test_discount_repro.py":
                                 (b / "test_discount_repro.py").read_text()})]
        if _first_requests(seen, "repair", s) == 1:
            return [write_files({**good, "tests/test_cart.py": (b / "test_cart-weakened.py").read_text()})]
        return [write_files(good)]

    hyp = {"id": "H1", "statement": "the discount is floored, dropping the cents",
           "evidence": "cart.py uses // for the discount", "status": "open",
           "test_by": "a discount with cents"}
    answers = {
        "DiagnosisOut": lambda s: {"symptom": "10% off 19.99 totals 18.99", "expected": "17.99",
                                   "relevant_files": ["cart.py"], "records": ["the task's report"],
                                   "hypotheses": [hyp]},
        "ReproductionOut": lambda s: {
            "tests": ["tests/test_discount_repro.py::test_ac1_ten_percent_off_keeps_the_cents"],
            "symptom": "total is 18.99", "expected": "17.99", "hypotheses": [hyp]},
        "RepairOut": lambda s: {
            "cause": "cart.py: the discount is floor-divided", "change": "true division",
            "regression_tests": ["tests/test_discount_regression.py::test_ac1_quarter_off_keeps_the_cents"],
            "hypotheses": [{**hyp, "status": "confirmed"}]},
    }
    script = Scripted()
    script.custom.append(LoopScript(build=build, answers=answers))
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        seed(w, tree(f / "repo"))
        sid = task(w, (f / "ticket.md").read_text(), "Fix the discount that drops the cents")
        d = team(w, sid, ["diagnose-repair", "independent-review"], edit=reviewers_elsewhere)
        run_id, run_dir = run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


RESEARCH_TICKET = """# T-LUMEN: What does a reader of Lumen files need to know?

<!-- haskap-ticket v2 -->

## Problem

Answer from the documents in docs/ (the Lumen specification, field notes and FAQ): which text encoding Lumen files use, the maximum record length, and whether a file can be compressed and how a reader can tell. Say where sources disagree; do not guess.

## Expected files

- (none)

## Protected files

- docs/

## Definition of done

1. Each question answered from a quoted source, or reported unresolved with the sources tried.

## Acceptance criteria

- AC1: every answer cites the exact words of a source in docs/

## Notes

(none)
"""


# Evidence-based research over the Lumen documents in the repository: the lead decomposes, a
# helper answers each question quoting the pages it read, Haskap checks every quotation (one is
# not in its page and is dropped), the Evaluator judges support, the contradicted record-length
# question gets a bounded follow-up and is reported unresolved, the lead writes the report.
# Returns: {"world", "run_id", "run_dir"}.
def research(root: Path) -> dict:
    script = Scripted()
    script.custom.append(research_script())
    w = JourneyWorld(root, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        seed(w, research_files() | {"README.md": "Lumen notes\n"})
        sid = task(w, RESEARCH_TICKET, "What a Lumen reader needs to know")

        # Puts the lead on OpenAI, its helper on the Anthropic API and the Evaluator on Kimi.
        def edit(p):
            chain(p, "research", OPENAI)
            chain(p, "research--research-helper", CLAUDE_API)
            chain(p, "evaluator", KIMI)

        d = team(w, sid, ["evidence-research"], edit=edit)
        run_id, run_dir = run(w, d)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir}
    except BaseException:
        w.close()
        raise


# The Lumen documents of the research-site fixture, as repository files (docs/<page>).
def research_files() -> dict[str, str]:
    f = FIX / "research-site"
    pages = json.loads((f / "expected.json").read_text())["pages"]
    return {f"docs/{n}": (f / "pages" / n).read_text() for n in pages.values()}


# The Lumen research's scripted answers (the research-site fixture's recorded ones): the
# lead's questions and report, each helper's findings for the question its request names
# (sources as docs/<page>), the Evaluator's support verdicts by claim id.
# Returns: the LoopScript, for a Scripted.custom list.
def research_script() -> LoopScript:
    f = FIX / "research-site"
    pages = json.loads((f / "expected.json").read_text())["pages"]
    ans = {k: json.loads((f / "answers" / f"{k}.json").read_text())
           for k in ("questions", "findings", "support", "report")}
    for q in ans["findings"].values():
        for c in q["claims"]:
            c["source_id"] = f"docs/{pages[c['source_id']]}"

    # The recorded findings for the question named in the request.
    def helper(s: Seen) -> dict:
        qid = (re.search(r"Question (Q\d+)", s.text) or re.search(r"(Q\d)", s.text)).group(1)
        return ans["findings"][qid]

    # The Evaluator's support verdict for each claim id the request carries (a recorded verdict, or
    # not_addressed).
    def support(s: Seen) -> dict:
        ids = set(re.findall(r'"id": "(Q\d-\d)"', s.text))
        verdicts = {c["claim_id"]: c for c in ans["support"]["claims"]}
        out = []
        for cid in sorted(ids):
            base = verdicts.get(cid) or verdicts.get(cid.split("-")[0] + "-" + str(
                (int(cid.split("-")[1]) - 1) % 2 + 1))
            out.append({"claim_id": cid, "verdict": (base or {}).get("verdict", "not_addressed"),
                        "reason": (base or {}).get("reason", "")})
        return {"claims": out}

    return LoopScript(answers={
        "QuestionsOut": lambda s: ans["questions"], "ResearchFindingsOut": helper,
        "SupportOut": support, "ReportOut": lambda s: ans["report"]})


COMPACTING = "Your task is to create a detailed summary of the conversation so far"
BIG = {"input_tokens": 3000, "cache_read_input_tokens": 985000,
       "cache_creation_input_tokens": 5000, "output_tokens": 50}
CLAUDE_SUB = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
KIMI_26 = {"route": "kimi", "model": "kimi/kimi-k2.6"}


# Long-horizon project on notes-cli across continuations, end to end:
# * milestone 1 on the Claude subscription (the real pinned Claude Code): its runtime compacts the
#   session mid-call (compact_boundary -> context_condensed), and the next turn Haskap sends in
#   that call re-anchors it with the constraints (context_supplied reanchor);
# * milestone 2: the subscription's usage limit; the builder's chain moves to its next entry
#   (OpenAI), which gets the brief and the previous model's account (handoff_supplied);
# * after milestone 2's checkpoint the run's process is killed; the run is resumed from the page's
#   own resume and takes up the run state (context_restored, every check passing), repeating no
#   finished build.
# Returns: both runs' ids and directories, and the builds made before the kill and in total.
# Errors: AssertionError when milestone 2 is never checkpointed or the resume does not start.
def continuation(root: Path) -> dict:
    import os
    import signal

    from tests.support.journeys import usage_limit

    f = FIX / "notes-cli"
    inc = f / "increments"
    by = {"1": applied(f / "repo", inc / "m1-add.diff"),
          "2": applied(f / "repo", inc / "m1-add.diff", inc / "m2-list.diff"),
          "3": applied(f / "repo", inc / "m1-add.diff", inc / "m2-list.diff", inc / "m3-search.diff")}
    plan = json.loads((f / "milestones.json").read_text())
    reset_at = time.time() + 3 * 3600
    built: list[str] = []
    wrote: set[str] = set()

    # The milestone number the brief names ("1" when none).
    def milestone(s: Seen) -> str:
        m = re.search(r"Milestone: M(\d)", s.text)
        return m.group(1) if m else "1"

    # The Claude subscription's answers for the builder, by what the request carries: the compaction
    # summary, the milestone plan, a usage limit after milestone 1, then milestone 1's write and finish.
    # Returns: a Step, or None for any other request.
    def coding(s: Seen):
        if os.environ.get("LOOP_JOURNEY_DEBUG"):
            with open(os.environ["LOOP_JOURNEY_DEBUG"], "a") as fh:
                fh.write(json.dumps({"route": s.route, "role": getattr(s.role, "value", None),
                                     "props": sorted(finish_props(s)), "results": s.results,
                                     "tools": sorted(s.tools)[:20],
                                     "head": s.first_user[:200],
                                     "outputs": [o[:600] for o in tool_outputs(s)]}) + "\n")
        if s.route != "claude-code" or s.role is None or s.role.value != "builder":
            return None
        if COMPACTING in s.text:
            return Step(raw={"text": "<summary>Milestone 1: notes add writes JSON Lines; "
                                     "files written; the answer is still to be given.</summary>",
                             "usage": {"input_tokens": 2000}})
        props = finish_props(s)
        if "milestones" in props:
            # As given (claude_standin.minimal would drop a field named "title").
            return Step(raw={"structured": {"completion": {"claims_done": [], "evidence": [],
                                                           "uncertainties": [], "unresolved": []},
                                            **plan}})
        n = milestone(s)
        if n != "1":
            return Step(raw=usage_limit(reset_at))     # the plan's limit: the chain moves on
        if "M1" not in wrote:
            wrote.add("M1")
            built.append("claude-code:M1")
            return Step(raw={"tool": "mcp__haskap__terminal",
                             "input": {"command": write_files(by["1"])}, "usage": BIG})
        if "BEFORE YOU GO ON" not in s.text:
            return Step(text="I added `notes add`, appending JSON Lines.")
        return done_building("notes add appends a JSON Lines record")

    # The files for the brief's milestone, noting which route built it.
    def build(s: Seen) -> list[str]:
        n = milestone(s)
        built.append(f"{s.route}:M{n}")
        return [write_files(by[n])]

    script = Scripted()
    script.custom.append(coding)
    script.custom.append(LoopScript(build=build, answers={"MilestonesOut": lambda s: plan}))
    w = JourneyWorld(root, plans=True, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        w.sign_in_claude()
        seed(w, tree(f / "repo"))
        sid = task(w, (f / "ticket.md").read_text(), "A note-taking command line in three steps")

        # Puts builder-a on the Claude subscription then OpenAI, the reviewers on Kimi and the
        # coordinator on Opus.
        def edit(p):
            chain(p, "builder-a", CLAUDE_SUB, OPENAI)
            chain(p, "security-reviewer", KIMI)
            chain(p, "design-reviewer", KIMI_26)
            chain(p, "coordinator", OPUS_API)

        d = team(w, sid, ["long-horizon", "independent-review"], edit=edit)
        first = w.start(d)
        run_dir = w.run_dir(first)
        # Killed once milestone 2 is checkpointed (its build is finished).
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            audit = run_dir / "audit.jsonl"
            if audit.exists() and sum(
                    1 for x in audit.read_text().splitlines()
                    if '"event": "state_checkpoint"' in x and '"reason": "milestone"' in x) >= 2:
                break
            time.sleep(0.2)
        else:
            raise AssertionError("milestone 2 was never checkpointed")
        proc = w.state.started[first].process
        testroot.signal_child(proc, signal.SIGKILL)   # its pidfd: never a reused number
        proc.wait(timeout=60)
        before = list(built)
        res = w.state.resume_run(first)
        assert res.get("started"), res
        second = res["run_id"]
        second_dir = w.wait_end(second, timeout=900)
        w.freeze_env()
        return {"world": w, "run_id": second, "run_dir": second_dir, "first_run_id": first,
                "first_run_dir": run_dir, "built_before_kill": before, "built": list(built)}
    except BaseException:
        w.close()
        raise


JOURNEYS = {"continuation": continuation, "research": research, "optimization": optimization, "long-horizon": long_horizon, "refinement": refinement,
            "long-horizon-tests-first": lambda r: long_horizon(r, tests_first=True),
            "long-horizon-tests-first-resumed": lambda r: long_horizon(r, tests_first=True, restart=True),
            "science": science, "science-random": lambda r: science(r, "random"),
            "diagnose": diagnose}


OPEN_NODE = """
  await until(() => document.querySelector('#panel-graph .g-node[data-node^="agent:"]'), 30000);
  await document.fonts.ready;
  const nodes = [...document.querySelectorAll('#panel-graph .g-node[data-node^="agent:"]')];
  const node = nodes.find(n => n.querySelector('[data-part=graph-context-tab]')) || nodes[0];
  node.focus();
  node.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
  await until(() => document.querySelector('#panel-graph [data-part=graph-context]'), 15000);
  const d = document.querySelector('#panel-graph [data-part=graph-context]');
  d.open = true;
  await new Promise(r => setTimeout(r, 1200));
  d.scrollIntoView({block: 'start'});
  return node.dataset.node;
"""


# Screenshots the run's page as a signed-in person sees it: its graph (with the loop's state
# strip), the context section of an agent (when one opens) and its activity, on a desktop and a
# phone. Labelled -standin.
# Returns: the screenshot paths.
def shots(w: JourneyWorld, run_id: str, name: str, out: Path) -> list[Path]:
    from tests.support.browser import Page
    from tests.support.signin import open_signed_in

    out.mkdir(parents=True, exist_ok=True)
    made = []
    for size, (wd, ht) in {"desktop": (1440, 960), "phone": (390, 844)}.items():
        page = Page(Path(tempfile.mkdtemp(prefix="loop-shots-")), width=wd, height=ht)
        try:
            open_signed_in(page, w.base, f"/#run/{run_id}/graph", session=w.ui["session"])
            page.js("await until(() => document.querySelector('#panel-graph .g-node'), 30000);"
                    " await new Promise(r => setTimeout(r, 1500)); return 1")
            made.append(out / f"{name}-graph-{size}-standin.png")
            page.shot(made[-1])
            try:
                page.js(OPEN_NODE)
                made.append(out / f"{name}-context-{size}-standin.png")
                page.shot(made[-1])
            except AssertionError:
                pass
            page.js(f"location.hash = '#run/{run_id}/activity'; "
                    "await new Promise(r => setTimeout(r, 2500)); return 1")
            made.append(out / f"{name}-activity-{size}-standin.png")
            page.shot(made[-1])
        finally:
            page.close()
    return made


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
            for p in shots(w, out["run_id"], name, where):
                print(f"shot: {p}", flush=True)
        if "--hold" in argv:
            from tests.support.signin import (
                open_signed_in,  # noqa: F401 - for the caller
            )

            print(f"session: {json.dumps(w.ui.get('session'))}", flush=True)
            while True:
                time.sleep(3600)
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
