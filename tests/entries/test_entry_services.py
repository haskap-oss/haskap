# tests/entries/test_entry_services.py
# Purpose: Checks that Haskap runs an installed entry's long-lived service on its own
#   (harness.entries.services, Hermes Agent's messaging gateway): with no bot connected nothing
#   starts and its words say what to connect; a bot with nobody allowed stays off and says to
#   choose who; a bot with who may message it starts it in the background (purpose "service",
#   on what is left of its own spending limit) and its status names the bots and who; Turn off
#   stops it and keeps it off across a restart of Haskap; connecting or disconnecting a bot
#   starts it again with the new set, and disconnecting the last stops it; an unexpected stop is
#   started again after a capped backoff, with a plain notice after repeated failures; at its
#   spending limit it pauses and says so, and goes on when the limit is raised; what waits on
#   the person (a question) is said, never answered for them; the corner notifications' feed;
#   and its scheduled jobs' own limit, a skipped job said, and a job turned off and on. Every
#   run is a stand-in (no host, no model, no bot); tokens are stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.entries import accounts, homes, registry, schedules, services, setup


class _State:
    pass


class _Runs:
    """Stand-in runs: what host_runs.start/stop/resume were asked, and each run's state."""

    def __init__(self):
        self.runs: dict[str, dict] = {}
        self.started: list[dict] = []
        self.stopped: list[str] = []
        self.resumed: list[tuple[str, dict]] = []
        self.waiting: dict[str, list] = {}

    def start(self, state, entry_id, body):
        run = f"run-{len(self.started) + 1}"
        self.started.append({"entry": entry_id, **body})
        self.runs[run] = {"state": "running", "status": {}, "spent_usd": 0.0}
        return 202, {"run_id": run}

    def stop(self, state, run):
        self.stopped.append(run)
        self.runs[run] = {"state": "interrupted", "status": {}, "spent_usd":
                          self.runs[run].get("spent_usd")}
        return 202, {"ok": True}

    def resume(self, state, run, body):
        self.resumed.append((run, body))
        self.runs[run] = {**self.runs[run], "state": "running", "status": {}}
        return 202, {"ok": True}


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    from harness import paths
    from harness.ui import host_runs

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "hermes-agent")
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    runs = _Runs()
    monkeypatch.setattr(host_runs, "start", runs.start)
    monkeypatch.setattr(host_runs, "stop", runs.stop)
    monkeypatch.setattr(host_runs, "resume", runs.resume)
    monkeypatch.setattr(services, "_describe", lambda state, run: (
        {"run_id": run, **runs.runs[run]} if run in runs.runs else None))
    monkeypatch.setattr(services, "_waiting_on", lambda state, run: runs.waiting.get(run, []))
    services._SEEN.clear()
    e = registry.get("hermes-agent")
    p = next(x for x in e.manifest.entry_points if x.id == "gateway")
    return e, p, runs


def _telegram(who="12345"):
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": "stand-in-telegram-token-1111",
                               "TELEGRAM_ALLOWED_USERS": who})


def test_no_bot_starts_nothing_and_says_what_to_connect(hermes):
    e, p, runs = hermes
    assert services.tick(_State()) == []
    st = services.status(_State(), e, p)
    assert st["state"] == "needs_bot" and not runs.started
    assert st["line"] == ("Message Hermes from Telegram, Discord, Slack or one of 23 more. "
                          "Connect one below to start.")
    assert {a["state"] for a in st["accounts"]} == {"none"}


def test_a_bot_with_nobody_allowed_stays_off_and_says_so(hermes):
    e, p, runs = hermes
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": "stand-in-telegram-token-1111"})
    services.tick(_State())
    st = services.status(_State(), e, p)
    assert not runs.started and st["state"] == "needs_who"
    assert st["line"] == "Choose who may message Hermes on Telegram."
    # Its token never reaches a run without who may talk to it.
    assert accounts.env_for(e.manifest) == {}


def test_a_bot_with_who_may_message_starts_it_and_turn_off_keeps_it_off(hermes):
    e, p, runs = hermes
    _telegram()
    (key, did), = services.tick(_State())
    assert key == "hermes-agent/gateway" and did == "started run-1"
    (body,) = runs.started
    assert body["entry_point"] == "gateway" and body["purpose"] == "service"
    assert body["works_on"] == "nothing" and body["max_usd"] == services.DEFAULT_USD
    services.tick(_State())          # it is running now: said once
    st = services.status(_State(), e, p)
    assert st["state"] == "answering" and st["running"]
    assert st["line"] == "Hermes is answering on Telegram · for 12345"
    assert [n["kind"] for n in services.notices()["notices"]] == ["answering"]
    # Turn off: stopped, and off it stays, across a restart of Haskap too.
    st = services.turn(_State(), e, p, False)
    assert runs.stopped == ["run-1"] and st["state"] == "off" and not st["on"]
    assert "It stays off until you turn it on" in st["line"]
    services._SEEN.clear()
    services.tick(_State())
    assert len(runs.started) == 1
    # Turn on: it starts at once.
    services.turn(_State(), e, p, True)
    assert len(runs.started) == 2


def test_bots_changing_restart_it_with_the_new_set_and_the_last_one_stops_it(hermes):
    e, p, runs = hermes
    _telegram()
    services.tick(_State())
    accounts.save("slack", {"SLACK_BOT_TOKEN": "stand-in-xoxb-2222",
                            "SLACK_APP_TOKEN": "stand-in-xapp-3333", "SLACK_ALLOWED_USERS": "U1"})
    assert services.tick(_State()) == [("hermes-agent/gateway", "stopping: changed")]
    assert runs.stopped == ["run-1"]
    assert services.tick(_State()) == [("hermes-agent/gateway", "started run-2")]
    services.tick(_State())
    st = services.status(_State(), e, p)
    assert st["line"] == "Hermes is answering on Telegram and Slack · for 12345, U1"
    # Its stop was Haskap's: not a failure.
    assert st["failures"] == 0
    accounts.disconnect("telegram")
    accounts.disconnect("slack")
    assert services.tick(_State()) == [("hermes-agent/gateway", "stopping: needs")]
    assert runs.stopped == ["run-1", "run-2"]
    services.tick(_State())
    assert len(runs.started) == 2 and services.status(_State(), e, p)["state"] == "needs_bot"


def test_an_unexpected_stop_restarts_it_after_a_capped_backoff_with_a_notice(hermes):
    e, p, runs = hermes
    _telegram()
    now = 1_900_000_000.0
    services.tick(_State(), now)
    services.tick(_State(), now + 1)
    for n in range(1, 5):
        last = f"run-{n}"
        runs.runs[last] = {"state": "ended", "status": {"detail": "it exited"}, "spent_usd": 0.1}
        services.tick(_State(), now + n * 1000)
        st = services.status(_State(), e, p, now + n * 1000)
        assert st["state"] == "retrying" and st["failures"] == n, st
        wait = services.BACKOFF[min(n, len(services.BACKOFF)) - 1]
        assert "starts it again in" in st["line"]
        assert services.tick(_State(), now + n * 1000 + wait - 1) == []
        assert services.tick(_State(), now + n * 1000 + wait) == [
            ("hermes-agent/gateway", f"started run-{n + 1}")]
        services.tick(_State(), now + n * 1000 + wait + 1)
    kinds = [x["kind"] for x in services.notices()["notices"]]
    assert "failing" in kinds and kinds.count("stopped") == 4
    st = services.status(_State(), e, p, now + 4000)
    assert st["failures"] == 4


def test_its_spending_limit_pauses_it_says_so_and_raising_it_lets_it_go_on(hermes):
    e, p, runs = hermes
    _telegram()
    services.save_choice(e.id, p.id, max_usd=2)
    services.tick(_State())
    assert runs.started[0]["max_usd"] == 2.0
    runs.runs["run-1"] = {"state": "paused", "status": {"status": "paused", "reason": "budget"},
                          "spent_usd": 2.0}
    services.tick(_State())
    st = services.status(_State(), e, p)
    assert st["state"] == "limit" and st["spent_usd"] == 2.0
    assert st["line"].startswith("Paused: Hermes reached its $2.00 spending limit")
    assert services.notices()["notices"][-1]["kind"] == "limit"
    assert not runs.resumed and len(runs.started) == 1
    services.set_limit(_State(), e, p, 5)
    assert runs.resumed == [("run-1", {"max_usd": 5.0})]


def test_what_waits_on_you_is_said_never_answered(hermes):
    e, p, runs = hermes
    _telegram()
    services.tick(_State())
    runs.waiting["run-1"] = [("q1", "May I post this to the team channel?")]
    services.tick(_State())
    st = services.status(_State(), e, p)
    assert st["state"] == "asking" and st["asking"] == ["May I post this to the team channel?"]
    ev = services.notices()["notices"][-1]
    assert ev["kind"] == "asking" and ev["run"] == "run-1"
    assert "waiting for your answer" in ev["words"]
    # Nothing answered it: it still waits.
    services.tick(_State())
    assert runs.waiting["run-1"] and [n["kind"] for n in services.notices()["notices"]].count(
        "asking") == 1


def test_scheduled_jobs_have_their_own_limit_skips_are_said_and_jobs_turn_off(hermes,
                                                                          monkeypatch):
    e, _p, runs = hermes
    h = homes.home("hermes-agent")
    (h / "cron").mkdir()
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "j1", "name": "Morning summary", "schedule": {"display": "every day at 08:00"},
         "next_run_at": "2026-01-01T08:00:00+00:00", "enabled": True,
         "origin": {"platform": "telegram"}}]}), encoding="utf-8")
    now = 1_800_000_000.0
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "")
    schedules.tick(_State(), now)
    (ev,) = services.notices()["notices"]
    assert ev["kind"] == "skipped" and ev["words"].startswith("Skipped at ")
    assert "no connection can run" in ev["words"]
    schedules.tick(_State(), now)    # said once per due time
    assert len(services.notices()["notices"]) == 1
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    schedules.tick(_State(), now)
    assert runs.started[-1]["purpose"] == "scheduled" and runs.started[-1]["max_usd"] == 5.0
    view = schedules.jobs_view(_State(), e)
    (job,) = view["jobs"]
    assert job["name"] == "Morning summary" and job["on"] and job["when"] == "every day at 08:00"
    assert job["added"].startswith("Added by Hermes from Telegram")
    assert view["limit"]["max_usd"] == 5.0
    # Turned off in its own jobs file: not due any more; on again: due.
    assert schedules.turn_job(e, "j1", False) == "Morning summary"
    saved = json.loads((h / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"][0]
    assert saved["enabled"] is False and saved["state"] == "paused"
    assert saved["next_run_at"] == "2026-01-01T08:00:00+00:00"
    assert schedules.due(now) == []
    schedules.turn_job(e, "j1", True)
    assert [j["id"] for _e, _p, js in schedules.due(now) for j in js] == ["j1"]
    with pytest.raises(ValueError):
        schedules.turn_job(e, "nope", True)


def test_its_service_scheduled_and_setup_points_are_never_a_plans_steps(hermes):
    from harness.haskap_agents import catalog_view

    e, _p, _runs = hermes
    # (Its interactive points, its terminal, its batch runs, its editor's ACP server, its
    # dashboard and its web app, opened from a run's preview, are steps a plan may run; its
    # service, scheduled and setup points are not.)
    assert [x["id"] for x in catalog_view._entry_points(e.manifest)] == [
        "solve", "terminal", "batch", "acp", "dashboard", "webapp"]
    for point in ("gateway", "cron", "extras"):
        assert "not a step a plan can run" in catalog_view.step_refusal(e.id, point)
    assert catalog_view.step_refusal(e.id, "solve") == ""


def test_a_second_scheduled_run_never_starts_while_one_still_runs_on_the_same_limit(hermes):
    _e, _p, runs = hermes
    h = homes.home("hermes-agent")
    (h / "cron").mkdir()
    job = {"id": "j1", "name": "A", "schedule": {"display": "hourly"}, "enabled": True,
           "next_run_at": "2026-01-01T08:00:00+00:00"}
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    now = 1_800_000_000.0
    schedules.tick(_State(), now)
    assert len(runs.started) == 1
    # Its first run is still going (its job not advanced yet) when another time falls due:
    # two runs would each be given the whole of what is left of one limit.
    job["next_run_at"] = "2026-01-01T09:00:00+00:00"
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    schedules.tick(_State(), now + 3600)
    assert len(runs.started) == 1
    runs.runs["run-1"]["state"] = "completed"
    schedules.tick(_State(), now + 7200)
    assert len(runs.started) == 2


def test_earliest_due_job_uses_timestamp_order_and_formats_numeric_skip_time(hermes, monkeypatch):
    e, _p, runs = hermes
    h = homes.home("hermes-agent")
    (h / "cron").mkdir()
    # 10:00+02:00 is 08:00 UTC, earlier than 09:00+00:00 even though "09" sorts before "10".
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "j-late", "name": "Late", "schedule": {"display": "daily"},
         "next_run_at": "2026-01-01T09:00:00+00:00", "enabled": True},
        {"id": "j-early", "name": "Early", "schedule": {"display": "daily"},
         "next_run_at": "2026-01-01T10:00:00+02:00", "enabled": True}]}))
    now = 1_800_000_000.0
    schedules.tick(_State(), now)
    assert runs.started[-1]["request_id"] == "schedule-hermes-agent-2026-01-01T10:00:00+02:00"

    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "")
    doc = {"runs": [], "spent": {}, "events": []}
    schedules._start(_State(), e, "cron", [{"id": "j-num", "next": 1_800_000_000}], doc, now)
    expected_hhmm = schedules.plain_time(1_800_000_000, now).split(" ")[-1]
    assert doc["events"][-1]["words"].startswith(f"Skipped at {expected_hhmm}:")


def test_a_job_due_as_a_number_or_zulu_text_still_fires(hermes):
    _e, _p, runs = hermes
    h = homes.home("hermes-agent")
    (h / "cron").mkdir()
    # The jobs file may store the next time as a count of milliseconds, or as UTC with a Z.
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "j-ms", "name": "Counted", "schedule": {},
         "next_run_at": 1_767_225_600_000, "enabled": True, "waits": "changed", "before": True,
         "kept_for": "x", "shows": {"says": "S"}, "why": [{"file": "f"}]},
        {"id": "j-z", "name": "Zulu", "schedule": {"expr": "0 9 * * *"},
         "next_run_at": "2026-01-01T09:00:00Z", "enabled": True}]}))
    schedules.tick(_State(), 1_800_000_000.0)
    assert runs.started[-1]["request_id"] == "schedule-hermes-agent-1767225600000"
    e = registry.get("hermes-agent")
    listed = {j["id"]: j for j in setup.listing(e, h)["schedules"]}
    assert listed["j-ms"]["schedule"] == ""
    assert listed["j-z"]["schedule"] == "0 9 * * *"
    shown = {j["id"]: j for j in schedules.jobs_view(_State(), e)["jobs"]}
    assert shown["j-z"]["next"]
    # What its file says in Haskap's place is not taken for it: Hermes Agent's jobs wait for nobody.
    assert shown["j-ms"]["on"] and not shown["j-ms"]["waits"] and not shown["j-ms"]["shows"]
    assert "waits for you" not in shown["j-ms"]["added"]
    assert schedules.plain_time(1e20) == ""


# A next time written with no zone is this computer's wall-clock time, as Hermes Agent reads one it
# wrote; one with a zone or a Z is that instant wherever this computer is.
def test_a_time_with_no_zone_is_this_computers_own(monkeypatch):
    import datetime as dt
    import time as clock

    if not hasattr(clock, "tzset"):
        # Windows has no tzset (its zone is the system's, not TZ): the time is this computer's
        # own wall clock, whatever zone it is set to.
        assert schedules._when("2026-01-01T09:00:00") == dt.datetime(2026, 1, 1, 9).timestamp()
        assert schedules._when("2026-01-01T17:00:00Z") == 1_767_286_800.0
        assert schedules._when("2026-01-01T09:00:00-08:00") == 1_767_286_800.0
        return
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    clock.tzset()
    try:
        # 09:00 in Los Angeles on 1 January 2026 is 17:00 UTC.
        assert schedules._when("2026-01-01T09:00:00") == 1_767_286_800.0
        assert schedules._when("2026-01-01T17:00:00Z") == 1_767_286_800.0
        assert schedules._when("2026-01-01T09:00:00-08:00") == 1_767_286_800.0
    finally:
        monkeypatch.delenv("TZ")
        clock.tzset()


# What Haskap does every few seconds loads only the few entries that have a service or scheduled jobs, and misses none.
def test_only_the_entries_that_have_a_service_are_loaded_for_it(monkeypatch):
    def those_with(entries, field):
        return [i for i, e in entries.items() if any(getattr(p, field, False) for p in e.manifest.entry_points)]

    for field in ("service", "scheduled"):
        few = registry.naming(field)
        assert those_with(few, field) == those_with(registry.entries(), field) != []
        assert len(few) < len(registry.listed()) / 4
        assert all(e is registry.get(i) for i, e in few.items())
    assert list(registry.naming("service", "scheduled")) == [
        i for i in registry.listed() if i in {**registry.naming("service"), **registry.naming("scheduled")}]
    monkeypatch.setattr(registry, "entries", lambda base=None: pytest.fail("the whole catalog was read"))
    # (As for one that is installed here.)
    asked = [(e, p) for e in registry.naming("service").values() for p in e.manifest.entry_points
             if getattr(p, "service", False) and p.service_accounts]
    assert asked and all(services.needs(e, p)["accounts"] for e, p in asked)
    services.tick(_State())
    services.background()
    schedules.due()
