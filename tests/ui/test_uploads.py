# tests/ui/test_uploads.py
# Purpose: Checks an upload whose name or bytes are already in the Library (harness.ui.uploads,
#   POST /api/attachments): the same bytes are the same file (no copy; the one not sent yet is
#   used as it is); another file of that name is asked about and nothing is kept until it is
#   answered; Keep both saves "name (1).ext"; Replace gives the new file the name and takes the
#   old entry out of the Library while a conversation that used the old file keeps its copy (an
#   old upload never sent is deleted instead); with the question turned off, the next free number
#   is used and the answer says so for the corner notification (renamed.auto); tar archives are
#   accepted and the refusal sentence names them.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.documents import attachments
from harness.record import library, same_name
from harness.ui import uploads


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    limits = attachments.Limits()
    return SimpleNamespace(tickets_root=tmp_path / "tickets", roots=[("live", tmp_path / "runs")],
                           config=SimpleNamespace(attachments=SimpleNamespace(
                               limits=lambda: limits)))


def _up(state, name: str, data: bytes, duplicate: str = "") -> tuple[int, dict]:
    body = json.dumps({"name": name, "data": base64.b64encode(data).decode(),
                       **({"duplicate": duplicate} if duplicate else {})}).encode()
    return uploads.answer(state, len(body), io.BytesIO(body))


def _names(state) -> list[str]:
    return sorted(r["name"] for r in library.index([state.roots[0][1]], state.tickets_root))


def test_the_same_bytes_are_the_same_file_and_nothing_is_copied(state):
    code, rec = _up(state, "notes.md", b"# Notes\n")
    assert code == 202
    code, again = _up(state, "copy of notes.md", b"# Notes\n")
    assert code == 200 and again["same"] and again["message"] == "That file is already in your Library."
    assert again["attachment"]["id"] == rec["id"] and again["item"]["name"] == "notes.md"
    assert len(list(attachments.root_of(state.tickets_root).iterdir())) == 1


def test_a_same_named_file_is_asked_about_then_kept_both_or_replaced(state):
    _up(state, "budget.md", b"v1")
    code, asked = _up(state, "Budget.md", b"v2")
    assert code == 409 and asked["duplicate"] and asked["message"] == "“Budget.md” is already in your Library."
    assert asked["keep_both_name"] == "Budget (1).md"
    assert len(list(attachments.root_of(state.tickets_root).iterdir())) == 1      # nothing kept
    code, kept = _up(state, "Budget.md", b"v2", "keep_both")
    assert code == 202 and kept["name"] == "Budget (1).md"
    assert kept["renamed"] == {"from": "Budget.md", "to": "Budget (1).md", "auto": False}
    code, third = _up(state, "budget.md", b"v3", "keep_both")
    assert third["name"] == "budget (2).md"
    assert _names(state) == ["Budget (1).md", "budget (2).md", "budget.md"]


def test_replace_keeps_what_history_used_and_deletes_an_upload_never_sent(state):
    _code, old = _up(state, "report.md", b"old")
    # Sent with a message: part of that conversation's record.
    attachments.bind(state.tickets_root, [old], "conv-1", "t1")
    code, new = _up(state, "report.md", b"new", "replace")
    assert code == 202 and new["replaced"] == ["report.md"]
    # The Library lists the new one under the name; the old record and its file stay.
    rows = library.index([state.roots[0][1]], state.tickets_root)
    assert [(r["name"], r["sha256"]) for r in rows] == [("report.md", new["sha256"])]
    kept = attachments.load(state.tickets_root, old["id"])
    assert kept["session_id"] == "conv-1"
    assert (attachments.root_of(state.tickets_root) / old["id"] / "original").read_bytes() == b"old"
    # An upload never sent is simply deleted when replaced.
    _code, draft = _up(state, "draft.md", b"d1")
    _up(state, "draft.md", b"d2", "replace")
    with pytest.raises(attachments.AttachmentError):
        attachments.load(state.tickets_root, draft["id"])
    # The old bytes uploaded again bring the replaced entry back.
    code, back = _up(state, "report-old.md", b"old")
    assert code == 202 and back["sha256"] == old["sha256"]
    assert old["sha256"] in {r["sha256"] for r in library.index([state.roots[0][1]],
                                                                state.tickets_root)}


def test_with_asking_off_the_next_number_is_used_and_said_for_the_corner(state):
    same_name.set_ask_on_upload(False)
    _up(state, "data.tar.gz", _tgz({"a.txt": b"1"}))
    code, rec = _up(state, "data.tar.gz", _tgz({"b.txt": b"2"}))
    assert code == 202 and rec["name"] == "data (1).tar.gz"
    assert rec["renamed"] == {"from": "data.tar.gz", "to": "data (1).tar.gz", "auto": True}
    code, taken = uploads.same_names(state, {"names": ["DATA.tar.gz", "other.zip"]})
    assert taken == {"taken": ["DATA.tar.gz"], "ask": False}


def _tgz(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_tar_archives_are_accepted_and_the_refusal_names_them(state):
    assert attachments.kind_of("x.tar.gz", _tgz({"a": b"1"})) == "archive"
    assert attachments.kind_of("x.tgz", _tgz({"a": b"1"})) == "archive"
    import bz2
    import lzma

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as t:
        info = tarfile.TarInfo("a")
        info.size = 1
        t.addfile(info, io.BytesIO(b"1"))
    assert attachments.kind_of("x.tar", raw.getvalue()) == "archive"
    assert attachments.kind_of("x.tar.xz", lzma.compress(raw.getvalue())) == "archive"
    assert attachments.kind_of("x.tbz2", bz2.compress(raw.getvalue())) == "archive"
    with pytest.raises(attachments.AttachmentError, match=r"\.tar\.gz, \.tar\.xz, \.tar\.bz2"):
        attachments.kind_of("x.gz", b"\x1f\x8b plain gzip")
    kinds = attachments.kinds_view(attachments.Limits())
    assert {".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2"} <= set(kinds["accept"])
    assert attachments.archive_words("a.tar.xz") == "tar archive"
    assert Path(state.tickets_root).name == "tickets"
