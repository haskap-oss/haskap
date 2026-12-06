# tests/ui/test_run_naming.py
# Purpose: Checks how runs are named (harness.ui.run_naming): each run is its own entry, its
#   relation (first, Revision n with the stored number less one, continued from, resumed in place),
#   the run a continuation or a revision went on in, a run refused at its start continuing nothing,
#   a run named by its task, the run page's breadcrumb, and concise automatic titles.
# Used by: pytest (scripts/run_tests.py collects it).
# Every run is a synthetic record in the test's own folders, its audit records written by the real
# writers (tests/support/audit_fixture.py). No model is asked anything and no record is changed by
# naming.

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.config import load_config
from harness.record import conversations as conv
from harness.record import events
from harness.ui import conversation_list, run_naming, server
from tests.support import audit_fixture as af

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
T0 = datetime(2026, 10, 19, 8, 0, tzinfo=UTC)


# A UIState on the trial mode with the test's own runs and tickets folders.
@pytest.fixture
def state(tmp_path):
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": tmp_path / "runs"})
    return server.UIState(config, CONFIG, tmp_path / "tickets")


# Writes run run_id's audit log as a run of this build writes it: its start `minutes` after T0 (with
#   resumed_from), then its working copy (unless refused at its start checks, which end before it),
#   a revision's revision_started (stored number `revision`), a takeover by another window, and its
#   ending.
# Returns: run_id.
def _run(state, run_id: str, minutes: int, *, objective: str = "o", resumed_from: str = "",
         revision_of: str = "", revision: int = 2, reattached: bool = False,
         refused: bool = False, status: str = "ready_for_pr") -> str:
    at = T0 + timedelta(minutes=minutes)
    rows: list = [af.run_start(ts=at, objective=objective,
                               resumed_from=resumed_from or revision_of)]
    if revision_of:
        rows.append(events.RevisionStarted(ts=at, parent_run_id=revision_of, revision=revision,
                                           request_id="rc-1", feedback="more tests", baseline={}))
    if refused:
        rows.append(events.RunFailed(ts=at, stage=None, outcome="refused",
                                     detail="could not prepare a working copy"))
    else:
        rows.append(events.WorkingCopy(ts=at, path="", origin="", base_sha="", reused=False))
        if reattached:
            rows.append(events.ControlReattached(ts=at, pid=4242))
        rows.append(af.outcome(status))
    rows.append(af.run_end())
    af.write(Path(state.runs_root) / run_id, *rows)
    return run_id


# Returns: Every run's naming, as the run page reads it.
def _names(state) -> dict:
    return run_naming.name_runs(run_naming.facts_of(state))


# Returns: The sha256 of every file under folder, by path.
def _files(folder: Path) -> dict:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(folder).rglob("*")) if p.is_file()}


# Returns: The light conversation list by id, and its projects by id.
def _listing(state) -> tuple[dict, dict]:
    out = conversation_list.listing(state)
    return {c["id"]: c for c in out["conversations"]}, {p["id"]: p for p in out["projects"]}


# Each run's relation is read from its records: the first run, Revision 1 and Revision 2 (stored 2
# and 3), a run that continues a revision, and a run another window took over in place (the same
# run, not a later one). The run a revision revises is "revised in" its newest revision run, and the
# revision continued is "continued in" that run; a revision continues nothing.
# Naming reads and changes no record.
def test_each_run_has_its_relation_from_its_records(state, tmp_path):
    _run(state, "run-aa-first", 0)
    _run(state, "run-mm-rev1", 20, revision_of="run-aa-first", revision=2)
    _run(state, "run-bb-rev2", 30, revision_of="run-mm-rev1", revision=3, status="paused_by_owner")
    _run(state, "run-cc-more", 40, resumed_from="run-bb-rev2")
    _run(state, "run-taken", 5, reattached=True)
    before = _files(tmp_path)
    names = _names(state)
    assert {r: n["relation"]["kind"] for r, n in names.items()} == {
        "run-aa-first": "first", "run-mm-rev1": "revision", "run-bb-rev2": "revision",
        "run-cc-more": "continued", "run-taken": "resumed"}
    assert names["run-mm-rev1"]["relation"] == {"kind": "revision", "revision": 1,
                                                "from_run_id": "run-aa-first"}
    assert names["run-bb-rev2"]["relation"]["revision"] == 2
    assert names["run-aa-first"]["revised_in_run_id"] == "run-mm-rev1"
    assert names["run-mm-rev1"]["revised_in_run_id"] == "run-bb-rev2"
    assert names["run-bb-rev2"]["continued_in_run_id"] == "run-cc-more"
    assert names["run-aa-first"]["continued_in_run_id"] == ""
    assert _files(tmp_path) == before, "naming changed a record"


# The run a later run continues is named as continued in it. A later run that refused to start
# continues nothing.
def test_the_origin_of_a_continuation_waits_for_nothing(state):
    _run(state, "run-paused", 0, status="paused_limit")
    _run(state, "run-kept", 1, status="paused_limit")
    _run(state, "run-goes-on", 10, resumed_from="run-paused")
    _run(state, "run-refused", 11, resumed_from="run-kept", refused=True)
    names = _names(state)
    assert names["run-paused"]["continued_in_run_id"] == "run-goes-on"
    assert not names["run-kept"].get("continued_in_run_id")
    assert names["run-refused"]["relation"] == {"kind": "continued", "revision": None,
                                                "from_run_id": "run-kept"}


# A run started from a terminal is named by its task (concise), and the list keeps it as its own
# entry; a revision of it is its own entry too.
def test_a_terminal_run_is_named_by_its_task(state):
    _run(state, "run-cli", 0, objective="Add `total_pages(items, per_page)` to src/paginate.py, "
                                         "counting a partial last page as a page.")
    _run(state, "run-cli-rev", 5, revision_of="run-cli")
    names = _names(state)
    assert names["run-cli"]["display_label"] == "Add total_pages(items, per_page) to src/paginate.py"
    assert names["run-cli-rev"]["relation"]["kind"] == "revision"
    rows, _ = _listing(state)
    assert rows["run-cli"]["kind"] == "run" and rows["run-cli"]["title"] == names["run-cli"]["display_label"]
    assert rows["run-cli-rev"]["kind"] == "run"


# The run page's naming: its own entry's title (a title the person gave is kept) and the project it
# is in; a run with no project has none.
def test_the_run_page_names_its_entry_and_project(state):
    _run(state, "run-one", 0, objective="Please add a word counter to the text tools. It counts words.")
    _run(state, "run-term", 1, objective="Fix the paginator.")
    pid = conv.create_project(state.tickets_root, "Text tools")["id"]
    conv.set_project(state.tickets_root, "run-one", pid, kind="run")
    got = run_naming.for_run(state, "run-one")
    assert (got["title"], got["project"]) == ("Add a word counter to the text tools",
                                              {"id": pid, "name": "Text tools"})
    conv.set_title(state.tickets_root, "run-one", "Word counter", kind="run")
    assert run_naming.for_run(state, "run-one")["title"] == "Word counter"
    term = run_naming.for_run(state, "run-term")
    assert (term["title"], term["project"]) == ("Fix the paginator", None)
    assert run_naming.for_run(state, "run-none") is None


# Automatic titles come from the request, made concise without a model: background such as "The
# repository is empty." is never the title, Markdown is left out, a title is cut at a word to about
# 48 characters without trailing punctuation, and a title the person gave is kept.
def test_titles_come_from_the_request(state):
    asks = {"run-a": "Count a partial last page, within a small API spending limit",
            "run-b": "Count a partial last page, on the ChatGPT plan",
            "run-c": "Count a partial last page; a helper adds the empty-list test",
            "run-d": "The repository is empty. Add a **snake game** with `pytest` tests.",
            "run-e": "Hi! Can you fix the [login](https://example.invalid/x) bug? It crashes."}
    for i, (rid, request) in enumerate(asks.items()):
        _run(state, rid, i, objective=request)
    _run(state, "run-mine", 9, objective="Count a partial last page")
    conv.set_title(state.tickets_root, "run-mine", "My own title", kind="run")
    rows, _ = _listing(state)
    titles = {rid: rows[rid]["title"] for rid in [*asks, "run-mine"]}
    assert titles == {"run-a": "Count a partial last page, within a small API spending limit",
                      "run-b": "Count a partial last page, on the ChatGPT plan",
                      "run-c": "Count a partial last page; a helper adds the empty-list test",
                      "run-d": "Add a snake game with pytest tests",
                      "run-e": "Fix the login bug",
                      "run-mine": "My own title"}
    assert all(len(t) <= conv.REQUEST_TITLE_MAX and t[-1].isalnum() for t in titles.values())
    assert conv.request_title("The repository is empty.") == ""


# A long request ends at a clause end late enough to say enough; with none, at a word with an
# ellipsis, and a bracket still open is closed after it (never left unbalanced).
def test_long_titles_end_at_a_clause_or_with_an_ellipsis():
    assert conv.request_title("Count a partial last page, on the Claude subscription, with the "
                              "plan's usage shown") == "Count a partial last page, on the Claude subscription"
    assert conv.request_title("Count a partial last page, when the ChatGPT plan reaches its limit "
                              "and the API backup takes over") == \
        "Count a partial last page, when the ChatGPT plan reaches its…"
    assert conv.request_title("Count a partial last page (a run from before agents were recorded "
                              "in the format of today)") == \
        "Count a partial last page (a run from before agents were…)"
    assert len(conv.request_title("word " * 40)) <= conv.REQUEST_TITLE_MAX
