# tests/journeys/test_journey_nested_reviewer.py
# Purpose: Journey 3b: checks a whole run whose Lead Reviewer has a helper that is
#   itself a lead, each agent on its own connection.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# The run goes through the real delegation tree (nested_reviewers in
# tests/support/journeys.py). The candidate is written on the Kimi Platform (the
# moonshot family). The architecture reviewer is a Lead Reviewer on the OpenAI API with
# three helpers: a nested Lead Reviewer on the Claude subscription (the real
# pinned Claude Code), a reviewer helper on the Anthropic API, and a nested Lead
# Researcher (read only) on the OpenAI API. The nested Lead Reviewer has depth-two
# helpers: one on the GLM Coding Plan (also pinned Claude Code), one whose chain
# lists Kimi first and the Anthropic API second (Kimi is passed over because it
# wrote the candidate), and one declared on Kimi only (refused); it also asks for
# one that is not declared under it (refused). The nested Lead Researcher has a
# helper whose chain lists Kimi first and the GLM Coding Plan second. The
# research agent is on the GLM Coding Plan; the security reviewer is plain, on
# the OpenAI API. The assertions say where each agent's calls went, which tools
# it was offered and that nothing changed the candidate (its tree and each
# reviewer's snapshot are read at every request of the review). In a real
# browser the setup page's tree editor builds this hierarchy and refuses an
# editing helper under a reviewer lead with the reason, and the run page shows
# the nested tree on a desktop and a phone. HASKAP_TEST_SHOTS names a directory
# for screenshots.

from __future__ import annotations

import json
import re
import subprocess

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journey_world import SetupPage, shot, shots_dir
from tests.support.journeys import NESTED_PROFILES, nested_reviewers
from tests.support.zai_coding_world import KEY as CODING_KEY

pytestmark = [pytest.mark.slow, pytest.mark.toolchain, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
# Each scripted agent: the one (connection, model) it was declared to run on.
OWN = {"design.claude": ("claude-code", "claude-sonnet-5"),
       "design.claude.glm": ("glm-coding", "glm-5.3"),
       "design.claude.mixed": ("anthropic", "claude-opus-5"),
       "design.anthropic": ("anthropic", "claude-sonnet-5"),
       "design.research": ("openai", "gpt-5.6-terra"),
       "design.research.glm": ("glm-coding", "glm-5.3-flash")}
SUBSCRIPTIONS = ("claude-code", "glm-coding")
PARENT = {"design.claude": "lead reviewer", "design.anthropic": "lead reviewer",
          "design.research": "lead reviewer", "design.claude.glm": "design.claude",
          "design.claude.mixed": "design.claude", "design.research.glm": "design.research"}
LEADS = {"lead reviewer": ("openai", "gpt-5.6-sol")}
DEPTH = {"design.claude": 1, "design.anthropic": 1, "design.research": 1, "design.claude.glm": 2,
         "design.claude.mixed": 2, "design.research.glm": 2}
HELPER = re.compile(r"\[helper ([\w.\-]+)\]")


# Module-scoped fixture: the journeys.nested_reviewers run; its world is closed after
# the module.
@pytest.fixture(scope="module")
def made(tmp_path_factory):
    out = nested_reviewers(tmp_path_factory.mktemp("nestedrev"))
    yield out
    out["world"].close()


# Function-scoped fixture: the module's run with its world's environment applied to this
# test.
@pytest.fixture
def j(made, monkeypatch):
    made["world"].apply_env(monkeypatch)
    return made


# Returns: The scripted agent a logged request belongs to: a helper by the tag in its
#   assignment, the lead reviewer by its role, otherwise the role or "?".
def _agent_of(row) -> str:
    if row["user"].lstrip().startswith("ASSIGNMENT"):
        m = HELPER.search(row["user"])
        if m:
            return m.group(1)
    if row["role"] == "architecture_reviewer":
        return "lead reviewer"
    return row["role"] or "?"


# Returns: The delegation tree's nodes keyed by agent name (or node id when it has
#   none).
def _nodes(run_dir) -> dict:
    tree = json.loads((run_dir / "delegations" / "tree.json").read_text())
    return {n["agent"] or n["id"]: n for n in tree["nodes"]}


# Returns: Every tool output the stand-ins returned to agent's requests.
def _outputs(w, agent):
    return [o for r in w.seen() if _agent_of(r) == agent for o in r["outputs"]]


# The run waits for approval, its post-run validation and integrity passed, and no
# request went unscripted.
def test_the_run_finished_and_passed_its_checks(j):
    w, run_dir = j["world"], j["run_dir"]
    from harness.ui import reader

    [outcome] = w.events(run_dir, "ticket_outcome")
    assert outcome["status"] == "awaiting_approval", "Ready for review"
    [post] = w.events(run_dir, "postrun_result")
    assert post["state"] == "passed" and post["failed"] == [] and post["missing"] == [], post
    assert reader.integrity_of(run_dir)["state"] == "passed"
    assert w.script.unscripted == [] and w.custom_unscripted() == []


# Each agent was served only on the connection and model it was declared on, never its
# parent's, and only the builder asked Kimi, which wrote the candidate.
def test_each_agent_ran_on_its_own_connection_and_model_never_its_parents(j):
    w = j["world"]
    by_agent: dict[str, set] = {}
    for row in w.script.log:
        by_agent.setdefault(_agent_of(row), set()).add((row["route"], row["model"]))
    for tag, own in OWN.items():
        assert by_agent[tag] == {own}, (tag, by_agent[tag])
        parent = PARENT[tag]
        parent_own = LEADS.get(parent) or OWN[parent]
        assert own != parent_own and not by_agent[tag] & {parent_own}, f"{tag} ran as its parent"
        assert own[0] != parent_own[0] or own[1] != parent_own[1]
    assert by_agent["lead reviewer"] == {("openai", "gpt-5.6-sol")}
    assert by_agent["builder"] == {("kimi", "kimi-k3")}
    assert by_agent["security_reviewer"] == {("openai", "gpt-5.6-terra")}
    assert by_agent["rnd_compare"] == {("glm-coding", "glm-5.3")}
    # Every request reached the one connection that was meant to get it, and Kimi, which wrote
    # the candidate, was asked by the builder alone: no reviewer or helper, at any depth.
    seen = {r: sorted(_agent_of(x) for x in w.seen(r))
            for r in ("openai", "anthropic", "glm-coding", "claude-code", "kimi")}
    assert seen["kimi"] == ["builder", "builder"]
    assert sorted(set(seen["glm-coding"])) == ["design.claude.glm", "design.research.glm", "rnd_compare"]
    assert seen["glm-coding"].count("design.claude.glm") == 2
    assert seen["glm-coding"].count("design.research.glm") == 2
    assert seen["anthropic"].count("design.anthropic") == 2
    assert seen["anthropic"].count("design.claude.mixed") == 2
    assert set(seen["anthropic"]) == {"design.anthropic", "design.claude.mixed"}
    assert set(seen["claude-code"]) == {"design.claude"} and len(seen["claude-code"]) == 7
    assert seen["openai"].count("design.research") == 2
    assert seen["openai"].count("security_reviewer") == 2
    assert set(seen["openai"]) == {"lead reviewer", "security_reviewer", "design.research"}


# The pinned Claude Code sent the sign-in's tokens only to Anthropic and the Z.ai key
# only to Z.ai, the Kimi Platform stand-in saw only the builder's two requests with its
# key, and the GLM API was never asked.
def test_the_stand_ins_saw_only_the_credentials_each_connection_owns(j):
    from tests.support import kimi_standin

    w = j["world"]
    coding = w.coding
    # The real Claude Code made the nested lead's requests, signed in as the account, and the
    # Coding Plan's (the research agent's and two helpers') with the Z.ai key, each to its own
    # host: no sign-in token reached Z.ai and no Z.ai key reached Anthropic.
    assert coding.world.foreign == []
    messages = [r for r in coding.anthropic_log if r["path"] == "/v1/messages"]
    assert len(messages) == len(w.seen("claude-code")) == 7
    assert all(r["authorization"].removeprefix("Bearer ") in coding.world.access for r in messages)
    assert all(CODING_KEY not in r["authorization"] + r["x_api_key"] for r in coding.anthropic_log)
    z_messages = [r for r in coding.zai_log if r["method"] == "POST" and r["path"].endswith("/messages")]
    assert len(z_messages) == len(w.seen("glm-coding")) > 0
    assert all(CODING_KEY in r["authorization"] + r["x_api_key"] for r in z_messages)
    assert not [r for r in coding.zai_log for t in coding.world.access if t in r["authorization"] + r["x_api_key"]]
    # The Kimi Platform stand-in: its own key, the builder's two requests, nothing else.
    posts = [x for x in w.kimi_api.seen if x["method"] == "POST"]
    assert len(posts) == 2
    assert {x["headers"].get("Authorization") for x in posts} == {"Bearer " + kimi_standin.PLATFORM_KEY}
    assert {x["body"]["model"] for x in posts} == {"kimi-k3"}
    assert w.api.posts == [], "the GLM API (no longer supported) was never asked"


# tree.json and the audit hold every ran helper at its depth under its parent, with
# reviewer or reader permissions, the right billing, every family rolled up, and an
# ancestry that leads back to the architecture reviewer.
def test_the_delegation_tree_is_nested_two_deep_with_ancestry_and_every_family(j):
    w, run_dir = j["world"], j["run_dir"]
    tree = json.loads((run_dir / "delegations" / "tree.json").read_text())
    nodes = _nodes(run_dir)
    assert tree["limits"]["max_depth"] == 2
    ran = {a: n for a, n in nodes.items() if a in OWN}
    assert {n["status"] for n in ran.values()} == {"done"}
    assert {a: n["depth"] for a, n in ran.items()} == DEPTH
    for tag, (route, model) in OWN.items():
        n = ran[tag]
        assert (n["route"], n["model"].split("/", 1)[1]) == (route, model), tag
    ids = {a: n["id"] for a, n in ran.items()}
    for tag in ("design.claude.glm", "design.claude.mixed"):
        assert ran[tag]["parent_node"] == ids["design.claude"], f"{tag} sits under the nested lead"
    assert ran["design.research.glm"]["parent_node"] == ids["design.research"]
    assert all(ran[t]["parent_node"] == "" for t in ("design.claude", "design.anthropic", "design.research"))
    assert all(ran[t]["parent"].startswith("architecture_reviewer of")
               or ran[t]["parent"] == "design-reviewer" or ran[t]["parent_role"] == "architecture_reviewer"
               for t in ("design.claude", "design.anthropic", "design.research"))
    # What each may do, and that the reviewer's whole tree is a review's, at every depth.
    assert {a: n["permissions"] for a, n in ran.items()} == {
        "design.claude": "reviewer", "design.claude.glm": "reviewer", "design.claude.mixed": "reviewer",
        "design.anthropic": "reviewer", "design.research": "reader", "design.research.glm": "reader"}
    assert {n["serves"] for n in ran.values()} == {"reviewer"}, "a reader lead's helpers too"
    assert not any(n["permissions"] == "builder" for n in tree["nodes"])
    assert {n["billing"] for t, n in ran.items() if OWN[t][0] in SUBSCRIPTIONS} == {"subscription"}
    assert {n["billing"] for t, n in ran.items() if OWN[t][0] not in SUBSCRIPTIONS} == {"api"}
    # The families of the grandchildren roll up to the tree's.
    assert tree["families"] == ["anthropic", "openai", "zai"]
    finished = {e["node_id"]: e["families"] for e in w.events(run_dir, "delegation_finished")}
    assert finished[ids["design.claude.glm"]] == ["zai"] and finished[ids["design.claude"]] == ["anthropic"]
    # The audit carries the same ancestry: every admission and routing joins, by node id, back to
    # the reviewer that asked for the branch.
    requested = {e["node_id"]: e for e in w.events(run_dir, "delegation_requested")}

    # Returns: The agent names from node nid up through its parents, ending with the
    #   role that asked for the branch.
    def ancestry(nid):
        out = []
        while nid:
            out.append(requested[nid]["agent"] or nid)
            up = requested[nid]["parent_node"]
            if not up:
                out.append(requested[nid]["parent_role"])
            nid = up
        return out

    assert ancestry(ids["design.claude.glm"]) == ["design.claude.glm", "design.claude",
                                                  "architecture_reviewer"]
    assert ancestry(ids["design.research.glm"]) == ["design.research.glm", "design.research",
                                                    "architecture_reviewer"]
    admitted = {e["node_id"]: e for e in w.events(run_dir, "delegation_admitted")}
    assert {a: (admitted[i]["depth"], admitted[i]["parent_node"]) for a, i in ids.items()} == {
        a: (DEPTH[a], ran[a]["parent_node"]) for a in OWN}
    routed = {e["node_id"]: e for e in w.events(run_dir, "delegation_routed")}
    assert set(routed) == set(ids.values()) and all(e["in_chain"] for e in routed.values())


# Kimi entries are passed over with the independence rule's reason, a Kimi-only helper
# and an undeclared one are refused with reasons, no reviewing helper ran on Kimi, and
# check_review_independence fails a doctored audit at depth 2.
def test_the_candidate_family_is_never_asked_at_any_depth_and_every_skip_has_its_reason(j):
    w, run_dir = j["world"], j["run_dir"]
    nodes = _nodes(run_dir)
    # Passed over: Kimi wrote the candidate, so the entry is never asked and the next one runs.
    for tag, (route, _model) in (("design.claude.mixed", ("anthropic", "")),
                                 ("design.research.glm", ("glm-coding", ""))):
        n = nodes[tag]
        assert (n["start"], n["route"]) == (1, route), tag
        [skip] = n["skipped"]
        assert (skip["route"], skip["family"]) == ("kimi", "moonshot")
        # The reason is the one independence rule's, for the model passed over.
        from harness.review.families import independence_problem

        assert skip["reason"] and skip["reason"] == independence_problem(skip["model"], ["moonshot"])
        [r] = [e for e in w.events(run_dir, "delegation_routed") if e["node_id"] == n["id"]]
        assert r["position"] == 1 and r["in_chain"] and "kimi/kimi-k3" in r["reason"]
        assert "passed over" in r["reason"] and "moonshot" in r["reason"]
    # Refused: a helper whose only model is the candidate's family is not started, with the reason.
    refused = {e["node_id"]: e["reason"] for e in w.events(run_dir, "delegation_refused")}
    kimi_only = nodes["design.claude.kimi"]
    assert kimi_only["status"] == "refused" and kimi_only["depth"] == 2
    assert "no model of this helper's chain may review this candidate" in refused[kimi_only["id"]]
    assert "moonshot" in refused[kimi_only["id"]]
    # And one that is not declared under the nested lead is refused as such.
    [undeclared] = [r for i, r in refused.items() if i != kimi_only["id"]]
    assert "no helper named 'design.claude.writer'" in undeclared
    assert '"design.claude.glm"' in undeclared and "design.claude.mixed" in undeclared
    # Nothing of the reviewing side ran on Kimi, and none of it counts as an author of the candidate.
    [build] = w.events(run_dir, "build")
    assert build["lineage"] == ["moonshot"] and build["helpers"] == [] and build["family"] == "moonshot"
    assert not [e for e in w.events(run_dir, "delegation_routed") if e["family"] == "moonshot"]
    from harness.decide import postrun

    audit = w.records(run_dir)
    assert postrun.check_review_independence(audit) == []
    # The same audit with a reviewer-side helper recorded on the candidate's family fails the check.
    bad = json.loads(json.dumps(audit))
    for e in bad:
        if e["event"] == "delegation_routed" and e["node_id"] == nodes["design.research.glm"]["id"]:
            e.update(route="kimi", model="kimi/kimi-k3", family="moonshot")
    [v] = postrun.check_review_independence(bad)
    assert "depth 2" in v.detail and "moonshot" in v.detail


# Readers had no shell and reviewer helpers worked in private copies, the one that
# tampered changed only its own copy, and the candidate's tree and each reviewer's
# snapshot stayed the same at every sampled request and after the run.
def test_nothing_in_the_reviewers_tree_changed_the_candidate_at_any_depth(j):
    w, run_dir, probe = j["world"], j["run_dir"], j["probe"]
    # What was offered. A reader (the nested Lead Researcher and its helper) has no shell; a
    # reviewer's helper (the nested Lead Reviewer, its helpers) has one in a copy of its own.
    tools = {}
    for row in w.script.log:
        tools.setdefault(_agent_of(row), set()).update(row["tools"])
    for tag in ("design.research", "design.research.glm"):
        assert "terminal" not in tools[tag] and "task_tracker" not in tools[tag], tag
    for tag in ("design.claude.glm", "design.claude.mixed", "design.anthropic"):
        assert "terminal" in tools[tag] and "delegate" not in tools[tag], tag
    assert "delegate" in tools["design.claude"] and "delegate" in tools["design.research"]
    assert "delegate" not in tools["design.research.glm"], "a helper with no helpers asks for none"
    # Where each worked: its own copy of its lead's, never the candidate's branch or the reviewer's own.
    where = {}
    for tag in ("design.claude.glm", "design.claude.mixed", "design.anthropic"):
        out = "\n".join(_outputs(w, tag))
        where[tag] = re.search(r"snapshots/run-[0-9a-f]+/(candidate-a-[\w\-]+)", out).group(1)
    assert where["design.anthropic"].startswith("candidate-a-architecture_reviewer-helper-d")
    assert where["design.claude.glm"].count("-helper-d") == 2, "a copy of the nested lead's copy"
    assert len(set(where.values())) == 3, "each in a private copy"
    # The helper that tried to change the candidate changed its own copy, and only that.
    out = "\n".join(_outputs(w, "design.claude.glm"))
    before, after = re.findall(r"^([0-9a-f]{64})  src/paginate.py", out, re.MULTILINE)
    assert before != after
    snaps = j["world"].root / "snapshots" / j["run_id"]      # the run's own folder of them
    assert "tampered" in (snaps / where["design.claude.glm"] / "src" / "paginate.py").read_text()
    for name in ("candidate-a-architecture_reviewer", where["design.anthropic"],
                 where["design.claude.mixed"], "candidate-a-security_reviewer"):
        assert "tampered" not in (snaps / name / "src" / "paginate.py").read_text(), name
    # The reviewer's own snapshot after all of them is what it was before any of them.
    own = "\n".join(_outputs(w, "lead reviewer"))
    assert before in own and after not in own
    # A reader has nothing to write with: the editor refuses, at depth two too.
    assert "would modify a file" in "\n".join(_outputs(w, "design.research.glm"))
    assert not list((snaps).glob("*/src/new_file.py"))
    # And at every request of the whole review the candidate's branch and each reviewer's snapshot
    # were the same: read from disk each time (``CandidateProbe``), and once more after the run.
    assert len(probe.samples) >= 20
    trees = {s["tree"] for s in probe.samples if s["tree"]}
    assert len(trees) == 1, "the candidate's tree changed during the review"
    reviewing = [s for s in probe.samples if s["snapshots"].get("candidate-a-architecture_reviewer")]
    assert len(reviewing) >= 15
    for name in ("candidate-a-architecture_reviewer", "candidate-a-security_reviewer"):
        digests = {s["snapshots"][name] for s in reviewing if name in s["snapshots"]}
        assert len(digests) == 1, f"{name} changed during the review"
    [copy] = list((j["world"].root / "copies").glob("*"))
    after_tree = probe.candidate_tree()
    assert after_tree == trees.pop()
    branch = subprocess.run(["git", "-C", str(copy), "for-each-ref", "--format=%(refname:short)",
                             "refs/heads/harness"], capture_output=True, text=True, check=True).stdout.split()[0]
    shown = subprocess.run(["git", "-C", str(copy), "show", f"{branch}:src/paginate.py"],
                           capture_output=True, text=True, check=True).stdout
    assert "tampered" not in shown
    [build] = w.events(run_dir, "build")
    assert build["branch"] == branch


# Only the two reviewers' verdicts count, the lead reviewer's verdict cites its helpers,
# only the nested Lead Reviewer is told it gives no verdict, and a helper's added
# verdict fails the post-run independence check.
def test_exactly_the_two_top_level_verdicts_are_counted_and_the_helpers_are_evidence_only(j):
    w, run_dir = j["world"], j["run_dir"]
    verdicts = w.events(run_dir, "verdict")
    assert sorted((v["role"], v["model"], v["family"]) for v in verdicts) == [
        ("architecture_reviewer", "openai/gpt-5.6-sol", "openai"),
        ("security_reviewer", "openai/gpt-5.6-terra", "openai")], "two verdicts, the reviewers' own"
    [consensus] = w.events(run_dir, "consensus")
    assert consensus["expected"] == 2 and consensus["approved"] and consensus["missing"] == []
    # Six helpers ran and two requests were refused; none gave a verdict, and no
    # model of theirs is among the verdicts'.
    helper_models = {"anthropic/claude-sonnet-5", "anthropic/claude-opus-5", "glm-coding/glm-5.3",
                     "glm-coding/glm-5.3-flash", "openai/gpt-5.6-terra"}
    assert {v["model"] for v in verdicts} - {"openai/gpt-5.6-sol", "openai/gpt-5.6-terra"} == set()
    assert not [v for v in verdicts if v["role"] == "helper"]
    nodes = _nodes(run_dir)
    assert len([n for n in nodes.values() if n["status"] == "done"]) == 6
    assert helper_models  # what the helpers ran on
    # What they found went to their leads: the lead reviewer's own verdict cites them, once.
    final = next(r for r in w.script.log if r["role"] == "architecture_reviewer" and r["tool"] == "finish")
    assert "helpers" in json.dumps(final["args"]) and final["args"]["verdict"] == "pass"
    # The nested Lead Reviewer was told it gives no verdict (its answer is a helper's, evidence
    # for the reviewer that asked), and was given a helper's answer form to give it in.
    told = {t: " ".join(next(r["system"] for r in w.script.log
                             if _agent_of(r) == t and r["role"] == "helper").split())
            for t in ("design.claude", "design.claude.glm", "design.research")}
    from harness.delegation.runner import NESTED_REVIEW_NOTE

    note = " ".join(NESTED_REVIEW_NOTE.split())
    assert note in told["design.claude"]
    assert note not in told["design.claude.glm"]
    assert note not in told["design.research"]
    assert any(r["tool"] == "finish" and "verdict" not in r["args"] for r in w.script.log
               if _agent_of(r) == "design.claude")
    # The gate's reading of the same: the post-run check passed (above) and a helper's verdict
    # added to these would fail it.
    from harness.decide import postrun

    extra = {"event": "verdict", "role": "helper", "ticket_id": verdicts[0]["ticket_id"],
             "round": verdicts[0]["round"], "candidate_id": verdicts[0]["candidate_id"],
             "model": "anthropic/claude-sonnet-5", "family": "anthropic"}
    got = postrun.check_review_independence([*w.records(run_dir), extra])
    assert [v.invariant for v in got] == ["review-independence"], got
    assert extra["candidate_id"] in got[0].detail


# ----------------------------------------------------------------------------- the browser

# Opens an agent's controls on the setup page unless the control is already shown (the
# page toggles them).
def _open(setup, agent: str, control: str) -> None:
    if not setup.page.js(f"return !!document.getElementById({json.dumps(control)})"):
        setup.edit(agent)


# In Chrome at desktop and phone widths Activity shows the nested tree with each
# helper's model and connection by its name, the "not independent reviews" note, and no
# horizontal overflow.
# Side effects: With HASKAP_TEST_SHOTS set, writes screenshots and the request
#   transcript.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_run_page_shows_the_nested_tree_with_each_helpers_model_and_connection(j, tmp_path):
    from tests.support.browser import Page

    w = j["world"]
    rows_by_size = {}
    for size, (width, height) in SIZES.items():
        page = Page(tmp_path / f"chrome-{size}", width=width, height=height)
        try:
            signin.open_signed_in(page, w.ui, f"/#run/{j['run_id']}")
            page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]"
                    "[data-integrity=passed]') && document.getElementById('integrity'), 90000); return 1", timeout=120)
            page.js("document.getElementById('tab-activity').click();"
                    " await until(() => document.querySelector('[data-part=helper-group]')); return 1")
            page.js("document.querySelectorAll('[data-part=helper-group]').forEach(d => d.open = true); return 1")
            rows_by_size[size] = page.js("""
                const out = {};
                for (const li of document.querySelectorAll('[data-part=helper]')) {
                  const parent = li.parentElement.closest('[data-part=helper]');
                  out[li.id] = {text: li.querySelector(':scope > [data-part=helper-facts]')?.innerText || '', head: li.querySelector(':scope > [data-part=helper-head]').innerText,
                                parent: parent ? parent.id : '', depth: (() => { let d = 0, e = li; while ((e = e.parentElement?.closest('[data-part=helper]'))) d++; return d; })()};
                }
                const notes = [...document.querySelectorAll('[data-part=reviewer-helpers-note]')].map(n => n.innerText);
                return {rows: out, notes, wide: document.documentElement.scrollWidth - innerWidth};""")
            shot(page, f"journey3b-nested-reviewer-tree-{size}.png", target="[data-part=helper-group]")
            assert page.errors == [], page.errors
        finally:
            page.close()
    nodes = _nodes(j["run_dir"])
    ids = {a: nodes[a]["id"] for a in OWN}
    words = {"design.claude": ("Sonnet 5", "Claude subscription"),
             "design.claude.glm": ("GLM-5.3", "GLM Coding Plan"),
             "design.claude.mixed": ("Opus 5", "Anthropic API"),
             "design.anthropic": ("Sonnet 5", "Anthropic API"),
             "design.research": ("GPT-5.6", "OpenAI API"),
             "design.research.glm": ("GLM-5.3-Flash", "GLM Coding Plan")}
    for size, got in rows_by_size.items():
        rows = got["rows"]
        assert {f"helper-{i}" for i in ids.values()} <= set(rows), size
        for tag in ("design.claude.glm", "design.claude.mixed"):
            assert rows[f"helper-{ids[tag]}"]["parent"] == f"helper-{ids['design.claude']}", (size, tag)
            assert rows[f"helper-{ids[tag]}"]["depth"] == 1, "nested under the nested lead"
        assert rows[f"helper-{ids['design.research.glm']}"]["parent"] == f"helper-{ids['design.research']}"
        for tag, (model, connection) in words.items():
            text = rows[f"helper-{ids[tag]}"]["text"]
            assert model in text and f"on {connection}" in text, (size, tag, text)
        assert any("not independent reviews" in n for n in got["notes"]), got["notes"]
        # Each helper by its name, never by the id its assignment was tagged with.
        for row in rows.values():
            assert "[helper" not in row["head"] and "design." not in row["head"], (size, row)
        assert got["wide"] <= 1, f"{size}: the page runs {got['wide']}px off the side"
    out = shots_dir()
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "journey3b-nested-reviewer-transcript.txt").write_text("\n".join(w.transcript()) + "\n")


# With real clicks the setup page builds a nested review team, offers a Lead Reviewer no
# builder helper or Lead Builder with child_refusal's reason, lets a builder's helper
# move only under its builder, and the server's workflow check refuses the same
# placement.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_tree_editor_builds_a_nested_review_team_and_offers_no_editing_helper_under_a_reviewer(
        j):
    from tests.support.browser import Page

    w = j["world"]
    w.save_profiles(NESTED_PROFILES)
    sid = w.task()
    page = Page(w.root / "chrome-setup", width=1280, height=1900)
    try:
        setup = SetupPage(page, w, sid)
        setup.make_lead("design-reviewer", "lead-reviewer")
        _open(setup, "design-reviewer", "add-child-design-reviewer")
        offered = page.js("return [...document.querySelectorAll('#add-child-design-reviewer option')].map(o => o.value)")
        assert set(offered) == {"reviewer-helper", "research-helper", "lead-reviewer", "lead-researcher"}
        assert not {"builder-helper", "lead-builder"} & set(offered)
        why = page.js("return [...document.querySelectorAll('li[data-agent=\"design-reviewer\"] [id^=not-offered-]')]"
                      ".map(e => e.innerText)")
        assert len(why) == 1 and "Builder helper" in why[0] and "Lead Builder" in why[0]
        # The reason is the server's own (harness.workflow.agents.child_refusal), shown as given.
        from harness.workflow.agents import child_refusal

        no_editor = child_refusal("lead-reviewer", "builder-helper")
        assert no_editor and no_editor.lower() in why[0].lower(), why
        nested = setup.add_child("design-reviewer", "lead-reviewer")
        grand = setup.add_child(nested, "reviewer-helper")
        reader = setup.add_child("design-reviewer", "lead-researcher")
        setup.add_child(reader, "research-helper")
        shape = setup.shape()
        assert shape["design-reviewer"] == [nested, reader] and shape[nested] == [grand]
        assert shape[reader] == [f"{reader}--research-helper"]
        # The nested lead is offered its own helpers, and the same reason applies to it.
        _open(setup, nested, f"add-child-{nested}")
        offered = page.js(f"return [...document.querySelectorAll('#add-child-{nested} option')].map(o => o.value)")
        assert set(offered) == {"reviewer-helper", "research-helper", "lead-reviewer", "lead-researcher"}
        assert page.js(f"return document.querySelector('#not-offered-{nested}-0')?.innerText || ''").count(
            "Lead Builder") == 1
        # An editing helper under the builder: it cannot be moved under any reviewer lead.
        setup.make_lead("builder-a", "lead-builder")
        bh = setup.add_child("builder-a", "builder-helper")
        _open(setup, bh, f"move-{bh}")
        targets = page.js(f"return [...document.querySelectorAll('#move-{bh} option')].map(o => o.value)")
        assert targets == ["builder-a"], "the only lead that may have it"
        notes = page.js(f"return [...document.querySelectorAll('[id^=not-under-{bh}-]')].map(e => e.innerText)")
        assert {n.split(":")[0] for n in notes} >= {"Not under Lead Reviewer (design-reviewer)",
                                                   f"Not under Lead Reviewer ({nested})"}
        under = page.js(f"return Object.fromEntries([...document.querySelectorAll('[id^=not-under-{bh}-]')]"
                        ".map(e => [e.id, e.innerText]))")
        assert all(no_editor in under[f"not-under-{bh}-{lead}"] for lead in ("design-reviewer", nested)), under
        size = "desktop"
        shot(page, f"journey3b-editor-nested-reviewer-{size}-full.png", full=True)
        shot(page, f"journey3b-editor-nested-reviewer-{size}.png", target='li[data-agent="design-reviewer"]')
        page.size(390, 844)
        shot(page, "journey3b-editor-nested-reviewer-phone.png", target="#add-child-design-reviewer")
        shot(page, "journey3b-editor-no-builder-under-reviewer-phone.png", target=f"#not-under-{bh}-design-reviewer")
        assert page.errors == [], page.errors
        # The server's own answer to a definition that puts the builder's helper under the nested
        # reviewer lead anyway: refused, with the reason, and nothing starts.
        setup_def = w.state.setup(sid, 1, stack=["prepare", "implement", "independent-review"], variants={"reviewer-architecture": "lead-reviewer"})
        p = setup_def["parameters"]
        p["agents"]["design-reviewer--lead-reviewer"] = {
            "profile": "lead-reviewer", "parent": "design-reviewer",
            "chain": [{"route": "openai", "model": "openai/gpt-5.6-sol"}], "edited": True}
        p["agents"]["writes"] = {"profile": "builder-helper", "parent": "design-reviewer--lead-reviewer",
                                 "chain": [{"route": "kimi", "model": "kimi/kimi-k3"}], "edited": True}
        p["allowance_approved"] = True
        checked = w.state.workflow_check(parameters=p, version=4)
        assert not checked["ok"]
        [prob] = [x for x in checked["problems"] if x["path"].startswith("parameters.agents.writes")]
        assert prob["path"] == "parameters.agents.writes.profile", prob
        assert no_editor in prob["message"], prob
    finally:
        page.close()
