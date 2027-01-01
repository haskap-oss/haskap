# tests/ui/test_entry_start.py
# Purpose: Checks that no page starts a run (the catalog's start route is gone), and one entry's
#   start as Haskap's own agents make it (harness.ui.host_runs.start) and that run's page, on the
#   real UI server signed in as the owner: the start form offers what the entry
#   can work on, the connections it works on and where it can start; a start writes a valid
#   one-step host workflow (the entry, Haskap's checks, the person's decision), copies attached
#   documents into a repository of their own and starts `harness host run` with them; refusals
#   start nothing; a run's page reads its state and events from its folder, and the decision,
#   pause, resume and stop each do what `harness host` does, only when the run is in a state
#   for it; its results are served like a run's, and nothing outside the host runs folder is.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from harness.host import workflow as hw
from harness.ui import host_runs
from tests.ui.test_catalog_and_results import call, raw, ui  # noqa: F401 - the fixture

GPT = "gpt-researcher"
LEAKS = "gitleaks"
CONNS = [{"ref": "anthropic/claude-haiku-4-5", "route": "anthropic", "route_name": "Anthropic",
          "model": "claude-haiku-4-5", "connection": "api_key", "connection_name": "API key",
          "works": True, "why": ""},
         {"ref": "glm-coding/glm-5", "route": "glm-coding", "route_name": "GLM", "model": "glm-5",
          "connection": "glm_sub", "connection_name": "GLM Coding Plan", "works": False,
          "why": "not this one"}]

# A start of one entry as Haskap's own agents make it (harness.ui.host_runs.start: no page
# reaches it since the catalog's start route was removed), answered as the route answered.
def start_of(ui, entry, body=None):  # noqa: F811
    return host_runs.start(ui["state"], entry, body if body is not None else {})


# What such a start may use and why it cannot start now (harness.ui.host_runs.start_form).
def form_of(ui, entry):  # noqa: F811
    return host_runs.start_form(ui["state"], entry)


# A process stand-in: what host_spawn returned (never a real process).
class _Proc:
    pid = 999999

    def __init__(self, argv):
        self.argv = argv

    def poll(self):
        return 0


# The server's state with entries installed, connections and a project, and a host_spawn that
# records each argv instead of starting it. Returns: (state, the argvs started).
@pytest.fixture
def ready(ui, monkeypatch, tmp_path):  # noqa: F811 - the fixture
    from harness.entries import install
    from harness.runtime import child_reaper

    state = ui["state"]
    state.host_runs_root = tmp_path / "host-runs"
    started: list[list[str]] = []
    state.host_spawn = lambda argv, **kw: (started.append(list(argv)), _Proc(argv))[1]
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [dict(c) for c in CONNS])
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    host_runs._REQUESTS.clear()
    host_runs._PROCS.clear()
    return state, started


# Returns: The value after flag in argv.
def _arg(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


# The start form says what each entry can work on, offers only connections it works on as such,
# and lets a run start on This PC only; a not-installed entry says how to install it.
def test_the_start_form_offers_what_the_entry_can_use(ui, ready, monkeypatch):  # noqa: F811
    # No page starts a run: the catalog's start route is gone (Haskap starts runs).
    assert call(ui, "GET", f"/api/catalog/{GPT}/start")[0] == 404
    assert call(ui, "POST", f"/api/catalog/{GPT}/start", {"task": "x"})[0] == 404
    status, form = form_of(ui, GPT)
    assert status == 200 and form["needs_model"] and not form["blockers"]
    point = form["entry_points"][0]
    assert point["task"] == "required" and point["documents"] == "documents"
    assert [o["id"] for o in point["works_on"]] == ["documents", "project", "nothing"]
    assert [c["works"] for c in form["connections"]] == [True, False]
    assert [c["startable"] for c in form["compute"]] == [True] + [False] * (len(form["compute"]) - 1)
    status, leaks = form_of(ui, LEAKS)
    assert not leaks["needs_model"] and leaks["connections"] == []
    # (Its own options may be given: "gitleaks:" lines.)
    assert leaks["entry_points"][0]["task"] == "optional"
    assert [o["id"] for o in leaks["entry_points"][0]["works_on"]] == ["project", "nothing"]
    from harness.entries import install

    monkeypatch.setattr(install, "installed", lambda entry: None)
    status, form = form_of(ui, LEAKS)
    assert form["blockers"] and "install it from its card" in form["blockers"][0]
    assert start_of(ui, LEAKS, {"works_on": "project"})[0] == 409
    assert form_of(ui, "no-such-entry")[0] == 404


# A start writes the one-step workflow the host accepts and starts `harness host run` with the
# chosen model, limit, run id and project; the same request again starts nothing new.
def test_starting_a_scanner_on_the_project(ui, ready):  # noqa: F811
    state, started = ready
    body = {"works_on": "project", "compute": "local", "max_usd": "2", "request_id": "r-1"}
    status, out = start_of(ui, LEAKS, body)
    assert status == 202, out
    rid = out["run_id"]
    assert start_of(ui, LEAKS, body) == (202, {"run_id": rid,
                                                                           "repeated": True})
    assert len(started) == 1
    argv = started[0]
    assert argv[argv.index("harness.cli") + 1:argv.index("harness.cli") + 3] == ["host", "run"]
    assert _arg(argv, "--run-id") == rid and _arg(argv, "--max-usd") == "2"
    assert _arg(argv, "--model") == host_runs.NO_MODEL
    assert _arg(argv, "--repo").endswith("project")
    assert _arg(argv, "--runs-root") == str(state.host_runs_root)
    wf = hw.load(Path(argv[argv.index("run") + 1]))
    assert [n.type for n in wf.nodes][:3] == ["entry", "check", "person"]
    run = wf.node("run")
    assert run.entry == LEAKS and run.workspace == "shared" and wf.node("check").kinds == []
    # Asking for changes runs it again with the note, at most a bound number of times.
    back = [e for e in wf.edges_from("approve") if e.to == "run"]
    assert back and back[0].when == ["revise"] and back[0].max == host_runs.REVISIONS
    assert run.inputs == ["approve"]
    # Before the host has made the folder, the page says it is starting or did not start.
    status, v = call(ui, "GET", f"/api/entry-runs/{rid}")
    assert status == 200 and v["state"] == "not_started" and v["entry"]["id"] == LEAKS
    # A project with no test command: none is given, as before.
    assert not any(a.startswith("--test-command") for a in argv)
    # One whose files name its runner: the run is given it, for Haskap's checks.
    project = Path(_arg(argv, "--repo"))
    (project / "go.mod").write_text("module x\n", encoding="utf-8")
    status, out = start_of(ui, LEAKS, {**body, "request_id": "r-2"})
    assert status == 202, out
    assert "--test-command=go test ./..." in started[-1]


# A cited report an agent had made (harness.haskap_agents.research.HostReports): a host run of GPT
# Researcher's report, on nothing of the person's, with the question as its task.
def test_an_agents_report_starts_gpt_researcher(ui, ready):  # noqa: F811
    from harness.haskap_agents import research

    state, started = ready
    reports = research.HostReports()
    reports.state = state
    model = CONNS[0]["ref"]
    assert reports.start("Its history", model)
    [argv] = started
    run = hw.load(Path(argv[argv.index("run") + 1])).node("run")
    assert (run.entry, run.entry_point, run.task) == (GPT, "research", "Its history")
    assert _arg(argv, "--model") == model and "--no-search" not in argv


# An entry that starts by itself on the project (its schedule, a wake-up it set) may not change the files the person
# gave last for that project; a start that names its own takes those.
def test_an_entry_started_by_itself_may_not_change_the_projects_files(ui, ready, tmp_path):  # noqa: F811
    from harness.runtime import ui_target

    state, started = ready
    project = tmp_path / "project"
    ui_target.keep_protected(str(project), ["tests/**"])
    body = {"entry_point": "wake", "task": "wake: w1", "works_on": "project", "model": f"{CONNS[0]['ref']}",
            "compute": "local", "max_usd": "2", "purpose": "scheduled", "project": project}
    for more, want in (({}, ["tests/**"]), ({"protected": ["*.lock"]}, ["*.lock"]), ({"protected": []}, [])):
        status, out = host_runs.start(state, "jcode", {**body, **more, "request_id": f"s-{want}"})
        assert status == 202, out
        assert [a.split("=", 1)[1] for a in started[-1] if a.startswith("--protected=")] == want, more


# The start form says whether the entry gets web search and pages through Haskap and its
# limits; unticked, the run is started with --no-search (and without, by default).
def test_web_search_and_pages_can_be_turned_off_for_a_run(ui, ready):  # noqa: F811
    _state, started = ready
    form = form_of(ui, GPT)[1]
    web = form["web_search"]
    # (No limit on either: each is recorded.)
    assert web["offered"] and web["searches"] is None and web["pages"] is None
    assert form_of(ui, LEAKS)[1]["web_search"]["offered"] is False
    body = {"works_on": "project", "compute": "local", "max_usd": "2"}
    for search, want in ((False, True), (True, False)):
        status, out = start_of(ui, LEAKS,
                           {**body, "search": search, "request_id": f"web-{search}"})
        assert status == 202, out
        assert ("--no-search" in started[-1]) is want

# Documents are uploaded as attachments and copied, each by its name, into a folder of their own
# that the host makes the run's copy of; refusals (no task, a connection it does not work on, a
# machine, no documents, a document still being read, a bad limit) start nothing.
def test_starting_research_on_attached_documents(ui, ready):  # noqa: F811
    import base64

    _state, started = ready
    status, att = call(ui, "POST", "/api/attachments",
                       {"name": "notes.md", "data": base64.b64encode(b"# Notes\nfacts").decode()})
    assert status == 202, att
    # (Read by its confined reader: on Windows the first one this process starts waits for the
    # sandbox's own check, made once, and its AppContainer, some seconds.)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if call(ui, "GET", f"/api/attachments/{att['id']}")[1].get("state") != "processing":
            break
        time.sleep(0.05)
    base = {"task": "What do the notes say?", "works_on": "documents", "documents": [att["id"]],
            "model": "anthropic/claude-haiku-4-5", "compute": "local"}
    for change, why in (({"task": ""}, "Say what you want"),
                        ({"model": "glm-coding/glm-5"}, "does not work on"),
                        ({"model": "other/x"}, "Choose one of your connections"),
                        ({"compute": "gpu-host"}, "Choose where it runs"),
                        ({"documents": []}, "Attach at least one"),
                        ({"documents": ["att-0000000000000000"]}, "could not be found"),
                        ({"max_usd": "-1"}, "spending limit"),
                        ({"works_on": "nothing"}, "only given when")):
        status, out = start_of(ui, GPT, {**base, **change})
        assert status in (400, 422) and why in out["error"], (change, out)
    assert started == []
    status, out = start_of(ui, GPT, base)
    assert status == 202, out
    argv = started[-1]
    docs = Path(_arg(argv, "--repo"))
    assert (docs / att["id"] / "notes.md").read_bytes() == b"# Notes\nfacts"
    assert call(ui, "GET", f"/api/entry-runs/{_arg(argv, '--run-id')}")[1]["state"] == "not_started"
    assert _arg(argv, "--model") == "anthropic/claude-haiku-4-5"
    wf = hw.load(Path(argv[argv.index("run") + 1]))
    assert wf.node("run").task == "What do the notes say?"


# Writes a host run folder as the host leaves it waiting for the person, with a report result.
# Returns: the run's folder.
def _waiting(root: Path, rid: str, entry: str = LEAKS) -> Path:
    import hashlib

    d = root / rid
    out = d / "host" / "nodes" / "run-1" / "outputs"
    out.mkdir(parents=True)
    (out / "report.md").write_bytes(b"# Report\nAll good.")      # (LF on Windows too)
    sha = hashlib.sha256((out / "report.md").read_bytes()).hexdigest()
    wf = host_runs.workflow_of(_manifest(entry), _manifest(entry).entry_points[0], "Look",
                               shared=False, model="")
    (d / "host" / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    (d / "host" / "run.json").write_text(json.dumps({"run_id": rid, "model": "a/b",
                                                     "max_usd": 2, "started": "2026-11-14T10:00:00+00:00"}), encoding="utf-8")
    (d / "host" / "status.json").write_text(json.dumps({
        "status": "waiting", "reason": "person", "node": "approve", "question": "Keep it?",
        "approval_mode": {"mode": "ask", "mode_name": "Ask", "why": "You decide."}}), encoding="utf-8")
    rows = [{"ts": "2026-11-14T10:00:00Z", "event": "host_started", "resumed": False},
            {"ts": "2026-11-14T10:00:01Z", "event": "adapter_started", "entry_id": entry,
             "model": "a/b", "connection": "api_key", "state": "run", "entry_point": "scan"},
            {"ts": "2026-11-14T10:00:02Z", "event": "adapter_finished", "entry_id": entry,
             "state": "run",
             "entry_point": "scan", "status": "completed", "detail": "done",
             "outputs": [{"name": "report", "kind": "report", "sha256": sha,
                          "path": "host/nodes/run-1/outputs/report.md"}], "problems": []},
            {"ts": "2026-11-14T10:00:03Z", "event": "host_step", "node": "check",
             "node_type": "check", "outcome": "passed", "detail": "checked 1 output(s)"},
            {"ts": "2026-11-14T10:00:03Z", "event": "host_paused", "node": "approve",
             "reason": "person", "question": "Keep it?"}]
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return d


# Returns: entry_id's manifest.
def _manifest(entry_id: str):
    from harness.entries import registry

    return registry.get(entry_id).manifest


# A run waiting for the person: its page has the question, its events in words and its result
# (served like a run's); the decision starts `harness host resume --decision`; asking for
# changes needs a note; pause and stop are refused while it is not running; resume is refused
# while it waits; a folder outside the host runs folder is never one.
def test_a_waiting_run_page_and_the_decision(ui, ready):  # noqa: F811
    state, started = ready
    _waiting(state.host_runs_root, "host-w1")
    status, v = call(ui, "GET", "/api/entry-runs/host-w1")
    assert status == 200 and v["state"] == "waiting" and v["can"] == {
        "decide": True, "revise": True, "pause": False, "resume": False, "stop": False}
    assert v["question"] == "Keep it?" and v["entry"]["name"] == "gitleaks"
    texts = [e["text"] for e in v["events"]]
    assert "Haskap's checks passed: checked 1 output(s)." in texts
    assert any(t.startswith("Waiting for your decision") for t in texts)
    status, res = call(ui, "GET", "/api/run/host-w1/results")
    assert status == 200 and res["results"][0]["viewer"] == "markdown"
    assert res["results"][0]["intact"] is True
    status, _h, data = raw(ui, "GET", "/api/run/host-w1/result?n=0")
    assert status == 200 and data == b"# Report\nAll good."
    assert call(ui, "GET", "/api/entry-runs", session=False)[0] == 401
    assert [r["run_id"] for r in call(ui, "GET", "/api/entry-runs")[1]["runs"]] == ["host-w1"]
    assert call(ui, "POST", "/api/entry-runs/host-w1/decide", {"decision": "revise"})[0] == 400
    assert call(ui, "POST", "/api/entry-runs/host-w1/decide", {"decision": "maybe"})[0] == 400
    assert call(ui, "POST", "/api/entry-runs/host-w1/pause", {})[0] == 409
    assert call(ui, "POST", "/api/entry-runs/host-w1/stop", {})[0] == 409
    assert call(ui, "POST", "/api/entry-runs/host-w1/resume", {})[0] == 409
    status, out = call(ui, "POST", "/api/entry-runs/host-w1/decide",
                       {"decision": "revise", "note": "Shorter, please."})
    assert status == 202, out
    argv = started[-1]
    assert argv[argv.index("host") + 1:argv.index("host") + 3] == ["resume", "host-w1"]
    assert _arg(argv, "--decision") == "revise" and _arg(argv, "--note") == "Shorter, please."
    for bad in ("..", ".ui", "nope", "a/b"):
        assert call(ui, "GET", f"/api/entry-runs/{bad}")[0] == 404
        assert host_runs.run_dir(state, bad) is None


# Pause asks the host to pause before its next step (pause.json, as `harness host pause`);
# a run paused at its spending limit resumes with a new limit; a stopped run says so and can be
# resumed.
def test_pause_resume_and_stop_follow_the_runs_state(ui, ready, monkeypatch):  # noqa: F811
    import os
    import subprocess
    import sys
    import time

    from harness.host import runs

    state, started = ready
    d = _waiting(state.host_runs_root, "host-p1")
    real = runs.describe
    # Its driver (a stand-in for `harness host` driving host-p1): the run is running.
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               "host-p1"], start_new_session=True)
    pid = {"now": driver.pid}
    monkeypatch.setattr(runs, "describe", lambda run_dir: {**real(run_dir), "state": "running",
                                                           "pid": pid["now"]})
    try:
        status, v = call(ui, "GET", "/api/entry-runs/host-p1")
        assert v["can"] == {"decide": False, "revise": False, "pause": True, "resume": False,
                            "stop": True}
        status, out = call(ui, "POST", "/api/entry-runs/host-p1/pause", {})
        assert status == 200 and (d / "pause.json").is_file()
        assert call(ui, "GET", "/api/entry-runs/host-p1")[1]["can"]["pause"] is False
        # A recorded pid that is not `harness host` driving the run (this test's own process):
        # not the run's, so the run is not running and nothing can be stopped or signalled.
        pid["now"] = os.getpid()
        status, v = call(ui, "GET", "/api/entry-runs/host-p1")
        assert v["state"] != "running" and not v["can"]["stop"], v
        status, out = call(ui, "POST", "/api/entry-runs/host-p1/stop", {})
        assert status == 409, out
    finally:
        driver.kill()
        driver.wait()
    monkeypatch.setattr(runs, "describe", real)
    (d / "host" / "status.json").write_text(json.dumps({"status": "paused", "reason": "budget",
                                                        "detail": "allowance used"}), encoding="utf-8")
    status, v = call(ui, "GET", "/api/entry-runs/host-p1")
    assert v["state"] == "paused" and v["can"]["resume"] and v["reason"] == "budget"
    assert call(ui, "POST", "/api/entry-runs/host-p1/resume", {"max_usd": "x"})[0] == 400
    status, out = call(ui, "POST", "/api/entry-runs/host-p1/resume", {"max_usd": "4"})
    assert status == 202
    assert started[-1][started[-1].index("host") + 1] == "resume"
    assert _arg(started[-1], "--max-usd") == "4"
    # Stopped by this window after its last status: shown as stopped, and resumable.
    host_runs._PROCS.clear()
    host_runs._write(host_runs._ui_dir(state, "host-p1") / "stopped.json", {"at": time.time() + 5})
    (d / "host" / "status.json").write_text(json.dumps({"status": "waiting", "reason": "person"}), encoding="utf-8")
    v = call(ui, "GET", "/api/entry-runs/host-p1")[1]
    assert v["state"] == "stopped" and v["can"]["resume"] and not v["can"]["decide"]
    # The run list says so too, so a run you stopped is never notified as stopped unexpectedly.
    rows = call(ui, "GET", "/api/entry-runs")[1]["runs"]
    assert [r["state"] for r in rows if r["run_id"] == "host-p1"] == ["stopped"]


# Resume checks the recorded process's identity: a run whose recorded pid was taken by an unrelated
# process (the run's driver ended; the number was reused) is not held as running, so Resume is
# offered and starts, and that process is never signalled. While the real driver runs, Resume is
# held.
def test_resume_checks_the_recorded_process_is_the_runs_driver(ui, ready, monkeypatch):  # noqa: F811
    import subprocess
    import sys

    from harness.host import runs

    state, started = ready
    d = _waiting(state.host_runs_root, "host-r1")
    (d / "host" / "status.json").write_text(json.dumps({"status": "paused", "reason": "budget",
                                                        "detail": "allowance used"}), encoding="utf-8")
    real = runs.describe
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"],
                                 start_new_session=True)
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               "host-r1"], start_new_session=True)
    pid = {"now": driver.pid}
    monkeypatch.setattr(runs, "describe", lambda run_dir: {**real(run_dir), "state": "running",
                                                           "pid": pid["now"]})
    try:
        # Its driver runs: Resume is held.
        v = call(ui, "GET", "/api/entry-runs/host-r1")[1]
        assert v["state"] == "running" and not v["can"]["resume"], v
        assert call(ui, "POST", "/api/entry-runs/host-r1/resume", {})[0] == 409
        # The recorded pid is an unrelated process now: the run is paused, as its status says,
        # Resume starts it, and the unrelated process is not signalled.
        pid["now"] = unrelated.pid
        v = call(ui, "GET", "/api/entry-runs/host-r1")[1]
        assert v["state"] == "paused" and v["can"]["resume"] and not v["can"]["stop"], v
        status, out = call(ui, "POST", "/api/entry-runs/host-r1/resume", {})
        assert status == 202, out
        assert started[-1][started[-1].index("host") + 1] == "resume"
        assert call(ui, "POST", "/api/entry-runs/host-r1/stop", {})[0] == 409
        assert unrelated.poll() is None and driver.poll() is None
    finally:
        for p in (unrelated, driver):
            p.kill()
            p.wait()


# Two Stops at once (two windows, or a double press) end the run's tree once: one SIGTERM reaches
# its driver, the other Stop sends nothing and says it is already stopping.
@pytest.mark.skipif(sys.platform == "win32", reason="counts the SIGTERM a driver receives; Windows has no signal to send it")
def test_two_stops_at_once_send_one_sigterm(ui, ready, monkeypatch, tmp_path):  # noqa: F811
    import os
    import subprocess
    import sys
    import threading

    from harness.host import runs

    state, _started = ready
    _waiting(state.host_runs_root, "host-c1")
    seen = tmp_path / "sigterms"
    # The driver counts each SIGTERM it gets (a line each) and ends after the grace's kill.
    code = ("import signal, sys, time\n"
            f"def on(*_):\n    open({str(seen)!r}, 'a').write('TERM\\n')\n"
            "signal.signal(signal.SIGTERM, on)\n"
            f"open({str(seen) + '.ready'!r}, 'w').close()\n"
            "while True: time.sleep(0.05)\n")
    driver = subprocess.Popen([sys.executable, "-c", code, "host", "host-c1"],
                              start_new_session=True)
    real = runs.describe
    monkeypatch.setattr(runs, "describe", lambda run_dir: {**real(run_dir), "state": "running",
                                                           "pid": driver.pid})
    try:
        # Its SIGTERM handler is in place before anything presses Stop.
        deadline = time.monotonic() + 20
        while not Path(str(seen) + ".ready").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        answers = []
        go = threading.Barrier(2)

        def press():
            go.wait()
            answers.append(call(ui, "POST", "/api/entry-runs/host-c1/stop", {}))

        presses = [threading.Thread(target=press) for _ in range(2)]
        for t in presses:
            t.start()
        for t in presses:
            t.join(30)
        codes = sorted(a[0] for a in answers)
        assert codes == [200, 202], answers
        assert next(a[1] for a in answers if a[0] == 200)["already_stopping"] is True
        # A third press while it is still ending sends nothing either.
        assert call(ui, "POST", "/api/entry-runs/host-c1/stop", {})[0] == 200
        deadline = time.monotonic() + 30
        while driver.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        assert driver.poll() is not None, "the tree did not end"
        assert seen.read_text(encoding="utf-8").splitlines() == ["TERM"], seen.read_text(encoding="utf-8")
    finally:
        if driver.poll() is None:
            os.killpg(driver.pid, 9)
            driver.wait()


# Each kind of event reads in words; an unknown one is left out.
def test_event_words():
    assert host_runs.event_words({"event": "host_started", "resumed": True}) == "Resumed."
    assert "refused a connection" in host_runs.event_words(
        {"event": "adapter_control", "control": "gate_refused", "reason": "evil.example"})
    assert host_runs.event_words({"event": "host_ended", "kind": "completed",
                                  "detail": "the workflow reached its end"}).startswith("Finished")
    assert "branch haskap/x" in host_runs.event_words(
        {"event": "host_applied", "branch": "haskap/x", "repo": "/r"})
    without = "These links in your project lead out of it, and what they lead to is not sent to the machine: data."
    assert host_runs.event_words({"event": "adapter_control", "control": "links_not_sent", "reason": without}) == without
    assert host_runs.event_words({"event": "something_else"}) == ""


# The process driving a host run: `harness host` by its command line (a stand-in here), in its
# own session, with a child of its own. Returns: the Popen.
def _driver(rid: str):
    import subprocess
    import sys

    # It ignores SIGTERM, as a hung process does: only the kill after Stop's grace ends it.
    code = ("import signal, subprocess, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); "
            "time.sleep(600)")
    return subprocess.Popen([sys.executable, "-c", code, "host", rid], start_new_session=True)


# Returns: The pids of the processes in session sid that still run.
def _in_session(sid: int) -> list[int]:
    import os

    out = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            if os.getsid(int(p.name)) == sid and (p / "stat").read_text(encoding="utf-8").split()[2] != "Z":
                out.append(int(p.name))
        except (OSError, IndexError):
            continue
    return out


# Stop ends a host run's whole process tree from a window that did not start it: the process is
# found from the run's own record (its pid) and verified as the one driving that run before any
# signal (harness.ui.host_runs.stop through harness.runtime.run_control.end_tree); its child
# ends with it, and a process that ignores SIGTERM is killed once Stop's grace is over. While it
# is still ending the run is not resumed beside it. A recorded pid that is gone, or is a process
# not driving this run, stops nothing. (The old run page's loop-run stop from a later window,
# tests/security/test_run_ownership.py and test_exec_paths.py, went with it, M13 S4.)
@pytest.mark.skipif(sys.platform == "win32", reason="finds the tree by its POSIX session (/proc); Windows ends it as kill_tree does, tested there")
def test_a_window_that_did_not_start_a_host_run_stops_its_whole_tree(ui, ready, monkeypatch):  # noqa: F811
    import os
    import subprocess
    import sys

    from harness.host import runs

    state, _started = ready
    _waiting(state.host_runs_root, "host-s1")
    real = runs.describe
    pid = {"now": 0}
    monkeypatch.setattr(runs, "describe", lambda run_dir: {**real(run_dir), "state": "running",
                                                           "pid": pid["now"]})
    # Missing, gone, or not the run's driver: refused, and nothing is signalled.
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)",
                                  "host", "host-other"], start_new_session=True)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    driver = None
    try:
        for p in (gone.pid, bystander.pid, os.getpid()):
            pid["now"] = p
            status, out = call(ui, "POST", "/api/entry-runs/host-s1/stop", {})
            assert status == 409, (p, out)
        assert bystander.poll() is None, "a process driving another run was signalled"
        driver = _driver("host-s1")
        deadline = time.monotonic() + 10
        while len(_in_session(driver.pid)) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(_in_session(driver.pid)) == 2
        pid["now"] = driver.pid
        status, out = call(ui, "POST", "/api/entry-runs/host-s1/stop", {})
        assert status == 202 and out["ok"], out
        time.sleep(1)
        assert driver.poll() is None, "SIGTERM is ignored: it lives until the grace is over"
        status, out = call(ui, "POST", "/api/entry-runs/host-s1/resume", {})
        assert status == 409, ("resumed beside the process still ending", out)
        deadline = time.monotonic() + 30
        while _in_session(driver.pid) and time.monotonic() < deadline:
            driver.poll()
            time.sleep(0.1)
        driver.poll()
        assert _in_session(driver.pid) == [], "the run's process tree outlived its Stop"
    finally:
        for p in (bystander, driver):
            if p is not None and p.poll() is None:
                os.killpg(p.pid, 9)
                p.wait()
