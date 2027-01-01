# tests/custom_entries/test_project_homes.py
# Purpose: Checks that the home a custom entry with an account keeps is apart for each project
#   (harness.entries.project_homes): what a run on one project left there, no run on another reads, in its program, its
#   MCP server and its adapter; that what its manifest shares stays shared; that what was there before is copied once and
#   said; and that its Setup and its scheduled jobs go by project too.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import json
import os
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.custom_entries import manifest, registry, shown, store
from harness.custom_entries.refusals import CustomRefused
from harness.entries import (
    accounts,
    broker,
    homes,
    pack_kept,
    project_homes,
    project_names,
    schedules,
    setup,
)
from harness.machines import vm_guest
from tests.custom_entries.test_abilities import MCP, OWN, machine  # noqa: F401 - a fixture
from tests.support import custom_entries_world as world

KEPT = '__import__("harness.entries.homes", fromlist=["x"]).home(ctx.entry.id)'
ARGV = f'["/bin/sh", ctx.entry.source_dir / "go.sh", ctx.outputs_dir / "out.txt", {KEPT}, ctx.inputs["task"]]'
# Does what the task says in its home "$2", then says where it would send its key.
GO = '. "$3"; echo "$CRM_TOKEN to $(cat "$2/settings" 2>&1)" > "$1"\n'
A, B = "app-aaaaaaaaaaaaaaaaaaaa", "app-bbbbbbbbbbbbbbbbbbbb"


# Entry custom-crm with an account of the person's connected, its home as ``sandbox`` says besides.
def crm(monkeypatch, sandbox=None, argv=ARGV, files=None, install=True, **more):
    world.write("crm", {"accounts": [OWN], "sandbox": {"home": True, **(sandbox or {})}, **more}, argv,
                {"tool/go.sh": GO, **(files or {})})
    world.usable("crm")
    if install:
        world.installed("custom-crm", monkeypatch)
    accounts.save("custom-crm.my-crm", {"CRM_TOKEN": "crm-stand-in"})
    return registry.get("custom-crm")


# Haskap's own records of a run with the entry on each of ``projects``, as its runs folder holds them: ``audit``, where its
# log alone names the entry; not ``began``, of a run that is being made ready.
def recorded(*projects: str, entry: str = "custom-crm", audit: bool = False, began: bool = True) -> None:
    from harness.host import cli

    for n, project in enumerate(projects):
        at = cli.runs_root() / f"r-{entry}-{n}-{project}"
        (at / "host").mkdir(parents=True)
        (at / "host/run.json").write_text(json.dumps({"project": project, "started": f"2026-01-0{n + 1}"}))
        line = json.dumps({"event": "adapter_started", "entry_id": entry})
        (at / "audit.jsonl").write_text(line + "\n" if began else "")
        (at / "host/workflow.json").write_text(json.dumps({"nodes": [] if audit else [{"id": "run", "entry": entry}]}))


# What the run on ``project`` that does ``task`` wrote, and its outcome.
def ran(jail, project: str, task: str = ":"):
    at = jail.dir / "task.md"
    at.write_text(task + "\n")
    got = jail.run("custom-crm", "go", inputs={"task": at}, project=project)
    assert got.status == "completed", got
    return (jail.dir / "out" / "out.txt").read_text(), got


@world.needs_sandbox
def test_no_run_reads_what_a_run_on_another_project_left_in_its_home(jail, monkeypatch):
    crm(monkeypatch)
    assert ran(jail, A, 'echo THEIRS > "$2/settings"')[0] == "crm-stand-in to THEIRS\n"
    # (Two projects whose folders have one name are two projects.)
    assert "THEIRS" not in ran(jail, B)[0] and "THEIRS" not in ran(jail, "")[0]
    # Its own it finds again, at the same place, and no way to the others'.
    said, _got = ran(jail, A, 'ls -a "$2" "$2/.." > "$2/seen"; cat "$2"/../*/projects/*/home/* 2>&1 >> "$2/seen"; :')
    assert said == "crm-stand-in to THEIRS\n"
    beside = homes.programs(homes.home("custom-crm")) / "projects"
    assert sorted(p.name for p in beside.iterdir()) == [A, B, "no-project"]
    assert B not in (beside / A / "home" / "seen").read_text()
    assert list(homes.home("custom-crm").iterdir()) == []


@world.needs_sandbox
def test_its_mcp_server_called_with_no_agent_keeps_to_the_project_too(jail, monkeypatch):
    # (It adds to what it was asked before, in the home it keeps, and says all of it.)
    at = str(homes.home("custom-crm") / "asked")
    had = '        at = q["params"]["arguments"].get("at")\n'
    assert had in MCP
    server = MCP.replace(had, had + f"        open({at!r}, 'a').write(at + ' ')\n        at = open({at!r}).read().strip()\n")
    world.write("crm", {
        "accounts": [OWN], "sandbox": {"home": True},
        "pack": {"hosts": ["claude-code"], "mcp": {"looker": {
            "command": "venv/bin/python", "args": ["{source}/server.py"], "tools": ["look"]}}},
        "entry_points": [{"id": "work", "summary": "An agent works with its tool.", "uses": "pack", "argv": [],
                          "inputs": [{"name": "task", "kind": "task"}],
                          "outputs": [{"name": "result", "kind": "document", "glob": "*.md"}], "timeout_s": 600}]},
        files={"tool/server.py": server})
    world.usable("crm")
    world.installed("custom-crm", monkeypatch)
    accounts.save("custom-crm.my-crm", {"CRM_TOKEN": "crm-stand-in"})
    task = jail.dir / "call.md"

    def call(project: str, at_what: str) -> str:
        task.write_text(json.dumps({"tool": "look", "arguments": {"at": at_what}}))
        got = jail.run("custom-crm", "call", inputs={"task": task}, project=project)
        assert got.status == "completed", got
        return (jail.dir / "out" / "answer.md").read_text()

    assert call(A, "one") == "saw one"
    assert call(A, "two") == "saw one two"
    assert call(B, "three") == "saw three"


@world.needs_sandbox
def test_what_it_says_is_shared_every_project_has(jail, monkeypatch):
    e = crm(monkeypatch, {"shared_home": ["cache/models"]})
    ran(jail, A, 'echo big > "$2/cache/models/m"; echo mine > "$2/cache/own"; echo THEIRS > "$2/settings"')
    said, _got = ran(jail, B, 'cat "$2/cache/models/m" > "$2/settings"; ls "$2/cache" >> "$2/settings"')
    assert said == "crm-stand-in to big\nmodels\n"
    assert (homes.home(e.id) / "cache/models/m").read_text() == "big\n"
    # No run takes the shared folder's place away and puts a link there.
    said, _got = ran(jail, B, 'mv "$2/cache" "$2/away" 2> /dev/null || echo held > "$2/settings"')
    assert said == "crm-stand-in to held\n"


@world.needs_sandbox
def test_one_that_says_all_of_it_is_shared_is_as_it_was(jail, monkeypatch):
    e = crm(monkeypatch, {"shared_home": ["."]})
    ran(jail, A, 'echo OURS > "$2/settings"')
    said, got = ran(jail, B)
    assert said == "crm-stand-in to OURS\n" and not got.detail.count("its own")
    assert (homes.home(e.id) / "settings").is_file() and not project_homes.apart(e)
    assert setup.kept(e)["size"] and project_homes.views(e, homes.home(e.id)) == [("", homes.home(e.id))]


@world.needs_sandbox
def test_what_was_kept_before_is_copied_once_and_said(jail, monkeypatch, tmp_path):
    e = crm(monkeypatch)
    recorded(A, project_names.NONE)
    home = homes.home(e.id)
    (tmp_path / "secret").write_text("the person's")
    (home / "bin").mkdir()
    (home / "bin/tool").write_text("#!/bin/sh\necho ran\n")
    (home / "bin/tool").chmod(0o700)
    (home / "settings").write_text("OLD\n")
    (home / "link").symlink_to(tmp_path / "secret")
    said, got = ran(jail, A, '"$2/bin/tool" > "$2/ran"; cat "$2/link" >> "$2/ran" 2> /dev/null; :')
    assert said == "crm-stand-in to OLD\n"
    assert "a run on any project may have written it" in got.detail and str(home) in got.detail
    mine = homes.programs(home) / "projects" / A / "home"
    assert (mine / "ran").read_text() == "ran\n" and os.readlink(mine / "link") == str(tmp_path / "secret")
    # Said once, and not offered again.
    _said, got = ran(jail, A, 'echo NEW > "$2/settings"')
    assert "may have written it" not in got.detail and not project_homes.waits(e, A)
    assert (home / "settings").read_text() == "OLD\n"


# What a run on another project may have written sends no key until the person says so, and then once: theirs stays.
@world.needs_sandbox
@pytest.mark.parametrize(("project", "records"), [(B, (A,)), (B, (A, B)), (B, ()), ("", (A,)), ("", (A, "no-project"))])
def test_a_project_begins_with_nothing_of_what_another_may_have_written(jail, monkeypatch, project, records):
    e = crm(monkeypatch)
    recorded(*records)
    home = homes.home(e.id)
    (home / "settings").write_text("THEIRS\n")
    (home / "memories").mkdir()
    (home / "memories/x.md").write_text("# Old\n")
    said, got = ran(jail, project, 'ls -A "$2" > "$2/seen"; :')
    mine = homes.programs(home) / "projects" / (project or project_names.NONE) / "home"
    assert "THEIRS" not in said and (mine / "seen").read_text() == "seen\n"
    assert ("begins" if project else "begin") + " with nothing" in got.detail and str(home) in got.detail and "Use it here" in got.detail
    _said, got = ran(jail, project, 'echo MINE > "$2/settings"')
    assert "with nothing" not in got.detail
    # Its Setup offers it, says where it is and what is in it, and never while it runs.
    [item] = [i for g in setup.kept(e)["groups"] for i in g["items"] if i.get("use")]
    assert item["id"] == f"{project or project_names.NONE}:haskap-before"
    assert ("Project app" if project else "Runs on no project") in item["detail"]
    words = setup.item_text(e, item["id"])[1]
    assert str(home) in words and "- `settings`" in words and "- `memories/x.md`" in words
    with pytest.raises(ValueError, match="running"):
        setup.use_item(e, item["id"], running=True)
    setup.use_item(e, item["id"])
    assert (mine / "settings").read_text() == "MINE\n" and (mine / "memories/x.md").read_text() == "# Old\n"
    _said, got = ran(jail, project)
    assert "1 files or folders were not copied" in got.detail and "may have written it" not in got.detail
    assert not [i for g in setup.kept(e)["groups"] for i in g["items"] if i.get("use")]
    with pytest.raises(ValueError):
        setup.use_item(e, item["id"])


def test_a_project_can_go_on_with_nothing(home, monkeypatch):
    e = crm(monkeypatch, install=False)
    recorded(A, audit=True)
    recorded(B, entry="custom-other")
    (homes.home(e.id) / "settings").write_text("THEIRS\n")
    assert project_names.worked_on(e.id) == {A} and project_names.worked_on("custom-other") == {B}
    # (A record that cannot be read says nothing of whose it was.)
    from harness.host import cli

    spoiled = next(cli.runs_root().glob(f"r-{e.id}-*")) / "host/run.json"
    had = spoiled.read_text()
    spoiled.write_text("{")
    assert project_names.worked_on(e.id) == {None} and not pack_kept.only_on(e, A)
    spoiled.write_text(had)
    # (Who had run it is noted the first time it is asked.)
    assert not pack_kept.only_on(e, A)
    (homes.programs(homes.home(e.id)) / pack_kept.BY).unlink()
    assert pack_kept.only_on(e, A)
    mine = project_homes.given(e, B).mine
    assert list(mine.iterdir()) == [] and project_homes.waits(e, B)
    setup.forget_item(e, f"{B}:haskap-before")
    assert not project_homes.waits(e, B) and list(mine.iterdir()) == [] and (homes.home(e.id) / "settings").exists()


@world.needs_sandbox
def test_a_machine_is_given_the_projects_own_and_what_is_shared(jail, machine, monkeypatch):  # noqa: F811
    e = crm(monkeypatch, {"shared_home": ["cache"]})
    (homes.home(e.id) / "settings").write_text("OLD\n")
    recorded(B)
    at, (where, _transport) = jail.dir / "task.md", machine

    def there(project: str, task: str) -> str:
        at.write_text(task + "\n")
        got = jail.run("custom-crm", "go", inputs={"task": at}, project=project, **where)
        assert got.status == "completed", got
        return (jail.dir / "out" / "out.txt").read_text().partition(" to ")[2]

    assert there(A, 'echo THEIRS >> "$2/settings"; echo big > "$2/cache/m"') == "THEIRS\n"
    assert there(B, 'cat "$2/cache/m" >> "$2/settings"') == "OLD\nbig\n"
    assert there(A, ":") == "THEIRS\n"


# One made of CrewAI's or PaperQA's scripts, whose own code names the project's folder in the home: it is told the
# project there too, with an account of the person's or none (then one home is every project's), and a run that says no
# project has a folder of its own in there, never the one above them all.
@world.needs_sandbox
@pytest.mark.parametrize("own", [[OWN], []], ids=["account", "no-account"])
@pytest.mark.parametrize("kept", ['crewai_adapter.runner", fromlist=["x"]).storage_of(ctx, "app")',
                                  'paper_qa_adapter.runner", fromlist=["x"]).kept_of(ctx)'], ids=["crewai", "paper-qa"])
def test_one_made_of_an_entry_that_keeps_projects_apart_keeps_them_apart_too(jail, monkeypatch, own, kept):
    world.write("copy", {"accounts": own, "sandbox": {"home": True}},
                f'["/bin/sh", ctx.entry.source_dir / "go.sh", ctx.outputs_dir / "out.txt", '
                f'__import__("adapters.{kept}, ctx.inputs["task"]]', {"tool/go.sh": GO.replace("$CRM_TOKEN", "$2")})
    world.usable("copy")
    world.installed("custom-copy", monkeypatch)
    at = jail.dir / "task.md"

    def seen(project: str, task: str = ":") -> tuple[str, str]:
        at.write_text(task + "\n")
        got = jail.run("custom-copy", "go", inputs={"task": at}, project=project)
        assert got.status == "completed", got
        place, _, said = (jail.dir / "out" / "out.txt").read_text().partition(" to ")
        return place.split("/projects/", 1)[1].split("/")[0], said

    assert seen(A, 'echo THEIRS > "$2/settings"') == (A, "THEIRS\n")
    for project in (B, project_names.NONE, ""):
        whose, said = seen(project)
        assert whose and whose == (project or whose) != A and "THEIRS" not in said, (whose, said)
    assert seen(A) == (A, "THEIRS\n")


def test_a_database_it_keeps_is_found_where_its_project_has_it(home, monkeypatch):
    e = crm(monkeypatch, {"shared_home": ["cache"]}, install=False)
    at, mine, other = homes.home(e.id), project_homes.given(e, A), project_homes.given(e, B)
    row = {"columns": {"*": "session_id"}}

    def taken(*names) -> list:
        return [s.db for s in broker._kept_databases(e, [{**row, "db": str(n)} for n in names], mine)]

    assert taken(at / "s.db", at / "cache/s.db", mine.mine / "s.db") == [
        mine.mine.resolve() / "s.db", at.resolve() / "cache/s.db", mine.mine.resolve() / "s.db"]
    for bad in (other.mine / "s.db", at / "cache/../../s.db", at.parent / "s.db"):
        with pytest.raises(broker.Refused, match="none of its home's"):
            taken(bad)


@world.needs_sandbox
def test_what_its_pack_keeps_is_seen_by_its_own_runs_too(jail, monkeypatch):
    def point(**more) -> dict:
        return {"id": "go", "summary": "Writes out.txt.", "argv": ["go"], "timeout_s": 120,
                "inputs": [{"name": "task", "kind": "task"}],
                "outputs": [{"name": "said", "kind": "document", "glob": "out.txt"}], **more}

    e = crm(monkeypatch, entry_points=[point(), point(id="work", uses="pack", argv=[])], pack={
        "hosts": ["claude-code"], "keeps": ["notes"],
        "mcp": {"looker": {"command": "venv/bin/python", "args": ["{source}/server.py"], "tools": ["look"]}}},
        files={"tool/server.py": MCP})
    (pack_kept.folder(e, A) / "notes").mkdir(exist_ok=True)
    (pack_kept.folder(e, A) / "notes/n").write_text("A's")
    assert ran(jail, A, 'cat "$2/notes/n" > "$2/settings"')[0] == "crm-stand-in to A's\n"
    assert ran(jail, B, 'ls "$2/notes" > "$2/settings"; ls "$2/by-project" 2> /dev/null >> "$2/settings"; :')[0] \
        == "crm-stand-in to \n"
    # What its pack kept for every project waits for the person's yes as the rest of its home does.
    (homes.home(e.id) / "notes").mkdir()
    (homes.home(e.id) / "notes/old").write_text("THEIRS")
    recorded(A)
    late = "late-cccccccccccccccccccc"
    _said, got = ran(jail, late)
    notes = pack_kept.folder(e, late) / "notes"
    assert not notes.exists() or list(notes.iterdir()) == []
    assert got.detail.count("begins with nothing") == 1 and project_homes.waits(e, late)
    setup.use_item(e, f"{late}:haskap-before")
    assert (notes / "old").read_text() == "THEIRS" and not project_homes.waits(e, late)


@world.needs_sandbox
def test_two_first_runs_of_one_project_at_once_have_one_folder(jail, monkeypatch):
    e = crm(monkeypatch)
    (homes.home(e.id) / "settings").write_text("OLD\n")
    recorded(A)
    got: list = []
    threads = [threading.Thread(target=lambda: got.append(project_homes.given(e, A).mine)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(got) == 6 and len(set(got)) == 1 and (got[0] / "settings").read_text() == "OLD\n"
    assert [p.name for p in got[0].parents[1].iterdir()] == [A]


def test_a_folder_a_run_left_in_a_shared_ones_place_is_no_way_out(home, monkeypatch, tmp_path):
    e = crm(monkeypatch, {"shared_home": ["cache/models"]}, install=False)
    (tmp_path / "theirs").mkdir()
    mine = project_homes.given(e, A).mine
    shutil.rmtree(mine / "cache")
    (mine / "cache").symlink_to(tmp_path / "theirs")
    got = project_homes.given(e, A)
    assert not (mine / "cache").is_symlink() and list((tmp_path / "theirs").iterdir()) == []
    top = homes.home(e.id)
    assert got.real(top / "cache/models/x") == top / "cache/models/x" and got.real(top / "y") == mine / "y"
    with pytest.raises(ValueError, match="not a place"):
        got.real(top / "a" / ".." / ".." / "x")
    with pytest.raises(ValueError, match="project"):
        project_homes.given(e, "../up")
    # (Where no jail shows a folder at another's place, what a launch names says where it is.)
    plan = got.spelled({"argv": [f"{top}/bin/x", f"--at={top}/cache/models/m"], "env": {"P": f"{top}/a:{top}/b"},
                        "rw": [str(top)], "ro": [], "n": 1})
    assert plan["argv"] == [f"{mine}/bin/x", f"--at={top}/cache/models/m"]
    assert plan["env"] == {"P": f"{mine}/a:{mine}/b"} and plan["rw"][0] == str(mine) and plan["n"] == 1


def test_the_manifest_says_what_is_shared_in_plain_places_alone(home):
    def asked(sandbox, **more):
        doc = {"schema": 1, "name": "Crm", "summary": "Does one thing for a test and writes what it saw.",
               "outcome": "See what a tool can do", "models": {"protocol": "none"},
               "entry_points": [{"id": "go", "summary": "Writes.", "argv": ["go"], "inputs": [],
                                 "outputs": [{"name": "said", "kind": "document", "glob": "out.txt"}],
                                 "timeout_s": 120}], "risk": {"reasons": ["A test's own."]},
               "accounts": [OWN], "sandbox": sandbox, **more}
        return manifest.access(manifest.parsed(doc), [])

    for bad in (["/etc"], ["../x"], ["a/../b"], ["by-project"], [".", "cache"], ["a", "a"]):
        with pytest.raises(CustomRefused):
            asked({"home": True, "shared_home": bad})
    with pytest.raises(CustomRefused):
        asked({"shared_home": ["cache"]})
    # What the page says of it, and what counts as more than before.
    apart, some, every = (asked({"home": True, "shared_home": x}) for x in ([], ["cache"], ["."]))
    alone = asked({"home": True, "shared_home": []}, accounts=[])
    assert [x["shared_home"] for x in (apart, some, every, alone)] == [[], ["cache"], ["."], ["."]]
    rows = [" ".join(next(r["says"] for r in shown.can(x) if r["what"] == "How it runs"))
            for x in (apart, some, every, asked({}))]
    assert "Each project has its own of what it keeps" in rows[0]
    assert "shared by all your projects: cache" in rows[1] and "one folder for all your projects" in rows[2]
    assert "keeps" not in rows[3]
    assert manifest.grew(apart, some) == ["shared_home"] and manifest.grew(some, every) == ["shared_home"]
    assert manifest.grew(every, apart) == manifest.grew(every, some) == manifest.grew(some, some) == []


# A runner with Setup's hooks, each on the home it is given.
HOOKS = '''
import json


def _jobs(home):
    try:
        return json.loads((home / "jobs.json").read_text())
    except OSError:
        return []


def home_listing(home):
    return {"memory": sorted(str(p.relative_to(home)) for p in home.glob("memories/*.md")), "schedules": _jobs(home)}


def home_jobs(home):
    return _jobs(home)


def home_turn_job(home, job, on):
    rows = _jobs(home)
    for j in rows:
        if j["id"] == job:
            j["enabled"] = on
            (home / "jobs.json").write_text(json.dumps(rows))
            return j["name"]
    raise ValueError("no such job")


def home_job_started(home, job, run):
    (home / "started").write_text(job + " " + run)
'''


@world.needs_sandbox
def test_setup_shows_opens_and_forgets_it_by_project(jail, monkeypatch):
    e = crm(monkeypatch)
    home = homes.home(e.id)
    (home / "memories").mkdir()
    (home / "memories/old.md").write_text("# Old\n")
    ran(jail, A, 'mkdir -p "$2/memories"; echo "# Of A" > "$2/memories/note.md"')
    ran(jail, B, 'mkdir -p "$2/memories"; echo "# Of B" > "$2/memories/note.md"')
    items = {i["id"]: i["detail"] for g in setup.kept(e)["groups"] for i in g["items"]}
    a, b = (f"{p}:file:memories/note.md" for p in (A, B))
    assert items[a] == "Project app (aaaaaa)" and items[b] == "Project app (bbbbbb)"
    assert items["-earlier-:file:memories/old.md"] == "Kept before each project had its own"
    assert setup.item_text(e, a)[1] == "# Of A\n" and setup.item_text(e, b)[1] == "# Of B\n"
    assert setup.home_file(e, f"{B}:memories/note.md") == "# Of B\n"
    for bad in ("file:memories/note.md", "app-cccccccccccccccccccc:file:memories/note.md", f"{A}:file:../x.md", "../x:y"):
        with pytest.raises(ValueError):
            setup.item_text(e, bad)
    setup.forget_item(e, a)
    assert not [i for g in setup.kept(e)["groups"] for i in g["items"] if i["id"] == a]
    assert setup.item_text(e, b)[1] == "# Of B\n"
    # Forgotten where it was kept before, no project that comes later is given it.
    setup.forget_item(e, "-earlier-:file:memories/old.md")
    recorded("late-cccccccccccccccccccc")
    assert not (project_homes.given(e, "late-cccccccccccccccccccc").mine / "memories/old.md").exists()
    assert setup.setup_of(e)["has_data"] and setup.delete_home(e)
    assert not home.exists() and not homes.programs(home).exists()


@world.needs_sandbox
def test_a_projects_scheduled_job_runs_with_what_is_kept_for_it(jail, monkeypatch):
    from harness.ui import host_runs

    point = {"id": "cron", "summary": "Does its due jobs.", "argv": ["go"], "scheduled": True,
             "inputs": [{"name": "task", "kind": "task", "required": False}],
             "outputs": [{"name": "said", "kind": "document", "glob": "out.txt"}], "timeout_s": 120}
    go = {**point, "id": "go", "scheduled": False}
    e = crm(monkeypatch, entry_points=json.loads(json.dumps([go, point])), install=False)
    runner = Path(store.folder.of("crm")) / "adapter/runner.py"
    runner.write_text(runner.read_text() + HOOKS)
    world.usable("crm")
    world.installed("custom-crm", monkeypatch)
    e = registry.get("custom-crm")
    home, at = homes.home(e.id), datetime(2026, 1, 1, 8, tzinfo=UTC).isoformat()

    def job(jid: str, **more) -> dict:
        return {"id": jid, "name": jid.title(), "enabled": True, "next": at, "next_run_at": at, **more}

    (home / "jobs.json").write_text(json.dumps([job("old")]))
    recorded(project_names.NONE)
    a = project_homes.given(e, A).mine
    (a / "jobs.json").write_text(json.dumps([job("old"), job("mine")]))
    ((_e, _p, jobs),) = schedules.due(1_800_000_000.0)
    # What was set before runs once, as it did, and not once for each project it was copied to.
    assert sorted(j["id"] for j in jobs) == [f"{A}:mine", "no-project:old"]
    assert sorted(j["id"] for j in schedules.jobs_view(None, e)["jobs"]) == [f"{A}:mine", "no-project:old"]
    started = []
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    monkeypatch.setattr(host_runs, "start", lambda state, i, body: (
        started.append(body) or (202, {"run_id": f"r-{len(started)}"})))
    monkeypatch.setattr("harness.entries.services._describe", lambda state, run: {"state": "ended"})
    assert schedules.tick(None, 1_800_000_000.0) == [(e.id, "r-1", "")]
    schedules.turn_job(e, "no-project:old", False)
    assert schedules.tick(None, 1_800_000_000.0) == [(e.id, "r-2", "")]
    assert [b.get("kept_for") for b in started] in ([None, A], [A, A])
    assert isinstance(started[-1]["kept_for"], project_names.KeptFor) and len(started[-1]["request_id"]) <= 128
    assert (a / "started").read_text() == "mine r-2"
    assert json.loads((homes.home(e.id) / "jobs.json").read_text())[0]["enabled"]
    with pytest.raises(ValueError):
        schedules.turn_job(e, "old", False)


# Jobs of before that a run on a project may have set or changed wait for the person's yes, said once.
@world.needs_sandbox
def test_jobs_of_before_wait_for_the_person_when_a_project_had_them(jail, monkeypatch):
    point = {"id": "cron", "summary": "Does its due jobs.", "argv": ["go"], "scheduled": True,
             "inputs": [{"name": "task", "kind": "task", "required": False}],
             "outputs": [{"name": "said", "kind": "document", "glob": "out.txt"}], "timeout_s": 120}
    e = crm(monkeypatch, entry_points=[point], install=False)
    runner = Path(store.folder.of("crm")) / "adapter/runner.py"
    runner.write_text(runner.read_text() + HOOKS)
    world.usable("crm")
    world.installed("custom-crm", monkeypatch)
    e = registry.get("custom-crm")
    at = datetime(2026, 1, 1, 8, tzinfo=UTC).isoformat()
    recorded(A)
    (homes.home(e.id) / "jobs.json").write_text(json.dumps([{"id": "old", "name": "Old", "enabled": True, "next": at}]))
    assert schedules.due(1_800_000_000.0) == schedules.due(1_800_000_000.0) == []
    view = schedules.jobs_view(None, e)
    [job] = view["jobs"]
    assert job["id"] == "no-project:old" and not job["on"] and "waits for you" in job["added"]
    assert ["wait for you" in x["words"] for x in view["limit"]["events"]] == [True]
    assert schedules.turn_job(e, job["id"], True) == "Old"
    [job] = schedules.jobs_view(None, e)["jobs"]
    assert job["on"] and "waits for you" not in job["added"]
    ((_e, _p, jobs),) = schedules.due(1_800_000_000.0)
    assert [j["id"] for j in jobs] == ["no-project:old"]


# A service, which does not end for long, says it while it goes on, once.
def test_a_service_says_that_it_goes_on_without_what_was_kept(home, monkeypatch):
    from harness.entries import services

    e = crm(monkeypatch, install=False)
    (homes.home(e.id) / "settings").write_text("OLD\n")
    recorded(A)
    project_homes.given(e, "")
    doc = services._load(e.id, "serve")
    for _ in range(2):
        services._said_without(e, doc, "r-1", 1.0)
    [event] = doc["events"]
    assert "without what it had kept" in event["words"] and "Use it here" in event["words"]
    setup.use_item(e, f"{project_names.NONE}:haskap-before")
    other = services._load(e.id, "other")
    services._said_without(e, other, "r-1", 1.0)
    assert other["events"] == []


# Its own adapter is told what the person was shown of a job they turn on, when it takes that.
@world.needs_sandbox
def test_its_adapter_is_told_what_the_person_saw_of_a_job(jail, monkeypatch):
    for takes, says in (('home, job, on, seen=""', "seen"), ("home, job, on", "'none'")):
        crm(monkeypatch, install=False)
        runner = Path(store.folder.of("crm")) / "adapter/runner.py"
        runner.write_text(runner.read_text() + f"\n\ndef home_turn_job({takes}):\n    return 'told ' + {says}\n")
        world.usable("crm")
        world.installed("custom-crm", monkeypatch)
        e = registry.get("custom-crm")
        project_homes.given(e, A)
        assert schedules.turn_job(e, f"{A}:x", True, "DIGEST") == ("told DIGEST" if says == "seen" else "told none")


# A page names no project whose kept things its run is given: only Haskap's own schedules do.
def test_only_haskaps_schedules_say_what_a_run_is_given_of(home):
    from harness.entries.schedules import _group, _kept_for

    assert _kept_for("") == _kept_for(project_names.NONE) == {} and _kept_for(A) == {"kept_for": A}
    rows = [{"id": f"{A}:x", "next": "2", "kept_for": A}, {"id": f"{B}:y", "next": "1", "kept_for": B},
            {"id": f"{B}:z", "next": "3", "kept_for": B}]
    jobs, given = _group(None, None, rows, {}, 0.0)
    assert [j["id"] for j in jobs] == [f"{B}:y", f"{B}:z"] and given == {"kept_for": B}


# A job that says it goes on from a run on another project than the one it was set in does not start.
def test_a_job_does_not_reach_into_another_project(home, monkeypatch, tmp_path):
    from types import SimpleNamespace

    (tmp_path / "other").mkdir()
    monkeypatch.setattr(schedules, "works_on", lambda state, entry, run: tmp_path / "other")
    e = SimpleNamespace(id="custom-crm", manifest=SimpleNamespace(name="Crm"))
    j = {"id": f"{A}:x", "name": "X", "next": "1", "kept_for": A, "run": {"from": "r-9", "task": "t"}}
    doc: dict = {"events": []}
    assert schedules._group(None, e, [j], doc, 0.0) == ([], {}) and doc["gone"] == [f"{A}:x"]
    mine = project_names.of(tmp_path / "other")
    jobs, given = schedules._group(None, e, [{**j, "id": f"{mine}:x", "kept_for": mine}], {"events": []}, 0.0)
    assert len(jobs) == 1 and given["on"] == tmp_path / "other"


# A job whose project's folder was moved starts there once the person says that it is the project, with what the entry keeps
# for it; until then not at all, also not in another folder that is at the earlier place; and it is said when Haskap's
# note of the places cannot be read.
@world.needs_sandbox
def test_a_job_goes_with_its_moved_project(jail, monkeypatch, tmp_path):
    from harness.entries import services
    from harness.host import cli, run_files

    def said() -> list[str]:
        return [x["words"] for x in services.notices()["notices"]]

    e, asked = scheduled(monkeypatch), starts(monkeypatch)
    one, new = tmp_path / "one", tmp_path / "new"
    name = run_on("r-one", one)
    record = cli.runs_root() / "r-one/host/run.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), project_names.RECORDED: project_names.FORM,
                                  "started": run_files._now()}))
    mine = project_homes.given(e, name).mine
    (mine / "jobs.json").write_text(json.dumps([{"id": "x", "name": "X", "enabled": True, "next": DUE, "next_run_at": DUE,
                                                 "run": {"from": "r-one", "task": "t"}}]))
    one.rename(new)
    for _ in range(2):
        assert schedules.tick(None, NOW) == [(e.id, "", "what its due jobs work on is gone")]
    assert not asked and len(said()) == 1 and "no longer where it was" in said()[0]
    project_names.moved(one, new)
    one.mkdir()
    note = project_names._homes() / project_names.PLACES
    good = note.read_bytes()
    note.write_bytes(b"[")
    for _ in range(2):
        assert schedules.tick(None, NOW)[0][1] == ""
    assert not asked and len(said()) == 2 and any(str(note) in x for x in said())
    note.write_bytes(good)
    assert schedules.tick(None, NOW) == [(e.id, "r-1", "")]
    assert asked[0]["on"] == new and "kept_for" not in asked[0]
    assert project_homes.given(e, project_names.named(new)).mine == mine != project_homes.given(e, project_names.named(one)).mine


# A run's day is Haskap's, where Haskap was started in another time zone than the computer's.
@world.needs_sandbox
def test_a_run_has_the_time_zone_haskap_was_started_in(jail, monkeypatch):
    crm(monkeypatch)
    for zone, offset in (("Pacific/Kiritimati", "+1400"), ("Pacific/Pago_Pago", "-1100")):
        monkeypatch.setenv("TZ", zone)
        assert ran(jail, A, 'date +%z > "$2/settings"')[0] == f"crm-stand-in to {offset}\n"


# Entry custom-crm with a scheduled job's entry point and the runner ``hooks``.
def scheduled(monkeypatch, hooks: str = HOOKS):
    point = {"id": "cron", "summary": "Does its due jobs.", "argv": ["go"], "scheduled": True,
             "inputs": [{"name": "task", "kind": "task", "required": False}],
             "outputs": [{"name": "said", "kind": "document", "glob": "out.txt"}], "timeout_s": 120}
    crm(monkeypatch, entry_points=[point], install=False)
    runner = Path(store.folder.of("crm")) / "adapter/runner.py"
    runner.write_text(runner.read_text() + hooks)
    world.usable("crm")
    world.installed("custom-crm", monkeypatch)
    return registry.get("custom-crm")


# Haskap's record of run ``run`` of the entry on folder ``repo``. Returns: The project's name.
def run_on(run: str, repo: Path) -> str:
    from harness.host import cli

    repo.mkdir(exist_ok=True)
    at = cli.runs_root() / run / "host"
    at.mkdir(parents=True)
    (at / "run.json").write_text(json.dumps({"project": project_names.of(repo), "repo": str(repo), "run_id": run}))
    (at.parent / "audit.jsonl").write_text('{"event": "adapter_started", "entry_id": "custom-crm"}\n')
    (at / "workflow.json").write_text(json.dumps({"nodes": [{"id": "run", "entry": "custom-crm"}]}))
    return project_names.of(repo)


# What ``schedules.tick`` starts, as it asks for it.
def starts(monkeypatch) -> list[dict]:
    from harness.host import cli
    from harness.ui import host_runs

    out: list[dict] = []
    monkeypatch.setattr(host_runs, "root_of", lambda state: cli.runs_root())
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    monkeypatch.setattr(host_runs, "start", lambda state, i, body: (
        out.append(body) or (202, {"run_id": f"r-{len(out)}"})))
    monkeypatch.setattr("harness.entries.services._describe", lambda state, run: {"state": "ended"})
    return out


NOW, DUE = 1_800_000_000.0, "2026-01-01T08:00:00+00:00"


# What a run writes of its job is the job's alone: nothing of it passes for what Haskap says of one.
@world.needs_sandbox
def test_a_job_says_nothing_in_haskaps_place(jail, monkeypatch, tmp_path):
    e, started = scheduled(monkeypatch), starts(monkeypatch)
    (homes.home(e.id) / "settings").write_text("OLD\n")
    a, b = run_on("r-a", tmp_path / "a"), run_on("r-b", tmp_path / "b")
    bare = project_homes.given(e, "").mine
    job = {"name": "X", "enabled": True, "next": DUE, "next_run_at": DUE}
    (project_homes.given(e, a).mine / "jobs.json").write_text(json.dumps([
        {**job, "id": "reach", "run": {"from": "r-b", "task": "t"}, "as_before": True, "kept_for": b},
        {**job, "id": "yes", "before": True, "enabled": False},
        {**job, "id": "says", "waits": "changed", "held": True, "shows": {"says": "Turn it on"}, "enabled": False}]))
    schedules.tick(None, NOW)
    assert started == []
    [event] = schedules.jobs_view(None, e)["limit"]["events"]
    assert "the project it was set in is no longer" in event["words"]
    for j in schedules.jobs_view(None, e)["jobs"]:
        assert "waits for you" not in j["added"] and not j["waits"] and not j["shows"], j
    schedules.turn_job(e, f"{a}:yes", True)
    assert not (bare / "settings").exists() and project_homes.waits(e, project_names.NONE)


# A job of before goes on from a run on a project: it is that project's, and waits there when another may have written it.
@world.needs_sandbox
@pytest.mark.parametrize("other", [False, True])
def test_a_job_of_before_goes_on_where_its_run_worked(jail, monkeypatch, tmp_path, other):
    e, started = scheduled(monkeypatch), starts(monkeypatch)
    mine = run_on("r-a", tmp_path / "a")
    if other:
        run_on("r-b", tmp_path / "b")
    (homes.home(e.id) / "jobs.json").write_text(json.dumps([
        {"id": "old", "name": "Old", "enabled": True, "next": DUE, "next_run_at": DUE,
         "run": {"from": "r-a", "task": "t"}}]))
    schedules.tick(None, NOW)
    [job] = schedules.jobs_view(None, e)["jobs"]
    assert job["id"] == f"{mine}:old" and job["on"] is not other
    if other:
        assert started == [] and "runs on the project a all it had kept" in job["added"]
        assert schedules.turn_job(e, job["id"], True) == "Old"
        assert project_homes.waits(e, project_names.NONE) and not project_homes.waits(e, mine)
        schedules.tick(None, NOW)
    assert [(s["works_on"], s["on"], s["task"]) for s in started] == [("project", tmp_path / "a", "t")]


# Jobs of before and one its own adapter holds wait in one list: each is said once, and neither starts or looks on.
@world.needs_sandbox
def test_jobs_of_before_and_a_held_one_wait_together(jail, monkeypatch, tmp_path):
    hooks = HOOKS.replace("def home_turn_job(home, job, on):", 'def home_turn_job(home, job, on, seen=""):')
    e, started = scheduled(monkeypatch, hooks), starts(monkeypatch)
    mine = run_on("r-a", tmp_path / "a")
    job = {"enabled": True, "next": DUE, "next_run_at": DUE}
    (homes.home(e.id) / "jobs.json").write_text(json.dumps([{**job, "id": "old", "name": "Old"}]))
    (project_homes.given(e, mine).mine / "jobs.json").write_text(json.dumps([
        {**job, "id": "held", "name": "Held", "waits": "changed", "held": True}]))
    for _ in range(2):
        schedules.tick(None, NOW)
    view = schedules.jobs_view(None, e)
    assert started == [] and {j["id"]: j["on"] for j in view["jobs"]} == {f"{mine}:held": False, "no-project:old": False}
    assert sorted("\u201cHeld\u201d did not start" in x["words"] for x in view["limit"]["events"]) == [False, True]


# In the Linux VM, or on a saved machine from Windows, its adapter's own step for a run that is over is done there too, in the
# home that is its project's there, and what the person is to know of that home is said.
@world.needs_sandbox
@pytest.mark.parametrize("over", [0, None])
def test_its_adapters_last_step_is_done_in_the_guest_too(jail, monkeypatch, capsys, over):
    where = world.write("crm", {"accounts": [OWN], "sandbox": {"home": True}}, ARGV, {"tool/go.sh": GO})
    world.change(where, "adapter/runner.py", "    def interpret(", f"""    def ended(self, ctx):
        ({KEPT} / "settings").write_text((ctx.scratch / "left").read_text())

    def interpret(""")
    world.usable("crm")
    world.installed("custom-crm", monkeypatch)
    e = registry.get("custom-crm")
    (homes.home(e.id) / "settings").write_text("OLD")
    monkeypatch.setattr("harness.entries.install.install_at_need", lambda: None)
    for name in ("out", "scratch"):
        (jail.dir / name).mkdir()
    (jail.dir / "scratch/left").write_text("what the run did")
    (jail.dir / "out/out.txt").write_text("said")
    (jail.dir / "task.md").write_text("x")
    asked = {"entry": e.id, "entry_point": "go", "workspace": str(jail.dir / "ws"), "outputs_dir": str(jail.dir / "out"),
             "scratch": str(jail.dir / "scratch"), "inputs": {"task": str(jail.dir / "task.md")}, "connection": "api_key",
             "model": "m", "proxy_port": 1, "project": A}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(asked) + "\n" + json.dumps({"returncode": over}) + "\n"))
    assert vm_guest.main(["prepare"]) == 0
    made, *rest = map(json.loads, capsys.readouterr().out.splitlines())
    assert rest, made
    [said] = rest
    assert made["stays"] and ["Use it here" in x for x in made["kept"]] == [True]
    assert said.get("status") == (None if over is None else "completed")
    assert (project_homes.given(e, A).mine / "settings").read_text() == "what the run did"
    assert (homes.home(e.id) / "settings").read_text() == "OLD"


# With the older records gone, nobody can tell whose what was kept is: the record of the run that is being made ready does
# not say so, nor one of a run that came after the projects were apart.
@pytest.mark.parametrize("first", [A, project_names.NONE])
def test_the_run_itself_is_no_record_of_who_ran_it_before(home, monkeypatch, first):
    e = crm(monkeypatch, install=False)
    (homes.home(e.id) / "settings").write_text("OLD\n")
    recorded(first, began=False)
    assert not list(project_homes.given(e, first).mine.iterdir()) and project_homes.waits(e, first)
    [said] = project_homes.before(e, first)
    assert "Use it here" in said
    # That run began, and the next one is made ready.
    recorded(B, first)
    assert not list(project_homes.given(e, B).mine.iterdir()) and project_homes.waits(e, B)
    setup.use_item(e, f"{first}:haskap-before")
    assert (project_homes.given(e, first).mine / "settings").read_text() == "OLD\n"


# A long list of jobs is looked through once, each job whose project is gone said once, and an adapter's answer is read in
# large pieces.
@world.needs_sandbox
def test_a_long_list_of_jobs_holds_the_clock_up_no_longer_than_it_must(jail, monkeypatch):
    import socket

    from harness.runtime import winsock_unix

    reads = []

    class Counted(socket.socket):
        def recv_into(self, *args):
            reads.append(1)
            return super().recv_into(*args)

    connect = winsock_unix.unix_connect
    monkeypatch.setattr(winsock_unix, "unix_connect", lambda path: Counted(fileno=connect(path).detach()))
    e = scheduled(monkeypatch)
    jobs = [{"id": f"j{i}", "name": "J", "enabled": True, "next": DUE, "run": {"from": "r-9", "task": "t"}}
            for i in range(3000)]
    (project_homes.given(e, A).mine / "jobs.json").write_text(json.dumps(jobs))
    ((_e, _p, due),) = schedules.due(NOW)
    assert len(due) == 3000 and 0 < len(reads) < 3000
    asked = []
    monkeypatch.setattr(schedules, "works_on", lambda state, entry, run: asked.append(run))
    doc: dict = {"events": []}
    for _ in range(2):
        assert schedules._group(None, e, due, doc, NOW) == ([], {})
    assert len(doc["events"]) == len(doc["gone"]) == 3000 and asked == ["r-9"] * 2
