# tests/execution/test_resume_after_rewording_journey.py
# Purpose: Checks end to end that a resume takes up a run's finished calls by their place when
#   briefs are worded anew between the run and its resume, and asks a call again only when an
#   input before it was computed again.
# Used by: pytest (scripts/run_tests.py collects it).
# The origin runs on the stand-ins: research, a test engineer, a builder whose suite fails in
# round 1, reviewers who block with a witness, a coordinator who asks for a revision, a round 2
# builder who fixes it, and then a Haskap fault in round 2's acceptance tests on a temporary copy
# (FAULT). The resume is the same build with some briefs worded anew (REWORDED). The stand-in's
# request log and the runs' records show that no call the first run finished is asked again
# while every input before it is the origin's, and that the step the fault interrupted runs.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

VENDORED = [f"vendor/openhands-sdk/openhands-{p}" for p in ("sdk", "tools", "workspace",
                                                             "agent-server")]

# ------------------------------------------------------------------ the origin's build

# Appended to harness/specialists/engine.py in a copy of this tree: overlaying round 2's
# acceptance tests fails with EBUSY as if the temporary copy could not be removed, so the run
# stops in round 2.
FAULT = '''

# ---- tests/execution/test_resume_after_rewording_journey.py
_overlay_unfaulted = _overlay_and_run


def _overlay_and_run(candidate, files, art):
    if str(art).endswith("-r2"):
        raise OSError(16, "Device or resource busy", "/tmp/haskap-acceptance-standin/tree")
    return _overlay_unfaulted(candidate, files, art)
'''


# Copies this checkout's harness, tests, config, scripts, pyproject.toml and vendored SDK
# packages into `dest` and appends FAULT to the copy's engine.py.
# Returns: `dest`.
def faulty_build(dest: Path) -> Path:
    for part in ("harness", "adapters", "tests", "config", "scripts"):
        shutil.copytree(ROOT / part, dest / part, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(ROOT / "pyproject.toml", dest / "pyproject.toml")
    for pkg in VENDORED:
        shutil.copytree(ROOT / pkg, dest / pkg, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests"))
    with open(dest / "harness" / "specialists" / "engine.py", "a", encoding="utf-8") as f:
        f.write(FAULT)
    return dest


# ------------------------------------------------------------------ the models

# Every request logged on stderr, then answered by role from the finish tool's
# fields. Round 1 and round 2 are told apart by what the call is shown.
SCENARIO = r'''
# ---------------------------------------------------------------- resume journey
import json as _rj
import os as _ro

# As shallow as run-ded8ec9be7a7's: it looks for a file and runs nothing.
_RJ_TEST = ("mkdir -p tests && printf 'import os\\n\\n\\n"
            "def test_ac1_the_module_is_there():\\n    # covers: AC1\\n"
            "    assert os.path.exists(\"src/paginate.py\")\\n' > tests/test_acceptance.py")
_RJ_ENV = ("printf 'import tempfile\\n\\n\\ndef test_the_browser_is_installed():\\n"
           "    where = tempfile.mkdtemp(prefix=\"haskap-untrusted-\")\\n"
           "    raise AssertionError(\"Executable doesn\\x27t exist at \" + where + \"/chrome\")\\n'"
           " > test_env.py")


def _rj_tools(kw):
    return sum(1 for m in kw.get("messages") or []
               if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool")


async def _resume_journey(**kw):
    props = finish_props(kw)
    text = text_of(kw)
    n = _rj_tools(kw)
    round2 = "REVISING SHARED WORK" in text or "Revision instructions" in text
    print("STAND-IN-REQUEST " + _rj.dumps({
        "props": sorted(props), "tools": n,
        "security": "You are a security reviewer" in text,
        "round1_change": "test_env.py" in text, "revising": round2}), file=sys.stderr, flush=True)

    def fin(**fields):
        return scripted_model.tool_call("finish", {"message": "done", **fields})

    def run(cmd):
        return scripted_model.tool_call("terminal", {"command": cmd})

    if "approaches" in props:
        return fin(approaches=[{"id": "A1", "overview": "ceiling division", "tradeoffs": "none"}])
    if "untestable" in props:
        if n == 0:
            return run(_RJ_TEST)
        return fin(tests=[{"test_id": "tests/test_acceptance.py::test_ac1_the_module_is_there",
                           "file": "tests/test_acceptance.py", "covers": "AC1",
                           "expectation": "the module exists"}],
                   untestable=[{"item": "AC2", "reason": "it needs a real account",
                               "cause": "external_dependency"}])
    if "implemented" in props:
        steps = ["rm -f test_env.py"] if round2 else [FIX, _RJ_ENV]
        if n < len(steps):
            return run(steps[n])
        return fin(implemented=True, what_changed="ceiling division",
                   test_added="test_a_partial_last_page_counts")
    if "verdict" in props:
        if n == 0:
            return run("cat src/paginate.py")
        if "test_env.py" in text and "You are a security reviewer" in text:
            return fin(verdict="block", reasoning="test_env.py fails the suite on every machine.",
                       findings=["test_env.py always fails"], checked=["test_env.py"],
                       evidence_claim="the suite fails",
                       evidence_command="python -m pytest -q test_env.py",
                       evidence_observed="1 failed")
        return fin(verdict="pass", reasoning="total_pages rounds up; the test covers it.",
                   checked=["src/paginate.py", "test_paginate.py"])
    if "action" in props:
        branch = re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", text)[0]
        if "test_env.py" in text:
            return fin(action="revise", rationale="test_env.py fails the suite",
                       revision_instructions="Remove test_env.py.", repair_baseline=branch)
        return fin(action="select", selected_branches=[branch], rationale="fixed")
    if "narrative" in props:
        return fin(narrative="n", blocking_issue="b", decision_needed="d")
    raise AssertionError("resume journey: an unscripted role was called: " + str(sorted(props)))


llm_mod.litellm_acompletion = _resume_journey
'''


# Writes `where`/scripted_harness.py: the CLI with this scenario's scripted models, built from
# the SCRIPTED and PROXIED constants of `tree`'s own tests/support/standin.py, with `tree`'s
# vendored SDK first on sys.path. `extra` runs before the CLI (a build that composes something
# differently).
# Returns: the script path.
def script(tree: Path, where: Path, extra: str = "") -> Path:
    import ast
    import textwrap

    found = {}
    for node in ast.parse((tree / "tests" / "support" / "standin.py").read_text()).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and getattr(node.targets[0], "id", None) in ("SCRIPTED", "PROXIED"):
            found[node.targets[0].id] = eval(  # the tree's own constant
                compile(ast.Expression(node.value), "standin", "eval"), {"textwrap": textwrap})
    head, tail = found["SCRIPTED"].format(root=str(tree)).split("from harness import cli\n")
    where.mkdir(parents=True, exist_ok=True)
    path = where / "scripted_harness.py"
    # The tree's own vendored SDK first (a scratch copy of this checkout has
    # no installation of its own).
    preamble = "import sys\nsys.path[0:0] = " + repr([str(tree / p) for p in VENDORED]) + "\n"
    path.write_text(preamble + head + SCENARIO + found["PROXIED"] + extra
                    + "from harness import cli\n" + tail)
    return path


# Returns: the stand-in's logged requests (STAND-IN-REQUEST lines) parsed from `output`.
def requests(output: str) -> list[dict]:
    return [json.loads(line.split(" ", 1)[1]) for line in output.splitlines()
            if line.startswith("STAND-IN-REQUEST ")]


# Returns: the run's audit.jsonl records, parsed.
def audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]


DEFINE = '''
import json, sys
sys.path[0:0] = {paths!r}
from harness.config import load_config
from harness.workflow import definition as wf
from harness.workflow import v4
cfg = load_config({cfg!r}, repo_path={repo!r})
d = wf.default_definition(cfg, {cfg!r}, ["prepare", "test-design", "implement", "browser-validation", "browser-screenshots", "independent-review"])
p = {{**d["parameters"], "builders": 1, "max_rounds": 2, "allowance_approved": True}}

print(json.dumps(wf.validate(v4.resolve_parameters(p, cfg, {cfg!r}), cfg, {cfg!r})))
'''


# ------------------------------------------------------------------ by place

# This build composes its builders' and reviewers' briefs in other words than
# the build that made the run: no text the resume knows finds those calls.
REWORDED = '''
from harness.specialists import engine as _rw_engine

_rw_builder, _rw_review = _rw_engine.Hooks.builder_brief, _rw_engine.Hooks.review_brief
_rw_engine.Hooks.builder_brief = (lambda self, *a, **k: _rw_builder(self, *a, **k)
                                  + "\\nREWORDED SINCE THE RUN.\\n")
_rw_engine.Hooks.review_brief = (lambda self, *a, **k: _rw_review(self, *a, **k)
                                 + "\\nREWORDED FOR REVIEWS.\\n")
'''
# And an input before the reviews that is genuinely computed again: the
# round's suite, whose output names another temporary directory each time.
SUITE_AGAIN = '''
from harness.record import taken_up as _rw_taken_up

_rw_taken_up.Origin.suite = lambda self, *a, **k: None
'''


# Makes the origin run with the faulty build against a seeded stand-in GitHub, in isolated
# XDG and HASKAP_* settings, and asserts it failed.
# Returns: {"work", "env", "base" (CLI arguments), "origin" (run id)}.
def _origin_run(tmp_path: Path) -> dict:
    from harness.decide import ticket_doc
    from harness.github.clones import ensure_clone
    from harness.models import Ticket
    from tests.support.github_world import FULL
    from tests.support.standin import seed_github, write_config

    home = tmp_path / "home"
    xdg = {"XDG_CONFIG_HOME": home / ".config", "XDG_STATE_HOME": home / ".local/state",
           "XDG_DATA_HOME": home / ".local/share", "XDG_CACHE_HOME": home / ".cache"}
    for d in xdg.values():
        d.mkdir(parents=True)
    tree = faulty_build(tmp_path / "faulty-build")
    _bare, git_base = seed_github(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    cfg = write_config(work)
    tickets = work / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text(ticket_doc.render(Ticket(
        id="T-1", problem="src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 "
                          "where it must return 2. Use ceiling division and add a regression test.",
        expected_files=("src/paginate.py", "test_paginate.py"),
        definition_of_done="1. total_pages([1,2,3], 2) == 2. 2. The suite passes.",
        acceptance_criteria=("total_pages([1,2,3], 2) == 2", "The suite passes.")),
        source="the test; no model call"))
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(("HASKAP_", "XDG_"))}
    keep = {k: v for k, v in os.environ.items() if k.startswith("HASKAP_")
            and k not in ("HASKAP_ROOTS_HOME", "HASKAP_ARCHIVE_ROOT", "HASKAP_SCRIPTED_TOKENS")}
    (tmp_path / "rt").mkdir(mode=0o700)
    env = {**base_env, **keep, **{k: str(v) for k, v in xdg.items()},
           "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_RUNTIME_DIR": str(tmp_path / "rt"), "HASKAP_SCRIPTED_TOKENS": "4000",
           "HASKAP_ARCHIVE_ROOT": str(tmp_path / "archive"), "HASKAP_ROOTS_HOME": str(home)}
    clone = ensure_clone(FULL, "main", token=None, root=xdg["XDG_DATA_HOME"] / "haskap" / "clones",
                         git_base=git_base)
    made = subprocess.run(
        [sys.executable, "-c", DEFINE.format(paths=[str(tree), *(str(tree / p) for p in VENDORED)],
                                             cfg=str(cfg), repo=str(clone))],
        cwd=work, env=env, capture_output=True, text=True, timeout=300, check=True)
    definition = json.loads(made.stdout.strip().splitlines()[-1])
    base = ["--config", str(cfg), "--tickets-root", str(tickets), "--repo", str(clone)]
    first = subprocess.run(
        [sys.executable, str(script(tree, work / "old")), *base, "run", "--ticket", str(ticket),
         "--workflow-json", json.dumps(definition)],
        cwd=work, env=env, capture_output=True, text=True, timeout=1500, check=False)
    out1 = first.stdout + first.stderr
    ids = [line.split()[2] for line in out1.splitlines() if line.startswith("run id:")]
    assert ids and any(e["event"] == "run_failed" for e in audit(work / "runs" / ids[0])), \
        out1[-3000:]
    return {"work": work, "env": env, "base": base, "origin": ids[0]}


# Resumes the origin as `new_id` with this checkout's scripted CLI plus `extra`.
# Returns: (the new run's audit records, the stand-in requests it made).
def _resume(w: dict, new_id: str, extra: str) -> tuple[list[dict], list[dict]]:
    done = subprocess.run(
        [sys.executable, str(script(ROOT, w["work"] / new_id, extra)), *w["base"], "resume",
         "--new-run-id", new_id, w["origin"]],
        cwd=w["work"], env=w["env"], capture_output=True, text=True, timeout=1500, check=False)
    run = w["work"] / "runs" / new_id
    assert (run / "audit.jsonl").exists(), (done.stdout + done.stderr)[-3000:]
    return audit(run), requests(done.stderr)


# With briefs worded anew, a finished call is taken up as the origin's at the same place
# (stage, round, candidate, role, n-th call, model) while every earlier call and check was taken
# up unchanged, and the record says so; with round 1's suite recomputed, the reviews after it
# are asked again and the record names the recomputed input.
def test_finished_calls_are_taken_up_by_their_place_when_a_brief_is_worded_anew(tmp_path):
    w = _origin_run(tmp_path)

    # ---- A: briefs worded anew, every input the origin's
    a, asked = _resume(w, "run-reworded", REWORDED)
    kinds = [tuple(r["props"]) for r in asked]
    assert not [k for k in kinds if "implemented" in k], ("a builder was asked again", kinds)
    assert not [r for r in asked if r["round1_change"]], "a round-1 review or decision again"
    assert not [e for e in a if e["event"] == "resume_take_up" and e["kind"] == "asked_again"]
    by_place = {(e["agent_role"], e["round"]) for e in a if e["event"] == "resume_take_up"
                and e["kind"] == "answer" and any("taken up by its place" in x
                                                  for x in e["earlier"])}
    assert {("builder", 1), ("builder", 2), ("security_reviewer", 1),
            ("architecture_reviewer", 1)} <= by_place, by_place
    # The interrupted step (round 2's acceptance tests) runs again, not taken up.
    assert [e for e in a if e["event"] == "check_ended" and e["check"] == "acceptance_tests"
            and e["round"] == 2 and not e.get("taken_up_from")]

    # ---- B: and round 1's suite computed again, not taken up
    b, asked = _resume(w, "run-suite-again", REWORDED + SUITE_AGAIN)
    kinds = [tuple(r["props"]) for r in asked]
    assert not [r for r in asked if "implemented" in r["props"] and not r["revising"]], \
        "round 1's builder came before the suite: still taken up by its place"
    again = {(e["agent_role"], e["round"]): e for e in b
             if e["event"] == "resume_take_up" and e["kind"] == "asked_again"}
    assert ("security_reviewer", 1) in again, again
    said = again[("security_reviewer", 1)]
    assert "tests check of round 1" in said["detail"] and said["earlier"], said
    assert [r for r in asked if "verdict" in r["props"] and r["round1_change"]], \
        "the reviews given the recomputed suite were asked again"
