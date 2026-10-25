# tests/planning/test_ticket_doc.py
# Purpose: Checks the on-disk ticket format of harness.decide.ticket_doc: it round-trips, is
#   versioned, never overwrites an existing ticket, and titles a ticket with its first sentence.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.decide import ticket_doc
from harness.decide.ticket_doc import FORMAT_VERSION, TicketDocError, _headline
from harness.models import Ticket


# Builds a Ticket for T-1 (a median() bug) with the given fields overridden.
def _t(**kw):
    base = {
        "id": "T-1",
        "problem": "median() is wrong for even-length lists.",
        "expected_files": ("src/stats.py", "tests/test_stats.py"),
        "definition_of_done": "median([1,2,3,4]) == 2.5, with a regression test.",
    }
    base.update(kw)
    return Ticket(**base)


# Rendering and parsing back keeps the id, problem, expected files, definition of done and notes.
def test_round_trip_preserves_every_field():
    t = _t(notes="the fix is in the index, not the sort")
    back, notes = ticket_doc.parse(ticket_doc.render(t, notes=t.notes))
    assert back.id == t.id
    assert back.problem == t.problem
    assert back.expected_files == t.expected_files
    assert back.definition_of_done == t.definition_of_done
    assert notes == t.notes


# A problem with several paragraphs and a dash list parses back unchanged.
def test_multi_paragraph_bodies_survive():
    t = _t(problem="First paragraph.\n\nSecond paragraph, with a - dash list:\n- one\n- two")
    back, _ = ticket_doc.parse(ticket_doc.render(t))
    assert back.problem == t.problem


# A ticket with no expected files (rendered as "- (none)") parses back with an empty tuple.
def test_a_ticket_with_no_files_round_trips():
    back, _ = ticket_doc.parse(ticket_doc.render(_t(expected_files=())))
    assert back.expected_files == ()


# The rendered file carries the `haskap-ticket v<FORMAT_VERSION>` marker.
def test_the_format_version_is_recorded():
    assert f"haskap-ticket v{FORMAT_VERSION}" in ticket_doc.render(_t())


# A marker one version newer than FORMAT_VERSION makes `parse` raise TicketDocError.
def test_a_file_from_a_future_version_is_refused():
    doc = ticket_doc.render(_t()).replace(
        f"haskap-ticket v{FORMAT_VERSION}", f"haskap-ticket v{FORMAT_VERSION + 1}")
    with pytest.raises(TicketDocError):
        ticket_doc.parse(doc)


# A Markdown file without the ticket marker and sections makes `parse` raise TicketDocError.
def test_something_that_is_not_a_ticket_is_refused():
    with pytest.raises(TicketDocError):
        ticket_doc.parse("# Just a heading\n\nsome notes\n")


# Two tickets with the same id get two serial-numbered files (0001-T-1.md, 0002-T-1.md); the first
# is not overwritten.
def test_write_never_overwrites(tmp_path):
    a = ticket_doc.write(_t(), tmp_path)
    b = ticket_doc.write(_t(problem="a different problem entirely."), tmp_path)
    assert a != b
    assert a.exists() and b.exists()
    assert "different problem" not in a.read_text()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["0001-T-1.md", "0002-T-1.md"]


# When another writer creates the chosen file between `next_path` and the create, `write` keeps
# that file and takes the next serial: two conversations finishing together both keep their tickets.
def test_tickets_written_at_the_same_moment_are_all_kept(tmp_path, monkeypatch):
    real, looks = ticket_doc.next_path, []

    # Wraps the real `next_path`: on the first call, writes a file at the returned path to simulate
    # the other conversation; records every path it returned.
    def raced(root, ticket_id):
        path = real(root, ticket_id)
        if not looks:
            path.write_text("the other conversation's ticket\n")   # written in between
        looks.append(path)
        return path

    monkeypatch.setattr(ticket_doc, "next_path", raced)
    mine = ticket_doc.write(_t(), tmp_path)
    assert (tmp_path / "0001-T-1.md").read_text() == "the other conversation's ticket\n"
    assert mine == tmp_path / "0002-T-1.md"
    assert ticket_doc.parse(mine.read_text())[0].problem == _t().problem


# `write` creates a missing root directory (several levels deep).
def test_write_creates_the_root(tmp_path):
    path = ticket_doc.write(_t(), tmp_path / "does" / "not" / "exist")
    assert path.exists()


# `_headline` takes the first sentence, joining a sentence wrapped over lines, and keeps a
# problem without terminal punctuation whole.
@pytest.mark.parametrize("problem,expected", [
    ("median() is wrong for even-length lists.",
     "median() is wrong for even-length lists."),
    # A wrapped first sentence must not be cut at the author's line break.
    ("The exporter drops the final column\nwhen the header is longer. Second sentence.",
     "The exporter drops the final column when the header is longer."),
    ("no terminal punctuation here", "no terminal punctuation here"),
])
def test_the_headline_is_a_sentence_not_a_slice(problem, expected):
    assert _headline(problem) == expected


# A first sentence over 100 characters is cut at a word boundary and ends with "...".
def test_a_very_long_sentence_is_cut_at_a_word_boundary():
    long = "The exporter drops the final column " * 10
    out = _headline(long)
    assert out.endswith("...")
    assert not out.removesuffix("...").endswith(" ")
    assert len(out) <= 104


# The rendered H1 is "# <id>: <_headline(problem)>", so the `_headline` tests above cover the title
# render writes.
def test_render_uses_the_headline_not_a_raw_slice():
    t = _t(problem="The exporter drops the final column\nwhen the header is longer. "
                   "And a second sentence that must not appear in the title.")
    first_line = ticket_doc.render(t).splitlines()[0]
    assert first_line == f"# T-1: {_headline(t.problem)}"
    assert "second sentence" not in first_line
    assert not first_line.endswith("column"), "title was cut at the author's line break"
