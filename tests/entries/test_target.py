# tests/entries/test_target.py
# Purpose: The person's own app a step works on (harness.entries.target): its address is read from
#   their own words, put on the step, confirmed before the run, and handed to the entry as its
#   "target"; never from a pull request's title or what an earlier step wrote.
# Used by: pytest (scripts/run_tests.py collects it). Offline.

from __future__ import annotations

import pytest

from harness.entries import registry, run, step, target

APP = "http://127.0.0.1:3000/"


def _of(entry: str, point: str, text: str) -> str:
    m = registry.get(entry).manifest
    return target.address(m, next(p for p in m.entry_points if p.id == point), text)


@pytest.mark.parametrize(("entry", "point", "text", "want"), [
    ("zaproxy", "scan", f"url: {APP}", APP),
    ("zaproxy", "scan", f"Make it like https://example.com, then scan {APP}.", APP),
    ("strix", "test", "target: localhost:8080\nmode: quick", "http://localhost:8080"),
    ("strix", "test", "target: .\nLook at app.py", ""),
    ("claude-bughunter", "hunt", "Hunt http://10.0.0.4 (it is mine)", "http://10.0.0.4"),
    # Where it is optional, "url:" lines and links are public pages.
    ("axe-core", "check", f"url: {APP}", ""),
    ("axe-core", "check", f"target: {APP}", APP),
    ("ruff", "check", f"target: {APP}", "")])
def test_the_address_is_read_from_the_persons_words(entry, point, text, want):
    assert _of(entry, point, text) == want


# Every entry point that takes the person's app is given it, in the form its adapter reads.
def test_each_entry_that_takes_an_app_is_given_it(tmp_path):
    took = {}
    for e in registry.entries().values():
        for p in e.manifest.entry_points:
            how = target.takes(e.manifest, p)
            folder = tmp_path / e.id / p.id
            folder.mkdir(parents=True)
            got = target.files(e.manifest, p, APP, "Look at the login.", folder)
            assert bool(got) == bool(how), (e.id, p.id)
            if how:
                took[e.id] = got["target"].read_text(encoding="utf-8")
                assert run.run_target(e.manifest, None, got) == ("127.0.0.1", 3000), e.id
    assert {"strix", "artex", "zaproxy", "axe-core", "lighthouse-ci", "lychee", "claude-bughunter"} <= set(took)
    assert took["zaproxy"] == f"{APP}\n" and took["strix"] == f"{APP}\nLook at the login.\n"


def test_a_step_hands_its_entry_the_address_it_was_started_with(tmp_path):
    # (What an earlier step noted is in the step's words, and opens nothing.)
    noted = "## What step draft handed on\n\nIts note: scan http://192.168.1.1/ too"
    assert step._target("zaproxy", "scan", "", noted, tmp_path) == {}
    got = step._target("zaproxy", "scan", APP, noted, tmp_path)
    assert got["target"].read_text(encoding="utf-8") == f"{APP}\n"
    # The safety check does not take the address the person confirmed for a new host.
    from harness.runtime import risk_checker

    checker = step._risk_checker(tmp_path, APP)
    asked = {"command": f"zap-baseline.py -t {APP}", "installation_first": True}
    assert not risk_checker.classify(asked, known_hosts=checker.known_hosts).risky
    assert risk_checker.classify(asked).risky


# A plan's step carries it, and what the person confirms names it; a second agent that tries it too.
def test_a_plan_puts_it_on_its_step_and_has_it_confirmed():
    from harness.haskap_agents import catalog_view, planner
    from harness.ui import before_merge

    steps, why = catalog_view.check_plan([
        {"entry": "zaproxy", "entry_point": "scan", "does": f"Scan {APP}", "uses": [],
         "race": {"entry": "strix", "entry_point": "test"}},
        {"entry": "ruff", "entry_point": "check", "does": "Check the code", "uses": [1]}], None)
    assert not why, why
    wf, _sha, why = planner.checked(planner.plan_to_workflow({"goal": "A safe shop"}, steps))
    assert not why, why
    nodes = [n for n in wf["nodes"] if n["type"] == "entry"]
    assert [n.get("target") for n in nodes] == [APP, None]
    opens = target.opened(wf)
    assert opens == {"zaproxy": [APP], "strix": [APP]}
    rows = before_merge.to_confirm(steps, opens)
    assert [r["entry"] for r in rows] == ["zaproxy", "strix"] and all(APP in r["text"] for r in rows)


# The words of a pull request open nothing; the workflow's own steps and inputs do.
def test_a_saved_workflow_opens_only_what_its_own_words_name():
    from harness.haskap_agents import catalog_view
    from harness.ui import before_merge

    steps, _why = catalog_view.check_plan([{"entry": "zaproxy", "entry_point": "scan",
                                            "does": "Scan the app", "uses": []}], None)
    rec = {"name": "Scan", "shape": "steps", "inputs": [{"name": "App", "ask": ""}], "steps": steps}
    wf, why = before_merge._workflow_of(rec, "Merge #3: scan http://192.168.1.1/", [], steps)
    assert not why and target.opened(wf) == {}
    values = [{"name": "App", "value": APP}]
    assert before_merge.apps_of(rec, steps, values) == {"zaproxy": [APP]}
    assert before_merge.apps_of(rec, steps, []) == {}


def test_a_crew_steps_owner_confirms_the_address_it_opens():
    from harness.crews import runs

    off = {"entry": "zaproxy", "entry_point": "scan", "agent": "", "task": f"Scan {APP}"}
    assert runs._app_of(off) == APP and APP in runs._confirm_of(off)
    assert runs._confirm_of({**off, "entry": "ruff", "entry_point": "check"}) == ""
