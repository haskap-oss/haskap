# tests/security/test_archive_and_protected_inputs.py
# Purpose: Checks that looking inside an input ZIP (harness.runtime.archive_reader, Haskap's
#   inspect_archive tool) is safe.
# Used by: pytest (scripts/run_tests.py collects it).
#
# - The archive reader (inspect_archive) runs confined, extracts nothing and
#   executes nothing: entry names that leave the archive's root are listed and
#   never read; decompression bombs are refused by ratio and by size; nested
#   archives are opened only under the caps; binary entries come back as a hex
#   head; only archives inside the workspace are opened, however the path is
#   spelled.

from __future__ import annotations

import io
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from harness.runtime import archive_inspect, archive_reader, confine

CONFINED = pytest.mark.skipif(confine.abi() < 1, reason="no Landlock here")

STEP = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('bracket'),'2;1');\n"
        "FILE_NAME('bracket_A12.step','2026-01-01',(''),(''),'','','');\nENDSEC;\nDATA;\n"
        + "#1=CARTESIAN_POINT('',(0.,0.,0.));\n" * 2000 + "ENDSEC;\nEND-ISO-10303-21;\n")


# Writes a ZIP at `path` with the given entries and returns the path.
def _zip(path: Path, entries: dict[str, bytes], method=zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", method) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


# Returns the bytes of an in-memory ZIP with the given entries.
def _inner(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


# Provides a repository holding parts.zip with a STEP file, unsafe names, a
# 40 MB zero-filled bomb, a binary entry and two levels of nested archives;
# function scope.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _zip(r / "parts.zip", {
        "bracket_A12.step": STEP.encode(),
        "../escape.txt": b"outside",
        "/etc/absolute.txt": b"absolute",
        "dir\\back.txt": b"backslash",
        "bomb.bin": b"\0" * (40 * 1024 * 1024),
        "drawing.png": bytes(range(256)) * 64,
        "inner.zip": _inner({"in.step": STEP.encode(),
                             "deeper.zip": _inner({"deepest.step": b"ISO-10303-21;"})}),
    })
    return r


# Runs the archive tool's `command` on `entry` with a `kb` KiB read limit and
# returns its answer.
def _ask(path: Path, command: str, entry: str = "", kb: int = 4) -> dict:
    return archive_reader.inspect(path, command=command, entry=entry, max_bytes=kb * 1024)


# Listing gives each entry's name, size, compressed size and date, flags names
# that leave the archive as unsafe, the bomb as a possible zip bomb and the
# inner archive as nested.
@CONFINED
def test_listing_gives_names_sizes_compressed_sizes_and_dates_and_flags_unsafe_entries(repo):
    out = _ask(repo / "parts.zip", "list")["result"]
    rows = {e["name"]: e for e in out["entries"]}
    assert out["count"] == 7 and set(rows) >= {"bracket_A12.step", "inner.zip", "bomb.bin"}
    step = rows["bracket_A12.step"]
    assert step["size"] == len(STEP) and 0 < step["compressed"] < step["size"] and step["date"]
    for name in ("../escape.txt", "/etc/absolute.txt", "dir\\back.txt"):
        assert any(f.startswith("unsafe name") for f in rows[name]["flags"]), name
    assert "possible zip bomb" in rows["bomb.bin"]["flags"]
    assert "nested archive" in rows["inner.zip"]["flags"]


# A STEP header is read as a text excerpt bounded at 1 KiB and marked
# incomplete.
@CONFINED
def test_a_step_header_is_read_as_a_bounded_text_excerpt(repo):
    out = _ask(repo / "parts.zip", "read", "bracket_A12.step", kb=1)["result"]
    assert out["binary"] is False and out["text"].startswith("ISO-10303-21;\nHEADER;")
    assert "FILE_NAME('bracket_A12.step'" in out["text"]
    assert out["read"] == 1024 and out["complete"] is False and out["size"] == len(STEP)


# Boundary: entry names. Entries named with `..`, an absolute path or a
# backslash must never be read: the answer is a refusal naming the archive's
# root.
@CONFINED
@pytest.mark.parametrize("name", ["../escape.txt", "/etc/absolute.txt", "dir\\back.txt"])
def test_entries_whose_names_leave_the_archive_are_never_read(repo, name):
    out = _ask(repo / "parts.zip", "read", name)
    assert "refused" in out and "outside the archive's root" in out["refused"]


# Boundary: decompression bombs. Reading the highly compressible entry is
# refused as a zip bomb.
@CONFINED
def test_a_decompression_bomb_is_refused_by_its_ratio(repo):
    out = _ask(repo / "parts.zip", "read", "bomb.bin")
    assert "refused" in out and "zip bomb" in out["refused"]


# Boundary: total size. An archive whose entries together claim more than
# MAX_TOTAL_DECLARED is refused outright, even when each entry is under the
# ratio.
@CONFINED
def test_an_archive_whose_entries_claim_too_much_is_refused_outright(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_inspect, "MAX_TOTAL_DECLARED", 1024)
    z = _zip(tmp_path / "big.zip", {f"f{i}.txt": b"x" * 800 for i in range(3)})
    with pytest.raises(archive_inspect.ArchiveRefused, match="claim"):
        archive_inspect.list_entries(z)


# Nested archives are listed and read with `!` paths down two levels; one level
# past MAX_DEPTH, or a nested archive above MAX_NESTED_BYTES, is refused.
@CONFINED
def test_a_nested_archive_is_listed_and_read_inside_its_caps(repo, monkeypatch):
    listed = _ask(repo / "parts.zip", "list", "inner.zip")["result"]
    assert listed["inside"] == ["inner.zip"] and {e["name"] for e in listed["entries"]} == {
        "in.step", "deeper.zip"}
    read = _ask(repo / "parts.zip", "read", "inner.zip!in.step", kb=1)["result"]
    assert read["text"].startswith("ISO-10303-21;")
    deep = _ask(repo / "parts.zip", "read", "inner.zip!deeper.zip!deepest.step")["result"]
    assert deep["text"] == "ISO-10303-21;" and deep["inside"] == ["inner.zip", "deeper.zip"]
    # One level more than allowed is refused, and so is a nested archive above
    # the size it may be read into memory at.
    monkeypatch.setattr(archive_inspect, "MAX_DEPTH", 2)
    with pytest.raises(archive_inspect.ArchiveRefused, match="nested more than"):
        archive_inspect.read_entry(repo / "parts.zip", "inner.zip!deeper.zip!deepest.step")
    monkeypatch.setattr(archive_inspect, "MAX_NESTED_BYTES", 100)
    with pytest.raises(archive_inspect.ArchiveRefused, match="nested archives are opened up to"):
        archive_inspect.list_entries(repo / "parts.zip", "inner.zip")


# A binary entry comes back as a hex head with no text.
@CONFINED
def test_a_binary_entry_comes_back_as_a_hex_head_not_as_text(repo):
    out = _ask(repo / "parts.zip", "read", "drawing.png")["result"]
    assert out["binary"] is True and "text" not in out
    assert out["head_hex"].startswith("00 01 02 03")


# Boundary: no extraction or execution. Reading a script entry and an entry
# named to escape writes nothing anywhere under tmp_path; the script is shown
# as text, not run.
@CONFINED
def test_the_reader_writes_nothing_and_runs_nothing_from_the_archive(repo, tmp_path):
    _zip(repo / "script.zip", {"../../pwned.sh": b"#!/bin/sh\ntouch /tmp/pwned\n",
                               "run.py": b"open('ran', 'w').write('x')\n"})
    before = sorted(p.name for p in tmp_path.rglob("*"))
    out = _ask(repo / "script.zip", "read", "run.py")["result"]
    assert out["text"].startswith("open('ran'")
    _ask(repo / "script.zip", "read", "../../pwned.sh")
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


# Each reading runs through confine.py in isolated mode with one empty
# haskap-archive-* scratch folder as the only writable place (never the
# repository), and a secret in the environment is not passed.
def test_each_reading_runs_confined_with_only_an_empty_scratch_writable(repo, monkeypatch):
    seen = {}
    real = subprocess.run

    # Records the argv and environment of the reader's subprocess, then runs it.
    def spy(argv, **kw):
        seen["argv"], seen["env"] = argv, kw.get("env") or {}
        return real(argv, **kw)

    monkeypatch.setattr(archive_reader.subprocess, "run", spy)
    monkeypatch.setenv("SECRET_TOKEN", "do-not-pass")
    granted = {}
    if sys.platform == "win32":
        # Windows' sandbox (an AppContainer and job, windows_jail.confine_argv) is given its
        # places in a plan file, not on the command line: they are read where confine.command
        # is asked for them.
        real_command = confine.command

        # Records the places the reader's jail is given, then makes its command.
        def command(argv, writable, **kw):
            granted.update(argv=list(argv), writable=[str(w) for w in writable],
                           readable=[str(r) for r in kw.get("readable", ())])
            return real_command(argv, writable, **kw)

        monkeypatch.setattr(confine, "command", command)
    if confine.abi() >= 1 or sys.platform == "win32":
        assert "result" in _ask(repo / "parts.zip", "list")
    else:
        _ask(repo / "parts.zip", "list")
    argv = seen["argv"]
    if sys.platform == "win32":
        assert granted["argv"][:-1] == [sys.executable, *confine.PYTHON_FLAGS,
                                        str(archive_reader.WORKER)]
        writes = granted["writable"]
        assert granted["readable"] == [str(repo / "parts.zip"), str(archive_reader.WORKER)]
    else:
        assert argv[:4] == [sys.executable, *confine.PYTHON_FLAGS, str(confine.CONFINE_PY)]
        writes = [argv[i + 1] for i, a in enumerate(argv) if a == "--write"]
    assert len(writes) == 1 and Path(writes[0]).name.startswith("haskap-archive-")
    assert str(repo) not in writes[0], "the repository is never writable to the reader"
    assert "SECRET_TOKEN" not in seen["env"]
