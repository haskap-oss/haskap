# tests/ui/test_protected_files.py
# Purpose: Checks the files a plan's run may not change (harness.ui.plan_runs, the card's "Files it may not
#   change") on the real UI server: the start form offers what was given last for the project; each entry is the
#   run's own --protected, bound to its flag; emptied, nothing is kept; a start that does not ask for them
#   takes the last ones; a run started again keeps them; entries that match no file are named, read from what
#   the project has committed; what is kept beside the chosen project outlives another choice, or none.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess

import pytest

from harness.cli import build_parser
from harness.runtime import ui_target
from harness.ui import host_runs, plan_runs, run_finish
from tests.haskap_agents.test_haskap_agents import CLAUDE
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_plan_on_host import _planned, world  # noqa: F401 - the fixture

BODY = {"task_version": 1, "workflow": "plan", "model": CLAUDE, "works_on": "project", "max_usd": "2"}


# Starts the plan of ``cid`` again and again (each start a new run). Returns: what its run was started with, as
# `harness host run` reads it.
@pytest.fixture
def starts(ui, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(plan_runs, "_live_run_of_plan", lambda *a: "")
    cid, n = _planned(ui, world), iter(range(99))

    def start(**more):
        status, out = call(ui, "POST", f"/api/agents/c/{cid}/start", {**BODY, **more, "request_id": f"p-{next(n)}"})
        if status != 202:
            return status, out
        argv = world["started"][-1]
        return out["run_id"], build_parser().parse_args(argv[argv.index("harness.cli") + 1:])

    start.cid = cid
    return start


def _commit(folder, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)


def _offered(u, cid) -> dict | None:
    return call(u, "GET", f"/api/agents/c/{cid}/plan")[1]["protected"]


def test_a_run_is_given_them_and_the_next_start_begins_with_them(ui, world, starts):  # noqa: F811
    assert _offered(ui, starts.cid) == {"entries": []}
    given = ["tests/**", "--max-usd", " a file, with a comma.txt ", "tests/**", ""]
    kept = ["tests/**", "--max-usd", "a file, with a comma.txt"]
    rid, args = starts(protected=given)
    # (Each is its own, whatever is in it, and never read as an option.)
    assert args.protected == kept and args.max_usd == 2
    record = json.loads((host_runs._ui_dir(world["state"], rid) / "started.json").read_text(encoding="utf-8"))
    assert record["protected"] == kept and _offered(ui, starts.cid) == {"entries": kept}
    # A start that does not ask for them (a voice call's) takes the last ones; emptied, there are none.
    assert starts()[1].protected == kept and _offered(ui, starts.cid) == {"entries": kept}
    assert starts(protected=[])[1].protected == [] and _offered(ui, starts.cid) == {"entries": []}
    assert starts()[1].protected == []


# A new project of its own has nothing yet: the project's entries are not its, and are not lost by it.
def test_a_new_empty_project_does_not_take_the_projects(ui, world, starts):  # noqa: F811
    starts(protected=["tests/**"])
    assert starts(works_on="empty")[1].protected == []
    assert _offered(ui, starts.cid) == {"entries": ["tests/**"]}


@pytest.mark.parametrize("bad", ["tests/**", [1], ["a\0b"], {"a": 1}, ["b", "x" * 5_000]])
def test_what_is_no_list_of_entries_starts_nothing(ui, world, starts, bad):  # noqa: F811
    status, out = starts(protected=bad)
    assert status == 400 and out["error"] and world["started"] == []
    assert call(ui, "POST", f"/api/agents/c/{starts.cid}/protected", {"entries": bad})[0] == 400


# (As long as a name can be is well: it is longer that no file can have.)
def test_an_entry_longer_than_a_name_can_be_is_refused_in_words():
    assert plan_runs.protected_given(["é" * 2048, " ", "a"]) == (["é" * 2048, "a"], "")
    assert plan_runs.protected_given(["a", "é" * 2049]) == (
        [], f"This is longer than the name of a file can be, so it protects none: {'é' * 60}…")


def test_a_run_started_again_keeps_them(ui, world, starts, monkeypatch):  # noqa: F811
    rid, _args = starts(protected=["*.lock"])
    folder = host_runs.root_of(world["state"]) / rid / "host"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"repo": str(world["project"]), "goal": "x"}), encoding="utf-8")
    monkeypatch.setattr(run_finish, "_folder", lambda _s, _r: folder.parent)
    status, out = run_finish.relaunch(world["state"], rid)
    assert status == 202, out
    assert "--protected=*.lock" in world["started"][-1]


def test_an_entry_that_matches_no_file_is_named(ui, world, starts):  # noqa: F811
    def said(*entries):
        status, out = call(ui, "POST", f"/api/agents/c/{starts.cid}/protected", {"entries": list(entries)})
        assert status == 200, out
        return out["unmatched"]

    # (No repository: that is no answer, never "it matches nothing".)
    assert said("tests/**") is None
    _commit(world["project"], {"tests/test_a.py": "a\n", "uv.lock": "\n"})
    (world["project"] / "later.txt").write_text("not committed\n", encoding="utf-8")
    assert said("tests/**", "tets/**", "*.LOCK", "later.txt", "tests") == ["tets/**", "later.txt"]
    assert said() == [] and said(".", "/", "test_a.py", "**/test_a.py") == ["test_a.py"]
    assert call(ui, "POST", "/api/agents/c/planner-0000000000000000/protected", {"entries": ["a"]})[0] == 404


def test_they_outlive_another_choice_of_project_or_none():
    ui_target.remember("/p/one", "make test")
    ui_target.keep_protected("/p/one", ["a", "b/**"])
    ui_target.keep_protected("/p/two", ["c"])
    assert ui_target.read()["test_command"] == "make test"
    ui_target.remember("/p/two", "", {"full_name": "o/r", "branch": "main"})
    assert ui_target.read()["path"] == "/p/two" and ui_target.protected("/p/one") == ["a", "b/**"]
    ui_target.forget()
    assert ui_target.read() is None and ui_target.protected("/p/two") == ["c"]
    ui_target.keep_protected("/p/one", [])
    ui_target.keep_protected("/p/two", [])
    assert ui_target.protected("/p/one") == ui_target.protected("/p/two") == []
    ui_target.forget()
    assert not ui_target.path().exists()
    # (Nothing given and nothing kept: nothing is written.)
    ui_target.keep_protected("/p/one", [])
    assert not ui_target.path().exists()
