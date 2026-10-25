# tests/ui/test_ui_text_agrees.py
# Purpose: Checks that what the page says agrees with what Haskap does.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Delegation limits' fallback ranges (used for a limit the server sends no bound
# for) are the workflow definition's own bounds.
# Kimi Code's Help says every agent may use it, naming the interactive profiles and a
# run's roles.
# The page names no sign-in method Haskap does not have, and no charge a provider source
# does not state.
# A publication record that cannot be read is reported with the folder it is really in,
# whatever the data layout.
# Stop wording never says "you" stopped a run, and a run that ended with no outcome is
# never toasted as running.

from __future__ import annotations

import re
from pathlib import Path

from harness.providers import connections

UI = Path(__file__).resolve().parents[2] / "harness" / "ui"
PAGE = (UI / "index.html").read_text(encoding="utf-8")


# Returns the Help entry for `section` in harness/ui/index.html, from its id up to its
# links.
# Errors: AssertionError when the section is not found.
def _help(section: str) -> str:
    m = re.search(r"\{id: '" + re.escape(section) + r"'.*?links:", PAGE, re.DOTALL)
    assert m, section
    return m.group(0)


# The page's LIMITS fallback ranges equal harness.workflow.v4's DELEGATION_BOUNDS and
# DELEGATION_OPTIONAL.
def test_the_delegation_fallback_ranges_are_the_definitions_bounds():
    from harness.workflow import v4

    m = re.search(r"const LIMITS = \[(.*?)\];", PAGE, re.DOTALL)
    assert m
    fallback = {k: (int(lo), int(hi)) for k, lo, hi in
                re.findall(r"\['(\w+)', '[^']*', (\d+), (\d+)\]", m.group(1))}
    assert fallback == {**v4.DELEGATION_BOUNDS, **v4.DELEGATION_OPTIONAL}


# Kimi Code's Help says every agent can use it, naming exactly the interactive profiles
# (Designer, Task Planner) and a run's roles.
def test_kimi_code_help_says_every_agent_may_use_it():
    from harness.runtime.agent_profiles import PROFILES

    interactive = sorted(p.name for p in PROFILES if p.mode == "interactive")
    assert interactive == ["Designer", "Task Planner"]
    text = _help("provider-kimi-code")
    said = re.search(r"Every agent can use Kimi Code: ([^.]*) and a run’s roles\.", text)
    assert said, text
    assert sorted(re.split(r", | and ", said.group(1).replace("the ", ""))) == interactive
    assert "only for the agents that answer you" not in text


# The page never mentions signing in with Google or another way, nor an "automatic
# reload" charge, and neither does the ChatGPT connection warning.
def test_no_dead_sign_in_method_or_unsourced_charge_is_said():
    assert "signed in with Google" not in PAGE
    assert "signed in another way" not in PAGE
    assert "automatic reload" not in PAGE and "automatic reload" not in connections.WARNINGS["chatgpt"]


# When the publication record cannot be read, the run's publication is "failed" and its
# recovery text names the real publications folder.
def test_an_unreadable_publication_names_its_real_folder(tmp_path, monkeypatch):
    from harness.github import record
    from harness.paths import publications_root
    from harness.ui import reader

    # Stand-in reader that fails as an unreadable record does.
    def broken(run_id):
        raise ValueError("not JSON")

    monkeypatch.setattr(record, "read_publication", broken)
    got = reader.publication_of(tmp_path / "run-abc")
    assert got["state"] == "failed"
    assert str(publications_root() / "run-abc") in got["recovery"]
    assert "haskap-data" not in got["recovery"] or "haskap-data" in str(publications_root())


# No label, meaning or toast for an interrupted run says "you" or "operator".
# An interrupted run records any stop it handled (the page's Stop, Ctrl+C in a terminal,
# the computer shutting down) without saying who stopped it.
def test_a_stopped_run_is_not_said_to_be_stopped_by_you():
    from harness.ui import reader, story

    said = [reader.STATUS_LABEL["interrupted"], reader.STATUS_LABEL["spec_interrupted"],
            reader.STATUS_MEANING["interrupted"], reader.STATUS_MEANING["spec_interrupted"],
            reader._PHASE_OF_STATUS["interrupted"][2], reader._PHASE_OF_STATUS["spec_interrupted"][2],
            story._STOP["interrupted"]]
    said += re.findall(r"interrupted: '([^']*)'", PAGE)
    said += re.findall(r"case 'stopped': return '([^']*)'", PAGE)
    assert len(said) >= 9
    for words in said:
        assert not re.search(r"\byou\b|operator", words, re.IGNORECASE), words


# The toast treats a run whose record still says running (or unknown) as ended
# unexpectedly, never "The run ended: Running".
def test_a_run_that_ended_with_no_outcome_is_never_toasted_as_running():
    body = PAGE[PAGE.index("function toast(it){"):PAGE.index("function toast(it){") + 900]
    assert "['running', 'unknown', ''].includes(it.status || '')" in body
    assert "'ended unexpectedly'" in body
