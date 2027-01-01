# tests/ui/test_workflow_schedules.py
# Purpose: Checks the saved workflows that run at set times (harness.record.workflow_schedules,
#   harness.ui.workflow_schedules) with a pretend clock and a stand-in for the run's process: a run
#   starts at its time, once, on the schedule's own inputs, project, model, spending limit and keys; a
#   time missed while Haskap was not running runs once when it is back, or is only noted; one that comes
#   while the last run is still going is skipped; what it needs that is gone is said, and it goes on
#   trying; what an entry has the person confirm is confirmed once for the schedule, until the schedule,
#   the workflow's steps or the words change; its notices, once per reason; Run now, Pause, Delete and Undo; what a schedule can be given;
#   its routes; and that a round started again stays the schedule's.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from harness.record import saved_workflows, schedule_times
from harness.record import workflow_schedules as store
from harness.runtime import child_reaper, notifications, ui_target
from harness.ui import host_runs, notifications_routes, plan_runs
from harness.ui import workflow_schedules as ws
from tests.support import host_records

ZONE = ZoneInfo("America/New_York")
MODEL = "claude-code/claude-opus-5-5"
OTHER = "chatgpt/gpt-6.2"
STEPS = [{"n": 1, "entry": "superpowers", "entry_point": "plan-and-build",
          "does": "updates the dependencies", "uses": []},
         {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "scans it for secrets",
          "uses": [1], "check": {"fail_at": "error"}}]


# Returns: The epoch of local time ``text`` ("2026-12-24 08:00").
def at(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=ZONE).timestamp()


# A run's stand-in process, which goes on until the test ends it.
class _Proc:
    pid = 999999
    code = None

    def poll(self):
        return self.code


# Returns: One offered connection, as host_runs.connections_for gives it.
def _connection(ref: str, works: bool = True, why: str = "") -> dict:
    return {"ref": ref, "route": ref.split("/")[0], "route_name": ref.split("/")[0],
            "model": ref.split("/")[1], "connection": "claude_sub", "connection_name": "x",
            "works": works, "why": why}


# Has window ``state`` start stand-ins for runs, with a saved workflow that asks for one input and what
# it needs there.  Returns: what a test uses of it.
def prepare(state, tmp_path, monkeypatch) -> SimpleNamespace:
    from harness.entries import setup
    from harness.haskap_agents import catalog_view, spread, workflow_recipes
    from harness.ui import conversation_list, help_chat_routes

    monkeypatch.setenv("TZ", "America/New_York")
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    project = tmp_path / "widgets"
    project.mkdir()
    procs, seen = {}, []

    def spawn(argv, **kw):
        seen.append(list(argv))
        procs[argv[argv.index("--run-id") + 1]] = proc = _Proc()
        return proc

    state.host_runs_root, state.host_spawn = tmp_path / "runs", spawn
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "widgets"})
    offered = [_connection(MODEL), _connection(OTHER)]
    monkeypatch.setattr(host_runs, "connections_for", lambda m: offered)
    monkeypatch.setattr(host_runs, "project_test_command", lambda st, path: "pytest -q")
    monkeypatch.setattr(plan_runs, "compute_of_plan", lambda ms: [
        {"id": "local", "kind": "this_pc", "startable": True}])
    missing = set()
    monkeypatch.setattr(setup, "_installed", lambda e: e.id not in missing)
    monkeypatch.setattr(help_chat_routes, "connection", lambda st: OTHER)
    monkeypatch.setattr(conversation_list, "_planner_found", lambda st: [])
    steps = catalog_view.check_plan(STEPS, None)[0]
    rec = saved_workflows.save(
        workflow_recipes.workflow_of_steps("Check my dependencies", "Updates them.", steps),
        name="Check my dependencies", description="Updates them.",
        steps=workflow_recipes.plan_steps(steps),
        inputs=[{"name": "Package", "hint": "", "default": ""}])
    out = SimpleNamespace(state=state, project=project, rec=rec, seen=seen, procs=procs,
                          offered=offered, missing=missing, tmp=tmp_path, spread=spread)
    # Keeps a schedule of it, made on the evening of 23 December.
    out.save = lambda line="daily 08:00", **kw: store.save(rec, schedule_times.parse(
        line, at("2026-12-23 20:00"), ZONE), **{
            "inputs": {"package": "numpy"}, "project": str(project), "model": MODEL,
            "max_usd": 3.5, "now": at("2026-12-23 20:00"), **kw})
    # Haskap looks at the time.
    out.tick = lambda text: ws.tick(state, at(text), ZONE)

    # Has the newest run end (or wait) as ``status`` says.
    def end(rid="", **status):
        rid = rid or seen[-1][seen[-1].index("--run-id") + 1]
        shutil.rmtree(state.host_runs_root / rid, ignore_errors=True)
        kept = host_runs._ui_dir(state, rid) / "started.json"
        was = kept.read_bytes()
        host_records.write_run(state.host_runs_root, rid, status=status, repo=str(project),
                               goal=next(a for a in seen[-1] if a.startswith("--goal=")).split("=", 1)[1])
        kept.write_bytes(was)
        procs[rid].code = 0
        return rid

    out.end = end
    return out


# A window of its own for them.
@pytest.fixture
def w(tmp_path, monkeypatch):
    yield prepare(SimpleNamespace(config=SimpleNamespace(
        resolved_project_root=tmp_path / "projects")), tmp_path, monkeypatch)
    host_runs._PROCS.clear()
    host_runs._REQUESTS.clear()


# Returns: The history of schedule ``sid`` as short pairs, newest first.
def _past(sid: str) -> list[tuple]:
    return [(h["what"], h["times"]) for h in store.get(sid)["history"]]


# Returns: The value of flag ``name`` in argv.
def _flag(argv, name):
    return argv[argv.index(name) + 1]


DONE = {"status": "ended", "outcome": "completed"}
FAILED = {"status": "ended", "outcome": "external_blocker", "detail": "A step could not finish."}


# At its time, once, on what the schedule has; nothing before it.
def test_it_runs_at_its_time_on_what_the_person_set(w):
    row = w.save()
    w.tick("2026-12-24 07:59")
    assert not w.seen
    w.tick("2026-12-24 08:00")
    w.tick("2026-12-24 08:01")
    assert len(w.seen) == 1
    argv = w.seen[0]
    assert _flag(argv, "--model") == MODEL and _flag(argv, "--max-usd") == "3.5"
    assert _flag(argv, "--repo") == str(w.project) and "--may-change-nothing" in argv
    assert "--goal=Check my dependencies" in argv and "--test-command=pytest -q" in argv
    assert "--modifiers" not in argv, "every step runs on the model the person picked"
    rid = _flag(argv, "--run-id")
    started = host_runs._read(host_runs._ui_dir(w.state, rid) / "started.json")
    assert started["schedule"] == {"id": row["id"], "due": at("2026-12-24 08:00"), "late": False}
    assert len(saved_workflows.get(row["workflow"])["used_in"]) == 1
    wf = host_runs._read(host_runs._ui_dir(w.state, rid) / "workflow.json")
    step = next(n for n in wf["nodes"] if n.get("entry") == "superpowers")
    assert "- Package: numpy" in step["task"] and "change nothing" in step["task"]
    assert step["workspace"] == "shared"
    assert next(n for n in wf["nodes"] if n["type"] == "check")["kinds"] == []
    v = ws.view(w.state, store.get(row["id"]), at("2026-12-24 08:01"), ZONE)
    assert v["going"]["run_id"] == rid and v["next"] == at("2026-12-25 08:00")
    assert [(h["what"], h["state"]) for h in v["history"]] == [("run", "running")]
    w.end(**DONE)
    w.tick("2026-12-24 09:00")
    assert store.get(row["id"])["history"][0]["state"] == "done"
    w.tick("2026-12-25 08:00")
    assert len(w.seen) == 2


# Returns: The files the run ``argv`` starts may not change.
def _kept_from(argv) -> list[str]:
    return [a.split("=", 1)[1] for a in argv if a.startswith("--protected=")]


# The files its runs may not change: the schedule's own list, also an empty one; without one, the one the person
# gave last for the project, as it is at that time. None in a new empty project.
def test_what_its_runs_may_not_change(w):
    ui_target.keep_protected(str(w.project), ["tests/**"])
    old = w.save()
    w.tick("2026-12-24 08:00")
    assert _kept_from(w.seen[-1]) == ["tests/**"]
    w.end(**DONE)
    ui_target.keep_protected(str(w.project), ["*.lock"])
    w.tick("2026-12-25 08:00")
    assert _kept_from(w.seen[-1]) == ["*.lock"]
    w.end(**DONE)
    # Set from the page for this schedule; saved again by one that says nothing of them, they stay.
    now, body = at("2026-12-25 20:00"), {"id": old["id"], "workflow": w.rec["id"], "inputs": {"Package": "numpy"},
                                         "when": {"every": "day", "at": "08:00"}, "project": str(w.project)}
    code, out = ws.save(w.state, {**body, "protected": ["docs/**", " docs/** ", "a b.txt"]}, now)
    assert code == 200 and out["schedule"]["protected"] == ["docs/**", "a b.txt"], out
    assert ws.save(w.state, body, now)[1]["schedule"]["protected"] == ["docs/**", "a b.txt"]
    w.tick("2026-12-26 08:00")
    assert _kept_from(w.seen[-1]) == ["docs/**", "a b.txt"]
    run = _flag(w.seen[-1], "--run-id")
    assert host_runs.view(w.state, run)[1]["protected"] == [
        {"from": "schedule", "entries": ["docs/**", "a b.txt"], "number": None}]
    w.end(**DONE)
    # Emptied, its runs may change any file, whatever the project's last list says.
    assert ws.save(w.state, {**body, "protected": []}, now)[1]["schedule"]["protected"] == []
    w.tick("2026-12-27 08:00")
    assert _kept_from(w.seen[-1]) == []
    assert ui_target.protected(str(w.project)) == ["*.lock"], "a schedule's list is its own"
    for bad in ("docs", [1], ["x" * 5000]):
        assert ws.save(w.state, {**body, "protected": bad}, now)[0] == 400, bad


# What the form begins the box with, and which of its entries match no file, asked of an offered project alone.
def test_its_form_offers_the_files_its_runs_may_not_change(w, tmp_path):
    ui_target.keep_protected(str(w.project), ["tests/**"])
    assert ws.form(w.state, w.rec["id"])[1]["protected"][str(w.project)] == ["tests/**"]
    body = {"press": "look", "project": str(w.project), "protected": ["nothing-here/**"]}
    assert ws.look(w.state, body)[0] == 200
    (tmp_path / "other").mkdir()
    assert ws.look(w.state, {**body, "project": str(tmp_path / "other")})[0] == 400
    assert ws.look(w.state, {**body, "protected": "x"})[0] == 400
    assert "longer than the name of a file can be" in ws.look(w.state, {**body, "protected": ["x" * 5000]})[1]["error"]


# Haskap was closed for three mornings: one run when it is back, said once; not when the person
# chose so.
def test_a_missed_time_runs_once_however_many_were_missed(w):
    row, off = w.save(), w.save(catch_up=False)
    notifications_routes._LAST[0] = 0
    assert _say(w) == []
    w.tick("2026-12-26 11:30")
    assert len(w.seen) == 1
    assert _past(row["id"]) == [("run", 3)] and store.get(row["id"])["history"][0]["late"]
    assert _past(off["id"]) == [("missed", 3)]
    said = _say(w)
    assert [i["title"] for i in said] == ["Runs now, after a missed time: Check my dependencies"]
    assert "3 times were missed" in said[0]["words"] and said[0]["kind"] == "done", said
    assert said[0]["open"] == {"kind": "entryrun", "id": store.get(row["id"])["history"][0]["run_id"]}
    assert _say(w) == []
    w.tick("2026-12-26 11:31")
    assert len(w.seen) == 1
    # A moment late is on time.
    w.end(**DONE)
    w.tick("2026-12-27 08:01")
    assert store.get(row["id"])["history"][0]["late"] is False


# Never two at once: a run still going, or waiting for the person, has the next time skipped.
def test_a_time_that_comes_while_the_last_run_is_going_is_skipped(w):
    row = w.save("every 30 minutes")
    _say(w)
    w.tick("2026-12-23 20:30")
    w.tick("2026-12-23 21:00")
    w.end(status="waiting", waiting_on="approve")
    w.tick("2026-12-23 21:30")
    assert len(w.seen) == 1 and _past(row["id"]) == [("skipped", 2), ("run", 1)]
    said = [i["title"] for i in _say(w)]
    assert said.count("“Check my dependencies” was skipped this time") == 1
    assert "Approval needed" in said, "the run that waits says so as any run does"
    w.tick("2026-12-23 22:00")
    assert _say(w) == [], "the same run is said once"
    code, out = ws.press(w.state, row["id"], "run")
    assert code == 409 and "already running" in out["error"]
    w.end(**DONE)
    w.tick("2026-12-23 22:30")
    assert len(w.seen) == 2


# Reads the notices' sources now.  Returns: What was added.
def _say(w) -> list[dict]:
    return notifications_routes.scan(w.state, force=True)


# What it needs that is gone: nothing runs, what to fix is said once while it is the same, the
# schedule stays, and it runs again once it is there.
def test_what_is_missing_is_said_and_the_schedule_goes_on(w):
    row = w.save()
    _say(w)

    # Its next time comes; returns why it could not run and the titles of what was said.
    def day(n):
        w.tick(f"2026-12-{n} 08:00")
        said = _say(w)
        got = ws.trouble(w.state, store.get(row["id"]))
        return (got or {}).get("why"), [i["title"] for i in said]

    could_not = ["“Check my dependencies” could not run at its time"]
    w.missing.add("gitleaks")
    why, said = day(24)
    assert "gitleaks is not installed" in why and said == could_not
    assert day(25)[1] == [] and _past(row["id"]) == [("blocked", 2)]
    # Another reason is said; the one before it is done with.
    w.missing.clear()
    w.offered[0] = _connection(MODEL, False, "it is signed out")
    why, said = day(26)
    assert "it is signed out" in why and said == could_not and not w.seen, why
    assert notifications.view()["needs"] == 1
    # The model the person picked is never swapped for another, also when it is gone altogether.
    del w.offered[0]
    why, _said = day(27)
    assert "Connect it in Settings, Models" in why or "Fix that in Settings, Models" in why, why
    assert not w.seen
    w.offered.insert(0, _connection(MODEL))
    w.project.rename(w.tmp / "moved")
    assert str(w.project) in day(28)[0]
    (w.tmp / "moved").rename(w.project)
    saved_workflows.trash(w.rec["id"])
    assert "in Trash" in day(29)[0]
    v = ws.view(w.state, store.get(row["id"]))
    assert v["gone"] and v["name"] == "Check my dependencies"
    saved_workflows.restore(w.rec["id"])
    assert day(30) == (None, []) and len(w.seen) == 1
    w.end(status="waiting", waiting_on="approve")
    assert [i["title"] for i in _say(w)] == ["Approval needed"]
    w.end(**DONE)
    assert _say(w)[0]["title"] == "Run finished" and notifications.view()["needs"] == 0
    # A run that does not finish, twice for one reason: said once, by the schedule alone.
    w.tick("2026-12-31 08:00")
    _say(w)
    w.end(**FAILED)
    assert [i["title"] for i in _say(w)] == ["“Check my dependencies” did not finish"]
    w.tick("2027-01-01 08:00")
    _say(w)
    w.end(**FAILED)
    assert _say(w) == []


# Has the workflow's entries ask the person to confirm ``words`` ({entry: text}; the test may change it).
def _asking(monkeypatch, words: dict) -> None:
    from harness.ui import before_merge

    monkeypatch.setattr(before_merge, "to_confirm", lambda steps, apps=None: [
        {"entry": k, "name": k, "text": v} for k, v in words.items()])


# A schedule nobody confirmed waits, and says so before its first time; one press confirms it for all
# its runs, each of which keeps what was confirmed and when.
def test_what_an_entry_asks_is_confirmed_once_for_the_schedule(w, monkeypatch):
    words = {"gitleaks": "Only yours."}
    _asking(monkeypatch, words)
    row = w.save(now=at("2026-12-23 20:00"))
    _say(w)
    got = ws.trouble(w.state, store.get(row["id"]))
    assert (got["kind"], got["again"]) == ("confirm", False), "said before its first time"
    w.tick("2026-12-24 08:00")
    assert not w.seen and _past(row["id"]) == [("blocked", 1)]
    # Neither without the words nor with others; and only the words are the confirmation.
    for given in (None, {}, ["gitleaks"], {"gitleaks": "Anyone's."}):
        for what in ("run", "confirm"):
            code, out = ws.press(w.state, row["id"], what, given)
            assert code == 409 and out["confirm"][0]["text"] == "Only yours.", given
    assert "confirmed" not in store.get(row["id"])
    assert ws.press(w.state, row["id"], "confirm", dict(words)) == (200, {"ok": True})
    assert ws.trouble(w.state, store.get(row["id"])) is None and not w.seen
    # Its runs start by themselves from then on.
    when = store.get(row["id"])["confirmed"]["at"]
    for day in (25, 26):
        w.tick(f"2026-12-{day} 08:00")
        rid = _flag(w.seen[-1], "--run-id")
        started = host_runs._read(host_runs._ui_dir(w.state, rid) / "started.json")
        assert started["confirmed"] == words and started["schedule"]["confirmed_at"] == when
        w.end(**DONE)
    assert len(w.seen) == 2
    # Paused, renamed and gone on again, it holds: none of that is what they confirmed.
    ws.press(w.state, row["id"], "pause")
    ws.press(w.state, row["id"], "resume")
    saved_workflows.rename(w.rec["id"], "Mind my dependencies")
    assert ws.trouble(w.state, store.get(row["id"])) is None


# Two agents that try a step at its set times: what the second one asks is confirmed with the first's, once, and
# each run has both; a second one that is not installed is said like any other.
def test_a_step_two_agents_try_runs_on_a_schedule(w):
    from harness.haskap_agents import catalog_view, workflow_recipes
    from harness.ui import before_merge

    steps, why = catalog_view.check_plan([{**STEPS[0], "race": {"entry": "artex", "entry_point": "test"}}, STEPS[1]], None)
    assert not why, why
    rec = saved_workflows.save(workflow_recipes.workflow_of_steps("Race", "Updates them.", steps), name="Race",
                               description="Updates them.", steps=workflow_recipes.plan_steps(steps), inputs=[])
    asks = ws.asks_of(rec)
    assert [a["entry"] for a in asks] == ["artex"] and asks == before_merge.to_confirm([{"entry": "artex"}])
    row = store.save(rec, schedule_times.parse("daily 08:00", at("2026-12-23 20:00"), ZONE), inputs={},
                     project=str(w.project), model=MODEL, max_usd=3.5, now=at("2026-12-23 20:00"))
    assert ws.trouble(w.state, row)["kind"] == "confirm"
    assert ws.press(w.state, row["id"], "confirm", {a["entry"]: a["text"] for a in asks})[0] == 200
    for day in ("2026-12-24", "2026-12-25"):
        w.tick(f"{day} 08:00")
        h = store.get(row["id"])["history"][0]
        assert h["what"] == "run", h
        kept = host_runs._ui_dir(w.state, h["run_id"])
        assert "artex" in json.loads((kept / "started.json").read_text())["confirmed"]
        [n] = [n for n in json.loads((kept / "workflow.json").read_text())["nodes"] if n.get("race")]
        assert n["race"]["entry"] == "artex" and n["entry"] == "superpowers", n
        w.end(status="ended", outcome="completed")
    w.missing.add("artex")
    w.tick("2026-12-26 08:00")
    assert "not installed" in ws.trouble(w.state, store.get(row["id"]))["why"]


# Run now confirms it for the schedule too.
def test_confirm_and_run_it_confirms_it_for_every_run(w, monkeypatch):
    words = {"gitleaks": "Only yours."}
    _asking(monkeypatch, words)
    row = w.save()
    assert ws.press(w.state, row["id"], "run", dict(words))[0] == 202
    w.end(**DONE)
    w.tick("2026-12-24 08:00")
    assert len(w.seen) == 2


# Each change of what was confirmed: the words, a setting of the schedule, the workflow's steps.
def _words_changed(w, row, words):
    words["gitleaks"] = "Only yours, and only once."


def _one_more_asks(w, row, words):
    words["nuclei"] = "Only your own sites."


def _schedule_changed(w, row, words):
    from harness.runtime import private_json

    path = private_json.config_dir() / store.NAME
    doc = json.loads(path.read_text(encoding="utf-8"))
    next(r for r in doc["schedules"] if r["id"] == row["id"])["model"] = OTHER
    path.write_text(json.dumps(doc), encoding="utf-8")


def _steps_changed(w, row, words):
    path = saved_workflows._dir() / f"{w.rec['id']}.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["steps"][0]["does"] = "deletes the dependencies"
    path.write_text(json.dumps(rec), encoding="utf-8")


@pytest.mark.parametrize("change", [_words_changed, _one_more_asks, _schedule_changed, _steps_changed])
def test_it_asks_again_when_what_was_confirmed_changes(w, monkeypatch, change):
    words = {"gitleaks": "Only yours."}
    _asking(monkeypatch, words)
    row = w.save(words=dict(words))
    _say(w)
    assert ws.trouble(w.state, store.get(row["id"])) is None
    change(w, row, words)
    got = ws.trouble(w.state, store.get(row["id"]))
    assert (got["kind"], got["again"]) == ("confirm", True)
    (said,) = _say(w)
    assert said["title"].endswith("needs your confirmation before it runs")
    assert said["words"] == " ".join(words.values()) and said["open"]["schedule"] == row["id"]
    assert _say(w) == [], "said once"
    w.tick("2026-12-24 08:00")
    assert not w.seen
    assert ws.press(w.state, row["id"], "confirm", dict(words))[0] == 200
    w.tick("2026-12-25 08:00")
    assert len(w.seen) == 1


# Saving it on the form confirms what the form showed, and only that; a change saved without it asks.
def test_saving_the_form_confirms_what_it_showed(w, monkeypatch):
    words = {"gitleaks": "Only yours."}
    _asking(monkeypatch, words)
    now = at("2026-12-23 20:00")
    shown = ws.form(w.state, w.rec["id"])[1]["confirm"]
    assert shown == [{"entry": "gitleaks", "name": "gitleaks", "text": "Only yours."}]
    body = {"workflow": w.rec["id"], "when": {"every": "day", "at": "08:00"},
            "inputs": {"Package": "numpy"}, "model": MODEL}
    assert ws.save(w.state, body, now)[0] == 409 and store.every() == []
    words["gitleaks"] = "Newer words."
    code, out = ws.save(w.state, {**body, "confirmed": {"gitleaks": "Only yours."}}, now)
    assert code == 409 and out["confirm"][0]["text"] == "Newer words." and store.every() == []
    code, out = ws.save(w.state, {**body, "confirmed": dict(words)}, now)
    assert code == 200 and out["schedule"]["trouble"] is None
    row = store.get(out["schedule"]["id"])
    assert row["confirmed"]["at"] == now and row["confirmed"]["words"] == words
    code, _out = ws.save(w.state, {**body, "id": row["id"], "max_usd": 9}, now)
    assert code == 409 and store.get(row["id"]) == row, "nothing changed"
    code, out = ws.save(w.state, {**body, "id": row["id"], "max_usd": 9, "confirmed": dict(words)}, now)
    assert code == 200 and out["schedule"]["trouble"] is None


# The words are the entry's own, of the catalog as it is.
def test_the_words_are_the_entrys_own():
    from harness.ui import before_merge, entries_routes

    good, _bad = entries_routes._entries()
    asks = next(e.manifest for e in good.values() if e.manifest.risk.confirm)
    got = before_merge.to_confirm([{"entry": asks.id}, {"entry": "superpowers"}, {"entry": asks.id},
                                   {"does": "a saved agent's step"}])
    assert got == [{"entry": asks.id, "name": asks.name,
                    "text": " ".join(asks.risk.confirm.split())}]


# Run now runs it while it is paused too; a paused one keeps still, and goes on from then.
def test_run_now_pause_delete_and_undo(w):
    row = w.save()
    assert ws.press(w.state, row["id"], "pause")[0] == 200
    w.tick("2026-12-24 08:00")
    assert not w.seen and ws.view(w.state, store.get(row["id"]))["next"] is None
    code, out = ws.press(w.state, row["id"], "run")
    assert code == 202 and out["run_id"] == _flag(w.seen[0], "--run-id")
    assert store.get(row["id"])["history"][0]["due"] == 0
    w.end(**DONE)
    assert store.pause(row["id"], False, now=at("2026-12-24 12:00"))
    w.tick("2026-12-24 12:01")
    assert len(w.seen) == 1, "what passed while it was paused is not missed"
    w.missing.add("gitleaks")
    code, out = ws.press(w.state, row["id"], "run")
    assert code == 409 and "not installed" in out["error"]
    assert len(store.get(row["id"])["history"]) == 1
    assert ws.press(w.state, row["id"], "delete")[0] == 200 and store.every() == []
    assert ws.press(w.state, row["id"], "restore")[0] == 200 and store.get(row["id"])
    assert ws.press(w.state, "sch-none", "run")[0] == 404


# Once on a date: it runs then, and has no time after it.
def test_once_runs_once(w):
    row = w.save("once 2026-12-24 09:00")
    w.tick("2026-12-24 09:00")
    w.end(**DONE)
    w.tick("2027-12-24 09:00")
    assert len(w.seen) == 1 and ws.next_of(store.get(row["id"]), at("2026-12-25 09:00"), ZONE) is None
    with pytest.raises(store.ScheduleError):
        w.save("once 2026-12-22 09:00")


# Several schedules of one workflow go on beside each other, each on its own settings.
def test_several_schedules_of_one_workflow(w):
    w.save(inputs={"Package": "numpy"})
    w.save("weekdays 08:00", inputs={"Package": "pandas"}, model=OTHER, project="")
    w.tick("2026-12-24 08:00")
    assert [_flag(a, "--model") for a in w.seen] == [MODEL, OTHER]
    # With no project, a workflow that changes code works in a new empty one of its own.
    assert _flag(w.seen[1], "--repo").startswith(str(w.tmp / "projects"))


# Two Haskaps on the same settings: a time is taken once.
def test_a_time_is_taken_once(w):
    row = w.save()
    assert store.claim(row["id"], row["seen"], at("2026-12-24 08:00"))
    assert not store.claim(row["id"], row["seen"], at("2026-12-24 08:00"))
    ws._due(w.state, row, at("2026-12-24 08:00"), ZONE)
    assert not w.seen


# Spread models only when the schedule has it on, then as a plan's switch does it.
def test_spread_models_only_when_turned_on(w, monkeypatch):
    monkeypatch.setattr(w.spread, "_usable", lambda planner, available: (
        lambda ref: True, [MODEL, OTHER]))
    monkeypatch.setattr(w.spread, "_step_works", lambda s, ref: True)
    seen = []
    pick = w.spread.assign_steps
    monkeypatch.setattr(w.spread, "assign_steps", lambda doc, *a, **k: (
        seen.append(doc["plan_spread"]), pick(doc, *a, **k))[1])
    w.save(spread=True)
    w.save()
    w.tick("2026-12-24 08:00")
    assert seen == [True, False]
    assert "spread_reviewers" in _flag(w.seen[0], "--modifiers") and "--modifiers" not in w.seen[1]


# The keys for runs it was given go to its run by name; one deleted since stops it, said.
def test_its_keys_for_runs(w, monkeypatch):
    kept = [{"name": "STRIPE_KEY"}]
    monkeypatch.setattr(plan_runs, "run_keys_offered", lambda: kept)
    row = w.save(run_keys=["STRIPE_KEY"])
    w.tick("2026-12-24 08:00")
    assert "--run-keys=STRIPE_KEY" in w.seen[0]
    w.end(**DONE)
    kept.clear()
    w.tick("2026-12-25 08:00")
    assert "STRIPE_KEY" in ws.trouble(w.state, store.get(row["id"]))["why"] and len(w.seen) == 1


# What the page is offered, what it may send, and what is refused in words.
def test_the_form_and_saving_it(w):
    code, f = ws.form(w.state, w.rec["id"])
    assert code == 200 and f["model"] == OTHER and f["project"] == str(w.project), f
    assert f["needs_model"] and f["files"] and f["code"] and f["max_usd"] == 5.0
    assert [m["ref"] for m in f["models"]] == [MODEL, OTHER] and f["zone"] == "America/New_York"
    assert ws.form(w.state, "nope")[0] == 404
    now = at("2026-12-23 20:00")
    good = {"workflow": w.rec["id"], "when": {"every": "week", "days": [0, 2], "at": "7:30"},
            "inputs": {"Package": "numpy"}}
    code, out = ws.save(w.state, good, now)
    s = out["schedule"]
    assert code == 200 and s["rule"] == {"every": "week", "days": [0, 2], "at": "07:30"}
    assert (s["model"], s["project"], s["max_usd"], s["spread"], s["catch_up"]) == (
        OTHER, str(w.project), 5.0, False, True)
    # Changed: the same schedule, with the rest as sent.
    code, out = ws.save(w.state, {**good, "id": s["id"], "model": MODEL, "max_usd": "12",
                                  "when": {"every": "hours", "n": 6, "at": "08:00"}}, now)
    s = out["schedule"]
    assert code == 200 and s["model"] == MODEL and s["max_usd"] == 12 and len(store.every()) == 1
    assert s["rule"]["at"] == "08:00" and s["next"] == at("2026-12-24 02:00")
    for bad, words in (({"inputs": {}}, "Fill in Package."), ({"max_usd": -1}, "more than $0"),
                       ({"when": {"every": "week", "days": [], "at": "08:00"}}, "at least one day"),
                       ({"when": {"every": "day", "at": ""}}, "time of day"),
                       ({"when": {"every": "hours", "n": 0}}, "whole number"),
                       ({"when": {"every": "once", "date": "", "at": "08:00"}}, "Choose the date"),
                       ({"when": {"every": "once", "date": "2026-01-01", "at": "08:00"}}, "passed"),
                       ({"when": {"every": "cron", "cron": "x"}}, "cron line"),
                       ({"project": "/not/there"}, "/not/there"),
                       ({"run_keys": ["NOPE"]}, "NOPE"),
                       ({"id": "sch-none"}, "not there any more")):
        code, out = ws.save(w.state, {**good, **bad}, now)
        assert code in (400, 404, 409) and words in out["error"], (bad, out)
    assert len(store.every()) == 1


# The routes, as the page calls them.
def test_its_routes(w):
    sent = []
    h = SimpleNamespace(state=w.state, _json=lambda code, body: sent.append((code, body)))
    assert ws.get(h, "/api/workflow-schedules/form", {"workflow": [w.rec["id"]]})
    assert ws.post(h, "/api/workflow-schedules", {
        "workflow": w.rec["id"], "when": {"every": "day", "at": "08:00"}, "inputs": {"Package": "x"}})
    sid = sent[-1][1]["schedule"]["id"]
    assert ws.get(h, "/api/workflow-schedules", {}) and sent[-1][1]["schedules"][0]["id"] == sid
    assert json.dumps(sent[-1][1])
    assert ws.post(h, "/api/workflow-schedules", {"id": sid, "press": "pause"}) and sent[-1][0] == 200
    assert not ws.get(h, "/api/other", {}) and not ws.post(h, "/api/other", {})
    from harness.ui import agents_page

    assert agents_page.card_of(saved_workflows.find(w.rec["id"]))["schedules"] == 1


# A run of it started again in its place is the schedule's run, and may still change nothing.
def test_a_run_started_again_stays_the_schedules(w):
    from harness.ui import run_finish

    row = w.save()
    w.tick("2026-12-24 08:00")
    rid = w.end(**FAILED)
    w.tick("2026-12-24 08:05")
    code, out = run_finish.relaunch(w.state, rid)
    assert code == 202 and "--may-change-nothing" in w.seen[-1], out
    had = store.get(row["id"])["history"][0]
    assert had["run_id"] == out["run_id"] and "state" not in had
    w.tick("2026-12-25 08:00")
    assert len(w.seen) == 2 and _past(row["id"])[0] == ("skipped", 1)
    listed = {r["run_id"]: r for r in host_runs.listing(w.state)["runs"]}
    assert listed[rid]["schedule"] == row["id"]


# A schedules file edited by hand into something it is not has none that can run.
def test_a_file_that_cannot_be_read_has_no_schedules(w):
    from harness.runtime import private_json

    w.save()
    path = private_json.config_dir() / store.NAME
    doc = json.loads(path.read_text("utf-8"))
    doc["schedules"].append({"id": "x", "workflow": "y", "rule": {"every": "day", "at": "26:00"}})
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert len(store.every()) == 1
    path.write_text("not json", encoding="utf-8")
    assert store.every() == []


# A schedule that this Haskap cannot run, and what else a newer one keeps there, stays in the file whatever is done to the others.
def test_what_cannot_be_read_of_the_file_is_never_lost(w):
    from harness.runtime import private_json

    row = w.save()
    path = private_json.config_dir() / store.NAME
    odd = [{"id": "x", "workflow": "y", "rule": {"every": "moon"}, "made": 1}, "by hand", None]
    doc = json.loads(path.read_text("utf-8"))
    path.write_text(json.dumps({**doc, "version": 2, "more": [1], "deleted": odd,
                                "schedules": [odd[0], *doc["schedules"], *odd[1:]]}), encoding="utf-8")
    for change in (lambda: store.pause(row["id"], True), lambda: w.save(sid=row["id"]), w.save,
                   lambda: store.delete(row["id"]), lambda: store.restore(row["id"])):
        change()
        kept = json.loads(path.read_text("utf-8"))
        assert (kept["version"], kept["more"]) == (2, [1])
        assert [[r for r in kept[k] if r in odd] for k in ("schedules", "deleted")] == [odd, odd]
        assert [r for r in kept["schedules"] if r not in odd] == store.every()
    assert len(store.every()) == 2
