# tests/host/test_sites.py
# Purpose: The web page a step of a run built (harness.host.sites): which folder of a project a browser can open (a
#   build's, a plain site's, never one still to be built), that only its own files are kept, no link, hidden file or
#   unknown type, that a page too large or left as it was is not, and that a run on the host keeps each step's.
# Used by: pytest (scripts/run_tests.py collects it). Offline: the host's stand-in entries (tests/host/host_world.py).

from __future__ import annotations

import contextlib
import json
import os

import pytest

from harness.host import deliverables, sites
from harness.host import workflow as hw
from tests.host.host_world import World, act, swapping

PAGE = "<!doctype html><title>Watches</title><link rel=stylesheet href=/assets/site.css><p>Hello"


# Writes ``files`` ({path: text}) under ``at``.
def _write(at, files) -> None:
    for rel, text in files.items():
        (at / rel).parent.mkdir(parents=True, exist_ok=True)
        (at / rel).write_text(text)


@pytest.mark.parametrize(("files", "found"), [
    ({"index.html": PAGE, "site.css": "p{}"}, "."),
    # A project with a build: its built page, never its sources.
    ({"index.html": '<script type=module src="/src/main.js">', "package.json": "{}", "dist/index.html": PAGE}, "dist"),
    ({"index.html": '<script type=module src="/src/main.js">', "package.json": "{}"}, None),
    ({"index.html": PAGE, "package.json": json.dumps({"scripts": {"build": "vite build"}})}, None),
    ({"index.html": PAGE, "package.json": json.dumps({"scripts": {"test": "node --test"}})}, "."),
    # An app of a project of several, a build a folder down, a template, a page of a package it uses.
    ({"apps/shop/dist/index.html": PAGE}, "apps/shop/dist"),
    ({"dist/shop/browser/index.html": PAGE}, "dist/shop/browser"),
    ({"public/index.html": '<link href="%PUBLIC_URL%/x.css">'}, None),
    ({"node_modules/x/dist/index.html": PAGE, ".cache/index.html": PAGE}, None),
    ({"app.py": "print()"}, None)])
def test_the_folder_a_browser_can_open(tmp_path, files, found):
    _write(tmp_path, files)
    got = sites.find(tmp_path)
    assert (got.relative_to(tmp_path).as_posix() if got else None) == found


def test_only_the_pages_own_files_are_kept(tmp_path, monkeypatch):
    work, run = tmp_path / "work", tmp_path / "run"
    (tmp_path / "secret.txt").parent.mkdir(exist_ok=True)
    (tmp_path / "secret.txt").write_text("not yours")
    _write(work, {"index.html": PAGE, "assets/site.css": "p{}", ".env": "KEY=1", ".git/config": "x", "run.sh": "ls",
                  "node_modules/a/a.js": "x", "server.py": "x"})
    os.symlink(tmp_path / "secret.txt", work / "notes.txt")
    os.symlink(tmp_path, work / "up")
    assert sites.keep(run, "home", work, "")
    kept = sites.folder(run, "home")
    assert sorted(p.relative_to(kept).as_posix() for p in kept.rglob("*") if p.is_file()) == ["assets/site.css", "index.html"]
    assert sites.of(run, "home")["files"] == 2 and sites.of(run, "home")["from"] == "."
    # Left as it was: not this step's. Changed: in place of the one before.
    now = sites.digest(work)
    assert not sites.keep(run, "next", work, now) and sites.of(run, "next") is None
    (work / "index.html").write_text(PAGE + " again")
    assert sites.keep(run, "home", work, now) and "again" in (kept / "index.html").read_text()
    assert [p.name for p in (run / "host" / "sites").iterdir()] == ["home"]
    # A name that leads out of the folder, and a page too large, are none.
    assert not sites.keep(run, "../x", work, "") and sites.of(run, "..") is None
    monkeypatch.setattr(sites, "MAX_BYTES", 10)
    assert sites.digest(work) == "" and not sites.keep(run, "big", work, "")


def test_a_page_behind_a_link_is_none(tmp_path):
    _write(tmp_path / "theirs", {"index.html": PAGE, "notes.txt": "private"})
    (tmp_path / "work" / "dist").mkdir(parents=True)
    for name in ("client", "browser"):
        (tmp_path / "work" / "dist" / name).symlink_to(tmp_path / "theirs")
    assert sites.find(tmp_path / "work") is None and not sites.keep(tmp_path / "run", "page", tmp_path / "work", "")


# A run: the step that builds the page has it, the next that only writes a script has none, and what the first left
# stays as it was when a later one changes it.
def test_a_run_keeps_each_steps_page(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"coder": lambda n: act(workspace=[{"dist/index.html": PAGE, "dist/assets/site.css": "p{}"},
                                                  {"tool.py": "print()\n"}, {"dist/index.html": PAGE + " v2"}][n])}
    steps = [{"id": i, "type": "entry", "entry": "coder", "entry_point": "solve"} for i in ("page", "tool", "more")]
    w.host({"format": hw.FORMAT, "name": "t", "start": "page", "nodes": steps, "edges": [
        {"from": "page", "to": "tool"}, {"from": "tool", "to": "more"}, {"from": "more", "to": "end"}]}).start()
    got = {g["node"]: g["site"] for g in deliverables.of_run(w.run_dir)["groups"]}
    assert got["page"]["from"] == "dist" and got["tool"] is None and got["more"]["digest"] != got["page"]["digest"]
    assert (sites.folder(w.run_dir, "page") / "index.html").read_text() == PAGE


@pytest.mark.skipif(os.name == "nt", reason="there a folder is gone over by its path")
def test_a_folder_swapped_for_a_link_while_the_page_is_kept_leads_nowhere(tmp_path):
    _write(tmp_path / "person", {f"{n}.css": "TOPSECRET" for n in range(50)})
    _write(tmp_path / "work", {"index.html": PAGE, "a.js": "x" * 1_000_000,
                                **{f"assets/{n}.css": "a project" for n in range(50)}})
    with swapping(tmp_path / "work" / "assets", tmp_path / "person"):
        for n in range(60):
            # (One that changes under it may be one that cannot be kept, as it always was.)
            with contextlib.suppress(OSError):
                sites.keep(tmp_path / "run", f"s{n}", tmp_path / "work", "")
            assert not [p for p in (tmp_path / "run").rglob("*.css") if p.read_text() == "TOPSECRET"]
