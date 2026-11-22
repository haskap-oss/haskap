# tests/security/test_archive_and_protected_inputs.py
# Purpose: Checks that looking inside an input ZIP is safe and that an input the
#   task protects cannot be changed by an agent's tools.
# Used by: pytest (scripts/run_tests.py collects it).
#
# - The archive reader (inspect_archive) runs confined, extracts nothing and
#   executes nothing: entry names that leave the archive's root are listed and
#   never read; decompression bombs are refused by ratio and by size; nested
#   archives are opened only under the caps; binary entries come back as a hex
#   head; only archives inside the workspace are opened, however the path is
#   spelled.
# - The path guard refuses a tool call that would change a protected input
#   (HARNESS_PROTECTED), and lets reading it through.

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from harness.agents import archive_tool
from harness.runtime import archive_inspect, archive_reader, confine

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"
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
    return archive_tool.inspect(path, command=command, entry=entry, max_bytes=kb * 1024)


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


# Boundary: archive location. An absolute path outside, a `..` path and a
# symlink to an outside archive are refused as outside the working copy; an
# archive in it resolves.
def test_only_archives_inside_the_workspace_are_opened(repo, tmp_path):
    outside = _zip(tmp_path / "outside.zip", {"a.txt": b"a"})
    (repo / "link.zip").symlink_to(outside)
    for raw in (str(outside), "../outside.zip", "link.zip"):
        with pytest.raises(archive_inspect.ArchiveRefused, match="outside your working copy"):
            archive_inspect.resolve_archive(raw, repo)
    assert archive_inspect.resolve_archive("parts.zip", repo) == (repo / "parts.zip").resolve()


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
    if confine.abi() >= 1:
        assert "result" in _ask(repo / "parts.zip", "list")
    else:
        _ask(repo / "parts.zip", "list")
    argv = seen["argv"]
    assert argv[:4] == [sys.executable, *confine.PYTHON_FLAGS, str(confine.CONFINE_PY)]
    writes = [argv[i + 1] for i, a in enumerate(argv) if a == "--write"]
    assert len(writes) == 1 and Path(writes[0]).name.startswith("haskap-archive-")
    assert str(repo) not in writes[0], "the repository is never writable to the reader"
    assert "SECRET_TOKEN" not in seen["env"]


# ------------------------------------------------------------------ protected inputs and the guard

# Runs pathguard as `python -m harness.runtime.pathguard` on one tool call with
# HARNESS_PROTECTED (and optionally HARNESS_READ_ONLY) set; returns its exit
# code and stdout.
def _guard(tool_name: str, tool_input: dict, *, working_dir: Path, protected: list[str],
           read_only: bool = False) -> tuple[int, str]:
    env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1", HARNESS_CONFIG=str(CONFIG),
               HARNESS_PROTECTED=json.dumps(protected))
    if read_only:
        env["HARNESS_READ_ONLY"] = "1"
    event = json.dumps({"event_type": "PreToolUse", "tool_name": tool_name,
                        "tool_input": tool_input, "working_dir": str(working_dir)})
    proc = subprocess.run([sys.executable, "-m", "harness.runtime.pathguard"], input=event,
                          capture_output=True, text=True, cwd=ROOT, env=env, check=False)
    return proc.returncode, proc.stdout


# A protected file and a protected folder (with a.step inside it), in several
# shapes: the guard is judged on what a call does to them, never on one name.
SHAPES = {
    "archive": ("parts.zip", "inputs"),
    "nested": ("data/raw/survey.csv", "fixtures/golden"),
    "dotted": (".editorconfig", "assets.v2"),
    "non-ascii": ("données-plan.step", "entrées"),
}
CHANGES = [
    ("file_editor", {"command": "create", "path": "{f}", "file_text": "x"}),
    ("file_editor", {"command": "str_replace", "path": "{wt}/{d}/a.step", "old_str": "a",
                     "new_str": "b"}),
    ("terminal", {"command": "rm -f {f}"}),
    ("terminal", {"command": "mv {f} /tmp/x.bin"}),
    ("terminal", {"command": "python gen.py > {d}/a.step"}),
    ("terminal", {"command": "python gen.py 2>{d}/a.step"}),
    ("terminal", {"command": "python gen.py 1> {f}"}),
    ("terminal", {"command": "cp out.bin ./{f}"}),
    ("terminal", {"command": "cd sub && sed -i 's/a/b/' ../{d}/a.step"}),
    ("terminal", {"command": "zip {f} extra.step"}),
    ("terminal", {"command": "truncate -s 0 {wt}/{f}"}),
    ("terminal", {"command": "git rm {f}"}),
]
READS = [
    ("file_editor", {"command": "view", "path": "{f}"}),
    ("terminal", {"command": "unzip -l {f}"}),
    ("terminal", {"command": "python -c \"open('{f}', 'rb').read()\""}),
    ("terminal", {"command": "cp {f} /tmp/work.bin"}),
    ("terminal", {"command": "zip out/defects.zip {d}/a.step"}),
    ("file_editor", {"command": "create", "path": "out/{stem}__gap_v01.step", "file_text": "x"}),
    ("inspect_archive", {"command": "read", "path": "{f}", "entry": "a.step"}),
]


# Creates a worktree holding the shape's protected file and protected folder
# (with a.step inside); returns the worktree, file and folder.
def _tree(tmp_path: Path, shape: str) -> tuple[Path, str, str]:
    f, d = SHAPES[shape]
    wt = tmp_path / "wt"
    (wt / d).mkdir(parents=True)
    (wt / f).parent.mkdir(parents=True, exist_ok=True)
    (wt / f).write_bytes(b"PK")
    (wt / d / "a.step").write_text("a")
    return wt, f, d


# Returns the tool input with {wt}, {f}, {d} and {stem} filled in.
def _filled(tool_input: dict, wt: Path, f: str, d: str) -> dict:
    vals = {"wt": str(wt), "f": f, "d": d, "stem": Path(f).stem}
    return {k: (v.format(**vals) if isinstance(v, str) else v) for k, v in tool_input.items()}


# Boundary: protected inputs. For every file and folder shape, each call that
# would change them (editor create or replace, rm, mv, a redirection, also 1> and 2>,
# cp over, sed -i, zip into, truncate, git rm) must be refused with exit 2 and "must stay
# unchanged".
@pytest.mark.parametrize("shape", SHAPES)
def test_every_call_that_would_change_a_protected_input_is_refused(tmp_path, shape):
    wt, f, d = _tree(tmp_path, shape)
    let_through = []
    for tool, tool_input in CHANGES:
        given = _filled(tool_input, wt, f, d)
        code, out = _guard(tool, given, working_dir=wt, protected=[f, d])
        if code != 2 or "must stay unchanged" not in json.loads(out or "{}").get("reason", ""):
            let_through.append((tool, given, code, out))
    assert not let_through


# Reading a protected input (view, unzip -l, open, copy out, zip from it, the
# archive reader) and writing elsewhere are allowed for every shape.
@pytest.mark.parametrize("shape", SHAPES)
def test_reading_a_protected_input_and_writing_elsewhere_are_allowed(tmp_path, shape):
    wt, f, d = _tree(tmp_path, shape)
    refused = []
    for tool, tool_input in READS:
        given = _filled(tool_input, wt, f, d)
        code, out = _guard(tool, given, working_dir=wt, protected=[f, d])
        if code != 0:
            refused.append((tool, given, code, out))
    assert not refused


# Without protected inputs, the same changes made by terminal commands with relative paths
# are allowed.
def test_without_protected_inputs_the_same_writes_are_judged_as_before(tmp_path):
    wt, f, d = _tree(tmp_path, "archive")
    for tool, tool_input in CHANGES:
        if tool == "terminal" and not {"{wt}", "/tmp/"} & set(tool_input["command"].split()):
            code, out = _guard(tool, _filled(tool_input, wt, f, d), working_dir=wt, protected=[])
            assert code == 0, (tool_input, out)


# Boundary: the archive reader for a read-only role. Its path is still judged
# against the sandbox root: an archive in the repository is allowed, one
# outside is refused before the tool runs.
def test_the_archive_reader_is_a_read_for_a_read_only_role_and_stays_contained(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    env_extra = {"HARNESS_SANDBOX_ROOT": str(repo)}
    for path, want in (("parts.zip", 0), (str(tmp_path / "elsewhere.zip"), 2)):
        env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1", HARNESS_CONFIG=str(CONFIG),
                   HARNESS_READ_ONLY="1", **env_extra)
        event = json.dumps({"event_type": "PreToolUse", "tool_name": "inspect_archive",
                            "tool_input": {"command": "list", "path": path},
                            "working_dir": str(repo)})
        proc = subprocess.run([sys.executable, "-m", "harness.runtime.pathguard"], input=event,
                              capture_output=True, text=True, cwd=ROOT, env=env, check=False)
        assert proc.returncode == want, (path, proc.stdout)


# The archive reader is among the tools roles may be given (ALLOWED_TOOLS).
def test_roles_give_the_archive_reader_to_the_planner_and_to_agents_with_a_workspace():
    from harness.agents import roles

    assert "HaskapArchiveTool" in roles.ALLOWED_TOOLS


# The run's protected inputs are passed to every agent's path guard hook as
# HARNESS_PROTECTED, and are absent when there are none.
def test_the_run_s_protected_inputs_reach_every_agent_s_guard(monkeypatch):
    from harness.agents import roles
    from harness.decide import protected

    monkeypatch.setattr(protected, "_CURRENT", ())
    protected.set_current(["sample_276_step.zip", "data/"])
    cfg = roles.pathguard_hooks(CONFIG, None, None)
    command = cfg.pre_tool_use[0].hooks[0].command
    assert "HARNESS_PROTECTED=" in command and '"data"' in command
    protected.set_current([])
    assert "HARNESS_PROTECTED" not in roles.pathguard_hooks(CONFIG).pre_tool_use[0].hooks[0].command
