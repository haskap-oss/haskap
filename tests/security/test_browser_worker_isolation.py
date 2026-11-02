# tests/security/test_browser_worker_isolation.py
# Purpose: Checks that a browser session's sandbox keeps Haskap's records and
#   keys out of reach of the application under test, with real bubblewrap.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The application under test is the candidate's code, and Chrome renders what
# it serves into the page the run's browser role reads back. The session's
# sandbox starts from `--ro-bind / /`, so every place in the checkout (tickets,
# conversation transcripts, attachments, other runs under
# <checkout>/haskap-data, and dotenv files holding keys) must be hidden
# explicitly. Each case runs a probe in place of the worker, in a sandbox made
# by the same code as a session's (worker_binds, worker_argv), and checks from
# the host what it could list, read and write.

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import sandbox
from harness.runtime.run_env import subprocess_env
from harness.specialists import browser

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
ROOT = Path(__file__).resolve().parents[2]

# Run inside the sandbox with `python -I`: what it can see of each named place.
PROBE = r"""
import json, os, sys
from pathlib import Path
args = json.loads(sys.argv[1])
def look(p):
    p = Path(p)
    out = {"exists": os.path.lexists(p)}
    try:
        out["list"] = sorted(os.listdir(p)) if p.is_dir() else None
    except OSError as e:
        out["list"] = type(e).__name__
    try:
        out["text"] = p.read_text() if p.is_file() else None
    except OSError as e:
        out["text"] = type(e).__name__
    return out
seen = {name: look(p) for name, p in args["look"].items()}
writes = {}
for name, p in args["write"].items():
    try:
        Path(p).write_text("written inside")
        writes[name] = "ok"
    except OSError as e:
        writes[name] = type(e).__name__
Path(args["report"]).write_text(json.dumps({"seen": seen, "writes": writes}))
"""


# Returns a new test-owned folder under /var/tmp (neither under the home
# directory nor /tmp, which the sandbox replaces); skips when /var/tmp is not
# writable.
def _outside_home_and_tmp(tag: str) -> Path:
    from tests.support import testroot

    base = Path("/var/tmp")
    if not os.access(base, os.W_OK):
        pytest.skip("no writable /var/tmp here")
    d = base / f"haskap-test-{tag}-{uuid.uuid4().hex[:10]}"
    d.mkdir()
    testroot.own_external(d)
    return d


# Returns a new test-owned folder inside the checkout (under .pytest_cache), as
# <checkout>/haskap-data is.
def _inside_checkout(tag: str) -> Path:
    from tests.support import testroot

    d = ROOT / ".pytest_cache" / f"haskap-test-{tag}-{uuid.uuid4().hex[:10]}"
    d.mkdir(parents=True)
    testroot.own_external(d)
    return d


# Sets the given Haskap and XDG layout variables and removes the other layout
# variables (HASKAP_TOOLCHAINS is left alone unless given).
def _layout(monkeypatch, **env):
    for name in ("HASKAP_LAYOUT", "HASKAP_HOME", "HASKAP_DATA_HOME", "HASKAP_TOOLCHAINS",
                 "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                 "HASKAP_SUBSCRIPTIONS", "HASKAP_KIMI_CODE_HOME", "HASKAP_CLAUDE_CODE_HOME",
                 "HASKAP_GLM_CODING_HOME", "HASKAP_ARCHIVE_ROOT"):
        if name in env:
            monkeypatch.setenv(name, str(env[name]))
        elif name != "HASKAP_TOOLCHAINS":
            monkeypatch.delenv(name, raising=False)


# Returns a unique SECRET marker for `tag`.
def _marker(tag: str) -> str:
    return f"SECRET-{tag}-{uuid.uuid4().hex}"


# Seeds a ticket, a conversation with an attachment, another run (live and
# archived) and the GitHub token, each holding its own marker; returns the
# markers.
def _seed_records() -> dict:
    m = {k: _marker(k) for k in ("ticket", "transcript", "attachment", "other", "archived", "token")}
    tickets, runs, archive = paths.resolve("tickets"), paths.resolve("runs"), paths.resolve("archive")
    (tickets / "sessions").mkdir(parents=True)
    (tickets / "attachments" / "s-1").mkdir(parents=True)
    (tickets / "T-1.md").write_text(f"# ticket\n{m['ticket']}\n")
    (tickets / "sessions" / "s-1.jsonl").write_text(json.dumps({"text": m["transcript"]}) + "\n")
    (tickets / "attachments" / "s-1" / "notes.txt").write_text(m["attachment"])
    (runs / "run-other").mkdir(parents=True)
    (runs / "run-other" / "audit.jsonl").write_text(json.dumps({"run_id": m["other"]}) + "\n")
    (archive / "run-other").mkdir(parents=True)
    (archive / "run-other" / "audit.jsonl").write_text(json.dumps({"run_id": m["archived"]}) + "\n")
    paths.config_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.token_path().write_text(m["token"])
    return m


# Creates a session's work directory and app copy (with its own dotenv file) as
# open_session makes them, and the run's browser artifacts folder; returns the
# three paths.
def _app(tmp_path: Path) -> tuple[Path, Path, Path]:
    work = Path(tempfile.mkdtemp(prefix="haskap-app-", dir=tmp_path))
    copy = work / "app"
    copy.mkdir()
    (copy / "index.html").write_text("APP-OK")
    (copy / ".env").write_text("VITE_TITLE=APP-ENV-OK\n")
    artifacts = paths.resolve("runs") / "run-own" / "browser" / "s-1"
    artifacts.mkdir(parents=True)
    return work, copy, artifacts


# Runs PROBE in a browser worker sandbox for the copy and artifacts (hiding
# `hide`) and returns its report of what it saw and wrote.
def _run_probe(work: Path, copy: Path, artifacts: Path, look: dict, write: dict,
               hide: tuple = ()) -> dict:
    report = artifacts / "probe.json"
    args = {"report": str(report), "look": {k: str(v) for k, v in look.items()},
            "write": {k: str(v) for k, v in write.items()}}
    argv = browser.worker_argv([sys.executable, "-I", "-c", PROBE, json.dumps(args)],
                               browser.worker_binds(copy, artifacts, hide=hide), copy, work)
    out = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False,
                         env=subprocess_env(base={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                                  "HOME": str(work), "LANG": "C.UTF-8"}))
    assert out.returncode == 0, out.stderr
    return json.loads(report.read_text())


# Returns True when the entry is absent or an empty directory, with no text.
def _empty(entry: dict) -> bool:
    return entry["list"] in (None, []) and entry["text"] is None


# Boundary: the default layout's records in the checkout and a separate archive
# root. The probe must see no marker, list no tickets, sessions or archive, see
# only its own run under runs, and fail to plant files among the records; the
# app's own files (including its dotenv file) are readable and the copy and artifacts
# writable.
def test_a_session_cannot_read_tickets_conversations_or_other_runs(monkeypatch, tmp_path):
    home, archive = _inside_checkout("home"), _outside_home_and_tmp("archive")
    _layout(monkeypatch, HASKAP_HOME=home, HASKAP_ARCHIVE_ROOT=archive)
    tickets, runs = paths.resolve("tickets"), paths.resolve("runs")
    assert paths.resolve("archive") == archive and runs.parent == home
    m = _seed_records()
    work, copy, artifacts = _app(tmp_path)
    r = _run_probe(work, copy, artifacts, look={
        "home": home, "tickets": tickets, "ticket": tickets / "T-1.md",
        "sessions": tickets / "sessions", "transcript": tickets / "sessions" / "s-1.jsonl",
        "attachment": tickets / "attachments" / "s-1" / "notes.txt",
        "runs": runs, "other": runs / "run-other" / "audit.jsonl",
        "archive": archive, "archived": archive / "run-other" / "audit.jsonl",
        "token": paths.token_path(), "app": copy / "index.html", "app_env": copy / ".env",
    }, write={"artifact": artifacts / "shot.txt", "app": copy / "built.txt",
              "tickets": tickets / "planted.md", "other": runs / "run-other" / "planted.txt",
              "archive": archive / "planted.txt"})
    seen, writes = r["seen"], r["writes"]
    # No marker reached the sandbox, from any of the places.
    blob = json.dumps(r)
    assert not [k for k, v in m.items() if v in blob], seen
    for name in ("ticket", "transcript", "attachment", "other", "archived", "token"):
        assert seen[name]["text"] in (None, ""), (name, seen[name])
    # Nothing to list: the records are not there, only the run's own path to
    # its artifacts directory.
    for name in ("tickets", "sessions", "archive"):
        assert _empty(seen[name]), (name, seen[name])
    assert seen["runs"]["list"] == ["run-own"], seen["runs"]
    assert set(seen["home"]["list"]) <= {"runs"}, seen["home"]
    # The application's own files are there, and what it needs to write is writable.
    assert seen["app"]["text"] == "APP-OK" and "APP-ENV-OK" in seen["app_env"]["text"]
    assert writes["artifact"] == "ok" and writes["app"] == "ok", writes
    assert (artifacts / "shot.txt").read_text() == "written inside"
    assert (copy / "built.txt").read_text() == "written inside"
    # Nothing is planted among the records.
    for name in ("tickets", "other", "archive"):
        assert writes[name] != "ok", writes
    assert not (tickets / "planted.md").exists() and not (runs / "run-other" / "planted.txt").exists()
    assert not (archive / "planted.txt").exists()


# Boundary: the checkout under an XDG layout. Dotenv files with keys in the
# checkout appear empty, its haskap-data folder holds nothing, no marker is
# seen, and nothing can be planted in that folder.
def test_the_checkout_dotenv_and_data_folder_are_hidden_under_another_layout(monkeypatch, tmp_path):
    checkout, base = _inside_checkout("checkout"), _outside_home_and_tmp("xdg")
    for name in ("setup.sh", "pyproject.toml"):
        (checkout / name).write_text("")
    registry = checkout / "config/writing/templates/registry.yaml"
    registry.parent.mkdir(parents=True)
    registry.write_text("[]\n")
    lockfile = checkout / "config/writing/mermaid/package-lock.json"
    lockfile.parent.mkdir(parents=True)
    lockfile.write_text("{}\n")
    key, local = _marker("env"), _marker("envlocal")
    (checkout / ".env").write_text(f"ANTHROPIC_API_KEY={key}\n")
    (checkout / ".env.local").write_text(f"ZAI_API_KEY={local}\n")
    folder = checkout / "haskap-data"
    (folder / "tickets").mkdir(parents=True)
    kept = _marker("folder")
    (folder / "tickets" / "T-9.md").write_text(kept)
    monkeypatch.setattr(paths, "harness_root", lambda: checkout)
    _layout(monkeypatch, HASKAP_LAYOUT="xdg", XDG_CONFIG_HOME=base / "config",
            XDG_STATE_HOME=base / "state", XDG_DATA_HOME=base / "data", XDG_CACHE_HOME=base / "cache")
    assert paths.default_home() == folder and paths.haskap_home() != folder
    m = _seed_records()
    work, copy, artifacts = _app(tmp_path)
    r = _run_probe(work, copy, artifacts, look={
        "env": checkout / ".env", "env_local": checkout / ".env.local", "folder": folder,
        "kept": folder / "tickets" / "T-9.md", "tickets": paths.resolve("tickets"),
        "data": paths.data_dir(), "app": copy / "index.html",
    }, write={"artifact": artifacts / "shot.txt", "folder": folder / "planted.md"})
    seen = r["seen"]
    blob = json.dumps(r)
    assert key not in blob and local not in blob and kept not in blob, seen
    assert not [k for k, v in m.items() if v in blob], seen
    # The dotenv files are there, empty; the folders hold nothing.
    assert seen["env"]["text"] == "" and seen["env_local"]["text"] == "", seen
    for name in ("folder", "kept", "tickets"):
        assert _empty(seen[name]), (name, seen[name])
    assert set(seen["data"]["list"]) <= {"runs"}, seen["data"]
    assert seen["app"]["text"] == "APP-OK"
    assert r["writes"]["artifact"] == "ok" and r["writes"]["folder"] != "ok", r["writes"]
    assert not (folder / "planted.md").exists()


# Boundary: a configuration's own runs, copy and snapshot roots outside the
# default places, given to worker_binds' hide as the broker gives them: the probe
# sees only its own run, empty copies and snapshots, and cannot plant into another
# run's copy.
def test_the_roots_a_run_s_configuration_names_are_hidden_wherever_they_are(monkeypatch, tmp_path):
    home, custom = _inside_checkout("home"), _outside_home_and_tmp("custom")
    _layout(monkeypatch, HASKAP_HOME=home)
    runs, copies, snaps = custom / "runs", custom / "copies", custom / "snapshots"
    m = {k: _marker(k) for k in ("other_run", "other_copy", "other_snapshot")}
    (runs / "run-other").mkdir(parents=True)
    (runs / "run-other" / "audit.jsonl").write_text(m["other_run"])
    (copies / "billing-0a1b2c3d4e").mkdir(parents=True)
    (copies / "billing-0a1b2c3d4e" / "NOTES.md").write_text(m["other_copy"])
    (snaps / "run-other" / "cand-r").mkdir(parents=True)
    (snaps / "run-other" / "cand-r" / "review.txt").write_text(m["other_snapshot"])
    work = Path(tempfile.mkdtemp(prefix="haskap-app-", dir=tmp_path))
    copy = work / "app"
    copy.mkdir()
    (copy / "index.html").write_text("APP-OK")
    artifacts = runs / "run-own" / "browser" / "s-1"
    artifacts.mkdir(parents=True)
    r = _run_probe(work, copy, artifacts, look={
        "runs": runs, "other_run": runs / "run-other" / "audit.jsonl", "copies": copies,
        "other_copy": copies / "billing-0a1b2c3d4e" / "NOTES.md", "snapshots": snaps,
        "other_snapshot": snaps / "run-other" / "cand-r" / "review.txt", "app": copy / "index.html",
    }, write={"artifact": artifacts / "shot.txt", "other_copy": copies / "planted.txt"},
        hide=(runs, copies, snaps))
    blob = json.dumps(r)
    assert not [k for k, v in m.items() if v in blob], r["seen"]
    assert r["seen"]["runs"]["list"] == ["run-own"], r["seen"]["runs"]
    assert _empty(r["seen"]["copies"]) and _empty(r["seen"]["snapshots"])
    assert r["seen"]["app"]["text"] == "APP-OK" and r["writes"]["artifact"] == "ok"
    assert r["writes"]["other_copy"] != "ok" and not (copies / "planted.txt").exists()
