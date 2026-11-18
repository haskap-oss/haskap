# tests/support/standin.py
# Purpose: The stand-ins behind the free end-to-end checks and `make demo`: a scripted model and a local GitHub.
# Used by: scripts/demo_ui.py, scripts/demo_walkthrough.py, tests/conftest.py,
#   tests/support/journey_world.py, tests/support/loop_journeys.py and 40 other test modules.
# Only two things are stood in, and they are labelled everywhere they are used:
# * the model: every agent's answer is scripted by role (a spec agent that asks one question and
#   writes the ticket, builders that fix the seeded bug, reviewers that pass it or block it, or
#   builders that hold while a switch file exists). The scripts are the SCRIPTED, EXTRA and
#   scenario strings below, written into a scripted copy of the harness CLI (write_script).
# * GitHub: a bare repository on disk seeded with `acme/widgets`, and its REST answers read from
#   that repository (tests.support.github_world.FakeGitHub).
# Everything else is the product: the UI server, `harness spec-turn`, a sandboxed `harness run`
# with the target's real suite, `harness publish`. Real providers and real GitHub are never
# contacted: isolate() removes inherited credentials and sets local-only mode.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

from tests.support.github_world import FULL, TOKEN, FakeGitHub, _ident, git

ROOT = Path(__file__).resolve().parents[2]
__all__ = ["FULL", "SCRIPTED", "TOKEN", "seed_github", "start_ui", "switches_dir", "write_config",
           "write_script"]


SCRIPTED = textwrap.dedent('''
    """`harness run` with the model scripted, by role."""
    import json, re, sys
    sys.path.insert(0, {root!r})
    import openhands.sdk.llm.llm as llm_mod
    from harness.runtime import proxy as proxy_mod
    from tests.support import run_diag, scripted_model, speedups

    speedups.install()
    # Its stacks on SIGUSR1 and SIGUSR2, when a test asks (tests/support/run_diag.py).
    run_diag.install()

    # What the patches below replace, for a script that sends its replies
    # through the egress proxy after all (PROXIED, in write_script).
    _real_acompletion = llm_mod.litellm_acompletion
    _real_forward = proxy_mod._Handler._forward

    def finish_props(kw):
        for tool in kw.get("tools") or []:
            fn = tool.get("function", {{}}) if isinstance(tool, dict) else {{}}
            if fn.get("name") == "finish":
                return set((fn.get("parameters") or {{}}).get("properties") or {{}})
        return set()

    # The Task Planner's PROJECT CONTEXT block (harness.context.project_context.render_block)
    # holds what other conversations of the project said, as reference data. The scripts
    # key on the request in front of them, so text_of leaves the block out: a planner does
    # not take another conversation's goal for this one's.
    _PROJECT_CONTEXT = re.compile(r"PROJECT CONTEXT from other conversations.*?(?:\\n\\n|\\Z)",
                                  re.S)

    # Returns: v with every PROJECT CONTEXT block taken out of its strings.
    def _own_words(v):
        if isinstance(v, str):
            return _PROJECT_CONTEXT.sub("", v)
        if isinstance(v, dict):
            return {{k: _own_words(x) for k, x in v.items()}}
        if isinstance(v, (list, tuple)):
            return [_own_words(x) for x in v]
        return v if v is None or isinstance(v, (bool, int, float)) else _own_words(str(v))

    def text_of(kw):
        return json.dumps(_own_words(kw.get("messages") or []), default=str)

    # One command: the SDK's terminal refuses several at once.
    # The probe first: what the agent's shell sees of a secret the harness was
    # started with (tests/journeys/test_end_to_end.py sets a dummy one).
    FIX = ("echo env-probe:${{CLAUDE_CODE_MESSAGING_TOKEN:-absent}} && "
           "printf 'def total_pages(items, per_page):\\n    return -(-len(items) // per_page)\\n'"
           " > src/paginate.py && printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
           "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n'"
           " >> test_paginate.py")

    async def acompletion(**kw):
        props = finish_props(kw)
        msgs = kw.get("messages") or []
        acted = any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"
                    for m in msgs)
        if "approaches" in props:
            return scripted_model.tool_call("finish", {{"message": "done", "approaches": [
                {{"id": f"A{{i}}", "overview": f"approach {{i}}", "tradeoffs": "t"}}
                for i in (1, 2)]}})
        if "change_requests" in props:
            # A review step of a workflow of agent steps (StepReviewOut): it looks, then accepts.
            if not acted:
                return scripted_model.tool_call("terminal", {{"command": "cat src/paginate.py"}})
            return scripted_model.tool_call("finish", {{
                "message": "done", "verdict": "accept", "findings": [], "change_requests": []}})
        if "report" in props and "artifacts" in props and "done" in props:
            # A work step of a workflow of agent steps (StepOut): the fix, then its report.
            if not acted:
                return scripted_model.tool_call("terminal", {{"command": FIX}})
            return scripted_model.tool_call("finish", {{
                "message": "done", "report": "total_pages now rounds up, with a regression test.",
                "artifacts": [], "done": True}})
        if "implemented" in props:
            if not acted:
                return scripted_model.tool_call("terminal", {{"command": FIX}})
            return scripted_model.tool_call("finish", {{
                "message": "done", "implemented": True,
                "what_changed": "ceiling division", "test_added": "test_a_partial_last_page_counts"}})
        if "verdict" in props:
            # A pass must show it looked (harness.decide.review_quality, S4).
            if not acted:
                return scripted_model.tool_call("terminal", {{"command": "cat src/paginate.py"}})
            return scripted_model.tool_call("finish", {{
                "message": "done", "verdict": "pass",
                "reasoning": "total_pages now rounds up; the new test covers 3 items at 2 per page.",
                "checked": ["src/paginate.py", "test_paginate.py"]}})
        if "action" in props:
            branch = re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{{10}}", text_of(kw))[0]
            return scripted_model.tool_call("finish", {{
                "message": "done", "action": "select", "selected_branches": [branch],
                "rationale": "correct and tested"}})
        if "narrative" in props:
            return scripted_model.tool_call("finish", {{
                "message": "done", "narrative": "n", "blocking_issue": "b",
                "decision_needed": "d"}})
        if "risk" in props and "unverified" in props:
            # The dependency check: the stand-in names no risk. It runs at the
            # gate and on a revision's baseline (harness.pipeline).
            return scripted_model.tool_call("finish", {{
                "message": "done", "risk": "low", "findings": [], "unverified": [],
                "summary": "stand-in: no risk named"}})
        if "tickets" in props:
            # The planner, for a run started from an objective: one ticket.
            return scripted_model.tool_call("finish", {{"message": "done", "tickets": [{{
                "id": "T-1",
                "problem": "src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 "
                           "where it must return 2. Use ceiling division and add a regression test.",
                "expected_files": ["src/paginate.py", "test_paginate.py"],
                "definition_of_done": "1. total_pages([1,2,3], 2) == 2. 2. The suite passes."}}]}})
        raise AssertionError("E2E: an unscripted role was called: " + str(sorted(props)))

    def refuse(*a, **kw):
        raise AssertionError("E2E: a call tried to leave the machine")

    llm_mod.litellm_acompletion = acompletion
    # Every model on the chat path the script answers; the Responses API path
    # is chosen from the model name, not the config.
    llm_mod.LLM.uses_responses_api = lambda self: False
    llm_mod.litellm_completion = refuse
    llm_mod.litellm_responses = refuse
    llm_mod.litellm_aresponses = refuse
    proxy_mod._Handler._forward = refuse

    from harness import cli
    raise SystemExit(cli.main(sys.argv[1:]))
''')


# Writes a pipeline config with every root under `tmp` and the test command on this Python.
# Inputs: modes also copies the committed config/modes.
# Returns: the path of the written pipeline.yaml (agents.yaml is copied beside it).
def write_config(tmp: Path, *, modes: bool = False) -> Path:
    cfg = tmp / "cfg"
    cfg.mkdir()
    (cfg / "agents.yaml").write_text((ROOT / "config/agents.yaml").read_text())
    lines = []
    for line in (ROOT / "config/pipeline.yaml").read_text().splitlines():
        key = line.split(":", 1)[0]
        if key == "runs_root":
            line = f'runs_root: "{tmp / "runs"}"'
        elif key == "test_command":
            line = f'test_command: "{sys.executable} -m pytest -q"'
        lines.append(line)
    lines += [f'copy_root: "{tmp / "copies"}"', f'archive_root: "{tmp / "archive"}"',
              f'snapshot_root: "{tmp / "snapshots"}"', f'project_root: "{tmp / "projects"}"']
    (cfg / "pipeline.yaml").write_text("\n".join(lines) + "\n")
    if modes:
        shutil.copytree(ROOT / "config" / "modes", cfg / "modes")
    return cfg / "pipeline.yaml"


COUNTER_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Counter</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><main><h1>Counter</h1><p>Count: <span id="count">0</span></p>
<button id="inc">Add one</button></main>
<script src="app.js"></script></body></html>
"""
# The seeded bug: "Add one" adds two.
COUNTER_JS = """let count = 0;
document.getElementById('inc').onclick = () => {
  count += 2;
  document.getElementById('count').textContent = String(count);
};
"""


# Creates the stand-in GitHub: a bare `acme/widgets` repository under <tmp>/gh, seeded with a
# target that has a real bug (total_pages floors), or, with `empty`, no commits at all.
# Inputs: webapp=True adds a counter page whose button adds two; "build" adds the web application
#   of tests/support/webapp_fixture.py; "node" seeds only the tests/fixtures/node-counter app.
# Returns: (bare repository path, file:// base URL of the stand-in's git server).
# Errors: subprocess.CalledProcessError from git.
def seed_github(tmp: Path, *, empty: bool = False, webapp: bool | str = False) -> tuple[Path, str]:
    gh = tmp / "gh"
    bare = gh / f"{FULL}.git"
    if empty:
        bare.parent.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        return bare, f"file://{gh}"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True, capture_output=True)
    # Its own identity: a fresh machine has no ~/.gitconfig to commit with.
    _ident(seed)
    if webapp == "node":
        # The Node application (tests/fixtures/node-counter) and nothing else:
        # its runner is npm's, detected from package.json.
        shutil.copytree(Path(__file__).resolve().parents[1] / "fixtures" / "node-counter", seed,
                        dirs_exist_ok=True, ignore=shutil.ignore_patterns("node_modules", "dist"))
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", "main")
        return bare, f"file://{gh}"
    (seed / "src").mkdir()
    (seed / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page):\n    return len(items) // per_page\n")
    (seed / "test_paginate.py").write_text("def test_nothing():\n    pass\n")
    if webapp == "build":
        from tests.support import webapp_fixture

        webapp_fixture.write(seed)
    elif webapp:
        (seed / "site").mkdir()
        (seed / "site" / "index.html").write_text(COUNTER_HTML)
        (seed / "site" / "app.js").write_text(COUNTER_JS)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "seed")
    git(seed, "push", "-q", "origin", "main")
    return bare, f"file://{gh}"


# The person's approval to spend for a terminal `harness run` of the configuration at
# config_path (its budget.run_usd, in mode when given): the configuration's budget alone
# approves nothing, so a run of a paid API team needs `--api-spending-limit USD`.
# Returns: The arguments to add to `run`.
def spending_approval(config_path, mode: str | None = None) -> list[str]:
    from harness.config import load_config

    return ["--api-spending-limit", str(load_config(Path(config_path), mode=mode).budget.run_usd)]


EXTRA = """
_by_role = llm_mod.litellm_acompletion

import asyncio as _asyncio

import os as _os

# The stand-in provider's keys, for this child only. The UI hands no key to
# the processes it starts (harness.runtime.run_env strips every provider key
# name); a child reads the saved keys itself, and when there is none for a
# name it is given this dummy one. A key a test saved wins, as it would for a
# person.
from harness.runtime import provider_keys as _pk
# HASKAP_JOURNEY_WITHHOLD_KEYS names keys this journey has nowhere.
_withheld = set(_os.environ.get("HASKAP_JOURNEY_WITHHOLD_KEYS", "").split())
for _k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
    if _k not in _withheld and not _os.environ.get(_k) and not _pk.saved_key(_k):
        _os.environ[_k] = "sk-standin-not-a-key"


async def _with_spec(**kw):
    props = finish_props(kw)
    revised = await _revision(kw, props)
    if revised is not None:
        return revised
    # A builder holds while the test's hold file exists: time to press Stop.
    hold = _os.environ.get("HASKAP_JOURNEY_HOLD", "")
    while "implemented" in props and hold and _os.path.exists(hold):
        await _asyncio.sleep(0.5)
    # A reviewer holds while <review-hold file>@<its ticket> exists: time to
    # stop a run after its build (and its documentation) and before its review.
    rhold = _os.environ.get("HASKAP_JOURNEY_REVIEW_HOLD", "")
    while "verdict" in props and rhold and any(
            _os.path.exists(rhold + "@" + _os.path.basename(a)) for a in sys.argv[1:] if a):
        await _asyncio.sleep(0.3)
    # While the delegate file exists, a builder that holds the delegate tool
    # hands one part to a helper (a regression test, in the helper's own
    # working copy), merges it, then makes its own change.
    delegate = _os.environ.get("HASKAP_JOURNEY_DELEGATE", "")
    # On for every run while the file exists; for one run while
    # <file>@<its ticket file> does (the walkthrough's runs side by side).
    if delegate and (_os.path.exists(delegate) or any(
            _os.path.exists(delegate + "@" + _os.path.basename(a)) for a in sys.argv[1:] if a)):
        _tools = {(t.get("function") or {}).get("name") for t in kw.get("tools") or []
                  if isinstance(t, dict)}
        _n = sum(1 for m in kw.get("messages") or []
                 if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool")
        if "implemented" in props and "delegate" in _tools:
            if _n == 0:
                return scripted_model.tool_call("delegate", {
                    "operation": "assign", "task": "Add a regression test for an empty list",
                    "context": "test_paginate.py uses pytest; total_pages([], 2) should be 0.",
                    "wait": True})
            if _n == 1:
                # The helper the assignment admitted, as its result names it.
                import re as _re2
                _said = json.dumps(kw.get("messages") or [], default=str)
                _ids = _re2.findall(r'id[^d]{1,8}(d[0-9]+)', _said)
                return scripted_model.tool_call("delegate", {"operation": "integrate",
                                                             "id": _ids[-1] if _ids else "d1"})
            if _n == 2:
                # A careful builder (the walkthrough's) also refuses a
                # per_page below 1, which its reviewers ask for.
                _careful = _os.environ.get("HASKAP_DEMO_CAREFUL", "")
                if _careful and (_os.path.exists(_careful) or any(
                        _os.path.exists(_careful + "@" + _os.path.basename(a))
                        for a in sys.argv[1:] if a)):
                    return scripted_model.tool_call("terminal", {"command": (
                        "printf 'def total_pages(items, per_page):\\n    if per_page < 1:\\n"
                        "        raise ValueError(per_page)\\n"
                        "    return -(-len(items) // per_page)\\n' > src/paginate.py && "
                        "printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
                        "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n"
                        "\\n\\ndef test_per_page_below_one_is_refused():\\n    import pytest\\n"
                        "    with pytest.raises(ValueError):\\n        total_pages([1], 0)\\n' >> test_paginate.py")})
                return scripted_model.tool_call("terminal", {"command": FIX})
            return scripted_model.tool_call("finish", {
                "message": "done", "implemented": True,
                "what_changed": "ceiling division; a helper added the empty-list test",
                "test_added": "test_a_partial_last_page_counts"})
        if "report" in props:
            if _n == 0:
                return scripted_model.tool_call("terminal", {"command": (
                    "printf '\\n\\ndef test_an_empty_list_has_no_pages():\\n"
                    "    assert total_pages([], 2) == 0\\n' >> test_paginate.py")})
            # The helper holds, its first change made, while the helper-hold
            # file exists: time to stop the run with a helper at work.
            _hh = _os.environ.get("HASKAP_JOURNEY_HELPER_HOLD", "")
            while _hh and _os.path.exists(_hh):
                await _asyncio.sleep(0.3)
            return scripted_model.tool_call("finish", {
                "message": "done", "report": "Added test_an_empty_list_has_no_pages.",
                "findings": ["test_paginate.py: an empty list has no pages"],
                "changed_files": ["test_paginate.py"]})
    # Reviewers block while the test's block file exists, with evidence.
    block = _os.environ.get("HASKAP_JOURNEY_BLOCK", "")
    if "verdict" in props and block and _os.path.exists(block):
        acted = any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"
                    for m in kw.get("messages") or [])
        if not acted:
            return scripted_model.tool_call("terminal", {"command": "cat src/paginate.py"})
        return scripted_model.tool_call("finish", {"message": "done", "verdict": "block",
            "reasoning": "total_pages([], 2) must be 0; the change is not checked for an empty list.",
            "findings": ["no test covers an empty list"],
            "checked": ["src/paginate.py", "test_paginate.py"],
            "evidence_claim": "total_pages([], 2) is untested",
            "evidence_command": "python -m pytest -q test_paginate.py",
            "evidence_observed": "no test exercises an empty list"})
    if "ready" in props and "reply" in props:
        # The spec agent's turn holds while the spec-hold file exists, and
        # fails as a provider would while the spec-fail file does.
        spec_fail = _os.environ.get("HASKAP_JOURNEY_SPEC_FAIL", "")
        if spec_fail and _os.path.exists(spec_fail):
            raise RuntimeError("stand-in provider error: 503 Service Unavailable")
        # The provider rejects the key while the auth-fail file exists, with
        # the error Anthropic returns for an invalid key. Removing the file
        # stands for correcting the key: the stand-in reads no real key.
        # With a good key named, the stand-in provider checks the key this
        # turn's process was actually given (saved on the Providers page), the
        # way the real one does, and rejects any other.
        good = _os.environ.get("HASKAP_JOURNEY_GOOD_KEY", "")
        if good:
            from harness.runtime.credentials import secret_for as _secret_for
            if _secret_for("ANTHROPIC_API_KEY") != good:
                import litellm as _litellm
                raise _litellm.AuthenticationError(
                    message='AnthropicException - {"type":"error","error":{"type":'
                            '"authentication_error","message":"invalid x-api-key"}}',
                    llm_provider="anthropic", model="claude-sonnet-5")
        auth_fail = _os.environ.get("HASKAP_JOURNEY_AUTH_FAIL", "")
        if auth_fail and _os.path.exists(auth_fail):
            import litellm as _litellm
            raise _litellm.AuthenticationError(
                message='AnthropicException - {"type":"error","error":{"type":"authentication_error",'
                        '"message":"API key is invalid."},"request_id":"req_standin_0001"}',
                llm_provider="anthropic", model="claude-sonnet-5")
        # It reads a file first, as the real one does, so its progress shows;
        # then holds, if asked, with that progress on the page.
        read = any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"
                   for m in kw.get("messages") or [])
        if not read and "--repo" in sys.argv:
            repo = sys.argv[sys.argv.index("--repo") + 1]
            return scripted_model.tool_call("file_editor", {"command": "view",
                                                            "path": repo + "/src/paginate.py"})
        spec_hold = _os.environ.get("HASKAP_JOURNEY_SPEC_HOLD", "")
        while spec_hold and _os.path.exists(spec_hold):
            await _asyncio.sleep(0.3)
        # It asks what the request leaves open, and is ready once answered.
        if "no pages" not in text_of(kw).lower():
            return scripted_model.tool_call("finish", {"message": "done", "ready": False,
                "reply": "I read `src/paginate.py`. The request settles partial pages. "
                         "**Two cases it leaves open:**\\n\\n"
                         "- For an empty list, should `total_pages` return 0 or 1?\\n"
                         "- For `per_page` below 1: raise `ValueError`, or keep today's "
                         "`ZeroDivisionError`?"})
        return scripted_model.tool_call("finish", {"message": "done", "ready": True,
            "reply": "Ticket ready.",
            "ticket": {"id": "T-1",
                       "problem": "src/paginate.py:total_pages floors: total_pages([1,2,3], 2) "
                                  "returns 1 where it must return 2. Use ceiling division and "
                                  "add a regression test."
                                  # An objective that asks for it (the Documentation lanes).
                                  + (" Update its documentation in the README."
                                     if "update its documentation" in text_of(kw).lower() else ""),
                       "expected_files": ["src/paginate.py", "test_paginate.py"],
                       "definition_of_done": "1. total_pages([1,2,3], 2) == 2. 2. The suite passes.",
                       "acceptance_criteria": ["total_pages([1,2,3], 2) == 2", "The suite passes."]}})
    special = await _specialist(kw, props)
    if special is not None:
        return special
    return await _by_role(**kw)


# A revision after Request changes (harness.record.revision), scripted by the person's
# feedback: the Task Planner's revision plan, and the revision's builder, which first reads
# src/paginate.py and says whether the reviewed candidate's change was in its worktree.
async def _revision(kw, props):
    text = text_of(kw)
    # The revision's Task Planner turn and its builder hold while their hold files exist:
    # time to stop a turn, or to restart the UI while the revision run works.
    for prop, name in (("must_change", "HASKAP_JOURNEY_REVISION_PLAN_HOLD"),
                       ("implemented", "HASKAP_JOURNEY_REVISION_HOLD")):
        held = _os.environ.get(name, "")
        while prop in props and held and _os.path.exists(held) and (
                prop == "must_change" or "REQUESTED CHANGES (REVISION" in text):
            await _asyncio.sleep(0.3)
    if "must_change" in props:
        said = ""
        for m in kw.get("messages") or []:
            if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) != "user":
                continue
            c = m.get("content") if isinstance(m, dict) else getattr(m, "content", "")
            said += c if isinstance(c, str) else " ".join(
                str(p.get("text", "")) for p in c if isinstance(p, dict))
        said = said.rsplit("HUMAN: ", 1)[-1]
        if "skip the tests" in said:
            return scripted_model.tool_call("finish", {"message": "done", "reply": "No.",
                "refusal": "Skipping the tests would weaken a required check."})
        if "PLAN-INVALID-FIRST" in said and "did not pass validation" not in text:
            return scripted_model.tool_call("finish", {"message": "done",
                "reply": "Plan.", "must_change": ["src/paginate.py: refuse per_page below 1"],
                "criteria_to_reassess": ["AC9"]})
        if "acceptance test" in said.lower():
            return scripted_model.tool_call("finish", {"message": "done",
                "reply": "Refuse per_page below 1; update the empty-list acceptance test.",
                "already_correct": ["ceiling division in src/paginate.py"],
                "must_change": ["src/paginate.py: refuse per_page below 1 with ValueError"],
                "tests_to_update": ["tests/test_acceptance.py::test_an_empty_list_has_no_pages"],
                "tests_to_rerun": ["tests/test_acceptance.py"], "criteria_to_reassess": ["AC1"]})
        if "only add a test" in said.lower():
            return scripted_model.tool_call("finish", {"message": "done",
                "reply": "Add one test for an empty list; the code stays as it is.",
                "already_correct": ["ceiling division in src/paginate.py"],
                "must_change": ["test_paginate.py: add test_an_empty_list_has_no_pages"],
                "must_stay_unchanged": ["src/paginate.py"],
                "tests_to_update": ["test_an_empty_list_has_no_pages"],
                "tests_to_rerun": ["test_paginate.py"], "criteria_to_reassess": ["AC2"]})
        changes = [ln.strip(" -") for ln in said.splitlines() if ln.strip()[:2] in
                   ("1.", "2.", "3.", "4.")] or [said.strip().splitlines()[0][:200]]
        return scripted_model.tool_call("finish", {"message": "done",
            "reply": "Refuse a per_page below 1 on top of the ceiling division.",
            "already_correct": ["ceiling division in src/paginate.py"],
            "must_change": changes, "must_stay_unchanged": ["the name total_pages"],
            "tests_to_update": ["test_per_page_below_one_is_refused"],
            "tests_to_rerun": ["test_paginate.py"], "criteria_to_reassess": ["AC1", "AC2"]})
    if "implemented" in props and "REQUESTED CHANGES (REVISION" in text:
        if "BUILDER-FAILS" in text:
            raise RuntimeError("stand-in provider error: the revision's builder failed")
        tools = [m for m in kw.get("messages") or []
                 if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"]
        if not tools:
            return scripted_model.tool_call("terminal", {"command": "cat src/paginate.py"})
        seen = json.dumps(tools[0], default=str)
        if len(tools) == 1:
            if "only add a test" in text.lower():
                cmd = ("printf '\\n\\ndef test_an_empty_list_has_no_pages():\\n"
                       "    assert total_pages([], 2) == 0\\n' >> test_paginate.py")
            else:
                cmd = ("printf 'def total_pages(items, per_page):\\n    if per_page < 1:\\n"
                       "        raise ValueError(per_page)\\n"
                       "    return -(-len(items) // per_page)\\n' > src/paginate.py && "
                       "printf '\\n\\ndef test_per_page_below_one_is_refused():\\n"
                       "    import pytest\\n    with pytest.raises(ValueError):\\n"
                       "        total_pages([1], 0)\\n' >> test_paginate.py")
            return scripted_model.tool_call("terminal", {"command": cmd})
        had = "-(-len(items) // per_page)" in seen
        return scripted_model.tool_call("finish", {"message": "done", "implemented": True,
            "what_changed": ("STARTED FROM THE REVIEWED CANDIDATE: its ceiling division was in "
                             "the worktree. " if had else "WORKTREE WITHOUT THE CANDIDATE. ")
                            + "Made the requested changes.",
            "test_added": "test_paginate.py"})
    return None


def _tools_offered(kw):
    return {(t.get("function") or {}).get("name") for t in kw.get("tools") or [] if isinstance(t, dict)}


def _tool_msgs(kw):
    return [m for m in kw.get("messages") or []
            if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"]


def _images(kw):
    import hashlib as _hashlib
    import base64 as _b64
    out = []
    for m in kw.get("messages") or []:
        content = m.get("content") if isinstance(m, dict) else getattr(m, "content", None)
        for part in content if isinstance(content, list) else []:
            if isinstance(part, dict) and part.get("type") == "image_url":
                url = (part.get("image_url") or {}).get("url", "")
                if url.startswith("data:image/png;base64,"):
                    out.append(_hashlib.sha256(_b64.b64decode(url.split(",", 1)[1])).hexdigest())
    return out


# The specialists, scripted. Each says in its answer what reached its request
# (images by digest, the browser tool), so a test can check it.
async def _specialist(kw, props):
    text = text_of(kw)
    if "checks" in props and "observations" in props:          # browser acceptance
        if "haskap_browser" not in _tools_offered(kw):
            raise AssertionError("E2E: the browser tool did not reach the acceptance agent's request")
        plan = [{"op": "goto", "path": "/"}, {"op": "click", "selector": "#inc"},
                {"op": "assert_text", "selector": "#count", "text": "1"},
                {"op": "screenshot", "name": "after-one-click"}]
        n = len(_tool_msgs(kw))
        if n < len(plan):
            return scripted_model.tool_call("haskap_browser", plan[n])
        return scripted_model.tool_call("finish", {"message": "done", "checks": [
            {"criterion": "Pressing Add one once shows 1", "assertions": ["A1"],
             "outcome": "checked", "note": "clicked once and read the count"}],
            "observations": []})
    if "findings" in props and "looked_at" in props:            # visual inspector
        ids = _re.findall(r"- (S[0-9]+): [0-9]+x[0-9]+", text)
        digests = _images(kw)
        return scripted_model.tool_call("finish", {"message": "done", "findings": [
            {"screenshot": ids[0] if ids else "S1", "severity": "minor",
             "finding": "The Add one button sits close to the count at the narrow size.",
             "where": "below the heading"},
            {"screenshot": "S9", "severity": "major", "finding": "A screenshot that was never shown.",
             "where": ""}],
            "looked_at": ids, "overall": "images received: " + ", ".join(digests)})
    if "completed" in props and "steps" in props:               # simulated user
        if "haskap_browser" not in _tools_offered(kw):
            raise AssertionError("E2E: the browser tool did not reach the simulated user's request")
        plan = [{"op": "goto", "path": "/"}, {"op": "screenshot", "name": "first-look"},
                {"op": "click", "selector": "#inc"}, {"op": "read", "selector": "#count"}]
        n = len(_tool_msgs(kw))
        if n < len(plan):
            return scripted_model.tool_call("haskap_browser", plan[n])
        return scripted_model.tool_call("finish", {"message": "done", "completed": True, "steps": [
            {"action": "opened the page", "expected": "a counter at 0", "happened": "the counter showed 0"},
            {"action": "pressed Add one", "expected": "the count to read 1",
             "happened": "the count read 2", "trouble": "it added two"}],
            "problems": ["Add one adds two."]})
    if "statements" in props and "unchanged_because" in props:   # documentation
        # Writes the README with one link to a file that is not there, then,
        # given Haskap's link check, corrects it in its second call.
        import base64 as _b64
        fixing = "HASKAP CHECKED THE MARKDOWN FILES" in text
        if not _tool_msgs(kw):
            if fixing:
                cmd = "sed -i 's#src/pagination.py#src/paginate.py#' README.md"
            else:
                nl = chr(10)
                body = nl.join(["# widgets", "", "## Pagination", "",
                                "`total_pages(items, per_page)` returns how many pages `items` "
                                "fill; a partial last page counts ([source](src/pagination.py), "
                                "[tests](test_paginate.py)).", "",
                                # One command Haskap runs (safe) and one it
                                # never runs (external access).
                                "```sh", "grep -c 'def total_pages' src/paginate.py",
                                "pip install widgets", "```", ""])
                cmd = "echo " + _b64.b64encode(body.encode()).decode() + " | base64 -d > README.md"
            return scripted_model.tool_call("terminal", {"command": cmd})
        return scripted_model.tool_call("finish", {"message": "done",
            "files": [{"path": "README.md", "change": "created",
                       "reason": "total_pages now counts a partial last page"}],
            "statements": [{"file": "README.md", "statement": "a partial last page counts",
                            "source": "src/paginate.py:2"}],
            "checks": [{"check": "link", "target": "src/paginate.py",
                        "result": "passed" if fixing else "not_run", "note": ""}],
            "uncertainties": [], "outside_docs": []})
    if "tests" in props and "untestable" in props and "Update only these tests:" in text_of(kw):
        # A revision's test engineer (harness.specialists.engine._revise_tests): it updates
        # the empty-list test it was given, adds a test file for per_page below 1, and leaves
        # the partial-page test exactly as it was.
        if not _tool_msgs(kw):
            nl = chr(10)
            body = nl.join(["from src.paginate import total_pages", "", "",
                            "def test_an_empty_list_has_no_pages():",
                            "    assert total_pages([], 2) == 0",
                            "    assert total_pages([], 5) == 0", "", "",
                            "def test_a_partial_last_page_counts():",
                            "    assert total_pages([1, 2, 3], 2) == 2", ""])
            more = nl.join(["import pytest", "", "from src.paginate import total_pages", "", "",
                            "def test_per_page_below_one_is_refused():",
                            "    with pytest.raises(ValueError):",
                            "        total_pages([1], 0)", ""])
            import base64 as _b64
            enc, enc2 = (_b64.b64encode(x.encode()).decode() for x in (body, more))
            return scripted_model.tool_call("terminal", {"command": "echo " + enc
                + " | base64 -d > tests/test_acceptance.py && echo " + enc2
                + " | base64 -d > tests/test_acceptance_per_page.py"})
        return scripted_model.tool_call("finish", {"message": "done", "tests": [
            {"test_id": "tests/test_acceptance.py::test_an_empty_list_has_no_pages",
             "file": "tests/test_acceptance.py", "covers": "an empty list has no pages",
             "expectation": "total_pages([], n) == 0"},
            {"test_id": "tests/test_acceptance.py::test_a_partial_last_page_counts",
             "file": "tests/test_acceptance.py", "covers": "1. total_pages([1,2,3], 2) == 2",
             "expectation": "a partial page counts"},
            {"test_id": "tests/test_acceptance_per_page.py::test_per_page_below_one_is_refused",
             "file": "tests/test_acceptance_per_page.py", "covers": "per_page below 1",
             "expectation": "per_page 0 raises ValueError"}], "untestable": []})
    if "tests" in props and "untestable" in props:              # test engineer
        if not _tool_msgs(kw):
            nl = chr(10)
            body = nl.join(["from src.paginate import total_pages", "", "",
                            "def test_an_empty_list_has_no_pages():",
                            "    assert total_pages([], 2) == 0", "", "",
                            "def test_a_partial_last_page_counts():",
                            "    assert total_pages([1, 2, 3], 2) == 2", ""])
            import base64 as _b64
            enc = _b64.b64encode(body.encode()).decode()
            return scripted_model.tool_call("terminal", {"command": "mkdir -p tests && echo " + enc
                                                         + " | base64 -d > tests/test_acceptance.py"})
        return scripted_model.tool_call("finish", {"message": "done", "tests": [
            {"test_id": "tests/test_acceptance.py::test_an_empty_list_has_no_pages",
             "file": "tests/test_acceptance.py", "covers": "an empty list has no pages",
             "expectation": "total_pages([], 2) == 0"},
            {"test_id": "tests/test_acceptance.py::test_a_partial_last_page_counts",
             "file": "tests/test_acceptance.py", "covers": "1. total_pages([1,2,3], 2) == 2",
             "expectation": "a partial page counts"}], "untestable": []})
    return None


import re as _re

llm_mod.litellm_acompletion = _with_spec

import os
from pathlib import Path as _P
from harness.github import client as _gh_client
from tests.support.github_world import FakeGitHub as _Fake
_gh_client.urllib_transport = _Fake(_P(os.environ["HASKAP_JOURNEY_BARE"]), token=None)

"""


WALKTHROUGH = '\n# ---------------------------------------------------------------- walkthrough\n# A scripted task with realistic content for looking at the product: two\n# approaches, a failing test, a specific block with evidence, a revision, a\n# second round and a selection. Scripted, and labelled so wherever it is\n# shown; none of it is a measure of how a real model reviews.\nimport re as _re\nimport shlex as _shlex\n\n_base_walk = llm_mod.litellm_acompletion\n\n\ndef _walk_switch(name):\n    # On for every run while the file exists; for one run while\n    # <file>@<its ticket file or run id> does: the walkthrough prepares its\n    # runs side by side (scripts/demo_walkthrough.py).\n    path = _os.environ.get(name, "")\n    if not path:\n        return False\n    return _os.path.exists(path) or any(\n        _os.path.exists(path + "@" + _os.path.basename(a)) for a in sys.argv[1:] if a)\n\n\ndef _write(path, text):\n    # One line: the agent terminal takes one command, and printf %b expands\n    # the escaped newlines.\n    return ("printf %b " + _shlex.quote(text.replace("\\\\", "\\\\\\\\").replace("\\n", "\\\\n"))\n            + " > " + path)\n\n\n_A1 = (\'def total_pages(items, per_page):\\n\'\n       \'    """How many pages ``items`` fill at ``per_page`` a page; a partial last page counts."""\\n\'\n       \'    return -(-len(items) // per_page)\\n\')\n_A2 = (\'def total_pages(items, per_page):\\n\'\n       \'    """How many pages ``items`` fill at ``per_page`` a page; a partial last page counts."""\\n\'\n       \'    if per_page < 1:\\n\'\n       \'        raise ValueError(f"per_page must be at least 1, not {per_page}")\\n\'\n       \'    return -(-len(items) // per_page)\\n\')\n_B1 = (\'import math\\n\\n\\n\'\n       \'def total_pages(items, per_page):\\n\'\n       \'    return max(1, math.ceil(len(items) / per_page))\\n\')\n_B2 = (\'import math\\n\\n\\n\'\n       \'def total_pages(items, per_page):\\n\'\n       \'    if per_page < 1:\\n\'\n       \'        raise ValueError(f"per_page must be at least 1, not {per_page}")\\n\'\n       \'    return math.ceil(len(items) / per_page)\\n\')\n_T_HEAD = \'import pytest\\n\\nfrom src.paginate import total_pages\\n\\n\\ndef test_nothing():\\n    pass\\n\'\n_T_PARTIAL = \'\\n\\ndef test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n\'\n_T_EMPTY = \'\\n\\ndef test_an_empty_list_has_no_pages():\\n    assert total_pages([], 2) == 0\\n\'\n_T_ZERO = (\'\\n\\ndef test_per_page_below_one_is_refused():\\n\'\n           \'    with pytest.raises(ValueError):\\n        total_pages([1], 0)\\n\')\n_REVIEW_ZERO = (\'import pytest\\n\\nfrom src.paginate import total_pages\\n\\n\\n\'\n                \'def test_zero_per_page_is_a_clear_error():\\n\'\n                \'    with pytest.raises(ValueError):\\n        total_pages([1], 0)\\n\')\n\n\ndef _acted(kw):\n    return any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"\n               for m in kw.get("messages") or [])\n\n\ndef _finish(**fields):\n    return scripted_model.tool_call("finish", {"message": "done", **fields})\n\n\nasync def _walkthrough(**kw):\n    props, text = finish_props(kw), text_of(kw)\n    # Simulated time, while the demo\'s delay file exists: long enough to\n    # reload, go elsewhere and open a second tab while an agent works.\n    delay = _os.environ.get("HASKAP_DEMO_DELAY", "")\n    if delay and _os.path.exists(delay):\n        await _asyncio.sleep(10 if "reply" in props else 15 if "implemented" in props\n                             else 6 if "verdict" in props else 4)\n    # The Kimi Platform refuses this run\'s calls while a switch says so (the demo\'s chain\n    # lanes): Kimi\'s own answer for a used-up balance or a refused key, sent back through\n    # the egress proxy (PROXIED), so the run meets it as it meets the provider\'s.\n    if "kimi" in str(kw.get("model") or ""):\n        if _walk_switch("HASKAP_DEMO_KIMI_EXHAUSTED"):\n            return {"status": 429, "error": {"type": "exceeded_current_quota_error", "message":\n                    "Your account is suspended due to insufficient balance"}}\n        if _walk_switch("HASKAP_DEMO_KIMI_REFUSED"):\n            return {"status": 401, "error": {"type": "invalid_authentication_error",\n                                             "message": "Invalid Authentication"}}\n    blocked_run = _walk_switch("HASKAP_JOURNEY_BLOCK")\n    if "approaches" in props:\n        return _finish(approaches=[\n            {"id": "A1", "overview": "Replace the floor division in `total_pages` with integer "\n             "ceiling division, `-(-len(items) // per_page)`, and add a regression test for a "\n             "partial last page.",\n             "tradeoffs": "The smallest change, with no import and exact integer arithmetic "\n             "for any length. The negated floor division is a known idiom but reads less "\n             "plainly than math.ceil.",\n             "risks": "Leaves what happens for per_page below 1 to the existing behaviour, a "\n             "ZeroDivisionError for 0."},\n            {"id": "A2", "overview": "Use `math.ceil(len(items) / per_page)` and state the "\n             "empty-list result in a test.",\n             "tradeoffs": "Reads plainly as rounding up. Adds an import and float division, "\n             "which is exact for any list this code will see.",\n             "risks": "Float division is only exact up to 2**53 items; a clamp or an "\n             "off-by-one in the empty case is easy to introduce."},\n            {"id": "A3", "overview": "Compute pages with `divmod` and add one when there is a "\n             "remainder.",\n             "tradeoffs": "Explicit about the remainder; two more lines than A1.",\n             "risks": "More code to review for the same behaviour."}])\n    if "implemented" in props and _walk_switch("HASKAP_JOURNEY_DELEGATE") and any(\n            (t.get("function") or {}).get("name") == "delegate" for t in kw.get("tools") or []\n            if isinstance(t, dict)):\n        # This run\'s builder hands a part to a helper (the delegate scenario).\n        return await _base_walk(**kw)\n    if "implemented" in props:\n        b_approach = bool(_re.search(r"ASSIGNED APPROACH \\(A2\\)", text))\n        revised = "REVISION INSTRUCTIONS" in text\n        careful = _walk_switch("HASKAP_DEMO_CAREFUL")\n        if blocked_run:\n            code, tests, words = _A1, _T_HEAD + _T_PARTIAL, (\n                "Replaced floor division with integer ceiling division.",\n                "test_a_partial_last_page_counts")\n        elif b_approach:\n            code = _B2 if revised else _B1\n            tests = _T_HEAD + _T_PARTIAL + _T_EMPTY + (_T_ZERO if revised else "")\n            words = (("Removed the max(1, ...) clamp so an empty list has 0 pages, and "\n                      "per_page below 1 now raises ValueError.") if revised else\n                     "Used math.ceil so a partial last page counts, and tested the empty list.",\n                     "test_an_empty_list_has_no_pages" + (", test_per_page_below_one_is_refused"\n                                                          if revised else ""))\n        else:\n            revised = revised or careful       # a careful builder guards per_page at once\n            code = _A2 if revised else _A1\n            tests = _T_HEAD + _T_PARTIAL + (_T_EMPTY + _T_ZERO if revised else "")\n            words = (("Kept integer ceiling division and added a ValueError for per_page "\n                      "below 1, with tests for it and for an empty list.") if revised else\n                     "Replaced floor division with integer ceiling division.",\n                     "test_a_partial_last_page_counts" + (", test_per_page_below_one_is_refused"\n                                                          if revised else ""))\n        if not _acted(kw):\n            while _walk_switch("HASKAP_JOURNEY_HOLD"):\n                await _asyncio.sleep(0.5)\n            # A large data file with the change, while the demo\'s large switch\n            # exists: a diff longer than the page previews.\n            large = _walk_switch("HASKAP_DEMO_LARGE")\n            table = (" && python3 -c \\"import pathlib; pathlib.Path(\'src/page_sizes.txt\').write_text("\n                     "\'\'.join(f\'{i:06d} \' + \'x\' * 640 + chr(10) for i in range(700)))\\"")\n            return scripted_model.tool_call("terminal", {"command": _write("src/paginate.py", code)\n                                                         + " && " + _write("test_paginate.py", tests)\n                                                         + (table if large else "")})\n        # Work that takes time, as real work does: the page shows when it\n        # started and ended (tests/execution/test_run_story.py).\n        await _asyncio.sleep(1.0)\n        return _finish(implemented=True, what_changed=words[0], test_added=words[1])\n    if "verdict" in props:\n        # The packet\'s diff is the last one: the role\'s own instructions\n        # mention the heading too.\n        diff = text.rsplit("DIFF UNDER REVIEW", 1)[-1]\n        security = "You are a security reviewer" in text\n        is_b, revised = "math.ceil" in diff, "raise ValueError(" in diff\n        if blocked_run and not security:\n            if not _acted(kw):\n                return scripted_model.tool_call("terminal", {"command": "grep -n empty test_paginate.py || true"})\n            return _finish(verdict="block",\n                           reasoning="The definition of done names `total_pages([], 2) == 0`, "\n                                     "but no test covers an empty list, so the change is not "\n                                     "checked against it.",\n                           findings=["no test for an empty list"],\n                           checked=["src/paginate.py", "test_paginate.py"],\n                           evidence_claim="total_pages([], 2) == 0 is not tested",\n                           evidence_command="python -m pytest -q test_paginate.py",\n                           evidence_observed="no test exercises an empty list")\n        if not security and not revised and not is_b:\n            if not _acted(kw):\n                return scripted_model.tool_call("terminal", {"command": _write(\n                    "test_review_per_page.py", _REVIEW_ZERO)\n                    + " && python -m pytest -q test_review_per_page.py || true"})\n            return _finish(verdict="block",\n                           reasoning="`total_pages(items, 0)` still raises a bare "\n                                     "ZeroDivisionError. The definition of done does not say "\n                                     "what `per_page` below 1 should do, and a clear "\n                                     "`ValueError` costs two lines. Add it with a test.",\n                           findings=["per_page = 0 fails with ZeroDivisionError, not a clear error"],\n                           checked=["src/paginate.py"],\n                           evidence_claim="total_pages([1], 0) raises ZeroDivisionError",\n                           evidence_test_path="test_review_per_page.py",\n                           evidence_command="python -m pytest -q test_review_per_page.py",\n                           evidence_observed="ZeroDivisionError: integer division or modulo by zero")\n        if not security and not revised and is_b:\n            if not _acted(kw):\n                return scripted_model.tool_call("terminal", {"command": "python -m pytest -q test_paginate.py || true"})\n            return _finish(verdict="block",\n                           reasoning="The change clamps to at least one page with `max(1, ...)`, "\n                                     "so an empty list reports 1 page. Its own new test, "\n                                     "`test_an_empty_list_has_no_pages`, fails on this change.",\n                           findings=["max(1, ...) makes an empty list 1 page",\n                                     "the change\'s own test fails"],\n                           checked=["src/paginate.py", "test_paginate.py"],\n                           evidence_claim="total_pages([], 2) returns 1",\n                           evidence_test_path="test_paginate.py",\n                           evidence_command="python -m pytest -q test_paginate.py",\n                           evidence_observed="assert 1 == 0")\n        if not _acted(kw):\n            return scripted_model.tool_call("terminal", {"command": "cat src/paginate.py"})\n        reason = {\n            (True, False, False): "`total_pages` in `src/paginate.py` changes arithmetic only: "\n                                  "no input handling, I/O or dependency change.",\n            (True, False, True): "`total_pages` in `src/paginate.py` gains an input check "\n                                 "for `per_page`, with a test; no I/O or dependency change.",\n            (True, True, False): "`src/paginate.py` adds `import math` from the standard "\n                                 "library; no new dependency and no I/O in `total_pages`.",\n            (True, True, True): "`src/paginate.py` imports only `math`; the new check in "\n                                "`total_pages` refuses `per_page` below 1 before dividing.",\n            (False, False, True): "In `total_pages`, `per_page` below 1 now raises ValueError "\n                                  "with a clear message, and `test_paginate.py` covers a "\n                                  "partial page, an empty list and per_page 0.",\n            (False, True, True): "The `max(1, ...)` clamp is gone from `total_pages`, an "\n                                 "empty list has 0 pages and `test_paginate.py` passes. Float "\n                                 "division through math.ceil is exact for any list this code "\n                                 "will see.",\n        }.get((security, is_b, revised), "The change does what the task asks and is tested.")\n        return _finish(verdict="pass", reasoning=reason,\n                       checked=["src/paginate.py", "test_paginate.py"])\n    if "action" in props:\n        rnd = int((_re.search(r"This is round (\\d+)", text) or [0, 1])[1])\n        blocks = text.split("\\n---\\n")\n        verdicts = text.split("This is round", 1)[-1]\n        if blocked_run or (rnd == 1 and ": block" in verdicts):\n            return _finish(action="revise",\n                           rationale="No change can go forward: each has a blocking review. "\n                                     "The objections are small and specific.",\n                           revision_instructions=(\n                               "Builder of the integer-division change: keep ceiling division "\n                               "and raise ValueError when per_page is below 1, with a test. "\n                               "Builder of the math.ceil change: remove the max(1, ...) clamp "\n                               "so an empty list has 0 pages, and raise ValueError when "\n                               "per_page is below 1, with a test."\n                               if not blocked_run else\n                               "Add a test for an empty list, as the definition of done asks."))\n        # The prompt arrives as JSON text: its newlines are escaped.\n        blocks = text.split("\\\\n---\\\\n")\n        pick = next((b for b in blocks if "-(-len(items)" in b), blocks[-1])\n        branch = _re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", pick)[0]\n        return _finish(action="select", selected_branches=[branch],\n                       rationale=("Both changes now pass review and their tests. The "\n                                  "integer-division change needs no import and keeps exact "\n                                  "integer arithmetic; the math.ceil change is equally correct "\n                                  "but adds an import and float division for no gain. Taking "\n                                  "the integer-division change forward."\n                                  if len(set(_re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", text))) > 1 else\n                                  "The change passes both reviews and its tests; taking it forward."))\n    if "narrative" in props:\n        return _finish(narrative="Both rounds were blocked by the architecture reviewer for the same "\n                                 "reason: no test covers an empty list, which the definition of "\n                                 "done names.",\n                       blocking_issue="total_pages([], 2) == 0 is not tested",\n                       decision_needed="Make the task say that an empty-list test is required, "\n                                       "or relax that part of the definition of done.")\n    if "ready" in props and "reply" in props and "no pages" in text.lower():\n        return _finish(ready=True, reply="**The task is ready.** A partial last page counts, an "\n                                         "empty list has 0 pages and `per_page` below 1 raises "\n                                         "`ValueError`, each with a test.",\n                       ticket={"id": "T-1",\n                               "problem": "`total_pages(items, per_page)` in `src/paginate.py` "\n                                          "rounds down, so a partial last page is dropped: "\n                                          "`total_pages([1, 2, 3], 2)` returns 1 instead of 2. "\n                                          "Make a partial last page count and add a regression "\n                                          "test.",\n                               "expected_files": ["src/paginate.py", "test_paginate.py"],\n                               "definition_of_done": "1. total_pages([1, 2, 3], 2) == 2. "\n                                                     "2. total_pages([], 2) == 0. "\n                                                     "3. total_pages([1], 0) raises ValueError. "\n                                                     "4. The existing suite passes.", "acceptance_criteria": ["total_pages([1, 2, 3], 2) == 2", "total_pages([], 2) == 0", "total_pages([1], 0) raises ValueError", "The existing suite passes."]})\n    return await _base_walk(**kw)\n\nllm_mod.litellm_acompletion = _walkthrough\n# The walkthrough\'s Kimi Platform calls go to the provider stand-in too (PROXIED).\n_WALK_KIMI = True\n\n# The stand-in GitHub refuses pushes while the publish-fail switch exists.\nif _walk_switch("HASKAP_JOURNEY_PUBLISH_FAIL"):\n    _gh_client.urllib_transport.can_push = False\n'

# The walkthrough's answers after Request changes (scripts/demo_walkthrough.py), for a person who
# tries the revision loop by hand: the Task Planner's revision plan follows whatever feedback was
# typed, and the revision's builder reads the reviewed candidate, then adds one test on top of it
# (and, unless the feedback asks for tests only, a note in total_pages's docstring). The
# reviewers, the test engineer and the coordinator answer as in the walkthrough. Installed
# right after WALKTHROUGH (it wraps it), so these two turns never reach its builder.
WALK_REVISION = r"""
# ---------------------------------------------------------------- walkthrough revisions
import base64 as _wrb64

_base_walk_rev = llm_mod.litellm_acompletion

# The test a revision adds, by revision number (revision 2 first, then round again).
_WALK_REV_TESTS = [
    ("an_exact_multiple_adds_no_page", "total_pages([1, 2, 3, 4], 2) == 2"),
    ("one_item_is_one_page", "total_pages([1], 5) == 1"),
    ("a_long_list_counts_its_partial_page", "total_pages(list(range(101)), 10) == 11"),
]
_WALK_REV_NOTE = "An empty list has 0 pages; per_page below 1 raises ValueError."


def _walk_user_text(kw, every=False):
    said = []
    for m in kw.get("messages") or []:
        if not every and (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) != "user":
            continue
        c = m.get("content") if isinstance(m, dict) else getattr(m, "content", "")
        # Not the PROJECT CONTEXT block: other conversations' words (_own_words).
        said.append(_own_words(c if isinstance(c, str) else " ".join(
            str(p.get("text", "")) for p in c if isinstance(p, dict))))
    return "\n".join(said)


def _walk_tests_only(feedback):
    low = feedback.lower()
    return "test" in low and "only" in low


def _walk_rev_test(revision):
    name, check = _WALK_REV_TESTS[(revision - 2) % len(_WALK_REV_TESTS)]
    more = "" if revision - 2 < len(_WALK_REV_TESTS) else "_" + str(revision)
    return "test_" + name + more, check


async def _walk_revision(**kw):
    props, text = finish_props(kw), text_of(kw)
    delay = _os.environ.get("HASKAP_DEMO_DELAY", "")
    slow = bool(delay and _os.path.exists(delay))
    if "must_change" in props:
        if slow:
            await _asyncio.sleep(10)
        said = _walk_user_text(kw)
        feedback = said.rsplit("HUMAN: ", 1)[-1].strip()
        everything = _walk_user_text(kw, every=True)
        asked = list(_re.finditer(r"REVISION (\d+) REQUESTED", everything))
        revision = int(asked[-1].group(1)) if asked else 2
        facts = everything[asked[-1].start():] if asked else everything
        criteria = sorted(set(_re.findall(r"\b(AC\d+): ", facts)), key=lambda x: int(x[2:]))
        name, _check = _walk_rev_test(revision)
        tests_only = _walk_tests_only(feedback)
        lines = [ln.strip().lstrip("-*0123456789.) ").strip() for ln in feedback.splitlines()]
        lines = [ln[:200] for ln in lines if ln][:4] or ["the change asked for"]
        return _finish(
            reply=("Revision plan: keep the reviewed candidate as it is and add what you asked "
                   "on top of it: a test for one more case" + ("" if tests_only else
                   ", and the empty-list and per_page rules stated in the docstring")
                   + ". The reviewers then check the whole change again."),
            already_correct=["ceiling division in src/paginate.py: a partial last page counts",
                             "ValueError for per_page below 1"],
            must_change=(["As asked: " + ln for ln in lines]
                         + ["test_paginate.py: add " + name]
                         + ([] if tests_only else
                            ["src/paginate.py: state the empty-list and per_page rules in the "
                             "total_pages docstring"])),
            must_stay_unchanged=(["src/paginate.py"] if tests_only
                                 else ["what total_pages returns and raises"]),
            tests_to_update=["test_paginate.py::" + name],
            tests_to_rerun=["test_paginate.py"],
            criteria_to_reassess=criteria)
    if "implemented" in props and "REQUESTED CHANGES (REVISION" in text:
        said = _walk_user_text(kw)
        asked = said.split("REQUESTED CHANGES (REVISION", 1)[-1]
        revision = int((_re.match(r"\s*(\d+)", asked) or [0, 2])[1])
        feedback = asked.split("<<<", 1)[-1].split(">>>", 1)[0].strip()
        name, check = _walk_rev_test(revision)
        tests_only = _walk_tests_only(feedback)
        tools = [m for m in kw.get("messages") or []
                 if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"]
        if not tools:
            if slow:
                await _asyncio.sleep(15)
            return scripted_model.tool_call("terminal", {
                "command": "cat src/paginate.py test_paginate.py"})
        if len(tools) == 1:
            quote = '"' * 3
            edit = "\n".join([
                "import pathlib",
                "p = pathlib.Path('src/paginate.py')",
                "s = p.read_text() if p.exists() else ''",
                "old = 'a partial last page counts.' + " + repr(quote),
                "new = 'a partial last page counts.\\n\\n    ' + " + repr(_WALK_REV_NOTE)
                + " + '\\n    ' + " + repr(quote),
                "if " + repr(not tests_only) + " and " + repr(_WALK_REV_NOTE)
                + " not in s and old in s:",
                "    p.write_text(s.replace(old, new, 1))",
                "t = pathlib.Path('test_paginate.py')",
                "ts = t.read_text() if t.exists() else ''",
                "if 'from src.paginate import total_pages' not in ts:",
                "    ts = 'from src.paginate import total_pages\\n' + ts",
                "if 'def " + name + "(' not in ts:",
                "    ts = ts.rstrip('\\n') + '\\n\\n\\ndef " + name + "():\\n    assert "
                + check.replace("'", "\\'") + "\\n'",
                "    t.write_text(ts)", ""])
            enc = _wrb64.b64encode(edit.encode()).decode()
            return scripted_model.tool_call("terminal", {
                "command": "echo " + enc + " | base64 -d | python3 && python -m pytest -q "
                           "test_paginate.py"})
        await _asyncio.sleep(1.0)
        seen = json.dumps(tools[0], default=str)
        first = (feedback.splitlines() or [""])[0].strip()[:120]
        return _finish(implemented=True,
                       what_changed=(("Started from the reviewed candidate's files (revision "
                                      + str(revision - 1) + "). " if "def total_pages" in seen
                                      else "")
                                     + ("For your feedback (" + repr(first) + "): " if first
                                        else "") + "added " + name + " to test_paginate.py"
                                     + ("" if tests_only else " and stated in the total_pages "
                                        "docstring that " + _WALK_REV_NOTE[0].lower()
                                        + _WALK_REV_NOTE[1:-1]) + "."),
                       test_added=name)
    return await _base_walk_rev(**kw)

llm_mod.litellm_acompletion = _walk_revision
"""


NEWFEATURE = '\n# ---------------------------------------------------------------- new feature\n# A scripted request for new code: a snake game added as new files, to an\n# existing repository or an empty one. The spec agent\'s first ticket forgets\n# to declare its new files, the harness\'s task check refuses it, and the agent\n# corrects it within the same turn. The builder creates the files during the\n# run; nothing is seeded.\nimport re as _re\nimport shlex as _shlex\n\n_base_new = llm_mod.litellm_acompletion\n\n\ndef _nf_write(path, text):\n    return ("mkdir -p " + _shlex.quote(path.rsplit("/", 1)[0] if "/" in path else ".")\n            + " && printf %b " + _shlex.quote(text.replace("\\\\", "\\\\\\\\").replace("\\n", "\\\\n"))\n            + " > " + path)\n\n\n_SNAKE = (\'"""A snake game\\\'s rules, with no input or output."""\\n\\n\\n\'\n          \'class SnakeGame:\\n\'\n          \'    def __init__(self, width=20, height=20):\\n\'\n          \'        self.width, self.height = width, height\\n\'\n          \'        self.snake = [(width // 2, height // 2)]\\n\'\n          \'        self.direction = (1, 0)\\n\'\n          \'        self.over = False\\n\\n\'\n          \'    def turn(self, dx, dy):\\n\'\n          \'        if (dx, dy) != (-self.direction[0], -self.direction[1]):\\n\'\n          \'            self.direction = (dx, dy)\\n\\n\'\n          \'    def step(self):\\n\'\n          \'        if self.over:\\n\'\n          \'            return\\n\'\n          \'        x, y = self.snake[0]\\n\'\n          \'        head = (x + self.direction[0], y + self.direction[1])\\n\'\n          \'        if not (0 <= head[0] < self.width and 0 <= head[1] < self.height) or head in self.snake:\\n\'\n          \'            self.over = True\\n\'\n          \'            return\\n\'\n          \'        self.snake = [head] + self.snake[:-1]\\n\')\n_SNAKE_TESTS = (\'from snake import SnakeGame\\n\\n\\n\'\n                \'def test_it_moves_right_by_default():\\n\'\n                \'    g = SnakeGame(5, 5)\\n\'\n                \'    g.step()\\n\'\n                \'    assert g.snake[0] == (3, 2)\\n\\n\\n\'\n                \'def test_the_wall_ends_the_game():\\n\'\n                \'    g = SnakeGame(3, 3)\\n\'\n                \'    g.step()\\n\'\n                \'    g.step()\\n\'\n                \'    assert g.over\\n\\n\\n\'\n                \'def test_it_cannot_reverse_onto_itself():\\n\'\n                \'    g = SnakeGame(5, 5)\\n\'\n                \'    g.turn(-1, 0)\\n\'\n                \'    assert g.direction == (1, 0)\\n\')\n_NF_TICKET = {\n    "id": "T-1",\n    "problem": "Add a snake game as a new component: `SnakeGame` holds the rules (moving, "\n               "turning, walls and self-collision end the game), with tests.",\n    "definition_of_done": "1. `SnakeGame(width, height)` moves one cell per `step()`. "\n                          "2. Hitting a wall or itself sets `over`. 3. It cannot reverse onto "\n                          "itself. 4. The suite passes, including the new tests.",\n    "acceptance_criteria": ["`SnakeGame(width, height)` moves one cell per `step()`", "Hitting a wall or itself sets `over`", "It cannot reverse onto itself", "The suite passes, including the new tests"],\n}\n\n\ndef _nf_acted(kw):\n    return any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"\n               for m in kw.get("messages") or [])\n\n\ndef _nf_finish(**fields):\n    return scripted_model.tool_call("finish", {"message": "done", **fields})\n\n\nasync def _newfeature(**kw):\n    props, text = finish_props(kw), text_of(kw)\n    # Only the snake task is this script\'s; anything else goes on to the\n    # scenario beneath it (the walkthrough\'s pagination task, for one).\n    if "snake" not in text.lower():\n        return await _base_new(**kw)\n    if "ready" in props and "reply" in props and "snake" in text.lower():\n        # It looks at the repository first, as the real one does, so its\n        # activity shows; then holds while the test\'s spec-hold file exists.\n        if not _nf_acted(kw) and "--repo" in sys.argv:\n            return scripted_model.tool_call("file_editor", {\n                "command": "view", "path": sys.argv[sys.argv.index("--repo") + 1]})\n        hold = _os.environ.get("HASKAP_JOURNEY_SPEC_HOLD", "")\n        while hold and _os.path.exists(hold):\n            await _asyncio.sleep(0.3)\n        if "did not pass validation" not in text:\n            # The first draft lists the new files as if they existed.\n            return _nf_finish(ready=True, reply="Ready: a snake game with tests.",\n                              ticket={**_NF_TICKET, "expected_files": ["snake.py", "tests/test_snake.py"]})\n        return _nf_finish(ready=True,\n                          reply="**The task is ready.** A new `snake.py` with the game\'s rules and "\n                                "`tests/test_snake.py` for them. Playing it interactively is not "\n                                "covered by the automated tests.",\n                          ticket={**_NF_TICKET, "expected_files": [],\n                                  "new_files": ["snake.py", "tests/test_snake.py"],\n                                  "new_symbols": ["SnakeGame"]})\n    if "approaches" in props:\n        return _nf_finish(approaches=[\n            {"id": "A1", "overview": "A `SnakeGame` class holding the body as a list of cells.",\n             "tradeoffs": "Simple; collision checks scan the body."},\n            {"id": "A2", "overview": "The same class with a set for occupied cells.",\n             "tradeoffs": "Faster collision checks; two structures to keep in step."}])\n    if "implemented" in props:\n        if not _nf_acted(kw):\n            return scripted_model.tool_call("terminal", {"command": _nf_write("snake.py", _SNAKE)\n                                                         + " && " + _nf_write("tests/test_snake.py", _SNAKE_TESTS)})\n        return _nf_finish(implemented=True, what_changed="Added snake.py with SnakeGame and its tests.",\n                          test_added="tests/test_snake.py")\n    if "verdict" in props:\n        if not _nf_acted(kw):\n            return scripted_model.tool_call("terminal", {"command": "cat snake.py && python -m pytest -q tests/test_snake.py"})\n        return _nf_finish(verdict="pass",\n                          reasoning="`SnakeGame` in `snake.py` keeps the rules free of input and "\n                                    "output, and `tests/test_snake.py` covers moving, walls and reversal.",\n                          checked=["snake.py", "tests/test_snake.py"])\n    if "action" in props:\n        branch = _re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", text)[0]\n        return _nf_finish(action="select", selected_branches=[branch],\n                          rationale="Both candidates pass; the list-based one is simpler.")\n    return await _base_new(**kw)\n\nllm_mod.litellm_acompletion = _newfeature\n'


WEBAPP = """
# ---------------------------------------------------------------- web app
# A scripted web feature: the counter page's Add one button adds two. The
# first fix changes the arithmetic and forgets to show it, so browser
# acceptance fails and reproduces; the revision round shows the count too.
import base64 as _wb64

from harness.agents.prompts import REPAIR_HEADING as _WEB_REPAIR_HEADING

_base_web = llm_mod.litellm_acompletion

_WEB_TICKET = {
    "id": "T-1",
    "problem": "On site/index.html the Add one button adds two to the count. Make it add one "
               "and show the new count, with a regression test.",
    "expected_files": ["site/app.js"],
    "new_files": ["test_counter.py"],
    "definition_of_done": "1. Pressing Add one once shows 1. 2. The suite passes.",
    "acceptance_criteria": ["Pressing Add one once shows 1", "The suite passes"],
}


def _web_repo_builds():
    # The application with a build (tests/support/webapp_fixture.py) keeps its
    # script in src/; the spec turn names the repository on its command line.
    repo = sys.argv[sys.argv.index("--repo") + 1] if "--repo" in sys.argv else ""
    return bool(repo) and _os.path.exists(_os.path.join(repo, "build.py"))
_NL = chr(10)
_FIRST = _NL.join(["let count = 0;", "document.getElementById('inc').onclick = () => {",
                   "  count += 1;", "};", ""])
_RIGHT = _NL.join(["let count = 0;", "document.getElementById('inc').onclick = () => {",
                   "  count += 1;", "  document.getElementById('count').textContent = String(count);",
                   "};", ""])
_TEST = _NL.join(["from pathlib import Path", "", "",
                  "def test_add_one_adds_one():",
                  "    assert 'count += 1' in Path('site/app.js').read_text()", ""])


def _web_write(path, text):
    return "echo " + _wb64.b64encode(text.encode()).decode() + " | base64 -d > " + path


def _web_py(code):
    return "echo " + _wb64.b64encode(code.encode()).decode() + " | base64 -d | python3"


def _web_repo_node():
    repo = sys.argv[sys.argv.index("--repo") + 1] if "--repo" in sys.argv else ""
    return bool(repo) and _os.path.exists(_os.path.join(repo, "package.json"))


def _web_switch(name):
    path = _os.environ.get(name, "")
    return open(path).read().strip() if path and _os.path.exists(path) else ""


# The Node application's files as a builder writes them. The first fix
# forgets to show the count, as on the static page; each change kind is one
# the attribution must tell apart, chosen by the change switch.
_N_COUNTER = _NL.join(["// The next count after one press of Add one.",
                       "export function next(count) {", "  return count + 1;", "}", ""])
_N_MAIN = _NL.join(['import { next } from "./counter.js";', "", "let count = 0;",
                    'document.getElementById("inc").onclick = () => {', "  count = next(count);",
                    '  document.getElementById("count").textContent = String(count);', "};", ""])
_N_MAIN_FORGETS = _N_MAIN.replace(_NL + '  document.getElementById("count").textContent = String(count);', "")
_N_MAIN_BREAKS = 'import { format } from "./format.js";' + _NL + _N_MAIN.replace(
    "String(count)", "format(count)")
_N_TEST = _NL.join(['import { test } from "node:test";', 'import assert from "node:assert/strict";',
                    'import { next } from "../src/counter.js";', "",
                    'test("Add one adds one", () => {', "  assert.equal(next(0), 1);", "});", ""])
_N_ADD_DEP = ("import json; p = json.load(open('package.json')); "
              "p['dependencies'] = {'left-pad': '1.3.0'}; "
              "open('package.json', 'w').write(json.dumps(p, indent=2) + chr(10))")
_N_CDN = ("import pathlib; f = pathlib.Path('src/index.html'); f.write_text(f.read_text().replace("
          "'src=' + chr(34) + 'app.js', 'src=' + chr(34) + 'https://cdn.example.net/counter/app.js'))")


def _node_change(repair):
    kind = _web_switch("HASKAP_JOURNEY_CHANGE")
    main = (_N_MAIN_BREAKS if kind == "breaks-build" else
            _N_MAIN if repair or kind else _N_MAIN_FORGETS)
    cmd = (_web_write("src/counter.js", _N_COUNTER) + " && " + _web_write("src/main.js", main)
           + " && mkdir -p test && " + _web_write("test/next.test.js", _N_TEST))
    if kind == "unavailable-dependency":
        cmd += " && " + _web_py(_N_ADD_DEP)
    if kind == "blocked-resource":
        cmd += " && " + _web_py(_N_CDN)
    return cmd


def _web_acted(kw):
    return any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"
               for m in kw.get("messages") or [])


def _web_finish(**fields):
    return scripted_model.tool_call("finish", {"message": "done", **fields})


def _web_user_text(kw):
    # The person's and the task's own words, never a role's instructions:
    # a system prompt that says "encounter" is not about the counter page.
    out = []
    for m in kw.get("messages") or []:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
        if role != "user":
            continue
        # Not the PROJECT CONTEXT block: other conversations' words (_own_words).
        content = _own_words(m.get("content") if isinstance(m, dict) else getattr(m, "content", ""))
        out.append(content if isinstance(content, str) else json.dumps(content, default=str))
    return " ".join(out)


def _web_launch(text, node, repair):
    # How the finished page starts, as its builder states it in its
    # completion. The Node application declares its own (package.json's
    # scripts), so its builder states none; the launch switch "none" makes a
    # builder forget it, "none-first" only until it is told.
    forget = _web_switch("HASKAP_JOURNEY_LAUNCH")
    if node or forget == "none" or (forget == "none-first" and "did not become ready" not in text):
        return None
    if "src/app.js" in text:
        return {"services": [{"name": "web", "runtime": "python", "argv": ["python", "serve.py"],
                              "readiness_path": "/",
                              "prepare": ["python", "-m", "pip", "install", "--no-index",
                                          "--find-links", "vendor/wheels", "--target", ".deps",
                                          "-r", "requirements.txt"],
                              "build": ["python", "build.py"]}]}
    return {"services": [{"name": "site", "runtime": "static", "working_directory": "site",
                          "readiness_path": "/index.html"}], "open_path": "/"}


async def _webapp(**kw):
    props, text = finish_props(kw), text_of(kw)
    if not _re.search(r"\\bcounter\\b|Add one", _web_user_text(kw)):
        return await _base_web(**kw)
    if "ready" in props and "reply" in props:
        ticket = _WEB_TICKET
        if _web_repo_node():
            ticket = {**_WEB_TICKET, "expected_files": ["src/counter.js", "src/main.js"],
                      "new_files": ["test/next.test.js"],
                      "problem": _WEB_TICKET["problem"].replace("site/index.html", "the counter page")}
        elif _web_repo_builds():
            ticket = {**_WEB_TICKET, "expected_files": ["src/app.js"],
                      "problem": _WEB_TICKET["problem"].replace("site/index.html", "the counter page")}
        return _web_finish(ready=True, reply="**The task is ready.** Add one adds one and shows it.",
                           ticket=ticket)
    if "approaches" in props:
        return _web_finish(approaches=[{"id": "A1", "overview": "Fix the increment in site/app.js.",
                                        "tradeoffs": "Smallest change."}])
    if "implemented" in props:
        # A revision round: its task opens with Haskap's revision heading
        # (sdk_stages._repair_brief), which no first-round task carries. Read
        # from the task, not from any wording a brief or a finding may use.
        repair = _WEB_REPAIR_HEADING in _web_user_text(kw)
        if not _web_acted(kw):
            # Whichever the repository has: the Node application, the built
            # application with its script in src/, or the static page in site/.
            body = _RIGHT if repair else _FIRST
            return scripted_model.tool_call("terminal", {"command": (
                "if [ -f package.json ]; then " + _node_change(repair) + "; else "
                "if [ -f build.py ]; then F=src/app.js; else F=site/app.js; fi && "
                + _web_write("$F", body) + " && " + _web_write("test_counter.py", _TEST)
                + " && sed -i 's#site/app.js#'$F'#' test_counter.py; fi")})
        # From the task as given, not the conversation: the scripted terminal
        # command above names the Node files whatever the repository is.
        asked = _web_user_text(kw)
        node = "next.test.js" in asked or "src/counter.js" in asked
        launch = _web_launch(asked, node, repair)
        return _web_finish(implemented=True,
                           what_changed=("Add one adds one and the page shows the count."
                                         if repair else "Add one adds one."),
                           test_added=("test/next.test.js" if node
                                       else "test_counter.py::test_add_one_adds_one"),
                           **({"launch": launch} if launch else {}))
    if "verdict" in props:
        if "src/counter.js" in text:
            if not _web_acted(kw):
                return scripted_model.tool_call("terminal", {"command": "cat src/counter.js test/next.test.js"})
            return _web_finish(verdict="pass", reasoning="src/counter.js returns count + 1; "
                                                         "test/next.test.js checks next(0) is 1.",
                               checked=["src/counter.js", "test/next.test.js"])
        if not _web_acted(kw):
            return scripted_model.tool_call("terminal", {"command": "cat site/app.js"})
        return _web_finish(verdict="pass", reasoning="site/app.js adds one per press; test_counter.py "
                                                     "checks the increment.",
                           checked=["site/app.js", "test_counter.py"])
    if "tests" in props and "untestable" in props:
        # The test engineer, before any build: what AC1 states happens in the
        # page's script, which only a browser runs (the repository has no
        # JavaScript runner), so browser acceptance verifies it; the project's
        # suite shows AC2.
        return _web_finish(tests=[], untestable=[{
            "item": "AC1 Pressing Add one once shows 1",
            "reason": "The count changes in the page's script, which runs only in a browser; "
                      "the repository has no JavaScript test runner.",
            "cause": "external_dependency",
            "verification": "browser acceptance: press Add one once and read #count"}])
    if "action" in props:
        if "NOT ELIGIBLE" in text and not _web_switch("HASKAP_JOURNEY_SELECT_ANYWAY"):
            return _web_finish(action="revise", rationale="The only candidate failed a check.",
                               revision_instructions="Make the page show the new count after each press.")
        branch = _re.findall(r"harness/[A-Za-z0-9._-]+/[0-9a-f]{10}", text)[0]
        return _web_finish(action="select", selected_branches=[branch], rationale="eligible and tested")
    return await _base_web(**kw)

llm_mod.litellm_acompletion = _webapp
"""


# The Lead Builder and Lead Reviewer, scripted for the walkthrough scenario (what each does is
# in the scenario's own opening comment).
LEADS = r"""
# ---------------------------------------------------------------- leads
# A Lead Builder and a Lead Reviewer (harness/catalog/profiles), told apart by
# the instructions their variant adds to the role's own. The Lead Builder
# gives two helpers a bounded part each (the change, the tests), integrates
# them one at a time and runs the tests on the combined result. The Lead
# Reviewer has two helpers inspect their own copies of the candidate, checks
# the change itself and gives one verdict. Python runs with -B and pytest
# without its cache, so no helper leaves bytecode behind in its copy.
# Scripted, like everything here; none of it measures how a real model leads.
import re as _lre
import shlex as _lshlex

_base_lead = llm_mod.litellm_acompletion

_LEAD_CODE = ('def total_pages(items, per_page):\n'
              '    # How many pages items fill at per_page a page; a partial last page counts.\n'
              '    if per_page < 1:\n'
              '        raise ValueError(f"per_page must be at least 1, not {per_page}")\n'
              '    return -(-len(items) // per_page)\n')
_LEAD_TESTS = ('import pytest\n\nfrom src.paginate import total_pages\n\n\n'
               'def test_nothing():\n    pass\n\n\n'
               'def test_a_partial_last_page_counts():\n    assert total_pages([1, 2, 3], 2) == 2\n\n\n'
               'def test_an_empty_list_has_no_pages():\n    assert total_pages([], 2) == 0\n\n\n'
               'def test_per_page_below_one_is_refused():\n'
               '    with pytest.raises(ValueError):\n        total_pages([1], 0)\n')
_UNFIXED = 'def total_pages(items, per_page):\n    return len(items) // per_page\n'


def _lead_write(path, text):
    return ("printf %b " + _lshlex.quote(text.replace("\\", "\\\\").replace("\n", "\\n"))
            + " > " + path)


def _lead_calls(kw):
    return sum(1 for m in kw.get("messages") or []
               if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool")


def _lead_offered(kw):
    return any((t.get("function") or {}).get("name") == "delegate"
               for t in kw.get("tools") or [] if isinstance(t, dict))


def _lead_ids(kw):
    # The helpers this agent was admitted, in the order its tool results name them.
    out = []
    for m in kw.get("messages") or []:
        if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) != "tool":
            continue
        for i in _lre.findall(r'"id":\s*"(d[0-9]+)"', json.dumps(
                m.get("content") if isinstance(m, dict) else getattr(m, "content", ""),
                default=str).replace('\\"', '"')):
            if i not in out:
                out.append(i)
    return out


def _lead_do(name, **args):
    return scripted_model.tool_call(name, args)


async def _leads(**kw):
    props, text = finish_props(kw), text_of(kw)
    n = _lead_calls(kw)
    if "implemented" in props and "LEAD BUILDER" in text and _lead_offered(kw):
        if n == 0:
            return _lead_do("delegate", operation="assign", wait=False, task=(
                "Make total_pages in src/paginate.py count a partial last page with integer "
                "ceiling division, and raise ValueError when per_page is below 1."), context=(
                "Scope: src/paginate.py only; change nothing else. Expected output: the change "
                "and the files you touched. Checks: call total_pages([1, 2, 3], 2) and "
                "total_pages([], 2) and report what they return. Another helper writes the "
                "tests in test_paginate.py."))
        if n == 1:
            return _lead_do("delegate", operation="assign", wait=False, task=(
                "Write tests in test_paginate.py for total_pages: a partial last page counts, "
                "an empty list has 0 pages, and per_page below 1 raises ValueError."), context=(
                "Scope: test_paginate.py only; keep test_nothing. Expected output: the tests "
                "and the files you touched. Checks: run python -B -m pytest -q -p no:cacheprovider test_paginate.py "
                "and report the result; another helper is changing total_pages, so the new "
                "tests may fail in your copy."))
        if n == 2:
            return _lead_do("delegate", operation="results", wait=True)
        ids = _lead_ids(kw)
        if n in (3, 4):
            return _lead_do("delegate", operation="integrate", id=ids[n - 3])
        if n == 5:
            # The combined result: no conflict markers left, then the suite.
            return _lead_do("terminal", command=(
                "! grep -rn '^<<<<<<<' src test_paginate.py && python -B -m pytest -q -p no:cacheprovider test_paginate.py"))
        return _lead_do("finish", message="done", implemented=True,
                        what_changed=("Two helpers each did one part: one changed total_pages in "
                                      "src/paginate.py (ceiling division, and ValueError when "
                                      "per_page is below 1), the other wrote the tests in "
                                      "test_paginate.py, which failed in its own copy against "
                                      "the old code. I integrated both, one at a time, without "
                                      "conflicts, and ran the tests on the combined result: "
                                      "they pass. Nothing is unresolved."),
                        test_added=("test_a_partial_last_page_counts, "
                                    "test_an_empty_list_has_no_pages, "
                                    "test_per_page_below_one_is_refused"))
    if "verdict" in props and "LEAD REVIEWER" in text and _lead_offered(kw):
        if n == 0:
            return _lead_do("delegate", operation="assign", wait=False, task=(
                "Check total_pages in src/paginate.py against items 1 to 3 of the definition "
                "of done, by running it."), context=(
                "Focus: src/paginate.py. Run total_pages([1, 2, 3], 2), total_pages([], 2) and "
                "total_pages([1], 0), and report each result with the command. Inspect and "
                "report; do not fix anything."))
        if n == 1:
            return _lead_do("delegate", operation="assign", wait=False, task=(
                "Check that the tests in test_paginate.py would catch the unfixed total_pages."),
                context=("Focus: test_paginate.py. In your own copy, put back the unfixed "
                         "total_pages (return len(items) // per_page) and run python -m pytest "
                         "-q test_paginate.py; report which tests fail. Your copy is yours: "
                         "nothing you change reaches the candidate."))
        if n == 2:
            return _lead_do("delegate", operation="results", wait=True)
        if n == 3:
            return _lead_do("terminal", command="cat src/paginate.py && python -B -m pytest -q -p no:cacheprovider test_paginate.py")
        return _lead_do(
            "finish", message="done", verdict="pass",
            reasoning=("`total_pages` in `src/paginate.py` uses integer ceiling division and "
                       "refuses per_page below 1; `test_paginate.py` passes here. Two helpers on "
                       "my model inspected their own copies: one ran the three cases of the "
                       "definition of done, the other showed that the new tests fail against "
                       "the unfixed code. Both reported the empty-list case; it is recorded "
                       "once. Their findings are evidence I checked, not independent reviews."),
            findings=[],
            checked=["src/paginate.py", "test_paginate.py",
                     "python -B -m pytest -q -p no:cacheprovider test_paginate.py (mine)",
                     "the three cases of the definition of done (a helper's run)",
                     "the new tests against the unfixed code (a helper's run)"])
    # Each helper by the assignment its lead gave it, word for word.
    if "report" in props and "Make total_pages in src/paginate.py count a partial" in text:
        if n == 0:
            return _lead_do("terminal", command=_lead_write("src/paginate.py", _LEAD_CODE))
        if n == 1:
            return _lead_do("terminal", command=(
                "python -B -c 'from src.paginate import total_pages as t; print(t([1, 2, 3], 2), t([], 2))'"))
        return _lead_do("finish", message="done",
                        report="total_pages now rounds up and refuses per_page below 1.",
                        findings=["src/paginate.py: total_pages([1, 2, 3], 2) is 2 and "
                                  "total_pages([], 2) is 0"],
                        evidence=["python -c ... printed: 2 0"],
                        changed_files=["src/paginate.py"])
    if "report" in props and "Write tests in test_paginate.py for total_pages" in text:
        if n == 0:
            return _lead_do("terminal", command=_lead_write("test_paginate.py", _LEAD_TESTS))
        if n == 1:
            return _lead_do("terminal", command="python -B -m pytest -q -p no:cacheprovider test_paginate.py || true")
        return _lead_do("finish", message="done",
                        report="Wrote three tests for total_pages in test_paginate.py.",
                        findings=["test_paginate.py: a partial last page, an empty list and "
                                  "per_page below 1"],
                        evidence=["python -B -m pytest -q -p no:cacheprovider test_paginate.py: the new tests fail "
                                  "here, against the old total_pages in my copy"],
                        uncertainties=["They pass only once the change to total_pages is in."],
                        changed_files=["test_paginate.py"])
    if "report" in props and "Check total_pages in src/paginate.py against items 1 to 3" in text:
        if n == 0:
            return _lead_do("terminal", command=(
                "python -B -c 'from src.paginate import total_pages as t; print(t([1, 2, 3], 2), "
                "t([], 2))' && python -B -c 'from src.paginate import total_pages as t; t([1], 0)' "
                "2>&1 | tail -1"))
        return _lead_do("finish", message="done",
                        report="Items 1 to 3 hold on this candidate.",
                        findings=["Demonstrated: total_pages([1, 2, 3], 2) == 2",
                                  "Demonstrated: total_pages([], 2) == 0 (the empty-list case)",
                                  "Demonstrated: total_pages([1], 0) raises ValueError"],
                        evidence=["python -c ... printed 2 0, then ValueError: per_page must be "
                                  "at least 1, not 0"])
    if "report" in props and "Check that the tests in test_paginate.py would catch" in text:
        if n == 0:
            return _lead_do("terminal", command=(
                _lead_write("src/paginate.py", _UNFIXED)
                + " && python -B -m pytest -q -p no:cacheprovider test_paginate.py | tail -5 || true"))
        return _lead_do("finish", message="done",
                        report="Against the unfixed total_pages the new tests fail, so they "
                               "would catch it.",
                        findings=["Demonstrated: test_a_partial_last_page_counts and "
                                  "test_per_page_below_one_is_refused fail on the unfixed code",
                                  "Demonstrated: the empty-list test passes on both, as 0 // 2 "
                                  "is 0"],
                        evidence=["python -B -m pytest -q -p no:cacheprovider test_paginate.py in my copy, with the "
                                  "unfixed total_pages: 2 failed, 2 passed"])
    return await _base_lead(**kw)

llm_mod.litellm_acompletion = _leads
"""


# Workflow blueprints (harness.workflow.blueprints) whose leads are required to
# delegate: a Lead Researcher that hands an analysis and a verification to its
# research helper and synthesises what they return, the helper answering each,
# and leads that do not delegate while a switch says so ("lazy-lead" until
# Haskap's correction turn names the requirement (harness.workflow.blueprint_run),
# "solo-lead" never). Scripted; none of it measures how a real model leads.
BLUEPRINT_LEADS = r"""
# ---------------------------------------------------------------- blueprint leads
_base_bp = llm_mod.litellm_acompletion
_BP_FIXED = "HASKAP CHECKED THE DELEGATION RECORDS"
_BP_ANALYSE = ("Analysis: find how total_pages in src/paginate.py computes the page count "
               "and which callers depend on it.")
_BP_VERIFY = ("Verification: check against the repository what total_pages must return for "
              "an empty list and for per_page below 1.")
_BP_ALONE = ('def total_pages(items, per_page):\n'
             '    return -(-len(items) // per_page)\n')
_BP_NESTED_PART = "Tests part: have tests for total_pages written in test_paginate.py."
_BP_NESTED_TESTS = ("Nested assignment: write test_paginate.py for total_pages: a partial last "
                    "page counts, an empty list has 0 pages, per_page below 1 raises ValueError.")


def _bp_since_correction(kw):
    # Haskap's correction goes on in the same conversation: from it on, the
    # lead's work starts over (its earlier tool calls are not its delegation).
    msgs = list(kw.get("messages") or [])
    at = max((i for i, m in enumerate(msgs)
              if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "user"
              and _BP_FIXED in json.dumps(m.get("content") if isinstance(m, dict)
                                          else getattr(m, "content", ""), default=str)),
             default=None)
    if at is None:
        return kw
    head = [m for m in msgs[:at]
            if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "system"]
    return {**kw, "messages": head + msgs[at:]}


async def _bp_leads(**kw):
    # Its assignment is in the whole conversation; its work from the correction on.
    whole = text_of(kw)
    kw = _bp_since_correction(kw)
    props, text = finish_props(kw), text_of(kw)
    n = _lead_calls(kw)
    solo = _walk_switch("HASKAP_JOURNEY_SOLO_LEAD")
    lazy = _walk_switch("HASKAP_JOURNEY_LAZY_LEAD") and _BP_FIXED not in text
    alone = solo or lazy
    if "approaches" in props and "LEAD RESEARCHER" in text and _lead_offered(kw):
        # One question at a time: the verification waits for the analysis.
        if not alone and n == 0:
            return _lead_do("delegate", operation="assign", wait=True, task=_BP_ANALYSE,
                            context="Read src/paginate.py and its tests; report what you find, "
                                    "with the lines.")
        if not alone and n == 1:
            return _lead_do("delegate", operation="assign", wait=True, task=_BP_VERIFY,
                            context="Read the tests and the task's definition of done; report "
                                    "each expected result with where it is stated.")
        helped = "" if alone else (" A helper found the floor division in total_pages; "
                                   "another verified that an empty list must give 0 pages.")
        return _finish(approaches=[
            {"id": "A1", "overview": "Integer ceiling division in total_pages, with a "
             "regression test for a partial last page.",
             "tradeoffs": "Smallest change; exact integer arithmetic.",
             "risks": "per_page below 1 is left as it was." + helped},
            {"id": "A2", "overview": "math.ceil over a float division, with a test for an "
             "empty list.", "tradeoffs": "Reads plainly; adds an import.",
             "risks": "Float division for very long lists."},
            {"id": "A3", "overview": "divmod and add one for a remainder.",
             "tradeoffs": "Explicit; two more lines.", "risks": "More to review."}])
    if "report" in props and _BP_ANALYSE in text:
        return _lead_do("finish", message="done",
                        report="total_pages floors len(items) / per_page, so a partial last "
                               "page is lost.",
                        findings=["src/paginate.py: return len(items) // per_page"],
                        evidence=["read src/paginate.py"])
    if "report" in props and _BP_VERIFY in text:
        return _lead_do("finish", message="done",
                        report="The definition of done says an empty list has 0 pages and "
                               "per_page below 1 raises ValueError.",
                        findings=["definition of done item 2: total_pages([], 2) == 0",
                                  "definition of done item 3: total_pages([1], 0) raises"],
                        evidence=["the task's definition of done"])
    nested = _walk_switch("HASKAP_JOURNEY_NESTED_LEAD")
    corrected = _BP_FIXED in text
    if nested and "implemented" in props and "LEAD BUILDER" in text and _lead_offered(kw):
        # A Lead Builder with a Lead Builder under it: lazy first; then the
        # code to its builder helper and the tests to the lead under it.
        if not corrected:
            if n == 0:
                return _lead_do("terminal", command=_lead_write("src/paginate.py", _BP_ALONE))
            return _lead_do("finish", message="done", implemented=True,
                            what_changed="Changed total_pages myself.", test_added="")
        if n == 0:
            return _lead_do("delegate", operation="assign", wait=False,
                            agent="builder-a--builder-helper", task=(
                "Make total_pages in src/paginate.py count a partial last page with integer "
                "ceiling division, and raise ValueError when per_page is below 1."),
                context="Scope: src/paginate.py only.")
        if n == 1:
            return _lead_do("delegate", operation="assign", wait=False,
                            agent="builder-a--lead-builder", task=_BP_NESTED_PART,
                            context="Scope: test_paginate.py only; keep test_nothing.")
        if n == 2:
            return _lead_do("delegate", operation="results", wait=True)
        ids = _lead_ids(kw)
        if n in (3, 4):
            return _lead_do("delegate", operation="integrate", id=ids[n - 3])
        if n == 5:
            return _lead_do("terminal", command=(
                "python -B -m pytest -q -p no:cacheprovider test_paginate.py"))
        return _lead_do("finish", message="done", implemented=True,
                        what_changed=("A builder helper changed total_pages; the lead under me "
                                      "had its own helper write the tests. Integrated both; "
                                      "the tests pass."),
                        test_added="test_a_partial_last_page_counts")
    if nested and "report" in props and _BP_NESTED_PART in whole and _lead_offered(kw):
        # The lead under the lead: lazy first, then its own helper writes the tests.
        if not corrected:
            return _lead_do("finish", message="done", report="Looked at the task; nothing written.",
                            findings=[])
        if n == 0:
            return _lead_do("delegate", operation="assign", wait=True,
                            agent="builder-a--lead-builder--builder-helper",
                            task=_BP_NESTED_TESTS, context="Scope: test_paginate.py only.")
        ids = _lead_ids(kw)
        if n == 1:
            return _lead_do("delegate", operation="integrate", id=ids[0])
        return _lead_do("finish", message="done", report="My helper wrote the tests; integrated.",
                        findings=["test_paginate.py"], changed_files=["test_paginate.py"])
    if nested and "report" in props and _BP_NESTED_TESTS in whole:
        if n == 0:
            return _lead_do("terminal", command=_lead_write("test_paginate.py", _LEAD_TESTS))
        return _lead_do("finish", message="done", report="Wrote test_paginate.py.",
                        findings=["test_paginate.py"], changed_files=["test_paginate.py"])
    if "implemented" in props and "LEAD BUILDER" in text and _lead_offered(kw) and alone:
        # The lead does the work itself, without a helper: a solo lead all of
        # it (a change that passes its tests and reviews), a lazy one a start.
        if n == 0 and solo:
            return _lead_do("terminal", command=_lead_write("src/paginate.py", _LEAD_CODE)
                            + " && " + _lead_write("test_paginate.py", _LEAD_TESTS))
        if n == 0:
            return _lead_do("terminal", command=_lead_write("src/paginate.py", _BP_ALONE))
        return _lead_do("finish", message="done", implemented=True,
                        what_changed=("Changed total_pages to integer ceiling division with a "
                                      "ValueError below 1, and tested it, myself."
                                      if solo else "Changed total_pages to integer ceiling "
                                      "division myself."),
                        test_added="test_a_partial_last_page_counts" if solo else "")
    return await _base_bp(**kw)

llm_mod.litellm_acompletion = _bp_leads
"""

# Installed after every scenario: what this child holds as each credential, as fingerprints
# only, for the isolation test (tests/journeys/test_demo_isolation.py).
KEY_REPORT = """
_before_report = llm_mod.litellm_acompletion


async def _report_keys(**kw):
    # "{run}": the command's own run directory, the one place of the runs
    # folder it may write (harness.runtime.sandbox.binds_for).
    _report = _os.environ.get("HASKAP_JOURNEY_KEY_REPORT", "").replace(
        "{run}", _os.environ.get("HASKAP_SANDBOX_RUN_ID", ""))
    if _report:
        import json as _rj

        from harness.runtime.credentials import secret_for as _sf
        from harness.runtime.provider_keys import fingerprint as _fp
        with open(_report, "w") as _fh:
            _fh.write(_rj.dumps({_k: _fp(_sf(_k) or "") for _k in (
                "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GITHUB_TOKEN")}))
    return await _before_report(**kw)

llm_mod.litellm_acompletion = _report_keys
"""


PROXIED = """
# ---------------------------------------------------------------- the proxy
# The scripted decisions above still answer every call, and an error they
# raise is raised as before. A reply now goes out through the harness's own
# egress proxy to a provider stand-in in this process, which hands back
# exactly that reply in the provider's format. So the proxy reserves, checks
# the role's instructions, forwards and logs each call as it would a
# provider's, the trace carries its grant, and the run's post-run integrity
# validation reads complete evidence. A decision that is a provider's refusal
# ({"status", "error"}) is answered with that status and error body, so the
# proxy records the refusal as it records a provider's.
import time as _ptime
import uuid as _puuid
from http.server import BaseHTTPRequestHandler as _PH, ThreadingHTTPServer as _PS
import threading as _pth

_decide = llm_mod.litellm_acompletion
_queued = {}


def _call_parts(c):
    fn = c.get("function") if isinstance(c, dict) else getattr(c, "function", None)
    name = fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", "")
    args = fn.get("arguments") if isinstance(fn, dict) else getattr(fn, "arguments", "")
    return name, args or "{}"


def _as_provider(reply, path, body):
    msg = reply.choices[0].message
    calls = [_call_parts(c) for c in (getattr(msg, "tool_calls", None) or [])]
    u = reply.usage
    pin, pout = int(getattr(u, "prompt_tokens", 0) or 0), int(getattr(u, "completion_tokens", 0) or 0)
    if path.endswith("/messages"):
        content = ([{"type": "tool_use", "id": "toolu_" + _puuid.uuid4().hex[:20], "name": n,
                     "input": json.loads(a)} for n, a in calls]
                   or [{"type": "text", "text": msg.content or ""}])
        return {"id": "msg_" + _puuid.uuid4().hex[:20], "type": "message", "role": "assistant",
                "model": body.get("model", ""), "content": content,
                "stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": pin, "output_tokens": pout}}
    if path.endswith("/responses"):
        output = ([{"type": "function_call", "id": "fc_" + _puuid.uuid4().hex[:20],
                    "call_id": "call_" + _puuid.uuid4().hex[:20], "name": n, "arguments": a,
                    "status": "completed"} for n, a in calls]
                  or [{"type": "message", "id": "msg_" + _puuid.uuid4().hex[:20],
                       "role": "assistant", "status": "completed",
                       "content": [{"type": "output_text", "text": msg.content or "",
                                    "annotations": []}]}])
        return {"id": "resp_" + _puuid.uuid4().hex[:20], "object": "response",
                "created_at": int(_ptime.time()), "status": "completed",
                "model": body.get("model", ""), "output": output,
                "usage": {"input_tokens": pin, "output_tokens": pout,
                          "total_tokens": pin + pout}}
    message = {"role": "assistant", "content": None if calls else (msg.content or "")}
    if calls:
        message["tool_calls"] = [{"id": "call_" + _puuid.uuid4().hex[:20], "type": "function",
                                  "function": {"name": n, "arguments": a}} for n, a in calls]
    return {"id": "chatcmpl-" + _puuid.uuid4().hex[:20], "object": "chat.completion",
            "created": int(_ptime.time()), "model": body.get("model", ""),
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"prompt_tokens": pin, "completion_tokens": pout,
                      "total_tokens": pin + pout}}


class _Provider(_PH):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        marker = (body.get("metadata") or {}).get("user_id") or body.get("user") or ""
        reply = _queued.get(marker)
        if isinstance(reply, dict) and "status" in reply:
            # Kept for the request's retries: the provider refuses each.
            code, out = int(reply["status"]), {"error": reply.get("error") or {}}
        else:
            _queued.pop(marker, None)
            code, out = (200, _as_provider(reply, self.path, body)) if reply is not None else (
                500, {"error": {"message": "stand-in provider: no scripted reply for this request"}})
        if code == 200 and body.get("stream") and not self.path.endswith("/responses"):
            # Asked to stream (the Task Planner's turns): the same reply, as
            # the provider streams it (tests/support/stream_standin.py).
            from tests.support import stream_standin as _ss
            events = (_ss.anthropic_events(out) if self.path.endswith("/messages") else
                      _ss.chat_events(out, include_usage=bool(
                          (body.get("stream_options") or {}).get("include_usage"))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in events:
                self.wfile.write(event)
                self.wfile.flush()
            return
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


_provider = _PS(("127.0.0.1", 0), _Provider)
_pth.Thread(target=_provider.serve_forever, daemon=True).start()
_purl = "http://127.0.0.1:%d" % _provider.server_address[1]
proxy_mod.UPSTREAM.update({"anthropic": _purl, "openai": _purl + "/v1",
                           **({"kimi": _purl + "/v1"} if globals().get("_WALK_KIMI") else {})})
proxy_mod._Handler._forward = _real_forward


async def _through_proxy(**kw):
    reply = await _decide(**kw)
    marker = "scripted-" + _puuid.uuid4().hex
    _queued[marker] = reply
    return await _real_acompletion(**{**kw, "user": marker})

llm_mod.litellm_acompletion = _through_proxy
"""


# Makes a new directory for one test's scripted CLI and switch files.
# It is inside the checkout (.pytest_cache, git-ignored) because the agents' sandbox has a private
# /tmp and sees the checkout (write_script); it is new each time, so two test processes running
# tests of the same name, or a directory an interrupted run left, never share one.
# Returns: the new directory.
# Side effects: records it with testroot.own_external, so a test that fails or is killed before
#   removing it leaves nothing once the run is over or pruned.
def switches_dir(kind: str, name: str) -> Path:
    import tempfile

    from tests.support import testroot

    parent = ROOT / ".pytest_cache" / f"haskap-{kind}"
    parent.mkdir(parents=True, exist_ok=True)
    made = Path(tempfile.mkdtemp(prefix=f"{name[:20]}-", dir=parent))
    testroot.own_external(made)
    return made


# The CAD journeys' stand-ins (tests/support/cad_standin.py): the Task Planner of a CAD request,
# the CAD Builder (real source, the real CAD tools) and the CAD Reviewer (the real 3D tool), each
# answering only its own requests; anything else goes on to the scripts beneath.
CAD = """
# ---------------------------------------------------------------- cad
from tests.support import cad_standin as _cad

_base_cad = llm_mod.litellm_acompletion


def _cad_finish(**fields):
    return scripted_model.tool_call("finish", {"message": "done", **fields})


async def _cad_scenario(**kw):
    props = finish_props(kw)
    for got in (_cad.revision_plan(kw, props, _cad_finish), _cad.planner(kw, props, _cad_finish),
                _cad.steps_planner(kw, props, _cad_finish),
                _cad.builder(kw, props, scripted_model.tool_call, _cad_finish),
                _cad.reviewer(kw, props, scripted_model.tool_call, _cad_finish)):
        if got is not None:
            return got
    return await _base_cad(**kw)

llm_mod.litellm_acompletion = _cad_scenario
"""


# Writes the harness CLI with the model and GitHub stood in to <where>/scripted_harness.py.
# Inputs: where must be inside the checkout (git-ignored): agents run in the sandbox, whose /tmp is
#   private and whose $HOME is hidden except for what it binds, the checkout among them. scenario
#   adds a scripted scenario ("walkthrough", "newfeature", "webapp" or "cad").
# Returns: the script path.
def write_script(where: Path, scenario: str = "") -> Path:
    head, tail = SCRIPTED.format(root=str(ROOT)).split("from harness import cli\n")
    where.mkdir(parents=True, exist_ok=True)
    path = where / "scripted_harness.py"
    # The walkthrough carries the new-feature task and the CAD stand-ins too: each answers only
    # its own.
    extra = EXTRA + ({"walkthrough": WALKTHROUGH + WALK_REVISION + NEWFEATURE + WEBAPP + LEADS
                      + BLUEPRINT_LEADS + CAD,
                      "newfeature": NEWFEATURE, "webapp": WEBAPP, "cad": CAD}.get(scenario, ""))
    path.write_text(head + extra + KEY_REPORT + PROXIED + "from harness import cli\n" + tail)
    return path


# Cuts this process and everything it starts off from real credentials and real endpoints.
# Through harness.runtime.isolation.isolate_process: inherited credential variables (every name
# the harness treats as a credential, any *_API_KEY, the GitHub tokens) are removed; config,
# state and data directories are under `data`; HASKAP_LOCAL_ONLY is set and the egress socket
# guard installed. Then it saves the provider stand-in's dummy keys (except those named in
# HASKAP_JOURNEY_WITHHOLD_KEYS), starts that stand-in and points provider endpoints at it.
# Returns: {"provider_standin": the running stand-in, "endpoints": the endpoint map}.
# Side effects: changes os.environ and saved keys for the whole process; starts a server thread.
def isolate(data: Path) -> dict:
    import json as _json

    from harness.runtime import provider_keys
    from harness.runtime.isolation import isolate_process
    from harness.runtime.provider_keys import ENDPOINTS_ENV
    from tests.support import provider_standin

    data = Path(data)
    withheld = set(os.environ.get("HASKAP_JOURNEY_WITHHOLD_KEYS", "").split())
    isolate_process(data)
    for pid, key in provider_standin.GOOD.items():
        if f"{pid.upper()}_API_KEY" not in withheld:
            provider_keys.save(pid, key)
    stand_in = provider_standin.start()
    os.environ[ENDPOINTS_ENV] = provider_standin.endpoints(stand_in)
    return {"provider_standin": stand_in,
            "endpoints": _json.loads(provider_standin.endpoints(stand_in))}


# Makes the provider stand-in list the catalogue's models on the API routes, so Refresh models
# can be tried in the demo. Model calls are answered as usual.
# Side effects: extends stand_in.models for "anthropic" and "openai".
def demo_model_lists(stand_in) -> None:
    from harness.providers import availability

    for route in ("anthropic", "openai"):
        listed = stand_in.models.setdefault(route, [])
        listed += [m.split("/", 1)[-1] for m in availability.route_models(route)
                   if m.split("/", 1)[-1] not in listed]


# Saves the demo person's agent profiles, as set on the Agent profiles page before any
# conversation: Anthropic builds, OpenAI reviews and evaluates (another family, as blind review
# needs), every role on an API route the demo stands in for.
# Side effects: writes the saved profiles through harness.runtime.agent_profiles.save.
def save_profiles() -> None:
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents

    # A primary choice on the Anthropic route for `model`.
    def claude(model):
        return {"route": "anthropic", "model": f"anthropic/{model}"}

    # A primary choice on the OpenAI route for `model`.
    def gpt(model):
        return {"route": "openai", "model": f"openai/{model}"}

    plan = {
        "spec": claude("claude-opus-5"), "planner": claude("claude-opus-5"),
        "research": gpt("gpt-5.6-terra"), "lead-researcher": gpt("gpt-5.6-terra"),
        "research-helper": gpt("gpt-5.6-terra"),
        "builder": claude("claude-sonnet-5"), "lead-builder": claude("claude-sonnet-5"),
        "builder-helper": claude("claude-sonnet-5"),
        "reviewer-security": gpt("gpt-5.6-terra"), "reviewer-architecture": gpt("gpt-5.6-terra"),
        "lead-reviewer": gpt("gpt-5.6-terra"), "reviewer-helper": gpt("gpt-5.6-terra"),
        "evaluator": gpt("gpt-5.6-terra"),
        "coordinator": claude("claude-opus-5"), "dependency-check": claude("claude-sonnet-4-6"),
        "escalation": claude("claude-sonnet-5"), "test-engineer": claude("claude-sonnet-5"),
        "browser-acceptance": claude("claude-sonnet-5"),
        "visual-inspector": claude("claude-sonnet-5"),
        # The Documentation role, on the builders' side (Anthropic).
        "documentation": claude("claude-sonnet-5"),
        # Designer (workflows made in a conversation; subscription models only, so this API
        # choice is kept but passed over).
        "designer": claude("claude-sonnet-5"),
    }
    # Judged against every route connected: the profile is the person's earlier
    # choice, whether or not a key is there today (journeys that withhold a key
    # then see the choice kept and said unavailable, as a person would).
    rts = agents.static_routes()
    for profile, primary in plan.items():
        ap.save(profile, primary, [], rts=rts)


# Starts the real UI server with every child it starts on the stand-ins.
# Inputs: data holds the stand-in GitHub, the config and every run; switches (inside the checkout)
#   holds the scripted CLI and the hold/block switch files; demo and scenario select the demo
#   label and scripted scenario; empty_repo and webapp shape the seeded repository; mailbox adds
#   the simulated mailbox page.
# Returns: a dict with the server, its state, the isolation result, the base URL, the bare repo,
#   the switch paths, the script path and the sign-in entries from signin_world.
# Side effects: isolates the process (isolate), sets the HASKAP_JOURNEY_* and HASKAP_DEMO_*
#   switch variables and dummy provider keys in os.environ, saves profiles, replaces the GitHub
#   transport, registers the server with ui_leaks and serves on a daemon thread.
def start_ui(data: Path, switches: Path, *, port: int = 0, demo: str = "",
             scenario: str = "", empty_repo: bool = False, webapp: bool | str = False,
             mailbox: bool = False):
    from harness.config import load_config
    from harness.github import client as gh_client
    from harness.ui import server

    isolation = isolate(data)
    if demo:
        demo_model_lists(isolation["provider_standin"])
    withheld = set(os.environ.get("HASKAP_JOURNEY_WITHHOLD_KEYS", "").split())
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        if key in withheld:
            os.environ.pop(key, None)
        else:
            os.environ[key] = "sk-standin-not-a-key"
    os.environ["OPENHANDS_SUPPRESS_BANNER"] = "1"
    bare, git_base = seed_github(data, empty=empty_repo,
                                 webapp=webapp or scenario == "webapp")
    os.environ["HASKAP_JOURNEY_BARE"] = str(bare)
    os.environ["HASKAP_JOURNEY_HOLD"] = str(switches / "hold")
    os.environ["HASKAP_JOURNEY_REVIEW_HOLD"] = str(switches / "review-hold")
    os.environ["HASKAP_JOURNEY_DELEGATE"] = str(switches / "delegate")
    os.environ["HASKAP_JOURNEY_LAZY_LEAD"] = str(switches / "lazy-lead")
    os.environ["HASKAP_JOURNEY_SOLO_LEAD"] = str(switches / "solo-lead")
    os.environ["HASKAP_JOURNEY_NESTED_LEAD"] = str(switches / "nested-lead")
    os.environ["HASKAP_JOURNEY_BLOCK"] = str(switches / "block")
    os.environ["HASKAP_JOURNEY_SPEC_HOLD"] = str(switches / "spec-hold")
    os.environ["HASKAP_JOURNEY_SPEC_FAIL"] = str(switches / "spec-fail")
    os.environ["HASKAP_JOURNEY_AUTH_FAIL"] = str(switches / "auth-fail")
    os.environ["HASKAP_JOURNEY_PUBLISH_FAIL"] = str(switches / "publish-fail")
    os.environ["HASKAP_DEMO_CAREFUL"] = str(switches / "careful")
    os.environ["HASKAP_DEMO_LARGE"] = str(switches / "large")
    os.environ["HASKAP_DEMO_KIMI_EXHAUSTED"] = str(switches / "kimi-exhausted")
    os.environ["HASKAP_DEMO_KIMI_REFUSED"] = str(switches / "kimi-refused")
    os.environ["HASKAP_JOURNEY_CHANGE"] = str(switches / "change")
    os.environ["HASKAP_JOURNEY_SELECT_ANYWAY"] = str(switches / "select-anyway")
    os.environ["HASKAP_JOURNEY_LAUNCH"] = str(switches / "launch")
    os.environ["HASKAP_JOURNEY_REVISION_HOLD"] = str(switches / "revision-hold")
    os.environ["HASKAP_JOURNEY_REVISION_PLAN_HOLD"] = str(switches / "revision-plan-hold")
    config_path = write_config(data, modes=True)
    save_profiles()
    gh_client.urllib_transport = FakeGitHub(bare, token=None)
    script = write_script(switches, scenario)

    httpd = server.serve(config=load_config(config_path), config_path=config_path,
                         tickets_root=data / "tickets", port=port)
    state = httpd.RequestHandlerClass.state
    # What it starts carries its mark; closing it ends its turns (tests.support.ui_leaks).
    from tests.support import ui_leaks

    ui_leaks.register(httpd, state)
    ui_close, provider = httpd.server_close, isolation["provider_standin"]

    # Closes the UI, then the provider stand-in isolate started for it: every teardown closes
    # the UI, so the stand-in's socket never outlives its test in the worker.
    def server_close():
        import contextlib

        try:
            ui_close()
        finally:
            with contextlib.suppress(Exception):
                provider.shutdown()
                provider.server_close()

    httpd.server_close = server_close
    # A UI restart inside one world closes only the UI's own socket: the stand-in stays up for the
    # next UI (tests.support.search_switch_journeys.restart).
    httpd.close_ui_only = ui_close
    state.github_api, state.github_git = "https://api.test", git_base
    state.demo = demo

    # Rewrites a harness CLI argv to run the scripted script instead, for spec-turn, run, resume and
    # publish only.
    def scripted(argv):
        # Only the commands that call a model or GitHub. The rest (the test runner probe, for
        # example) run as they would for a person.
        argv = list(argv)
        if argv[1:3] == ["-m", "harness.cli"] and {"spec-turn", "run", "resume", "publish"} & set(argv):
            argv[1:3] = [str(script)]
        return argv

    real_argv, real_spawn = state.cli_argv, state.spawn
    state.cli_argv = lambda *a, **kw: scripted(real_argv(*a, **kw))
    state.spawn = lambda argv, **kw: real_spawn(scripted(argv), **kw)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    return {"httpd": httpd, "state": state, **signin_world(base, mailbox=mailbox),
            "isolation": isolation,
            "base": base, "bare": bare, "hold": switches / "hold",
            "block": switches / "block", "spec_hold": switches / "spec-hold",
            "spec_fail": switches / "spec-fail", "delegate": switches / "delegate",
            "switches": switches, "script": script}


# Prepares owner sign-in for the UI at `base` in this isolated, local-only process.
# Always: mail settings for sign-in codes (in a local-only process codes go to the outbox, never
# to a mail server) and the stand-in owner account enrolled through the access module
# (tests.support.signin).
# With `mailbox`: also starts the simulated mailbox page that shows the outbox.
# Returns: owner_email, owner_password and session (a minted owner session for tests); with
#   mailbox also mailbox and mailbox_url. stop_signin closes the mailbox.
def signin_world(base: str, *, mailbox: bool = False) -> dict:
    from tests.support import signin

    out: dict = {}
    if mailbox:
        from tests.support.mailbox_standin import Mailbox

        box = Mailbox()
        out = {"mailbox": box, "mailbox_url": box.base}
    signin.enroll()
    return {**out, "owner_email": signin.OWNER_EMAIL, "owner_password": signin.OWNER_PASSWORD,
            "session": signin.mint()}


# Closes the simulated mailbox that signin_world started, if any.
def stop_signin(ui: dict) -> None:
    if ui.get("mailbox") is not None:
        ui["mailbox"].close()


# Lets the runs this UI started finish by themselves for up to `wait` seconds in total, then
# stops the rest (stop_runs): a test's runs must not outlive it (ui_leaks fails a test whose runs do).
def end_runs(ui: dict, wait: float = 60.0) -> None:
    import contextlib
    import time

    deadline = time.monotonic() + wait
    for r in list(getattr(ui.get("state"), "started", {}).values()):
        with contextlib.suppress(Exception):
            r.process.wait(timeout=max(0.0, deadline - time.monotonic()))
    stop_runs(ui)


# Stops the runs and publishers this UI started that are still going, as Stop run does:
# SIGTERM to the process group (to the process when it leads none), then SIGKILL after `timeout`
# seconds, each through a pidfd taken while the process is still the UI's unreaped child
# (testroot.signal_child): never a process or group that took its number.
# Side effects: signals processes; waits for them.
def stop_runs(ui: dict, timeout: float = 20.0) -> None:
    import signal

    from tests.support import testroot

    state = ui.get("state")
    procs = [r.process for r in list(getattr(state, "started", {}).values())]
    for proc in procs + list(getattr(state, "publishing", {}).values()):
        if proc.poll() is not None:
            continue
        testroot.signal_child(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=timeout)
        except Exception:  # noqa: BLE001 - it did not stop in time
            testroot.signal_child(proc, signal.SIGKILL)
