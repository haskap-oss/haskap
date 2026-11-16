# tests/delegation/test_helper_names.py
# Purpose: Checks that helpers are named, not identified, wherever a person reads about
#   them, while their ids stay in the technical details, the records and the download.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A helper's assignment is the lead's own text, and the scripted journeys tag it
# with the helper's id ("Run the suite ... [helper design.claude]"); a refusal
# names, by id, what the lead asked for and the helpers configured. The run
# page's helper tree, the checkpoint panel and the Troubleshooting summary show
# each helper by the name the run's saved definition gives it
# ("Lead Reviewer (security) › Lead Reviewer › Review helper 1"), from the one
# naming the run report uses (troubleshooting.AgentIds); the records are read
# and never rewritten. The run is tests.support.trouble_world.review_helpers: the
# real delegation tree, a nested Lead Reviewer asking for two configured helpers
# and one nobody configured (refused).

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from harness.ui import reader
from harness.ui import run_troubleshooting as ts
from tests.support import signin
from tests.support import trouble_world as tw
from tests.support.browser import CHROME
from tests.support.github_world import get
from tests.support.shots import shots_dir

LEAD = "Lead Reviewer (security)"
NAMES = {"security-reviewer.lead": f"{LEAD} › Lead Reviewer",
         "security-reviewer.read": f"{LEAD} › Lead Researcher",
         "security-reviewer.lead.deep": f"{LEAD} › Lead Reviewer › Review helper 1",
         "security-reviewer.lead.oai": f"{LEAD} › Lead Reviewer › Review helper 3"}
UNCONFIGURED = "security-reviewer.lead.writer"


# Returns: Every agent id the run's definition declares, plus the one a lead made up.
def _ids() -> set[str]:
    from tests.delegation.test_nested_lead_reviewer import _reviewing_roster

    return set(_reviewing_roster()) | {UNCONFIGURED}


# Asserts that text holds no "[helper" tag and no agent id as a whole token.
def _no_id(text: str) -> None:
    assert "[helper" not in text, text
    for ident in _ids():
        assert not re.search(r"(?<![\w.-])" + re.escape(ident) + r"(?![\w-])", text), (ident, text)


# Returns: The SHA-256 of every file under run_dir, by relative path.
def _digest(run_dir: Path) -> dict[str, str]:
    return {str(p.relative_to(run_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(run_dir.rglob("*")) if p.is_file()}


# Function-scoped fixture: the review_helpers run under scratch XDG directories.
# Returns: Its run directory.
@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tw.review_helpers(tmp_path / "runs")


# Returns: The page's helpers keyed by the agent each was asked as (from the tree the
#   run kept), the undeclared one under UNCONFIGURED.
def _by_agent(nodes: list[dict], run_dir: Path) -> dict[str, dict]:
    tree = json.loads((run_dir / "delegations" / "tree.json").read_text())
    agent_of = {n["id"]: n["agent"] or UNCONFIGURED for n in tree["nodes"]}
    return {agent_of[n["id"]]: n for n in nodes}


# The live view names every helper by its declared path, the refused one by where it was
# asked, holds no id in its plain fields, keeps the ids in the technical fields, and
# changes no record.
def test_the_run_pages_helpers_carry_their_names_and_keep_the_ids_beside_them(run_dir):
    before = _digest(run_dir)
    nodes = reader.live_view(run_dir)["delegation"]
    got = _by_agent(nodes, run_dir)
    assert set(got) == set(NAMES) | {UNCONFIGURED}
    for agent, path in NAMES.items():
        assert got[agent]["path"] == path, (agent, got[agent])
        assert got[agent]["name"] == path.rsplit(" › ", 1)[1]
    # The one nobody configured is named for where it was asked, never for what was made up.
    refused = got[UNCONFIGURED]
    assert refused["status"] == "refused" and refused["path"].startswith(f"{LEAD} › Lead Reviewer › ")
    # What normal UI reads holds no id; the assignment keeps its words.
    for n in nodes:
        for k in ("name", "path", "task_plain", "reason_plain", "error_plain", "summary_plain"):
            _no_id(n.get(k) or "")
        assert n["task_plain"] == "Run the suite on the candidate and report"
    assert "Review helper 1" in refused["reason_plain"] and "Review helper 3" in refused["reason_plain"]
    # The ids are still there for the technical details, as recorded.
    assert f"[helper {UNCONFIGURED}]" in refused["task"] and UNCONFIGURED in refused["reason"]
    assert got["security-reviewer.lead.deep"]["agent"] == "security-reviewer.lead.deep"
    assert _digest(run_dir) == before, "reading the run changed none of its records"


# The Troubleshooting summary names helpers and who asked them, holds no id in its plain
# fields, lists the ids in its technical details and keeps the refusal in the download,
# changing no record.
def test_the_troubleshooting_summary_names_helpers_and_lists_their_ids_in_the_technical_details(run_dir):
    before = _digest(run_dir)
    rep = ts.build_run(run_dir)
    s = rep["summary"]
    tree = s["delegation"]["tree"]
    [root] = tree
    assert root["name"] == LEAD
    walked = list(ts._walk(tree))
    named = {n.get("agent") or UNCONFIGURED: n for n in walked if n.get("id")}
    assert named["security-reviewer.lead.deep"]["asked_by_name"] == NAMES["security-reviewer.lead"]
    for n in walked:
        for k in ("name", "asked_by_name", "reason_plain", "error_plain", "status_plain"):
            _no_id(n.get(k) or "")
    [refusal] = [p for p in s["what_failed"] if p["kind"] == "helper"]
    assert refusal["agent_name"].startswith(f"{LEAD} › Lead Reviewer › ")
    _no_id(refusal["agent_name"] + " " + refusal["plain"] + " " + refusal["title"])
    tech = json.dumps(s["technical"])
    for ident in ("security-reviewer.lead", "security-reviewer.lead.deep", "security-reviewer.lead.oai"):
        assert f'"{ident}"' in tech, ident
    assert UNCONFIGURED in json.dumps(rep), "the download keeps the refusal as recorded"
    assert _digest(run_dir) == before


# AgentIds replaces a declared id only as a whole token, describes an undeclared one as
# not configured, and leaves file names alone.
def test_a_dotted_id_is_replaced_only_as_a_whole_token(run_dir):
    from harness.record import jsonl

    raw = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    ids = ts.AgentIds(ts.Audit(jsonl.Tolerant(raw, [], [])), json.loads((run_dir / "workflow.json").read_text()))
    # A longer id that is not declared is not read as a declared one with words after it.
    got = ids.text(f"asked for {UNCONFIGURED}; security-reviewer.lead.deep ran.")
    assert "Lead Reviewer.writer" not in got and "Review helper 1 ran." in got, got
    assert "a helper not configured under Lead Reviewer" in got
    # File names are not agents.
    assert ids.text("see builder-a.py and src/paginate.py") == "see builder-a.py and src/paginate.py"


# In Chrome the run page's helper tree shows each helper's name with its path as the
# title and the assignment's words, and the timeline shows no id.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_run_pages_helper_tree_shows_names_and_the_assignment_never_an_id(ui, tmp_path):
    from tests.support.browser import Page

    run = tw.review_helpers(Path(ui["state"].runs_root))
    nodes = get(ui, f"/api/run/{run.name}/live")["delegation"]
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, ui, f"/#run/{run.name}/activity")
        got = page.js("""await until(() => document.querySelector('[data-part=helper-group]'), 30000);
            document.querySelectorAll('details[data-part=helper-group]').forEach(d => d.open = true);
            const out = {};
            for (const li of document.querySelectorAll('li[data-part=helper]'))
              out[li.id] = {head: li.querySelector(':scope > [data-part=helper-head]').innerText,
                            title: li.querySelector(':scope > [data-part=helper-head] [data-part=helper-task]').title,
                            text: [...li.children].filter(c => c.tagName !== 'DETAILS').map(c => c.innerText).join('\\n')};
            return {rows: out, all: document.querySelector('[data-part=timeline]').innerText}""")
        shots = shots_dir("helper-names")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            page.screenshot(Path(shots) / "run-helper-tree-names.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    rows = got["rows"]
    assert {f"helper-{n['id']}" for n in nodes} == set(rows)
    for n in nodes:
        row = rows[f"helper-{n['id']}"]
        assert n["name"] in row["head"] and row["title"] == n["path"], (row, n)
        assert "Run the suite on the candidate and report" in row["text"]
    refused = next(n for n in nodes if n["status"] == "refused")
    assert "Review helper 1" in rows[f"helper-{refused['id']}"]["text"]
    _no_id(got["all"])
