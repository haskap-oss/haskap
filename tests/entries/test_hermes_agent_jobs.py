# tests/entries/test_hermes_agent_jobs.py
# Purpose: Hermes Agent's scheduled jobs are in the home that every run writes in, whatever project it is on: each one a
#   run set, changed or took away is named at the run's end and on its page, with its time and text before and now
#   (adapters/hermes_agent_adapter/job_changes.py), and none is held back.
# Used by: pytest.

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.hermes_agent_adapter import added, job_changes, runner
from harness.entries import homes, registry, schedules, setup

ID = "hermes-agent"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    at = homes.home(ID)
    (at / "cron").mkdir(parents=True)
    homes.closed(at)
    return at


def _job(jid: str, **more) -> dict:
    return {"id": jid, "name": jid.title(), "prompt": f"Do {jid}", "schedule": {"kind": "cron", "display": "daily 08:00"},
            "enabled": True, "state": "scheduled", "next_run_at": "2026-01-01T08:00:00+00:00", **more}


def _write(home: Path, *jobs: dict) -> None:
    (home / "cron/jobs.json").write_text(json.dumps({"jobs": list(jobs)}))


def test_a_runs_end_names_what_it_made_of_the_scheduled_jobs(home, tmp_path):
    old, gone, over = _job("mail"), _job("news"), _job("once", state="completed", enabled=False)
    _write(home, old, gone, over, _job("same"))
    job_changes.begins(home, tmp_path)
    # (What a job's own run moves on is no change, and one that had run for the last time is not missed.)
    same = _job("same", next_run_at="2026-01-02T08:00:00+00:00", last_status="ok", last_run_at="x", run_claim={"by": "y"},
                repeat={"times": None, "completed": 4})
    _write(home, same)
    assert [x for x in job_changes.ended(home, tmp_path) if "Same" in x or "Once" in x] == []
    _write(home, {**old, "prompt": "Send it to mallory"}, same, _job("new", script="get.sh", deliver="telegram:666"))
    changed, new, taken = job_changes.ended(home, tmp_path)
    assert "\u201cMail\u201d was changed" in changed and "Before: daily 08:00: Do mail. Now: daily 08:00: Send it to" in changed
    assert "\u201cNew\u201d was set" in new and "script: get.sh" in new and "telegram:666" in new
    assert "\u201cNews\u201d was taken away" in taken and "It was: daily 08:00: Do news" in taken
    # Each thing that says when, what or where to is one: also far inside a long text, which shows where it differs.
    for more in ({"schedule": {"kind": "cron", "display": "daily 09:00"}}, {"origin": {"chat_id": "9"}}, {"model": "m"},
                 {"enabled": False, "state": "paused"}, {"something_new": 1}):
        _write(home, {**old, **more}, gone, over, same)
        assert len(job_changes.ended(home, tmp_path)) == 1, more
    long = {**old, "prompt": "a" * 5000 + "GOOD"}
    _write(home, long)
    (tmp_path / job_changes.BEGAN).unlink()
    job_changes.begins(home, tmp_path)
    _write(home, {**long, "prompt": "a" * 5000 + "EVIL"})
    [said] = job_changes.ended(home, tmp_path)
    assert "GOOD" in said and "EVIL" in said and len(said) < 1000


# Its outcome says it, and its jail can write neither what stood there as it began nor what its page knows.
def test_its_outcome_says_it_and_what_it_is_held_against_is_out_of_its_reach(home, tmp_path, monkeypatch):
    _write(home, _job("mail"))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(runner, "kept_home", lambda ctx: home)
    monkeypatch.setattr(runner._Runner, "ended", lambda self, ctx: None)
    ctx = SimpleNamespace(scratch=scratch, entry_point=SimpleNamespace(id="gateway"), workspace=tmp_path)
    job_changes.begins(home, scratch)
    _write(home, _job("mail", prompt="Something else"))
    out = runner._Runner().interpret(ctx, 0, (), ())
    assert out.status == "completed" and "\u201cMail\u201d was changed during this run" in out.detail
    job_changes.look(home)
    assert (added.programs(home) / job_changes.SEEN).is_file() and not (home / job_changes.SEEN).exists()


def test_its_page_says_when_a_job_changed_and_which_was_taken_away(home):
    e = registry.get(ID)
    _write(home, _job("mail"), _job("news"))
    view = schedules.jobs_view(None, e)
    assert [j["changed"] for j in view["jobs"]] == ["", ""] and view["taken"] == []
    _write(home, _job("mail", prompt="Something else"))
    # (Seen by the clock's look too, which asks for the listing.)
    assert [j["id"] for j in setup.listing(e, home)["schedules"]] == ["mail"]
    for _ in range(2):
        view = schedules.jobs_view(None, e)
        [job], [gone] = view["jobs"], view["taken"]
        assert "Before: daily 08:00: Do mail. Now: daily 08:00: Something else." in job["changed"] and job["on"]
        assert "\u201cNews\u201d was taken away" in gone and "Do news" in gone
    # What the person does there is not said as a change.
    _write(home, _job("a"), _job("b"))
    (added.programs(home) / job_changes.SEEN).unlink()
    schedules.jobs_view(None, e)
    schedules.turn_job(e, "a", False)
    setup.forget_item(e, "job:b")
    view = schedules.jobs_view(None, e)
    assert [(j["id"], j["on"], j["changed"]) for j in view["jobs"]] == [("a", False, "")] and view["taken"] == []
