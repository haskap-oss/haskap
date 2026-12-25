# tests/custom_entries/test_making.py
# Purpose: Checks that a custom entry is made by a normal run: the agent is given the exact kit,
#   Haskap's own checks decide, what fails goes back with the reason a limited number of times,
#   and one that passes waits in the person's folder until they add it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil

import pytest

from harness.custom_entries import folder, kit, making, manifest, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.entries import manifest as built_in
from tests.support import custom_entries_world as world

WHO = {"id": "claude-code", "name": "Claude Code", "saved": False}


# A turn of the agent that copies the worked example into entry/, then changes it with ``then``.
def writes(then=lambda entry: None):
    def turn(copy, _task):
        shutil.rmtree(copy / "entry", ignore_errors=True)
        shutil.copytree(world.EXAMPLE, copy / "entry")
        then(copy / "entry")
    return turn


# The working folder of a making run, as making.start writes it.
@pytest.fixture
def docs(home):
    src = home / "program"
    src.mkdir()
    (src / "count.py").write_text("print('a program')\n", encoding="utf-8")
    kit.write(home / "docs", "Word count", "Count words.", program=src)
    return home / "docs"


def test_the_kit_says_every_field_rule_and_contract_the_checks_use(docs):
    how, fields = ((docs / f).read_text(encoding="utf-8") for f in ("HOW.md", "FIELDS.md"))
    # (Every field a catalog entry's manifest has is there, but for what Haskap writes itself.)
    for name, f in built_in.EntryManifest.model_fields.items():
        name = f.alias or name
        assert name in manifest.FORBIDDEN or f"\n- {name}: " in fields or name == "schema", name
    for name, why in manifest.FORBIDDEN.items():
        assert f"- {name}: {why}" in fields
    assert "- github: GitHub" in fields and "accounts[].hosts" in fields
    contract = (docs / "reference" / "contract.py").read_text(encoding="utf-8")
    assert "class Outcome" in contract and "def prepare" in contract
    assert {p.name for p in (docs / "reference" / "entries").iterdir()} == set(kit.SHOWN)
    assert "Node: `install: {method: npm-ci}`" in how and "Go, Rust, C" in how
    assert (docs / "source" / "count.py").is_file() and (docs / "entry").is_dir()
    assert folder.digest(docs / "example") == folder.digest(world.EXAMPLE)


@world.needs_sandbox
def test_what_fails_goes_back_with_the_reason_and_what_passes_waits_to_be_added(
        home, docs, monkeypatch, capsys):
    world.with_uv(monkeypatch)

    def broken(entry):
        world.change(entry, "tool/word_count.py", '"report.md"', '"other.md"')

    seen = world.scripted_agent(monkeypatch, writes(broken), writes())
    code, run = world.host_run(home, making.workflow("word-count", "Word count", WHO), docs)
    assert code == 0, capsys.readouterr()
    assert len(seen) == 2 and "Read HOW.md" in seen[0]
    assert "What step check handed on" in seen[1] and "“count” did not finish" in seen[1]
    v = store.view("word-count")
    assert (v.state, v.passed) == ("new", True)
    assert folder.digest(folder.of("word-count")) == folder.digest(world.EXAMPLE)
    assert store.maker(v.record, v.authored) == {"who": "you", "name": ""}
    assert registry.get("custom-word-count") is None        # (Nothing uses it yet.)
    assert store.approve("word-count", v.digest).state == "ready"
    assert registry.why_not(registry.get("custom-word-count")) is None
    last = json.loads((run / "host" / "custom-entry" / "last.json").read_text(encoding="utf-8"))
    assert last["problems"] == []


@world.needs_sandbox
def test_it_ends_plainly_after_the_last_repair_and_puts_nothing_in_the_folder(
        home, docs, monkeypatch, capsys):
    world.with_uv(monkeypatch)

    def names_itself(entry):
        with (entry / "adapter" / "manifest.yaml").open("a", encoding="utf-8") as f:
            f.write("id: claude-code\n")

    seen = world.scripted_agent(monkeypatch, *[writes(names_itself)] * 9)
    code, run = world.host_run(home, making.workflow("word-count", "Word count", WHO), docs)
    status = json.loads((run / "host" / "status.json").read_text(encoding="utf-8"))
    assert code == 1 and status["outcome"] == "target_unmet"
    assert len(seen) == 1 + making.REPAIRS
    assert "says “id”, which Haskap writes itself" in seen[-1] and not folder.of("word-count").exists()


@world.needs_sandbox
def test_a_new_version_leaves_what_the_person_changed_meanwhile(home, monkeypatch, capsys):
    world.with_uv(monkeypatch)
    where = world.put()
    before = world.usable().digest
    kit.write(home / "docs", "Word count", "Say it in capitals.", entry=where)
    assert (home / "docs" / "entry" / "tool" / "word_count.py").is_file()

    def turn(copy, _task):
        with (copy / "entry" / "README.md").open("a", encoding="utf-8") as f:
            f.write("\nMore.\n")
        if edits:
            (where / "README.md").write_text("mine\n", encoding="utf-8")

    edits = False
    world.scripted_agent(monkeypatch, turn)
    wf = making.workflow("word-count", "Word count", WHO, before)
    assert world.host_run(home, wf, home / "docs")[0] == 0
    v = store.view("word-count")
    assert (v.state, v.passed, v.record["approved"]) == ("changed", True, before)
    assert store.difference(v)["changed"] == ["README.md"]
    # The next one meets a folder the person changed while it worked: theirs stays.
    edits = True
    seen = world.scripted_agent(monkeypatch, *[turn] * 5)
    wf = making.workflow("word-count", "Word count", WHO, v.digest)
    assert world.host_run(home, wf, home / "docs", "host-20260101-000001-abcdef")[0] == 1
    assert (where / "README.md").read_text(encoding="utf-8") == "mine\n"
    assert len(seen) == 1           # (Not the agent's to correct: it is not asked again.)


@world.needs_sandbox
def test_one_put_there_by_hand_is_checked_as_it_was_approved(home, monkeypatch, capsys):
    world.with_uv(monkeypatch)
    where = world.put()
    store.approve("word-count", store.view("word-count").digest)
    assert store.view("word-count").state == "unchecked"
    wf = making.check_workflow("word-count", "Word count")
    assert world.host_run(home, wf)[0] == 0
    assert store.view("word-count").state == "ready"
    # One that does not do what it says is never usable, whoever approved it.
    world.change(where, "tool/word_count.py", "found = count(", "found = 1 / 0 or count(")
    store.approve("word-count", store.view("word-count").digest)
    assert world.host_run(home, wf, run_id="host-20260101-000001-abcdef")[0] == 1
    v = store.view("word-count")
    assert v.state == "failed" and v.record["checks"][v.digest]["problems"]
    assert "has not passed" in str(registry.why_not(registry.get("custom-word-count")))


# ------------------------------------------------------------------ whether to offer it

TOOL = "import argparse\n\nif __name__ == '__main__':\n    argparse.ArgumentParser()\n"


@pytest.mark.parametrize(("files", "changed", "main"), [
    ({"csv_to_ical.py": TOOL}, [], "csv_to_ical.py"),
    ({"tools/convert.py": TOOL, "tools/lib/x.py": TOOL}, ["README.md"], "tools/convert.py"),
    ({"go.sh": "#!/bin/sh\necho $1\n"}, [], "go.sh"),
    ({"cli.mjs": "console.log(process.argv[2])\n", "package.json": "{}"}, [], "cli.mjs"),
    ({"main.go": "package main\nfunc main() { println(os.Args[1]) }\n", "go.mod": "x"}, [],
     "main.go"),
    ({"src/main.rs": "fn main() { let a = std::env::args(); }\n", "Cargo.toml": "x"}, [],
     "src/main.rs"),
    ({"server.py": "from mcp.server.fastmcp import FastMCP\n"
                   "if __name__ == '__main__':\n    FastMCP('x').run()\n"}, [], "server.py"),
    ({"csv_to_ical.py": TOOL}, ["src/app.py"], None),           # an edit to the project
    ({"notes.md": "text"}, [], None),                           # nothing to start
    ({"lib.py": "def f():\n    return 1\n"}, [], None),         # a library: nothing starts it
    ({"hello.py": "if __name__ == '__main__':\n    print(1)\n"}, [], None),     # takes nothing in
    ({"tests/test_x.py": TOOL}, [], None),
])
def test_only_a_program_that_takes_something_in_is_offered(tmp_path, files, changed, main):
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    got = making.program_in(tmp_path, {"added": sorted(files), "changed": changed})
    assert (got or {}).get("main") == main


def test_its_name_is_the_program_s_or_the_task_s():
    assert making.name_for("csv_to_ical.py", "x") == "Csv to ical"
    assert making.name_for("main.py", "turn CSV into calendars") == "Turn CSV into calendars"


# ------------------------------------------------------------------ what it is made from

def test_a_program_is_copied_without_links_secrets_or_leftovers(home, tmp_path):
    src = home / "home" / "work" / "tool"
    (src / "__pycache__").mkdir(parents=True)
    for rel in ("main.py", ".env", "server.pem", "__pycache__/x.pyc"):
        (src / rel).write_text("x", encoding="utf-8")
    (src / "out").symlink_to("/etc")
    (src / "passwd").symlink_to("/etc/passwd")
    making.gather(None, {"kind": "folder", "path": str(src)}, tmp_path / "copy")
    assert [p.name for p in (tmp_path / "copy").rglob("*")] == ["main.py"]


def test_a_folder_that_holds_more_than_a_program_is_refused(home, tmp_path):
    from harness import paths

    paths.data_dir().mkdir(parents=True, exist_ok=True)
    for bad in (home / "home", home, paths.data_dir(), "relative", "", home / "none"):
        with pytest.raises(CustomRefused):
            making.gather(None, {"kind": "folder", "path": str(bad)}, tmp_path / "copy")


@pytest.mark.parametrize("url", ["https://example.com/a/b", "github.com/a/b/../../c", "--x/y",
                                 "https://github.com/a/b;rm", "file:///etc", "a", "a/.."])
def test_only_a_github_repository_is_fetched(url):
    with pytest.raises(CustomRefused):
        making.repo_name(url)


def test_a_public_repository_is_fetched_without_running_anything_of_it(home, tmp_path,
                                                                       monkeypatch):
    from tests.host.host_world import git_repo

    git_repo(tmp_path / "gh" / "someone" / "tool", {"main.py": TOOL, "LICENSE": "MIT"})
    monkeypatch.setattr(making, "GITHUB", f"file://{tmp_path}/gh/")
    told = making.gather(None, {"kind": "repo", "url": "https://github.com/someone/tool"},
                         tmp_path / "copy")
    assert "someone/tool" in told and (tmp_path / "copy" / "main.py").is_file()
    assert not (tmp_path / "copy" / ".git").exists()
