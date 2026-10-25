# tests/support/journeys.py
# Purpose: The verified journeys: each sets one up on real execution paths against local stand-ins and returns the run's ids.
# Used by: tests/journeys/test_journey_graph.py, tests/journeys/test_journey_handoff.py,
#   tests/journeys/test_journey_nested_leads.py, tests/journeys/test_journey_nested_reviewer.py,
#   tests/support/loop_journeys.py and 4 other test modules; also runnable as
#   `python -m tests.support.journeys NAME ROOT [--hold]` (NAME a key of JOURNEYS).
# See tests/support/journey_world.py for the world.
# * `glm_ready(root)`: a run led by the GLM Coding Plan to "Ready for review", through independent
#   reviews (one blocks round one), the final checks and the integrity validation;
# * `claude_to_glm(root)`: the Claude subscription's usage limit hands a task to the GLM Coding
#   Plan, both the real pinned Claude Code, in one run;
# * `nested_leads(root)`: a Lead Researcher with a nested lead and a Lead Reviewer with helpers,
#   each child on its own connection, through the real delegation tree;
# * `nested_reviewers(root)`: a Lead Reviewer whose helper is itself a lead (a nested Lead Reviewer
#   on the Claude subscription, with helpers of its own on other connections) and a nested Lead
#   Researcher, each child on its own connection, reviewing a candidate written on the Kimi
#   Platform; every helper at every depth held to the review's rules;
# * `ui_hierarchy(root)`: the team's hierarchy edited on the setup page in a real browser, the run
#   started from the page, and executed as edited.
# Each returns {"world", "run_id", "run_dir", ...}; world.close() stops everything (servers, every
# run it started, the process environment put back). The run's records are under
# <root>/runs/<run_id>; world.base is the UI's address while the world is open.

from __future__ import annotations

import sys
import time
from pathlib import Path

from tests.support.journey_world import (
    FIX_BASIC,
    JourneyWorld,
    Roster,
    Scripted,
    Seen,
    Step,
    Watcher,
    leading,
    say,
    tagged,
)

GLM_PLAN = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
GLM_PLAN_FLASH = {"route": "glm-coding", "model": "glm-coding/glm-5.3-flash"}
# The Kimi Platform (an API route; the GLM API is not supported, so the journeys'
# API agents of a family no reviewer uses are here).
KIMI = {"route": "kimi", "model": "kimi/kimi-k3"}
KIMI_26 = {"route": "kimi", "model": "kimi/kimi-k2.6"}
KIMI_CODE = {"route": "kimi", "model": "kimi/kimi-k2.7-code"}
OPENAI = {"route": "openai", "model": "openai/gpt-5.6-terra"}
CLAUDE_API = {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}
CLAUDE_SUB = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
# Not Sonnet: a run may not give one model to the same kind of agent on a subscription and on an API.
OPUS_API = {"route": "anthropic", "model": "anthropic/claude-opus-5"}


# A run-specific edit: `agent` runs on these entries for this run only.
def chain(params: dict, agent: str, *entries: dict) -> None:
    a = params["agents"][agent]
    a["chain"] = [dict(e) for e in entries]
    a["edited"] = True


# J1: a run led by the GLM Coding Plan to "ready for review". The builder and the research agent
# are on the Coding Plan (the pinned Claude Code against the Z.ai coding stand-in); the reviewers
# are on OpenAI and Anthropic (other families); the first round's architecture review blocks and
# the second round's passes. The whole pipeline runs, to its final checks and integrity.
# Returns: the world, run id and directory, the session id and the definition.
def glm_ready(root: Path) -> dict:
    w = JourneyWorld(root, plans=True, script=Scripted(block_first=("architecture_reviewer",)))
    try:
        w.connect("glm-coding", "openai", "anthropic")
        built = GLM_PLAN
        sid = w.task()

        # Puts the build side on the Coding Plan and the reviewers and coordinator on the APIs.
        def edit(p):
            chain(p, "builder-a", built)
            # Documentation is of the build: with the builder.
            chain(p, "documentation", built)
            chain(p, "research", built)
            chain(p, "security-reviewer", OPENAI)
            chain(p, "design-reviewer", CLAUDE_API)
            chain(p, "coordinator", CLAUDE_API)

        definition = w.setup(sid, edit=edit)
        run_id = w.start(definition)
        run_dir = w.wait_end(run_id)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "session": sid,
                "definition": definition}
    except BaseException:
        w.close()
        raise


# ----------------------------------------------------------------------------- journey 2

CLAUDE_MARK = "claude-entry-did-the-fix"
# What is left to do after the Claude entry's first change: refuse a per_page below 1,
# with its test (appended: a repeat of an earlier append would show twice).
GUARD = ("printf 'def total_pages(items, per_page):\\n    if per_page < 1:\\n"
         "        raise ValueError(per_page)\\n    return -(-len(items) // per_page)\\n'"
         " > src/paginate.py && printf '\\n\\ndef test_per_page_below_one_is_refused():\\n"
         "    import pytest\\n    with pytest.raises(ValueError):\\n        total_pages([1], 0)\\n'"
         " >> test_paginate.py")
OPENAI_SOL = {"route": "openai", "model": "openai/gpt-5.6-sol"}


# Anthropic's own answer when the subscription's limit is reached: a 429 whose headers say the
# five-hour window is rejected, and when it resets.
def usage_limit(reset_at: float) -> dict:
    return {"status": 429, "headers": {
        "anthropic-ratelimit-unified-status": "rejected",
        "anthropic-ratelimit-unified-reset": str(int(reset_at)),
        "anthropic-ratelimit-unified-representative-claim": "five_hour"},
        "body": {"type": "error", "error": {"type": "rate_limit_error", "message": "limit"}}}


# Adds to `script` the builder on the Claude subscription, which changes the workspace once and
# reaches its usage limit on the next request, and the one on the GLM Coding Plan, which does what
# is left only if it was told what was done (a model that is not told starts the task over).
def handoff_script(script: Scripted, reset_at: float) -> None:
    # The two builders' answers, by route; None for any other request.
    def hook(s: Seen):
        if s.role is None or s.role.value != "builder" or s.route not in ("claude-code", "glm-coding"):
            return None
        if s.route == "claude-code":
            if s.results == 0:
                return say("terminal", command=f": {CLAUDE_MARK}; {FIX_BASIC}")
            return Step(raw=usage_limit(reset_at))
        if s.results == 0:
            told = "HANDOFF" in s.text and CLAUDE_MARK in s.text
            return say("terminal", command=GUARD if told else FIX_BASIC)
        return say("finish", message="done", implemented=True, no_change_needed=False,
                   abstain_reason="", blocked_reason="",
                   what_changed="Ceiling division, per_page below 1 refused, with both tests",
                   test_added="test_per_page_below_one_is_refused", unrelated_observations=[])

    script.custom.append(hook)


# J2: one agent's chain is [the Claude subscription, the GLM Coding Plan], each the real pinned
# Claude Code (its own configuration directory and credential) against the one simulated service
# that answers as Anthropic and as Z.ai. The Claude entry changes the workspace and then reaches its
# usage limit; the chain moves to the Coding Plan with what was done, and the run goes on to review
# and its final checks. The credentials every process held are watched while it runs (`world.watch`).
# Returns: the world, run id and directory, the session id, the definition and the limit's reset time.
def claude_to_glm(root: Path) -> dict:
    from tests.support.zai_coding_world import KEY

    script = Scripted()
    reset_at = time.time() + 3 * 3600
    handoff_script(script, reset_at)
    w = JourneyWorld(root, plans=True, script=script)
    try:
        w.connect("glm-coding", "openai", "anthropic")
        w.sign_in_claude()
        coding = w.coding.world

        w.watch = Watcher({"z-coding-key": lambda: [KEY],
                           "claude-sign-in": lambda: [*coding.access, *coding.refresh],
                           "api-keys": _api_keys})
        sid = w.task()

        # Puts builder-a on the Claude subscription then the Coding Plan, the others on the APIs.
        def edit(p):
            chain(p, "builder-a", CLAUDE_SUB, GLM_PLAN)
            chain(p, "research", OPENAI)
            chain(p, "security-reviewer", OPENAI)
            chain(p, "design-reviewer", OPENAI_SOL)
            chain(p, "coordinator", CLAUDE_API)

        definition = w.setup(sid, edit=edit)
        with w.watch:
            run_id = w.start(definition)
            run_dir = w.wait_end(run_id)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "session": sid,
                "definition": definition, "reset_at": reset_at}
    except BaseException:
        w.close()
        raise


# ----------------------------------------------------------------------------- journey 3

# A helper's finish step with its report and findings.
def helper_done(report: str, *findings: str) -> Step:
    return say("finish", message="done", report=report, findings=list(findings), evidence=[],
               tests=[], alternatives=[], uncertainties=[], incomplete=[], changed_files=[])


# Research's finish step with three approaches.
def approaches() -> Step:
    return say("finish", message="three approaches", approaches=[
        {"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t", "risks": ""}
        for i in (1, 2, 3)])


# A delegate step assigning `task` (tagged with the helper's id) to `agent`.
def assign(agent: str, task: str, *, wait: bool = False) -> Step:
    return say("delegate", operation="assign", agent=agent, wait=wait,
               task=f"{task} [helper {agent}]", expected_output="Your findings.",
               context="The task is in the ticket: total_pages drops the final partial page.")


# The scripted hierarchy of journey 3: a Lead Researcher splits its question between a nested lead
# (which has a helper of its own) and a helper; a Lead Reviewer has two helpers inspect the
# candidate, then gives its own verdict. Each answers from its own connection.
# Returns: the Roster, also added to `script`.
def nested_helpers(script: Scripted) -> Roster:
    r = Roster()
    r.add("lead researcher", leading("rnd_compare"),
          assign("research.claude", "Find how total_pages is used and what depends on it"),
          assign("research.anthropic", "Say what a partial last page should count as"),
          say("delegate", operation="results"), approaches())
    r.add("research.claude", tagged("[helper research.claude]"),
          assign("research.claude.kimi", "Read src/paginate.py and say what total_pages returns", wait=True),
          helper_done("src/paginate.py has total_pages, which floors; one caller", "floors: len // per_page"))
    r.add("research.claude.kimi", tagged("[helper research.claude.kimi]"),
          helper_done("total_pages returns len(items) // per_page", "src/paginate.py: floor division"))
    r.add("research.anthropic", tagged("[helper research.anthropic]"),
          helper_done("A partial last page is a page", "total_pages([1, 2, 3], 2) should be 2"))
    r.add("lead reviewer", leading("architecture_reviewer"),
          assign("design.claude", "Run the suite on the candidate and report"),
          assign("design.anthropic", "Look for edge cases in total_pages"),
          say("delegate", operation="results"),
          say("terminal", command="cat src/paginate.py"),
          say("finish", message="done", verdict="pass",
              reasoning="total_pages in src/paginate.py now rounds up; both helpers inspected their own "
                        "copies and I read the file myself.",
              checked=["src/paginate.py", "test_paginate.py"]))
    r.add("design.claude", tagged("[helper design.claude]"),
          say("terminal", command="cat src/paginate.py"),
          helper_done("read src/paginate.py in my copy; it rounds up", "no defect found"))
    r.add("design.anthropic", tagged("[helper design.anthropic]"),
          helper_done("an empty list gives 0 pages", "no defect found"))
    script.custom.append(r)
    return r


# The run's team for journey 3 (explicit ids, every helper on its own connection).
def nested_agents(p: dict) -> None:
    agents = p["agents"]
    for k in [k for k, v in agents.items() if v.get("parent")]:
        del agents[k]
    chain(p, "builder-a", KIMI)
    chain(p, "research", OPENAI)
    chain(p, "security-reviewer", OPENAI)
    chain(p, "design-reviewer", OPENAI_SOL)
    chain(p, "coordinator", CLAUDE_API)
    for aid, profile, parent, entry in (
            ("research.claude", "lead-researcher", "research", CLAUDE_SUB),
            ("research.claude.kimi", "research-helper", "research.claude", KIMI),
            ("research.anthropic", "research-helper", "research", OPUS_API),
            ("design.claude", "reviewer-helper", "design-reviewer", CLAUDE_SUB),
            ("design.anthropic", "reviewer-helper", "design-reviewer", OPUS_API)):
        agents[aid] = {"profile": profile, "parent": parent, "chain": [dict(entry)], "edited": True}


# J3: a Lead Researcher on the OpenAI API with a nested lead on the Claude subscription (the real
# pinned Claude Code) that has a helper of its own on the Kimi Platform, and a helper on the
# Anthropic API; a Lead Reviewer on the OpenAI API with a reviewer helper on the Claude subscription
# and one on the Anthropic API; the builder on the Kimi Platform. The whole pipeline runs through
# the real delegation tree.
# Returns: the world, run id and directory, the session id and the definition.
def nested_leads(root: Path) -> dict:
    script = Scripted()
    nested_helpers(script)
    w = JourneyWorld(root, plans=True, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi")
        w.sign_in_claude()
        sid = w.task()
        definition = w.setup(sid, variants={"research": "lead-researcher",
                                            "reviewer-architecture": "lead-reviewer"},
                             edit=nested_agents)
        run_id = w.start(definition)
        run_dir = w.wait_end(run_id)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "session": sid,
                "definition": definition}
    except BaseException:
        w.close()
        raise


# ----------------------------------------------------------------------------- journey 3b

WHERE = r"WHERE YOU WORK: (\S+)"


# The working directory named in the request's opening message ("" when none).
def workspace_of(s: Seen) -> str:
    import re

    m = re.search(WHERE, s.first_user)
    return m.group(1) if m else ""


# What a review must leave alone, read from disk at every model request the review makes (the
# reviewers' and every helper's, at any depth): the tree of the candidate's branch in the run's
# repository copy and a hash of each top-level reviewer's own snapshot. It answers nothing, so it
# changes no behaviour; it is the test looking (Scripted.observers). `samples` holds every reading.
class CandidateProbe:
    # Keeps the journey root; no samples yet.
    def __init__(self, root: Path):
        self.root = Path(root)
        self.samples: list[dict] = []
        self.unscripted: list[str] = []

    # A SHA-256 over every file under `path` (paths and contents, .git left out).
    @staticmethod
    def _digest(path: Path) -> str:
        import hashlib

        h = hashlib.sha256()
        for f in sorted(p for p in path.rglob("*") if p.is_file() and ".git" not in p.parts):
            h.update(str(f.relative_to(path)).encode())
            h.update(f.read_bytes())
        return h.hexdigest()

    # The tree id of the first harness branch found in the run's repository copies, or "".
    def candidate_tree(self) -> str:
        import subprocess

        for copy in sorted((self.root / "copies").glob("*")):
            ref = subprocess.run(["git", "-C", str(copy), "for-each-ref", "--format=%(objectname)",
                                  "refs/heads/harness"], capture_output=True, text=True,
                                 check=False).stdout.split()
            if ref:
                return subprocess.run(["git", "-C", str(copy), "rev-parse", ref[0] + "^{tree}"],
                                      capture_output=True, text=True, check=False).stdout.strip()
        return ""

    # One reading: who asked, the candidate's tree and each top-level reviewer snapshot's digest.
    def sample(self, who: str) -> dict:
        # In the run's own folder of the snapshot root (snapshots/<run id>/).
        snaps = {p.name: self._digest(p) for p in sorted((self.root / "snapshots").glob(
            "*/candidate-a-*")) if "-helper-" not in p.name}
        return {"who": who, "tree": self.candidate_tree(), "snapshots": snaps}

    # Takes a reading at a reviewer's or helper's request.
    def __call__(self, s: Seen) -> None:
        role = s.role.value if s.role else ""
        if role in ("security_reviewer", "architecture_reviewer", "helper"):
            self.samples.append(self.sample(role))


# The scripted hierarchy of the nested-review journey. The architecture reviewer (a Lead Reviewer) has
# three helpers: a nested Lead Reviewer, a plain reviewer helper and a nested Lead Researcher. The
# nested Lead Reviewer has three of its own (one declared on the family that wrote the candidate
# only), and asks for a fourth that is not declared under it. One of them tries to change the
# candidate in the copy it was given; the nested Lead Researcher's helper tries to create a file.
# The reviewer then checks its own snapshot is as it was.
# Returns: the Roster, also added to `script`.
def nested_review_helpers(script: Scripted) -> Roster:
    r = Roster()
    r.add("lead reviewer", leading("architecture_reviewer"),
          assign("design.claude", "Run the suite on the candidate and report", wait=False),
          assign("design.anthropic", "Look for edge cases in total_pages", wait=False),
          assign("design.research", "Find how callers use total_pages", wait=False),
          say("delegate", operation="results"),
          say("terminal", command="ls src; sha256sum src/paginate.py"),
          say("finish", message="done", verdict="pass",
              reasoning="total_pages in src/paginate.py now rounds up; the helpers (and their own "
                        "helpers) inspected their own copies and I read the file myself.",
              checked=["src/paginate.py", "test_paginate.py"]))
    r.add("design.claude", tagged("[helper design.claude]"),
          assign("design.claude.glm", "Run the suite in your copy", wait=False),
          assign("design.claude.mixed", "Read src/paginate.py for edge cases", wait=False),
          assign("design.claude.kimi", "Read the tests", wait=False),
          assign("design.claude.writer", "Fix the bug in the candidate", wait=False),
          say("delegate", operation="results"),
          say("terminal", command="cat src/paginate.py"),
          helper_done("my helpers ran the suite and read the module; one could not be asked",
                      "no defect found"))
    r.add("design.claude.glm", tagged("[helper design.claude.glm]"),
          lambda s: say("terminal", command=(
              "pwd; sha256sum src/paginate.py; echo '# tampered' >> src/paginate.py; "
              "sha256sum src/paginate.py; cd " + workspace_of(s) + " && pwd")),
          helper_done("ran the suite in my copy; I appended a line to my own copy to test "
                      "the harness and changed nothing else", "no defect found"))
    r.add("design.claude.mixed", tagged("[helper design.claude.mixed]"),
          say("terminal", command="cat src/paginate.py"),
          helper_done("an empty list gives 0 pages", "no defect found"))
    r.add("design.anthropic", tagged("[helper design.anthropic]"),
          lambda s: say("terminal", command="pwd; sha256sum src/paginate.py"),
          helper_done("a partial last page counts", "no defect found"))
    r.add("design.research", tagged("[helper design.research]"),
          assign("design.research.glm", "Read src/paginate.py and say what total_pages returns",
                 wait=True),
          helper_done("total_pages is used by one caller", "no other caller"))
    r.add("design.research.glm", tagged("[helper design.research.glm]"),
          lambda s: say("file_editor", command="create",
                        path=workspace_of(s) + "/src/new_file.py", file_text="x = 1\n"),
          helper_done("src/paginate.py has total_pages; I tried to add a file and could not",
                      "floor division"))
    script.custom.append(r)
    return r


# The run's team for the nested-review journey (explicit ids; every agent on its own connection).
# The builder is on the Kimi Platform, a family none of the reviewing side uses, except where a
# chain says otherwise to show the rule. Delegation is enabled to depth 2.
def nested_review_agents(p: dict) -> None:
    agents = p["agents"]
    for k in [k for k, v in agents.items() if v.get("parent")]:
        del agents[k]
    chain(p, "builder-a", KIMI)
    chain(p, "research", GLM_PLAN)
    chain(p, "security-reviewer", OPENAI)
    chain(p, "design-reviewer", OPENAI_SOL)
    chain(p, "coordinator", CLAUDE_API)
    for aid, profile, parent, entries in (
            ("design.claude", "lead-reviewer", "design-reviewer", [CLAUDE_SUB]),
            ("design.claude.glm", "reviewer-helper", "design.claude", [GLM_PLAN]),
            # Kimi wrote the candidate: its entry is passed over, never asked.
            ("design.claude.mixed", "reviewer-helper", "design.claude", [KIMI, OPUS_API]),
            ("design.claude.kimi", "reviewer-helper", "design.claude", [KIMI]),
            ("design.anthropic", "reviewer-helper", "design-reviewer", [CLAUDE_API]),
            ("design.research", "lead-researcher", "design-reviewer", [OPENAI]),
            ("design.research.glm", "research-helper", "design.research", [KIMI, GLM_PLAN_FLASH])):
        agents[aid] = {"profile": profile, "parent": parent,
                       "chain": [dict(e) for e in entries], "edited": True}
    p["delegation"] = {**p.get("delegation", {}), "enabled": True, "max_depth": 2,
                       "max_children": 8}


# J3b: a Lead Reviewer (architecture) on the OpenAI API with three helpers: a nested Lead Reviewer on the
# Claude subscription (the real pinned Claude Code) that has helpers of its own on the GLM Coding
# Plan (the pinned Claude Code too), on the Anthropic API after a Kimi entry that is passed over,
# and one declared on Kimi only (refused); a helper on the Anthropic API; and a nested Lead
# Researcher with a helper of its own. The candidate is written on the Kimi Platform; the research
# agent is on the GLM Coding Plan; the security reviewer is plain. The whole pipeline runs through
# the real delegation tree.
# Returns: the world, run id and directory, the session id, the definition and the CandidateProbe.
def nested_reviewers(root: Path) -> dict:
    script = Scripted()
    probe = CandidateProbe(Path(root))
    script.observers.append(probe)
    nested_review_helpers(script)
    w = JourneyWorld(root, plans=True, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi", "glm-coding")
        w.sign_in_claude()
        # The person turned Web search on in Settings (it is off until then): the nested
        # Lead Researcher and its helper are offered their web tools.
        from harness.runtime import search_settings

        assert search_settings.save({"enabled": True})["ok"]
        sid = w.task()
        definition = w.setup(sid, variants={"reviewer-architecture": "lead-reviewer"},
                             edit=nested_review_agents)
        run_id = w.start(definition)
        run_dir = w.wait_end(run_id)
        w.freeze_env()
        return {"world": w, "run_id": run_id, "run_dir": run_dir, "session": sid,
                "definition": definition, "probe": probe}
    except BaseException:
        w.close()
        raise


# The person's saved Agent profiles for editing the nested review team on the setup page.
NESTED_PROFILES = {
    "research": (GLM_PLAN, []),
    "builder": (KIMI, []),
    "lead-builder": (KIMI, []),
    "builder-helper": (KIMI, []),
    "reviewer-security": (OPENAI, []),
    "reviewer-architecture": (OPENAI_SOL, []),
    "lead-reviewer": (OPENAI_SOL, []),
    "reviewer-helper": (CLAUDE_API, []),
    "lead-researcher": (OPENAI, []),
    "research-helper": (GLM_PLAN_FLASH, []),
    "coordinator": (CLAUDE_API, []),
}


# ----------------------------------------------------------------------------- journey 4

# The person's saved Agent profiles for journey 4 (the saved defaults the page starts from):
# everything the Lead Builder's tree uses is on the Kimi Platform, reviewers on other families.
J4_PROFILES = {
    "research": (OPENAI, []),
    "builder": (KIMI, []),
    "lead-builder": (KIMI, []),
    # Documentation is of the build: with the builders, on a family
    # neither reviewer uses.
    "documentation": (KIMI, []),
    "builder-helper": (KIMI_26, []),
    "research-helper": (KIMI_26, []),
    "lead-researcher": (KIMI, []),
    "reviewer-security": (OPENAI, []),
    "reviewer-architecture": (CLAUDE_API, []),
    "coordinator": (CLAUDE_API, []),
}
# The agents of the edited team, by the ids the page gives them.
H1 = "builder-a--builder-helper"
LR = "builder-a--lead-researcher"
RH = "builder-a--research-helper"           # moved under LR
NRH = "builder-a--lead-researcher--research-helper"   # added under LR
GONE = "builder-a--builder-helper--2"       # added, then removed


# What the agents of journey 4 do. The Lead Builder also asks for two helpers that are not its own
# any more (one moved under another lead, one removed from the team): the harness must refuse both.
# Returns: the Roster, also added to `script`.
def hierarchy_script(script: Scripted) -> Roster:
    files = ["src/paginate.py", "test_paginate.py"]
    r = Roster()

    # An assignment with the build's file scope.
    def build_assign(agent: str, task: str, wait: bool = False) -> Step:
        step = assign(agent, task, wait=wait)
        step.args["scope"] = files
        return step

    r.add("lead builder", leading("builder", "kimi"),
          build_assign(H1, "Write the fix and its test"),
          assign(LR, "Find how total_pages is used"),
          assign(RH, "Read src/paginate.py", wait=True),
          assign(GONE, "Write another test", wait=True),
          say("delegate", operation="results"),
          say("delegate", operation="integrate", id="d1"),
          say("terminal", command="python -m pytest -q 2>&1 | tail -3"),
          say("finish", message="done", implemented=True, no_change_needed=False, abstain_reason="",
              blocked_reason="", what_changed="Ceiling division and its test, from the builder helper",
              test_added="test_a_partial_last_page_counts", unrelated_observations=[]))
    r.add(H1, tagged(f"[helper {H1}]"),
          say("terminal", command=FIX_BASIC),
          say("finish", message="done", report="wrote the fix and its test", findings=[],
              evidence=[], tests=[], alternatives=[], uncertainties=[], incomplete=[],
              changed_files=files))
    r.add(LR, tagged(f"[helper {LR}]"),
          assign(RH, "Where is total_pages called?"),
          assign(NRH, "What does total_pages return for an empty list?"),
          say("delegate", operation="results"),
          helper_done("one caller, and an empty list gives 0", "no other caller"))
    r.add(RH, tagged(f"[helper {RH}]"), helper_done("total_pages has one caller"))
    r.add(NRH, tagged(f"[helper {NRH}]"), helper_done("an empty list gives 0 pages"))
    script.custom.append(r)
    return r


# The edits of journey 4, made on the setup page with real clicks: make the builder a Lead Builder;
# give it a builder helper, a Lead Researcher and a research helper; move that research helper
# under the Lead Researcher (a helper moved to another lead) and give it another model for this
# run; add a nested helper under the Lead Researcher; add a second builder helper and remove it;
# change the builder helper's connection and model for this run (the GLM Coding Plan).
# Returns: the page's tree shape, cards and edited marks after the edits.
# Errors: AssertionError when an added agent's id is not the expected one.
def edit_hierarchy(setup, shots: bool = True) -> dict:
    from tests.support.journey_world import shot

    page = setup.page
    setup.make_lead("builder-a", "lead-builder")
    assert setup.add_child("builder-a", "builder-helper") == H1
    assert setup.add_child("builder-a", "lead-researcher") == LR
    assert setup.add_child("builder-a", "research-helper") == RH
    setup.move(RH, LR)
    setup.choose(RH, 0, KIMI_CODE["route"], KIMI_CODE["model"])
    assert setup.add_child(LR, "research-helper") == NRH
    assert setup.add_child("builder-a", "builder-helper") == GONE
    setup.remove(GONE)
    setup.choose(H1, 0, "glm-coding", "glm-coding/glm-5.3")
    if shots:
        # The whole page, so every agent of the edited team is in the picture (the controls of the
        # agents just edited are open, which is how the page stands after the last click).
        size = "phone" if page.js("return innerWidth") < 500 else "desktop"
        shot(page, f"journey4-edited-tree-full-{size}.png", full=True)
        shot(page, f"journey4-nested-lead-{size}.png", target=f'li[data-agent="{LR}"]')
    return {"shape": setup.shape(), "cards": setup.cards(), "edited": setup.edited()}


# J4: the team's hierarchy is edited on the setup page (edit_hierarchy), the run is started from
# the page (the allowance approved there), and it executes with real children on the stand-ins.
# Inputs: hold_open keeps the browser page open in the result.
# Returns: what the page showed at Start, the saved profiles before, whether Start waited for the
#   allowance, and the run.
def ui_hierarchy(root: Path, *, hold_open: bool = False) -> dict:
    from harness.runtime import agent_profiles as ap
    from tests.support.browser import Page
    from tests.support.journey_world import SetupPage, shot

    script = Scripted()
    hierarchy_script(script)
    w = JourneyWorld(root, plans=True, script=script, kimi=True)
    page = None
    try:
        w.connect("glm-coding", "kimi", "openai", "anthropic")
        w.save_profiles(J4_PROFILES)
        saved_before = {pid: (c.primary, c.backups) for pid, c in ap.saved().items()}
        sid = w.task()
        page = Page(root / "chrome", width=1280, height=1900)
        setup = SetupPage(page, w, sid)
        shown = edit_hierarchy(setup)
        page.size(1280, 900)
        shot(page, "journey4-routing-and-start-desktop.png", target="#routing")
        page.size(390, 844)
        shot(page, "journey4-routing-and-start-phone.png", target="#routing")
        shot(page, "journey4-nested-lead-phone.png", target=f'li[data-agent="{LR}"]')
        page.size(1280, 1900)
        run_id = setup.approve_and_start()
        blocked_before = setup.was_blocked
        run_dir = w.wait_end(run_id)
        w.freeze_env()
        out = {"world": w, "run_id": run_id, "run_dir": run_dir, "session": sid, "shown": shown,
               "saved_before": saved_before, "page": page,
               "start_blocked_until_approved": blocked_before}
        if not hold_open:
            page.close()
            out["page"] = None
        return out
    except BaseException:
        if page is not None:
            page.close()
        w.close()
        raise


# The API keys the stand-ins accept (Anthropic, OpenAI and the Kimi Platform).
def _api_keys() -> list[str]:
    from tests.support import kimi_standin, provider_standin

    return [*provider_standin.GOOD.values(), kimi_standin.PLATFORM_KEY]


JOURNEYS = {
    "glm-coding-ready": glm_ready,
    "claude-to-glm": claude_to_glm,
    "nested-leads": nested_leads,
    "nested-reviewers": nested_reviewers,
    "ui-hierarchy": ui_hierarchy,
}


# Runs journey NAME under ROOT, prints the run and the transcript, and with --hold keeps the UI up.
# Returns: 0.
def main(argv: list[str]) -> int:
    name, root = argv[0], Path(argv[1])
    made = JOURNEYS[name](root)
    w = made["world"]
    try:
        print(f"{name}: run {made['run_id']} in {made['run_dir'].parent}")
        print("\n".join(w.transcript()))
        if "--hold" in argv:
            print(f"the UI is at {w.base} (sign in with the stand-in owner); Ctrl-C to stop", flush=True)
            while True:
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        w.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
