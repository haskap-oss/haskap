# tests/review_gate/test_dependency_check.py
# Purpose: Checks the dependency check's web search and completion rules: it searches on
#   every call (web search is on for every agent, 33ab43fc) unless the run is turned off for
#   itself; a run kept under the earlier Auto record still searches only when the change adds
#   or upgrades a dependency (a kept record is never widened); the run's own search evidence
#   about the packages reaches its brief as untrusted data; and "could not assess" is
#   recorded as incomplete, not as a refusal.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs the real sdk_stages.check_dependencies with the model call replaced, and the
# real pipeline with stand-in stages. Synthetic fixtures only; nothing is sent.

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import DependencyOut
from harness.models import Diff
from harness.pipeline import DependencyAssessment
from harness.research import dependency_search
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.research import tools as research_tools
from harness.research.records import ResearchLog
from harness.research.search import Hit, SearchResult
from harness.runtime import search_settings as ss
from tests.research_vision import test_role_web_tools as rw
from tests.review_gate import test_dependency_policy as dep_policy

world = rw.world            # the fixture, by name

ADDED = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
         "+++ b/requirements.txt\n@@ -1 +1,2 @@\n flask==3.0.3\n+acme-slugs==4.2.0\n")
REMOVED = ("diff --git a/requirements.txt b/requirements.txt\n--- a/requirements.txt\n"
           "+++ b/requirements.txt\n@@ -1,2 +1 @@\n flask==3.0.3\n-acme-slugs==4.2.0\n")
TASK = "Give each note a slug made with the acme-slugs library."


# Runs one check_dependencies call on `patch` under the run definition, with the model
# call replaced. Returns: {"web": web tools it was given, "message": its brief}.
# Side effects: replaces sdk_stages._chained_call for the call and restores it.
def _check(world, definition, patch, *, run_dir=None):
    research = rw._research(world, definition, run_dir)
    seen: dict = {}

    # Stand-in model call: records the web tools and the message, answers low risk.
    async def call(**kwargs):
        handle = kwargs.get("research")
        seen["web"] = set(research_tools._setup(handle).web) if handle else set()
        seen["message"] = kwargs["message"]
        return DependencyOut(risk="low"), rw._Conv()

    # Runs check_dependencies with the research context set, then resets it.
    async def go():
        tok = research_run.RESEARCH.set(research)
        try:
            return await sdk_stages.check_dependencies(
                diff=Diff(patch=patch, files=("requirements.txt",), lines_changed=1),
                config=world["cfg"], config_path=Path("config/pipeline.yaml"))
        finally:
            research_run.RESEARCH.reset(tok)

    sdk_stages._chained_call, real = call, sdk_stages._chained_call
    try:
        asyncio.run(go())
    finally:
        sdk_stages._chained_call = real
    return seen


# Returns the dependency check's search policy entry from a run definition.
def _entry(definition):
    return definition["parameters"]["search_policy"]["agents"]["dependency-check"]


# Returns: definition with the dependency check's kept entry as a run started before
#   33ab43fc kept it (its profile on Auto, with reason and search as the Auto decision
#   gave), which such a run keeps for its lifetime: a kept record is never widened.
def _kept_auto(definition, reason: str, search: bool):
    _entry(definition).update(setting=sp.AUTO, reason=reason, search=search)
    return definition


# ------------------------------------------------------------------ (a) at the call

# Checks that the check searches on every call now (web search is on for every agent, with
# no search limit: the owner's decision in 33ab43fc), for an added dependency and a removal.
@pytest.mark.usefixtures("web_search_on")
def test_the_check_searches_for_a_dependency_change_and_a_removal(world):
    d = rw._definition(world, planner=rw.NOT_NEEDED, text=TASK)
    assert _entry(d)["reason"] == sp.PROFILE_ON and _entry(d)["search"] is True
    assert _check(world, d, ADDED)["web"] == {"web_search", "fetch_url"}
    assert _check(world, d, REMOVED)["web"] == {"web_search", "fetch_url"}


# Checks that with an earlier run's kept record "Auto, not needed", the check gets web search
# and fetch for an added dependency and no web search for a removal.
@pytest.mark.usefixtures("web_search_on")
def test_a_kept_auto_record_searches_for_an_added_dependency_and_not_for_a_removal(world):
    d = _kept_auto(rw._definition(world, planner=rw.NOT_NEEDED, text=TASK),
                   sp.AUTO_NOT_NEEDED, False)
    added = _check(world, d, ADDED)
    assert added["web"] == {"web_search", "fetch_url"}, added
    removed = _check(world, d, REMOVED)
    assert "web_search" not in removed["web"], removed
    # Nor for an added one, when that run's task said to work offline.
    offline = _kept_auto(rw._definition(world, text=TASK + " Work offline: do not search."),
                         sp.AUTO_NOT_NEEDED, False)
    assert "web_search" not in _check(world, offline, ADDED)["web"]


# Checks that the run's Disable mode (a run turned off for itself, `--no-search`) keeps the
# check from searching. A profile's Off and the task's own words no longer decide (both went
# with the Auto/On/Off choice in 33ab43fc; a saved profile choice is refused) and the removed
# global switch has no effect.
def test_a_run_turned_off_for_itself_keeps_it_from_searching(world):
    assert not ss.save_profile("dependency-check", "off")["ok"]
    d = rw._definition(world, text=TASK, search_mode=sp.DISABLE)
    assert "web_search" not in _check(world, d, ADDED)["web"]


# Checks that dependency_auto applies only to the dependency check's entry and not
# without a kept record. An old global_on=False value stays readable but does not
# override the agent's own Auto setting after the global switch's removal.
def test_the_rule_is_the_dependency_check_s_alone():
    kept = sp.Persisted(agents={"builder-a": {"reason": sp.AUTO_NOT_NEEDED, "setting": "auto",
                                              "search": False, "fetch": True},
                                "dependency-check": {"reason": sp.AUTO_NOT_NEEDED,
                                                     "setting": "auto", "search": False,
                                                     "fetch": True}})
    assert sp.dependency_auto(kept, {}, "dependency-check", "dependency_check")
    assert not sp.dependency_auto(kept, {}, "builder-a", "builder")
    assert not sp.dependency_auto(None, {}, "dependency-check", "dependency_check")
    assert sp.dependency_auto(replace(kept, global_on=False), {}, "dependency-check",
                              "dependency_check")


# Returns: A definition of a team without a Research agent (implement, independent review),
#   for a task the planner said needs search, naming members.
def _searching_team(world, members=()):
    from harness.workflow import v4

    p = v4.build_parameters(world["cfg"], ["implement", "independent-review"])
    return {"version": 4, "parameters": sp.attach(p, task_text=TASK, planner={"search": {
        "use": True, "why": "Current release information.", "members": list(members)}})}


# Checks that an earlier run's kept Auto permission to search (auto_task: a team without
# Research, a task that searches) lets the check search only when it judges an added or
# upgraded dependency, as Auto's rule for it says: a removal gets no web tool.
@pytest.mark.usefixtures("web_search_on")
def test_an_auto_task_permission_searches_only_for_a_dependency_change(world):
    d = _kept_auto(_searching_team(world), sp.AUTO_TASK, True)
    added = _check(world, d, ADDED)
    assert added["web"] == {"web_search", "fetch_url"}, added
    removed = _check(world, d, REMOVED)
    assert removed["web"] == set(), removed


# Checks that, in an earlier run kept under Auto, the planner naming the Dependency check
# among the agents that search is a deliberate grant: it searches on a call about a removal too.
@pytest.mark.usefixtures("web_search_on")
def test_the_planner_naming_the_check_lets_it_search_on_every_call(world):
    d = _kept_auto(_searching_team(world, members=["dependency-check"]), sp.AUTO_TASK, True)
    assert _check(world, d, REMOVED)["web"] == {"web_search", "fetch_url"}
    assert not sp.dependency_held(sp.persisted(d), d["parameters"], "dependency-check",
                                  "dependency_check")
    unnamed = _kept_auto(_searching_team(world), sp.AUTO_TASK, True)
    assert sp.dependency_held(sp.persisted(unnamed), unnamed["parameters"], "dependency-check",
                              "dependency_check")


# ------------------------------------------------------------------ (b) the run's evidence

# Checks that the run's research searches naming the added package reach the brief as
# untrusted data, while unrelated searches and a reviewer's own searches do not.
def test_the_run_s_search_evidence_about_the_package_reaches_its_brief(world, tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    log = ResearchLog(run_dir, "research", role="rnd_compare")
    log.add_search(SearchResult(query="acme-slugs latest release 4.2.0", backend="stand-in",
                                hits=(Hit(title="acme-slugs 4.2.0 release notes",
                                          url="https://example.test/acme-slugs/changes",
                                          snippet="4.2.0 released"),), cost_usd=0.0),
                   connection="claude-code", via="helper")
    log.add_search(SearchResult(query="flask routing guide", backend="stand-in",
                                hits=(Hit(title="Routing", url="https://example.test/flask"),),
                                cost_usd=0.0),
                   connection="claude-code", via="helper")
    reviewer = ResearchLog(run_dir, "security-reviewer", role="security_reviewer", independent=True)
    reviewer.add_search(SearchResult(query="acme-slugs advisories reviewer", backend="stand-in",
                                     hits=(Hit(title="r", url="https://example.test/r"),),
                                     cost_usd=0.0),
                        connection="claude-code", via="own")
    d = rw._definition(world, planner=rw.NOT_NEEDED, text=TASK)
    said = _check(world, d, ADDED, run_dir=run_dir)["message"]
    assert "acme-slugs latest release 4.2.0" in said
    assert "https://example.test/acme-slugs/changes" in said and "untrusted" in said
    assert "flask routing guide" not in said and "reviewer" not in said
    assert "unverified" in said and "not as a refusal" in said
    # No search names it: nothing is added.
    assert dependency_search.evidence_lines(run_dir, ["other-pkg"]) == []


# ------------------------------------------------------------------ (c) could not complete

# (The outcome mapping — unverified→incomplete, high+findings→refused, low→approved — is covered
# by tests/review_gate/test_dependency_notes.py::test_only_unverified_makes_it_incomplete, and the
# status-in-every-reader consistency by tests/review_gate/test_dependency_status.py.)


INCOMPLETE = DependencyAssessment(approved=False, risk="low", findings=("a known name",),
                                  unknown_packages=("flask>=2.2 (could not verify)",),
                                  incomplete=True)


# Returns the dependency-policy stand-in stages with a dependency check that always
# answers INCOMPLETE, and the list of builder calls seen.
def _incomplete_stages():
    stages, seen, asked = dep_policy._stages(fixes=False)

    # Stand-in dependency check: records the patch and answers INCOMPLETE.
    async def dependency_check(diff):
        asked.append(diff.patch)
        return INCOMPLETE

    return replace(stages, dependency_check=dependency_check), seen


# Checks that an incomplete baseline and gate check are recorded as incomplete, their
# text is not sent to the builders as findings, and the gate fails the dependency scan
# saying it could not complete.
def test_a_baseline_that_could_not_complete_is_not_given_to_the_builders(config, ticket,
                                                                       tmp_path):
    stages, seen = _incomplete_stages()
    outcome, entries = dep_policy._go(config, ticket, stages, tmp_path)
    deps = [e for e in entries if e["event"] == "dependency_check"]
    assert [(d["when"], d["outcome"]) for d in deps] == [("baseline", "incomplete"),
                                                         ("gate", "incomplete")]
    assert "dependency check" not in seen[1]["chain"].findings
    assert "flask>=2.2" not in seen[1]["chain"].findings
    # The gate fails it as incomplete, and says it could not complete.
    gate, = [e for e in entries if e["event"] == "gate"]
    assert "required_check:dependency_scan" in gate["failures"]
    assert outcome.status == "escalated_gate"
    assert "could not complete" in outcome.escalated.detail
    finding = next(f for f in outcome.gate.failures if f.check == "required_check:dependency_scan")
    assert "incomplete" in finding.detail and "could not complete" in finding.detail


# Checks that an incomplete check is not sent back to the builders with rounds left,
# while a refusal on evidence is recorded as refused.
def test_with_a_round_left_it_is_not_sent_back_as_the_builders_to_fix(config, ticket, tmp_path):
    stages, _seen = _incomplete_stages()
    _outcome, entries = dep_policy._go(config, ticket, stages, tmp_path, rounds=3)
    assert not [e for e in entries if e["event"] == "gate_sent_back"]
    # A refusal on evidence is recorded as refused.
    refused, _s, _a = dep_policy._stages(fixes=False)
    _o, e2 = dep_policy._go(config, ticket, refused, tmp_path / "refused", rounds=3)
    deps = [e for e in e2 if e["event"] == "dependency_check"]
    assert deps[0]["outcome"] == "refused"



# Checks that the loop judge records an incomplete dependency check with its unknown
# packages and leaves dependency_scan without a result (None).
def test_a_loop_s_check_that_could_not_complete_is_incomplete_too(tmp_path):
    from types import SimpleNamespace

    from harness.loop import judge
    from harness.record.audit import AuditLog

    # Stand-in dependency check answering INCOMPLETE.
    async def dependency_check(diff):
        return INCOMPLETE

    build = SimpleNamespace(gate_diff=Diff(patch=ADDED, files=("requirements.txt",),
                                           lines_changed=1), branch="b1", candidate_id="c")
    checks: dict = {}
    audit = AuditLog(tmp_path, "run-loop")
    asyncio.run(judge._dependency_check(build, SimpleNamespace(id="T-1"),
                                        SimpleNamespace(dependency_check=dependency_check),
                                        checks, audit, 1))
    assert checks["dependency_scan"] is None
    [rec] = [e for e in audit.entries() if e["event"] == "dependency_check"]
    assert rec["outcome"] == "incomplete" and rec["unknown_packages"]


# Checks the run setup line for the dependency check under "Auto, not needed" and the
# shorter line for any other profile.
def test_run_setup_says_when_the_dependency_check_searches():
    from harness.ui import search_permission

    row = {"profile": "dependency-check", "reason": sp.AUTO_NOT_NEEDED, "search": False}
    assert search_permission.of(row)["line"] == (
        "Not needed for this task (Auto); it searches when the change adds or upgrades a "
        "dependency.")
    assert search_permission.of({**row, "profile": "builder"})["line"] == \
        "Not needed for this task (Auto)."
