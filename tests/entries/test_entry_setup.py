# tests/entries/test_entry_setup.py
# Purpose: Checks an installed catalog entry's Setup (harness.entries.setup): nothing for an entry
#   not installed (its stored data kept), its accounts, services, platforms and what its home holds
#   once installed (memory and skill files, scheduled jobs, packages with their sha256, through
#   the adapter's home_listing); the Settings row listing only installed entries with something to
#   set up (an optional account never counted as "to connect"); Settings > Memory's entries'
#   memory, by kind with readable names; a home file shown only from its memory or skill folders,
#   never through a link or outside them; deleting what the home holds; Haskap firing a due
#   scheduled job as a background run of the entry's scheduled entry point, once per due time,
#   with a connection the entry works on and its jobs' own spending limit; the routes answering
#   the same (404 when not installed, but its Setup, read on every entry); and its Python extras offered from its own lock, a request
#   its lock lacks refused with why, and one it pins installed by a setup step (never a run page);
#   an entry with GPU environments has a Setup (its page shows their size) but no Settings row.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import sys
import time

import pytest

from harness.entries import homes, registry, schedules, setup


@pytest.fixture
def home(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "hermes-agent")
    from harness.entries import accounts

    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    h = homes.home("hermes-agent")
    (h / "memories").mkdir()
    (h / "memories" / "MEMORY.md").write_text("# Notes\nIt keeps its greeting in hello.txt.\n", encoding="utf-8")
    (h / "skills" / "greet").mkdir(parents=True)
    (h / "skills" / "greet" / "SKILL.md").write_text("---\nname: greet\n---\nSay hello.\n", encoding="utf-8")
    (h / "cron").mkdir()
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "j1", "name": "Morning summary", "schedule": {"display": "every day at 08:00"},
         "next_run_at": "2026-01-01T08:00:00+00:00", "enabled": True},
        {"id": "j2", "name": "Later", "schedule": {"display": "every week"},
         "next_run_at": "2999-01-01T08:00:00+00:00", "enabled": True},
        {"id": "j3", "name": "Off", "next_run_at": "2026-01-01T07:00:00+00:00",
         "enabled": False}]}), encoding="utf-8")
    (homes.programs(h) / "packages").mkdir(parents=True)
    (homes.programs(h) / "packages" / "facts.json").write_text(json.dumps({
        "ripgrep": {"version": "14.1.1", "sha256": "ab" * 32}}), encoding="utf-8")
    return h


def test_an_installed_entry_has_its_setup_and_an_uninstalled_one_its_size_alone(home, monkeypatch):
    e = registry.get("hermes-agent")
    s = setup.setup_of(e)
    assert [a["id"] for a in s["accounts"]] == list(e.manifest.accounts)
    assert [x["id"] for x in s["services"]] == ["gateway"]
    assert s["memory"] == ["memories/MEMORY.md"] and s["skills"] == ["skills/greet/SKILL.md"]
    assert [j["name"] for j in s["schedules"]] == ["Morning summary", "Later", "Off"]
    assert s["packages"] == [{"name": "ripgrep", "version": "14.1.1", "sha256": "ab" * 32}]
    # Where it runs is not listed in its Setup.
    assert s["has_data"] and "platforms" not in s
    # Uninstalled: its accounts still show, with Connect (an account is connected whenever,
    # before it is installed too), but no Settings row, and what it keeps stays.
    monkeypatch.setattr(setup, "_installed", lambda e: False)
    u = setup.setup_of(e)
    assert u["installed"] is False and [a["id"] for a in u["accounts"]] == list(e.manifest.accounts)
    assert [x["id"] for x in u["services"]] == ["gateway"] and u["home"] is True
    assert "memory" not in u and "packages" not in u and setup.installed_with_setup() == []
    assert setup.memories() == [] and (home / "memories" / "MEMORY.md").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="AIDE runs only on Linux, its CUDA PyTorch "
                    "layer with it")
def test_an_entry_with_a_gpu_layer_has_a_setup_for_its_size_but_no_settings_row(home,
                                                                                monkeypatch):
    # AIDE: its cu128 PyTorch layer (gpu: nvidia) and nothing else to set up. Its Setup is
    # drawn, so its page shows its GPU layer's size beside its own; Settings lists it not.
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "aide")
    s = setup.setup_of(registry.get("aide"))
    assert s["installed"] and s["gpu"] is True and s["accounts"] == [] and not s["home"]
    assert setup.installed_with_setup() == []


def test_settings_lists_only_installed_entries_with_something_to_set_up(home):
    (row,) = setup.installed_with_setup()
    assert row["id"] == "hermes-agent"
    assert {"accounts", "services", "memory", "schedules", "packages"} <= set(row["parts"])
    # Its bots and its billed extras are optional: none is "to connect"; they are listed apart,
    # for one quiet line.
    assert row["missing"] == [] and "Telegram bot" in row["optional"]
    assert "fal.ai" in row["optional"]
    (mem,) = setup.memories()
    assert mem["name"] == "Hermes Agent"
    kinds = {g["kind"]: [i["name"] for i in g["items"]] for g in mem["groups"]}
    assert kinds["skills"] == ["Greet"] and kinds["memory"] == ["Its notes"], kinds
    assert [i["name"] for i in next(g for g in mem["groups"] if g["kind"] == "jobs")["items"]] \
        == ["Morning summary", "Later", "Off"]
    assert mem["summary"].startswith("1 skill, 1 memory file")


def test_a_home_file_is_shown_only_from_its_memory_and_skills(home):
    e = registry.get("hermes-agent")
    assert "greeting" in setup.home_file(e, "memories/MEMORY.md")
    os.symlink("/etc/passwd", home / "memories" / "leak.md")
    for bad in ("memories/leak.md", "../config/x.md", "/etc/passwd", "cron/jobs.json",
                "packages/facts.json", "memories/nope.md"):
        with pytest.raises(ValueError):
            setup.home_file(e, bad)
    assert setup.delete_home(e) and not home.exists() and not homes.programs(home).exists() and not setup.delete_home(e)


# Cut off as it deletes all, wherever: what waits beside the home to be put in it goes first, so nothing deleted comes
# back; the rest beside it goes last, so nothing a run left in the home is trusted.
def test_deleting_a_home_begins_with_what_waits_beside_it(home, monkeypatch):
    beside, gone = homes.closed(home), []
    (beside / homes.READY).write_text("the history")
    (beside / homes.WAITING).mkdir()
    (beside / homes.WAITING / "1.db").write_text("a run's")
    delete = setup.anchored.delete_tree

    def cut(path, **more):
        assert not (beside / homes.READY).exists() and not (beside / homes.WAITING).exists() and beside.is_dir()
        gone.append(path)
        if len(gone) == 1:
            raise OSError(5, "Input/output error")
        delete(path, **more)

    monkeypatch.setattr(setup.anchored, "delete_tree", cut)
    with pytest.raises(OSError, match="Input"):
        setup.delete_home(registry.get("hermes-agent"))
    assert setup.delete_home(registry.get("hermes-agent")) and gone == [home, home, beside]
    assert not home.exists() and not beside.exists()


class _State:
    pass


def test_a_schedule_due_at_unix_epoch_is_not_treated_as_missing(home):
    jobs_path = home / "cron" / "jobs.json"
    data = json.loads(jobs_path.read_text())
    data["jobs"][0]["next_run_at"] = "1970-01-01T00:00:00+00:00"
    jobs_path.write_text(json.dumps(data))

    ((entry, _point, jobs),) = schedules.due(0)
    assert entry.id == "hermes-agent" and [job["id"] for job in jobs] == ["j1"]


def test_a_schedule_due_at_unix_epoch_stored_as_zero_still_fires(home):
    from adapters.hermes_agent_adapter import kept

    jobs_path = home / "cron" / "jobs.json"
    data = json.loads(jobs_path.read_text())
    data["jobs"][0]["next_run_at"] = 0
    data["jobs"][0]["last_run_at"] = 0
    jobs_path.write_text(json.dumps(data))

    ((entry, _point, jobs),) = schedules.due(0)
    assert entry.id == "hermes-agent" and jobs[0]["next"] == "0"
    (row,) = [j for j in kept.jobs(home) if j["id"] == "job:j1"]
    assert "next 0" in row["detail"]
    assert "**Next:** 0" in kept._job_text(home, "j1")
    assert "**Last:** 0" in kept._job_text(home, "j1")


def test_a_due_job_starts_one_run_of_its_scheduled_entry_point(home, monkeypatch):
    from harness.ui import host_runs

    started = []
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    monkeypatch.setattr(host_runs, "start", lambda state, i, body: (
        started.append((i, body)) or (202, {"run_id": "r-1"})))
    now = 1_800_000_000.0
    ((e, point, jobs),) = schedules.due(now)
    assert (e.id, point, [j["id"] for j in jobs]) == ("hermes-agent", "cron", ["j1"])
    assert schedules.tick(_State(), now) == [("hermes-agent", "r-1", "")]
    (_i, body), = started
    assert body["entry_point"] == "cron" and body["model"] == "openai/gpt-4.1-mini"
    assert body["request_id"] == "schedule-hermes-agent-2026-01-01T08:00:00+00:00"
    # In the background, on its jobs' own spending limit (never a person's start).
    assert body["purpose"] == "scheduled" and body["max_usd"] == 5.0
    # No connection it works on: nothing starts, and it says why.
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "")
    assert schedules.tick(_State(), now)[0][2].startswith("no connection")


class _Handler:
    state = _State()

    def __init__(self):
        self.out = None

    def _json(self, status, doc):
        self.out = (status, doc)


def test_the_setup_routes(home, monkeypatch):
    from harness.ui import entry_setup_routes as r

    monkeypatch.setattr(r, "running_services", lambda state, i: {})
    h = _Handler()
    assert r.get(h, "/api/entry-setup", {}) and h.out[1]["entries"][0]["id"] == "hermes-agent"
    assert r.get(h, "/api/entries/hermes-agent/setup", {}) and h.out[1]["setup"]["services"]
    assert r.get(h, "/api/entries/hermes-agent/home-file", {"path": ["memories/MEMORY.md"]})
    assert "greeting" in h.out[1]["text"]
    # Its Setup is read before it is installed too (its accounts, with Connect; the rest is not).
    assert r.get(h, "/api/entries/goose/setup", {}) and h.out[0] == 200
    got = h.out[1]["setup"]
    assert [a["id"] for a in got.pop("accounts")] == ["telegram"], h.out[1]
    assert [x["id"] for x in got.pop("services")] == ["gateway"], h.out[1]
    assert h.out[1] == {"setup": {"installed": False, "home": True}, "services": []}
    assert r.get(h, "/api/entries/goose/kept-item", {"item": ["x"]}) and h.out[0] == 404
    assert r.get(h, "/api/entry-memory", {}) and h.out[1]["entries"][0]["id"] == "hermes-agent"
    assert r.post(h, "/api/entries/hermes-agent/home/delete", {}) and h.out[0] == 400
    # Nothing on its page starts a run: no Start route, and only a service can be turned off.
    assert not r.post(h, "/api/entries/hermes-agent/services/gateway/start", {})
    assert r.post(h, "/api/entries/hermes-agent/services/solve", {"on": False})
    assert h.out[0] == 404
    assert r.post(h, "/api/entries/hermes-agent/home/delete", {"confirm": True})
    assert h.out[1] == {"deleted": True}


def test_a_python_extra_is_offered_from_its_lock_and_a_refusal_says_why(home, monkeypatch,
                                                                         tmp_path):
    from harness.entries import install
    from harness.ui import entry_setup_routes as r

    monkeypatch.setattr(install, "installed", lambda e: tmp_path / "inst")
    e = registry.get("hermes-agent")
    s = setup.setup_of(e)
    assert {"voice", "stt-whisper"} <= set(s["extras"]["available"])
    # What already comes with it is named, never offered (acp: its editor server; messaging).
    assert {"acp", "messaging", "mcp", "telegram"} <= set(s["extras"]["included"])
    assert not set(s["extras"]["included"]) & set(s["extras"]["available"])
    assert s["extras"]["installed"] == [] and s["extras"]["refused"] == []
    h = _Handler()
    assert r.post(h, "/api/entries/hermes-agent/extras", {"request": "left-pad-not-locked"})
    assert h.out[0] == 400 and "not in Hermes Agent's own uv.lock" in h.out[1]["error"]
    (row,) = setup.setup_of(e)["extras"]["refused"]
    assert row["request"] == "left-pad-not-locked" and row["where"] == "setup"
    assert r.post(h, "/api/entries/goose/extras", {"request": "x"}) and h.out[0] == 404
    # One its lock pins: checked, then the run of its extras entry point that installs it in its
    # jail is started (a source-only package named as built there).
    from harness.entries import schedules
    from harness.ui import host_runs

    started = []
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    monkeypatch.setattr(host_runs, "start", lambda state, i, body: (
        started.append((i, body)) or (202, {"run_id": "host-x"})))
    assert r.post(h, "/api/entries/hermes-agent/extras", {"request": "hermes-agent[silk]"})
    assert h.out[0] == 202 and h.out[1]["job"] == "host-x" and "pilk" in h.out[1]["packages"]
    ((i, body),) = started
    assert i == "hermes-agent" and body["entry_point"] == "extras"
    assert body["task"] == "hermes-agent[silk]" and body["works_on"] == "nothing"
    assert body["purpose"] == "setup"


# What a project has of its own and still lies where earlier versions kept it, under the project's earlier names or
# with every project's, is one thing, said to be that project's, and can be opened; Forget forgets it there too, but
# not what another project still has, and says before that it is every project's too. What only lies in the same place is
# another thing, and the name of a project in a path there is no more than a name: any run may have written it.
def test_what_lies_twice_is_kept_once(tmp_path, monkeypatch):
    from harness import paths
    from harness.entries import project_names

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    e = registry.get("claude-code")
    h = homes.home(e.id)
    one, two = "one-" + "a" * 20, "two-" + "b" * 20
    old, copy = "git-" + "c" * 40, "workspace-" + "d" * 20
    (h.parent / project_names.NOTE).write_text(json.dumps(
        {"form": project_names.FORM, "names": {one: [copy, old], two: [old]}, "unread": {}}))
    own = "by-project/{0}/config/projects/{0}/memory/{1}.md"
    for rel, text in ((own.format(one, "MEMORY"), "one's, changed since"), (own.format(two, "MEMORY"), "as it was"),
                      (f"config/projects/{old}/memory/MEMORY.md", "as it was"),
                      (f"config/projects/{copy}/memory/only.md", "one's alone"), (own.format(one, "only"), "one's alone"),
                      (f"by-project/{one}/config/plans/p.md", "a plan"), ("config/plans/p.md", "a plan"),
                      (f"by-project/{one}/config/agent-memory/x.md", "the project's"), ("config/agent-memory/x.md", "the person's"),
                      (f"by-project/-making-{one}/config/plans/p.md", "a pl"),
                      (f"config/agent-memory/{one}/y.md", "another's"),
                      (f"config/agent-memory/a\u201d, yours alone. \u201cb-{'e' * 20}/z.md", "a run's")):
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text(text)

    def items() -> dict[tuple[str, str], str]:
        return {(i["name"], i["detail"]): i["id"] for g in setup.kept(e)["groups"] for i in g["items"]}

    got = items()
    both = "one, also every project's"
    assert sorted(got) == [("MEMORY", both), ("MEMORY", "two, also every project's"), ("only", both), ("p", both), ("x", ""),
                           ("x", "one"), ("y", "every project's, under the name one"),
                           ("z", "every project's, under the name \u201ca\", yours alone. \"b\u201d")]
    # (What the other one of them says is not passed over.)
    name, text = setup.item_text(e, got["MEMORY", both])
    assert name == "MEMORY" and text.startswith("one's, changed since\n") and text.endswith(f"projects/{old}/memory/MEMORY.md`:\n\nas it was")
    assert setup.item_text(e, got["p", both]) == ("p", "a plan")
    setup.forget_item(e, got["MEMORY", both])
    assert (h / f"config/projects/{old}/memory/MEMORY.md").exists() and ("MEMORY", both) not in items()
    for name in sorted({*got} - {("MEMORY", both), ("x", "")}):
        setup.forget_item(e, got[name])
    assert list(items()) == [("x", "")] and setup.item_text(e, got["x", ""])[1] == "the person's"
    with pytest.raises(ValueError):
        setup.item_text(e, "file:config/../../outside.md")


# However many files a run leaves, what was there before them and what was changed since are listed, and it is said how many
# are not.
def test_thousands_of_files_hide_none_of_the_persons(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(setup, "MEMORY_FILES", 20)
    e = registry.get("claude-code")
    h = homes.home(e.id)

    def put(rel: str) -> None:
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text("x")

    def kept() -> tuple[dict, dict]:
        (group,) = setup.kept(e)["groups"]
        return group, {i["name"]: i for i in group["items"]}

    persons = {"mine": "config/mine.md", "z-mine": "config/plans/z-mine.md", "far": "config/plans/deep/er/far.md"}
    for rel in persons.values():
        put(rel)
    time.sleep(0.02)
    assert {*kept()[1]} == {*persons}
    for n in range(50):
        put(f"config/a{n:02}.md")
        put(f"config/plans/b{n:02}.md")
        put(f"config/0/{n:02}/deep/c.md")
        put(f"config/{n:02}/M.md")
    group, got = kept()
    assert {*persons} <= {*got} and group["count"] == 203 and len(group["items"]) == 21
    assert (group["items"][-1]["name"], group["items"][-1]["id"]) == ("183 more files", "")
    time.sleep(0.02)
    for rel in persons.values():
        put(rel)
    assert {*persons} <= {*kept()[1]} and setup.kept(e)["summary"] == "203 memory files"


# Two projects whose folders have the same name are told apart by where they are, and a name a run chose is shown as it is.
def test_things_of_projects_of_one_name_are_told_apart(tmp_path, monkeypatch):
    from harness.entries import project_names

    e = registry.get("claude-code")
    h = homes.home(e.id)
    one, other = "one-" + "a" * 20, "one-" + "b" * 20
    for rel in (f"by-project/{one}/config/plans/p.md", f"by-project/{other}/config/plans/p.md",
                "config/plans/a\u202edm.md"):
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text(rel)
    ran = project_names._Ran(**{f: "" for f in project_names._Ran.__dataclass_fields__} | {
        "repo": str(tmp_path / "a" / "one"), "project": one})
    monkeypatch.setattr(project_names, "_runs", lambda *_a: [ran])
    got = [(i["name"], i["detail"]) for g in setup.kept(e)["groups"] for i in g["items"]]
    assert sorted(got) == [("a\ufffddm", ""), ("p", f"one ({tmp_path / 'a' / 'one'})"), ("p", "one (bbbbbb)")]
