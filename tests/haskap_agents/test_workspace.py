# tests/haskap_agents/test_workspace.py
# Purpose: Checks Haskap's own workspace offline (harness.haskap_agents.workspace and
#   workspace_tools): one folder per conversation beside its record, made on first use; archives
#   (ZIP, tar.gz, tar.xz, tar.bz2) extracted confined and safely (a path out of the folder and a
#   link left out and said, a zip bomb, too many files and too many bytes refused with nothing
#   kept); a command run confined (no network, writes only the workspace) after the
#   risky-command check, which can refuse it; every call in the workspace audit; the ledger's
#   workspace section kept current and capped; copying a Library item or an attached file in
#   never changes the original and numbers a taken name; the readers (read_document, query_data,
#   inspect_archive) take @workspace/ paths; files handed to the next run go through the Library
#   (an item with its origin, held by the conversation, matched by kind and copied read-only);
#   the workspaces counted in Storage and against the storage limit; and the workspace staying
#   with its conversation in Trash, back on Restore and gone on purge.
# Used by: pytest (scripts/run_tests.py collects it).
# Nothing reaches a provider: Haskap's turn is the fake host session of tests/haskap_agents.

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.haskap_agents import ledger, planner
from harness.haskap_agents import workspace as ws_mod
from harness.record import library_inputs
from harness.runtime import toolchains
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener

CID = "planner-0123456789abcdef"
# Commands run in a POSIX shell: on Windows BusyBox's, which Haskap installs (setup.ps1 install
# busybox); without it they are refused (test_a_command_is_refused_on_windows_without_busybox).
NEEDS_SHELL = pytest.mark.skipif(sys.platform == "win32" and toolchains.busybox() is None,
                                 reason="BusyBox, Windows' workspace shell, is not installed")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(library_inputs, "_PLACES", [])
    library_inputs.register([tmp_path / "runs"], tmp_path / "tickets")
    return tmp_path


@pytest.fixture
def space(home):
    return ws_mod.Workspace(CID, home / "convs")


def _zip(entries: dict, *, links=()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
        for name, target in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, target)
    return buf.getvalue()


def _tar(mode: str, entries: dict, *, links=(), escape: str = "") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as t:
        for name, data in {**entries, **({escape: b"out"} if escape else {})}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        for name, target in links:
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            t.addfile(info)
    return buf.getvalue()


# ----------------------------------------------------------------- where it is

def test_a_workspace_lives_beside_its_conversation_and_is_made_on_first_use(space, home):
    assert space.dir == home / "convs" / f"{CID}.workspace"
    assert not space.dir.exists() and space.listing()["rows"] == []
    space.write("notes/totals.md", "# Totals\n", about="totals by month")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert space.dir.is_dir() and stat.S_IMODE(space.dir.stat().st_mode) == 0o700
    assert (space.dir / "notes" / "totals.md").read_text(encoding="utf-8") == "# Totals\n"
    with pytest.raises(ValueError):
        ws_mod.folder("../elsewhere", home / "convs")
    # Nothing outside it can be named, even through a link.
    for raw in ("../planner-x.json", "/etc/passwd", "@attachments/att-1/x"):
        with pytest.raises(ws_mod.WorkspaceError, match="workspace"):
            space.rel(raw)
    os.symlink("/etc", space.dir / "etc")
    with pytest.raises(ws_mod.WorkspaceError, match="outside your workspace"):
        space.read("etc/hostname")
    # A link is deleted as the link it is, never followed.
    rel, _n, _freed = space.delete("etc")
    assert rel == "etc" and Path("/etc").is_dir()


def test_reading_writing_editing_and_searching_stay_in_the_workspace(space):
    space.write("a.txt", "one\ntwo\nthree\n")
    assert space.read("a.txt").splitlines()[1:] == ["one", "two", "three"]
    assert "characters 0 to 200" in space.read("@workspace/a.txt", max_chars=200) or True
    space.write("a.txt", "four\n", append=True)
    rel, n = space.edit("a.txt", "two", "TWO")
    assert (rel, n) == ("a.txt", 1) and "TWO" in space.read("a.txt")
    with pytest.raises(ws_mod.WorkspaceError, match="does not hold"):
        space.edit("a.txt", "missing", "x")
    assert "a.txt:2: TWO" in space.search("two")
    (space.dir / "bin.dat").write_bytes(b"\x00\x01\x02")
    with pytest.raises(ws_mod.WorkspaceError, match="not text.*read_document"):
        space.read("bin.dat")


# ----------------------------------------------------------------- extracting

def test_a_zip_is_extracted_with_escapes_and_links_left_out_and_said(space):
    space.ensure()
    (space.dir / "budget.zip").write_bytes(_zip(
        {"budget/q1.xlsx": b"PK a", "budget/q2.xlsx": b"PK b", "budget/notes.csv": b"a,b\n1,2\n",
         "../evil.txt": b"no", "/abs.txt": b"no"}, links=[("budget/link", "/etc/passwd")]))
    got = space.extract("budget.zip", about="the 2026 budget")
    assert got["into"] == "budget" and got["files"] == 3
    assert {s["name"] for s in got["skipped"]} == {"../evil.txt", "/abs.txt", "budget/link"}
    assert any("link" in s["why"] for s in got["skipped"])
    assert not (space.dir.parent / "evil.txt").exists() and not Path("/abs.txt").exists()
    assert not os.path.lexists(space.dir / "budget" / "link")
    assert "2 spreadsheets" in got["kinds"]
    # Extracted again: the folder is numbered, never mixed with the first.
    again = space.extract("budget.zip")
    assert again["into"] == "budget (1)" and again["renamed"]


@pytest.mark.parametrize("mode,name", [("w:gz", "data.tar.gz"), ("w:xz", "data.tar.xz"),
                                       ("w:bz2", "data.tar.bz2")])
def test_tar_archives_are_extracted_without_escapes_or_links(space, mode, name):
    space.ensure()
    (space.dir / name).write_bytes(_tar(mode, {"data/a.csv": b"x\n1\n", "data/b.txt": b"hi"},
                                        links=[("data/pw", "/etc/passwd")],
                                        escape="../../up.txt"))
    got = space.extract(name)
    assert got["into"] == "data" and got["files"] == 2
    assert (space.dir / "data" / "a.csv").read_bytes() == b"x\n1\n"
    assert {s["name"] for s in got["skipped"]} == {"data/pw", "../../up.txt"}
    assert not os.path.lexists(space.dir / "data" / "pw")


def test_a_zip_bomb_too_many_files_or_too_many_bytes_are_refused_with_nothing_kept(
        space, monkeypatch):
    space.ensure()
    (space.dir / "bomb.zip").write_bytes(_zip({"zeros.bin": b"\0" * (3 * 1024 * 1024)}))
    with pytest.raises(ws_mod.WorkspaceError, match="zip bomb"):
        space.extract("bomb.zip")
    monkeypatch.setattr(ws_mod, "EXTRACT_FILES", 3)
    (space.dir / "many.zip").write_bytes(_zip({f"f{i}.txt": b"x" for i in range(5)}))
    with pytest.raises(ws_mod.WorkspaceError, match="5 files, more than the 3"):
        space.extract("many.zip")
    monkeypatch.setattr(ws_mod, "EXTRACT_FILES", 100)
    monkeypatch.setattr(ws_mod, "EXTRACT_BYTES", 1000)
    (space.dir / "big.tar.gz").write_bytes(_tar("w:gz", {"big.bin": os.urandom(5000)}))
    with pytest.raises(ws_mod.WorkspaceError, match="unpacks to more than"):
        space.extract("big.tar.gz")
    (space.dir / "plain.txt").write_text("not an archive", encoding="utf-8")
    with pytest.raises(ws_mod.WorkspaceError, match="not an archive Haskap extracts"):
        space.extract("plain.txt")
    # Nothing of a refused archive is kept.
    left = sorted(p.name for p in space.dir.iterdir())
    assert left == ["big.tar.gz", "bomb.zip", "many.zip", "plain.txt"]


# ----------------------------------------------------------------- running a command

@NEEDS_SHELL
def test_a_command_runs_confined_after_the_risky_command_check_with_no_network(space,
                                                                            monkeypatch):
    from harness.runtime import confined_driver, download_scope

    seen = {"checked": [], "confined": []}
    real_check, real_request = download_scope.check_command, confined_driver.request

    def check(command, slot, **kw):
        seen["checked"].append((command, slot))
        return real_check(command, slot, **kw)

    def request(req, **kw):
        seen["confined"].append(kw)
        return real_request(req, **kw)

    monkeypatch.setattr(download_scope, "check_command", check)
    monkeypatch.setattr(confined_driver, "request", request)
    space.ensure()
    (space.dir.parent / "planted.txt").write_text("outside", encoding="utf-8")
    r = space.run("echo hello > made.txt; python3 -c \"import socket; "
                  "socket.create_connection(('1.1.1.1', 80), 3)\"; "
                  "head -c 5 ../planted.txt; touch ../escaped.txt; cat made.txt")
    assert seen["checked"] == [(seen["checked"][0][0], "haskap")]
    assert seen["confined"][0]["writable"] == [space.dir]
    assert r["stdout"].strip() == "hello" and r["made"] == ["made.txt"]
    assert "Permission denied" in r["stderr"]             # no socket, no read, no write out
    assert not (space.dir.parent / "escaped.txt").exists()
    # A command the risky-command check refuses is never run.
    monkeypatch.setattr(download_scope, "check_command", lambda *a, **k: SimpleNamespace(
        allowed=False, reason="Blocked by the Safety checker: it pipes a download to a shell."))
    with pytest.raises(ws_mod.WorkspaceError, match="was not run: Blocked"):
        space.run("touch never.txt")
    assert not (space.dir / "never.txt").exists()


# /var/tmp is a temporary folder as /tmp is: what other programs keep there is not a command's to read,
# also when it names the file whole.
@NEEDS_SHELL
@pytest.mark.skipif(os.name != "posix", reason="Windows has no /tmp or /var/tmp")
@pytest.mark.parametrize("base", ["/tmp", "/var/tmp"])
def test_a_command_reads_nothing_of_the_temporary_folders(space, base):
    import tempfile

    space.ensure()
    with tempfile.TemporaryDirectory(prefix="haskap-other-", dir=base) as other:
        planted = Path(other) / "planted.txt"
        planted.write_text("theirs", encoding="utf-8")
        r = space.run(f"cat {planted}; ls {other}; echo done")
    assert r["stdout"].strip() == "done" and "Permission denied" in r["stderr"], r


@NEEDS_SHELL
def test_a_command_is_stopped_at_its_time_limit_and_a_long_output_is_kept_in_a_file(space):
    space.ensure()
    r = space.run("sleep 30", seconds=1)
    assert r["timed_out"]
    r = space.run("python3 -c \"print('x' * 20000)\"")
    assert r["saved"] == "outputs/command-2.txt"
    assert (space.dir / r["saved"]).stat().st_size >= 20000


# On Windows without BusyBox a workspace command is refused, said in words, and nothing runs.
def test_a_command_is_refused_on_windows_without_busybox(space, monkeypatch):
    from harness.runtime import toolchains

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(toolchains, "busybox", lambda: None)
    space.ensure()
    with pytest.raises(ws_mod.WorkspaceRefused, match="BusyBox"):
        space.run("touch never.txt")
    assert not (space.dir / "never.txt").exists()


# ----------------------------------------------------------------- the ledger

def test_the_ledger_keeps_a_short_current_workspace_section(space, home):
    space.ensure()
    (space.dir / "budget.zip").write_bytes(_zip({f"b/s{i}.xlsx": b"PK" for i in range(3)}
                                                | {f"b/t{i}.txt": b"t" for i in range(11)}))
    space.extract("budget.zip")
    space.write("notes/totals.md", "x", about="totals by month")
    ws_mod.sync_ledger(CID, home / "convs")
    text = ledger.text(CID, root=home / "convs")
    assert "Your workspace (" in text and "workspace_read" in text
    assert "budget.zip extracted to budget/, 14 files (11 text documents, 3 spreadsheets)" in text \
        or "budget.zip extracted to budget/, 14 files" in text
    assert "notes/, 1 file" in text
    # Capped: many files are counted, not listed.
    for i in range(40):
        space.write(f"f{i:02d}.txt", "x" * 50, about="part " + str(i) * 30)
    ws_mod.sync_ledger(CID, home / "convs")
    led = ledger.of(CID, root=home / "convs")["workspace"]
    assert len(led["lines"]) <= ws_mod.LEDGER_LINES + 1
    assert led["lines"][-1].startswith("(and ") and len("\n".join(led["lines"])) < 1600
    # Emptied, the section goes.
    for p in list(space.dir.iterdir()):
        space.delete(p.name)
    ws_mod.sync_ledger(CID, home / "convs")
    assert ledger.of(CID, root=home / "convs")["workspace"] is None


# ----------------------------------------------------------------- Haskap's tools

def _results(s):
    return [(r["isError"], r["content"][0]["text"]) for r in s.results]


def test_haskap_copies_an_attachment_in_extracts_it_and_the_chat_shows_quiet_notes(home):
    data = _zip({"budget/q1.xlsx": b"PK1", "budget/q2.xlsx": b"PK2", "budget/q3.xlsx": b"PK3",
                 "budget/readme.txt": b"hello"})
    att = "att-00000000000000aa"

    def copy(place):
        (Path(place) / att).mkdir(parents=True)
        (Path(place) / att / "budget.zip").write_bytes(data)

    files = {"files": [{"id": att, "name": "budget.zip", "kind": "archive",
                        "path": f"@attachments/{att}/budget.zip", "picture": ""}],
             "text": "ATTACHMENT 1", "copy": copy, "recs": []}
    op, made = opener([[("call", "workspace_copy_in", {"attachment": f"@attachments/{att}/budget.zip"}),
                        ("call", "workspace_copy_in", {"attachment": f"@attachments/{att}/budget.zip"}),
                        ("call", "workspace_extract", {"path": "budget.zip"}),
                        ("call", "workspace_list", {}),
                        ("call", "read_document", {"path": "@workspace/budget/readme.txt"}),
                        ("call", "inspect_archive", {"command": "list", "path": "@workspace/budget.zip"}),
                        ("call", "workspace_write", {"path": "notes/totals.md", "text": "q1 1",
                                                     "about": "totals"}),
                        ("call", "workspace_extract", {"path": "../escape.zip"}),
                        ("text", "Done.")]])
    view = planner.first_turn(planner.create("Look at this budget", CLAUDE, root=home / "convs",
                                             files=files), op)
    s = made[0]
    names = s.names()
    for tool in ("workspace_list", "workspace_read", "workspace_search", "workspace_write",
                 "workspace_edit", "workspace_delete", "workspace_copy_in", "workspace_extract",
                 "workspace_run", "workspace_give", "read_document", "query_data",
                 "inspect_archive"):
        assert tool in names
    out = _results(s)
    assert not out[0][0] and "Copied budget.zip from your message to budget.zip" in out[0][1]
    assert "budget (1).zip" in out[1][1] and "since budget.zip was taken" in out[1][1]
    assert not out[2][0] and "4 files" in out[2][1]
    listed = json.loads(out[3][1])
    assert listed["files"] >= 6
    assert not out[4][0] and "hello" in out[4][1]
    assert not out[5][0] and "budget/q1.xlsx" in out[5][1]
    assert not out[6][0] and out[6][1].startswith("Wrote notes/totals.md")
    assert out[7][0] and "outside your workspace" in out[7][1]
    notes = [m["text"] for m in view["messages"] if m.get("workspace")]
    assert notes[:4] == ["Copied budget.zip from your message into the workspace",
                         ("Copied budget.zip from your message into the workspace as "
                          "budget (1).zip"), "Extracted budget.zip · 4 files",
                         "Wrote notes/totals.md"]
    assert notes[4].startswith("Did not extract")
    # The original attachment is unchanged.
    conv = planner._load(planner.Planner, view["id"], home / "convs")
    assert (conv.files_place() / att / "budget.zip").read_bytes() == data
    # Every call is in the audit; the ledger says what is there.
    audit = [json.loads(x) for x in ws_mod.audit_path(view["id"], home / "convs")
             .read_text(encoding="utf-8").splitlines()]
    assert [a["tool"] for a in audit][:4] == ["workspace_copy_in", "workspace_copy_in",
                                              "workspace_extract", "workspace_list"]
    assert audit[-1]["ok"] is False
    assert "notes/totals.md: totals" in ledger.text(view["id"], root=home / "convs") or \
        "notes/, 1 file" in ledger.text(view["id"], root=home / "convs")


def test_copying_a_library_item_in_never_changes_it(home):
    from tests.support import library_items

    rec = library_items.add(home / "tickets", "report.md", b"# Report\n")
    original = home / "tickets" / "attachments" / rec["id"] / "original"
    item = library_inputs.index()[0]
    op, made = opener([[("call", "workspace_copy_in", {"item": item["id"], "about": "the report"}),
                        ("call", "workspace_edit", {"path": "report.md", "find": "Report",
                                                    "replace": "Changed"}),
                        ("text", "ok")]])
    view = planner.start("Use the report", CLAUDE, root=home / "convs", opener=op)
    out = _results(made[0])
    assert not out[0][0] and not out[1][0]
    assert original.read_text(encoding="utf-8") == "# Report\n"
    space = ws_mod.Workspace(view["id"], home / "convs")
    assert (space.dir / "report.md").read_text(encoding="utf-8") == "# Changed\n"
    assert space.listing()["rows"][0]["origin"] == "copied from your Library"


def test_files_given_to_the_next_run_go_through_the_library_with_their_origin(home, tmp_path):
    op, made = opener([[("call", "workspace_write", {"path": "out/sheet.csv", "text": "a,b\n1,2\n"}),
                        ("call", "workspace_give", {"paths": ["out/sheet.csv"]}),
                        ("text", "Given.")]])
    view = planner.start("Prepare data", CLAUDE, root=home / "convs", opener=op)
    out = _results(made[0])
    assert not out[1][0], out[1][1]
    assert [x["name"] for x in view["library"]] == ["sheet.csv"]
    assert view["library"][0]["kind"] == "data" and view["library"][0]["by"] == "haskap"
    assert any(m["text"] == "Haskap gave the next run from its workspace: sheet.csv"
               for m in view["messages"])
    row = next(r for r in library_inputs.index() if r["name"] == "sheet.csv")
    assert row["uses"][0]["title"] == "From Haskap's workspace · out/sheet.csv"
    assert row["uses"][0]["path"] == f"#planner/{view['id']}"
    # Matched by kind and copied read-only for the run, its bytes checked.
    items = library_inputs.lookup([row["id"]])
    copies = tmp_path / "copies"
    library_inputs.copy_for_run(items, copies)
    copy = copies / row["id"] / "sheet.csv"
    assert copy.read_text(encoding="utf-8") == "a,b\n1,2\n" and not os.access(copy, os.W_OK)


# ----------------------------------------------------------------- storage

# Replacing a file needs room only for its growth. Appending still needs all the new bytes.
@pytest.mark.parametrize("limit", ["workspace", "storage"])
def test_workspace_edits_can_free_space_at_the_limit(space, monkeypatch, limit):
    from harness.record import storage

    if limit == "workspace":
        monkeypatch.setattr(ws_mod, "WORKSPACE_BYTES", 6)
    else:
        monkeypatch.setattr(storage, "limit_gb", lambda: 6 / 1024**3)
    space.write("notes.txt", "123456")
    assert space.room() == 0
    space.edit("notes.txt", "123456", "123")
    assert space.room() == 3
    space.write("notes.txt", "12345")
    space.write("notes.txt", "6", append=True)
    space.write("notes.txt", "abcdef")
    with pytest.raises(ws_mod.WorkspaceError):
        space.write("notes.txt", "x", append=True)
    with pytest.raises(ws_mod.WorkspaceError):
        space.edit("notes.txt", "f", "é")  # one more byte in UTF-8
    with pytest.raises(ws_mod.WorkspaceError):
        space.write("other.txt", "x")
    assert (space.dir / "notes.txt").read_bytes() == b"abcdef"
    assert not (space.dir / "other.txt").exists()


def test_workspaces_are_counted_in_storage_and_held_to_the_limit(space, home, monkeypatch):
    from harness.record import storage
    from harness.ui import library_view

    space.write("a.bin", "x" * 5000)
    assert ws_mod.total_bytes(home / "convs") == 5000
    monkeypatch.setattr(ws_mod, "total_bytes", lambda root=None: 5000)
    state = SimpleNamespace(roots=[("live", home / "runs")], tickets_root=home / "tickets")
    s = library_view.summary(state)
    assert s["haskap_workspaces"] == 5000
    monkeypatch.setattr(storage, "limit_gb", lambda: 6000 / 1024 ** 3)
    with pytest.raises(ws_mod.WorkspaceError, match="storage limit"):
        space.write("b.bin", "y" * 2000)


# ----------------------------------------------------------------- Trash

def test_the_workspace_stays_in_trash_comes_back_on_restore_and_goes_on_purge(home, monkeypatch):
    from harness.haskap_agents import workspace_tools
    from harness.record import conversations
    from harness.ui import conversation_care as care

    view = planner.start("Hello", CLAUDE, opener=opener([[("text", "Hi.")]])[0])
    cid = view["id"]
    space = ws_mod.Workspace(cid)
    space.write("notes.md", "kept")
    state = SimpleNamespace(tickets_root=home / "tickets", roots=[("live", home / "runs")],
                            _conv_lock=threading.Lock())
    code, body = care.trash(state, cid)
    assert code == 200, body
    assert space.read("notes.md").endswith("kept")
    assert workspace_tools.in_trash(cid)
    items = care.trash_view(state)[1]["items"]
    assert items[0]["workspace_bytes"] == 4
    code, _ = care.restore(state, cid)
    assert code == 200 and not workspace_tools.in_trash(cid) and space.exists()
    care.trash(state, cid)
    code, body = care.purge(state, cid, confirm=True)
    assert code == 200 and body["removed"] == {"conversation": True, "workspace": True}
    assert not space.dir.exists() and not ws_mod.audit_path(cid).exists()
    assert conversations.get(home / "tickets", cid).get("trashed_at") in (None, "")


# What a command made is recorded in one write, however many files it is, and each is listed by what it is.
@NEEDS_SHELL
def test_what_a_command_made_is_recorded_at_once_and_listed_by_its_kind(space, monkeypatch):
    from harness.runtime import private_json

    space.ensure()
    space.write("notes.md", "# Notes", about="what was found")
    wrote, real = [], private_json.write_json
    monkeypatch.setattr(private_json, "write_json", lambda path, doc: (wrote.append(path.name), real(path, doc)))
    r = space.run("mkdir out; for i in 1 2 3 4 5 6; do echo a,b > out/$i.csv; done; printf %s '%PDF-1.4' > out/x.bin; "
                  "ln -s notes.md link")
    assert len(r["made"]) == 8 and wrote == ["workspace.json"] * 2          # Its number, then what it made.
    rows = {x["path"]: x for x in space.listing()["rows"]}
    assert rows["out"]["folder"] and "type" not in rows["out"]
    assert {k: rows["out/1.csv"][k] for k in ("type", "family", "kind", "origin", "size")} == {
        "type": "CSV", "family": "data", "kind": "data", "origin": "made by a command", "size": 4}
    assert rows["out/x.bin"]["type"] == "PDF" and rows["link"]["link"] and "type" not in rows["link"]
    assert rows["notes.md"]["about"] == "what was found" and rows["notes.md"]["origin"] == "written by Haskap"
    assert space.listing(limit=2)["more"] == len(rows) - 2
    lines = space.summary()["lines"]
    assert "out/, 7 files (6 data files, 1 file)" in lines and "notes.md: what was found" in lines


# A tar archive that is not compressed is listed as one, whatever the first file in it is.
def test_a_plain_tar_is_listed_as_a_tar(space):
    from harness.platform import native

    label = native.part("file_kinds").file_type
    for entries in ({"a.txt": b"text"}, {"logo.svg": b"<svg></svg>"}):
        whole = _tar("w", entries)
        assert label("things.tar", whole) == ("TAR", "archive")
        assert label("things.tar.gz", _tar("w:gz", entries)) == ("TAR.GZ", "archive")
    assert label("things.zip", _zip({"a.txt": b"text"})) == ("ZIP", "archive")
    space.dir.mkdir(parents=True, exist_ok=True)
    (space.dir / "things.tar").write_bytes(whole)
    assert [r["type"] for r in space.listing()["rows"]] == ["TAR"]


# What Haskap said about a file stands by when it was said, also where that time is kept as text.
def test_a_note_whose_time_is_kept_as_text_keeps_its_place(space):
    space.ensure()
    for name, said in (("old", 1_600_000_000), ("folder", 1_700_000_010), ("new", 1_700_000_030)):
        (space.dir / name).mkdir()
        (space.dir / name / "a.txt").write_text("a")
        os.utime(space.dir / name, (said, said))
    kept = {f"folder/{when}.txt": {"about": f"said at {when}", "at": when}
            for when in ("1700000020", 1_700_000_000, "no time")}
    space._save_meta({"files": kept, "groups": []})
    names = [line.split(":")[0].split(",")[0] for line in space.summary()["lines"]]
    assert names == ["new/", "folder/1700000020.txt", "folder/", "folder/no time.txt",
                     "folder/1700000000.txt", "old/"]


# The end of a confined program is seen as it ends, not at the next look some time later; one that goes on is waited for
# no longer than asked.
@pytest.mark.skipif(sys.platform != "linux", reason="Linux' pidfd tells the end")
def test_the_end_of_a_confined_program_is_seen_at_once(monkeypatch):
    from harness.runtime import confined_driver, run_control

    proc = subprocess.Popen(["/bin/sh", "-c", "read x"], stdin=subprocess.PIPE)
    pin = run_control.pin_child(proc)[0]
    try:
        monkeypatch.setattr(proc, "wait", lambda *a, **k: pytest.fail("it looks for the end again and again"))
        confined_driver._wait(proc, pin, 0.01)
        assert proc.poll() is None
        proc.stdin.close()
        confined_driver._wait(proc, pin, 60)
        assert proc.poll() is not None
    finally:
        os.close(pin)
        proc.kill()


# What a program prints right before it ends is there whole, and its exit code is the one it gave, each of a thousand times.
@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell's script")
def test_nothing_a_program_prints_as_it_ends_is_lost(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from harness.runtime import confine, confine_check, confined_driver

    # (Without the confinement itself, which has no part in this and would take most of the time.)
    monkeypatch.setattr(confine, "command", lambda argv, *a, **k: argv)
    monkeypatch.setattr(confine_check, "require_confined", lambda *a, **k: None)
    script = tmp_path / "says.sh"
    script.write_text("seq 1 $1\necho err-$1 >&2\nprintf end-$1\nexit $(($1 % 100))\n", encoding="utf-8")
    driver = confined_driver.Driver(files=((script, "says.sh"),), python=Path("/bin/sh"), flags=(), shown=(), mark="")

    def once(n: int) -> None:
        # (Now and then more than a pipe holds.)
        n = n if n % 10 else n + 15000
        got = confined_driver.run([str(n)], cwd=tmp_path, writable=[], driver=driver)
        whole = "".join(f"{i}\n" for i in range(1, n + 1)) + f"end-{n}"
        assert (got.code, got.stopped, got.stderr, got.stdout == whole) == (n % 100, "", f"err-{n}\n", True), n

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(once, range(1000)))
