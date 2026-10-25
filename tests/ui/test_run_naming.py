# tests/ui/test_run_naming.py
# Purpose: Checks how runs and conversations are named (harness.ui.run_naming): a run's conversation,
#   its number there in the order runs started, its relation (first, new attempt, Revision n with the
#   stored number less one, continued from, resumed in place), the origin of a continuation that
#   waits for nothing, a run refused at its start checks attributed to its conversation, a run from a
#   terminal named by its task, the run page's breadcrumb, and concise automatic conversation titles.
# Used by: pytest (scripts/run_tests.py collects it).
# Every conversation and run is a synthetic record in the test's own folders: sessions saved with
# harness.decide.spec_session, runs as audit records written by the real writers
# (tests/support/audit_fixture.py). No model is asked anything and no record is changed by naming.

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import conversations as conv
from harness.decide import spec_session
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


# Saves a conversation sid opened with request (and, with ticket, a ready task whose headline it is).
# Returns: sid.
def _session(state, sid: str, request: str, ticket: str = "") -> str:
    s = spec_session.Session(session_id=sid, objective=request)
    spec_session.append(s, "human", request or "go")
    spec_session.append(s, "spec", "Which file?")
    if ticket:
        t = Path(state.tickets_root) / f"{sid}-T-1.md"
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(f"# T-1: {ticket}\n\n<!-- haskap-ticket v2 -->\n")
        s.ticket_path, s.status = str(t), "ready"
    spec_session.save(s, state.tickets_root)
    return sid


# Writes run run_id's audit log as a run of this build writes it: its start `minutes` after T0 (with
#   ticket and resumed_from), then its working copy and conversation link (unless refused at its start
#   checks, which end before them), a revision's revision_started (stored number `revision`), a
#   takeover by another window, and its ending.
# Returns: run_id.
def _run(state, run_id: str, minutes: int, *, session: str = "", objective: str = "o",
         ticket: str = "", resumed_from: str = "", revision_of: str = "", revision: int = 2,
         reattached: bool = False, refused: bool = False, status: str = "ready_for_pr") -> str:
    at = T0 + timedelta(minutes=minutes)
    rows: list = [af.run_start(ts=at, objective=objective, ticket_path=ticket,
                               resumed_from=resumed_from or revision_of)]
    if revision_of:
        rows.append(events.RevisionStarted(ts=at, parent_run_id=revision_of, revision=revision,
                                           request_id="rc-1", feedback="more tests", baseline={}))
    if refused:
        rows.append(events.RunFailed(ts=at, stage=None, outcome="refused",
                                     detail="could not prepare a working copy"))
    else:
        rows.append(events.WorkingCopy(ts=at, path="", origin="", base_sha="", reused=False))
        if session:
            rows.append(events.SpecSessionLinked(ts=at, ticket_path=ticket, session_id=session,
                                                 file="spec_session.jsonl"))
        if reattached:
            rows.append(events.ControlReattached(ts=at, pid=4242))
        rows.append(af.outcome(status))
    rows.append(af.run_end())
    af.write(Path(state.runs_root) / run_id, *rows)
    return run_id


# Returns: Every run's naming, as GET /api/runs and the run page read it.
def _names(state) -> dict:
    return run_naming.name_runs(run_naming.facts_of(state),
                                conversation_list.session_heads(state.tickets_root))


# Returns: The sha256 of every file under folder, by path.
def _files(folder: Path) -> dict:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(folder).rglob("*")) if p.is_file()}


# One conversation's runs are numbered in the order they started (not by their ids), each with its
# relation from its records: the first run, a new attempt from scratch, Revision 1 and Revision 2
# (stored 2 and 3; a revision run with no link of its own goes with the run it revises) and a run
# that continues a revision; the revision continued is "continued in" that run. Another
# conversation's run that another window took over in place keeps its number and has no relation
# words (it is the same run, not a later one).
# Naming reads and changes no record.
def test_runs_are_numbered_per_conversation_with_their_relations(state, tmp_path):
    sid = _session(state, "spec-pages", "Count a partial last page")
    other = _session(state, "spec-other", "Add a word counter")
    _run(state, "run-zz-first", 0, session=sid)
    _run(state, "run-aa-again", 10, session=sid)
    _run(state, "run-mm-rev1", 20, revision_of="run-aa-again", revision=2)
    _run(state, "run-bb-rev2", 30, session=sid, revision_of="run-mm-rev1", revision=3,
         status="paused_by_owner")
    _run(state, "run-cc-more", 40, session=sid, resumed_from="run-bb-rev2")
    _run(state, "run-taken", 5, session=other, reattached=True)
    before = _files(tmp_path)
    names = _names(state)
    assert {r: (n["conversation_id"], n["display_label"]) for r, n in names.items()} == {
        "run-zz-first": (sid, "Run 1"),
        "run-aa-again": (sid, "Run 2 · New attempt"),
        "run-mm-rev1": (sid, "Run 3 · Revision 1"),
        "run-bb-rev2": (sid, "Run 4 · Revision 2"),
        "run-cc-more": (sid, "Run 5 · Continued from Run 4"),
        "run-taken": (other, "Run 1"),
    }
    assert names["run-mm-rev1"]["relation"] == {"kind": "revision", "revision": 1,
                                                "from_run_number": 2, "from_run_id": "run-aa-again"}
    assert names["run-bb-rev2"]["relation"]["revision"] == 2
    # The run a revision revises is "revised in" its newest revision run.
    assert (names["run-aa-again"]["revised_in_run_id"],
            names["run-aa-again"]["revised_in_run_number"]) == ("run-mm-rev1", 3)
    assert names["run-mm-rev1"]["revised_in_run_number"] == 4
    assert (names["run-bb-rev2"]["continued_in_run_id"],
            names["run-bb-rev2"]["continued_in_run_number"]) == ("run-cc-more", 5)
    # A revision does not make the run it revises "continued in" it.
    assert names["run-aa-again"]["continued_in_run_id"] == ""
    assert _files(tmp_path) == before, "naming changed a record"


# The run a later run continues waits for nothing: its row's resume action is dropped and the later
# run named (as GET /api/runs gives it), and it says "continued in" by number. A later run that
# refused to start continues nothing: the paused run keeps its action.
def test_the_origin_of_a_continuation_waits_for_nothing(state):
    sid = _session(state, "spec-limit", "Count a partial last page on the plan")
    _run(state, "run-paused", 0, session=sid, status="paused_limit")
    _run(state, "run-kept", 1, session=sid, status="paused_limit")
    _run(state, "run-goes-on", 10, session=sid, resumed_from="run-paused")
    _run(state, "run-refused", 11, session=sid, resumed_from="run-kept", refused=True)
    rows = [{"run_id": r, "live": False, "phase": {"phase": "awaiting", "paused": True,
                                                    "action": "continue_limit"}}
            for r in ("run-paused", "run-kept")]
    run_naming.name_rows(state, rows)
    paused, kept = rows
    assert (paused["continued_in_run_id"], paused["continued_in_run_number"]) == ("run-goes-on", 3)
    assert paused["phase"]["action"] == "" and paused["phase"]["resumed_as"] == "run-goes-on"
    assert kept["continued_in_run_id"] == "" and kept["phase"]["action"] == "continue_limit"
    # The refused run is still listed under its conversation, numbered, continuing nothing.
    names = _names(state)
    assert names["run-refused"]["display_label"] == "Run 4 · Continued from Run 2"


# A run refused at its start checks wrote no conversation link (the link follows the working copy):
# it belongs to the conversation whose ticket its run_start names, and is numbered there. A run that
# reached its working copy without a link is not attributed by its ticket.
def test_a_run_refused_at_its_start_belongs_to_its_conversation(state):
    sid = _session(state, "spec-snake", "Add a snake game to this repository", ticket="Snake")
    ticket = spec_session.header(state.tickets_root, sid)["ticket_path"]
    _run(state, "run-ok", 0, session=sid, ticket=ticket)
    _run(state, "run-refused", 5, ticket=ticket, refused=True, status="run_failed")
    _run(state, "run-unlinked", 6, ticket=ticket)
    names = _names(state)
    assert (names["run-refused"]["conversation_id"], names["run-refused"]["display_label"]) == (
        sid, "Run 2 · New attempt")
    assert names["run-unlinked"]["conversation_id"] == ""
    rows, _ = _listing(state)
    assert "run-refused" not in rows and sid in rows


# Returns: The light conversation list by id, and its projects by id.
def _listing(state) -> tuple[dict, dict]:
    out = conversation_list.listing(state)
    return {c["id"]: c for c in out["conversations"]}, {p["id"]: p for p in out["projects"]}


# A run started from a terminal has no conversation: it is named by its task (concise), has no
# number, and the list keeps it as its own entry; a revision of it does not join a made-up
# conversation either.
def test_a_terminal_run_is_named_by_its_task(state):
    _run(state, "run-cli", 0, objective="Add `total_pages(items, per_page)` to src/paginate.py, "
                                         "counting a partial last page as a page.")
    _run(state, "run-cli-rev", 5, revision_of="run-cli")
    names = _names(state)
    assert names["run-cli"]["conversation_id"] == "" and names["run-cli"]["run_number"] is None
    assert names["run-cli"]["display_label"] == "Add total_pages(items, per_page) to src/paginate.py"
    assert names["run-cli-rev"]["conversation_id"] == ""
    assert names["run-cli-rev"]["relation"]["kind"] == "revision"
    rows, _ = _listing(state)
    assert rows["run-cli"]["kind"] == "run" and rows["run-cli"]["title"] == names["run-cli"]["display_label"]


# The run page's naming: its conversation's title (a title the person gave is kept), the project it
# is in, and "Run 2 · Revision 1" from the server, whatever the page has read; a terminal run's title
# is its task.
def test_the_run_page_names_its_conversation_and_project(state):
    sid = _session(state, "spec-crumb", "Please add a word counter to the text tools. It counts words.")
    _run(state, "run-one", 0, session=sid)
    _run(state, "run-two", 5, revision_of="run-one")
    _run(state, "run-term", 1, objective="Fix the paginator.")
    pid = conv.create_project(state.tickets_root, "Text tools")["id"]
    conv.set_project(state.tickets_root, sid, pid)
    got = run_naming.for_run(state, "run-two")
    assert (got["title"], got["conversation_id"], got["display_label"], got["project"]) == (
        "Add a word counter to the text tools", sid, "Run 2 · Revision 1",
        {"id": pid, "name": "Text tools"})
    conv.set_title(state.tickets_root, sid, "Word counter")
    assert run_naming.for_run(state, "run-two")["title"] == "Word counter"
    term = run_naming.for_run(state, "run-term")
    assert (term["conversation_id"], term["title"], term["project"]) == ("", "Fix the paginator", None)


# Automatic titles come from the person's own request, made concise without a model: distinct
# requests give distinct titles (also when their tickets share one headline), background such as
# "The repository is empty." is never the title, Markdown is left out, a title is cut at a word to
# about 48 characters without trailing punctuation, the ticket's headline is used only when there is
# no request, and a title the person gave is kept.
def test_titles_come_from_the_persons_request(state):
    shared = "`total_pages(items, per_page)` in `src/paginate.py` counts pages"
    asks = {"spec-a": "Count a partial last page, within a small API spending limit",
            "spec-b": "Count a partial last page, on the ChatGPT plan",
            "spec-c": "Count a partial last page; a helper adds the empty-list test",
            "spec-d": "The repository is empty. Add a **snake game** with `pytest` tests.",
            "spec-e": "Hi! Can you fix the [login](https://example.invalid/x) bug? It crashes."}
    for sid, request in asks.items():
        _session(state, sid, request, ticket=shared)
    _session(state, "spec-none", "", ticket="Add a snake game as a new component: `SnakeGame` "
                                            "holds the rules")
    _session(state, "spec-mine", "Count a partial last page", ticket=shared)
    conv.set_title(state.tickets_root, "spec-mine", "My own title")
    rows, _ = _listing(state)
    titles = {sid: rows[sid]["title"] for sid in [*asks, "spec-none", "spec-mine"]}
    assert titles == {"spec-a": "Count a partial last page, within a small API spending limit",
                      "spec-b": "Count a partial last page, on the ChatGPT plan",
                      "spec-c": "Count a partial last page; a helper adds the empty-list test",
                      "spec-d": "Add a snake game with pytest tests",
                      "spec-e": "Fix the login bug",
                      "spec-none": "Add a snake game as a new component: SnakeGame holds the rules",
                      "spec-mine": "My own title"}
    assert len(set(titles.values())) == len(titles)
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


# A clarification is placed under the conversation it is about (nested_in); a record an
# unsupported development version made belongs to no conversation and takes no number, while a
# damaged record keeps its conversation and number (no gap); a reason
# that names another run by its id names it as the sidebar does; a conversation turn's record has
# its conversation's breadcrumb.
def test_clarifications_unsupported_records_reasons_and_turn_records(state):
    sid = _session(state, "spec-orig", "Small fix: count a partial last page")
    _run(state, "run-one", 0, session=sid)
    old = Path(state.runs_root) / "run-old"
    af.write(old, af.run_start(ts=T0 + timedelta(minutes=1), schema_version=6),
             events.SpecSessionLinked(ticket_path="", session_id=sid, file=""), af.run_end())
    _run(state, "run-two", 2, session=sid)
    # A damaged record (a line that is not JSON) keeps its conversation and its number.
    broken = Path(state.runs_root) / _run(state, "run-broken", 3, session=sid)
    with open(broken / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write("{not json\n")
    _run(state, "run-three", 4, session=sid)
    clar = _session(state, "spec-clar", "Changes to the reviewed candidate")
    conv.relate(state.tickets_root, clar, relation="clarification", of_kind="run", of_id="run-one",
                origin=sid)
    turn = Path(state.runs_root) / "run-turn"
    af.write(turn, events.SpecStart(objective="o", config="c", session_id=sid), af.run_end())
    names = _names(state)
    assert names["run-old"]["conversation_id"] == "" and names["run-old"]["run_number"] is None
    assert names["run-two"]["display_label"] == "Run 2 · New attempt"
    assert (names["run-broken"]["conversation_id"], names["run-broken"]["run_number"]) == (sid, 3)
    assert names["run-three"]["run_number"] == 4
    rows, _ = _listing(state)
    assert rows[clar]["nested_in"] == sid and rows[sid]["nested_in"] == ""
    assert rows[clar]["title"] == 'Changes to "Small fix: count a partial last page"'
    said = run_naming.named_text(state, "a working copy is held by run run-two (pid 2)")
    assert said == 'a working copy is held by Run 2 of "Small fix: count a partial last page" (pid 2)'
    got = run_naming.for_run(state, "run-turn")
    assert (got["conversation_id"], got["display_label"]) == (sid, run_naming.TURN_LABEL)
