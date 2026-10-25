# tests/ui/test_resume_search_switch.py
# Purpose: Checks resuming a run with another search connection through the UI server
#   and the run page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Two cases: a run paused when its provider stopped it (a plan limit, or search refused;
# the continuation's decision) and a run that was stopped (a plain resume). The server
# checks the choice before anything starts, against the run's saved team and kept
# permissions, and passes it to the resumed run as the --search-* arguments its record
# is made from; a choice that may not be made starts nothing and decides nothing.
# The resumed processes are not run here (the journeys run them:
# tests/journeys/test_search_switch_journey.py).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.config import load_config
from harness.record import checkpoints
from harness.research import search_policy as sp
from harness.runtime import search_settings as ss
from tests.subscriptions.test_subscription_policy import CONFIG, paused_run
from tests.support import team_world as tw
from tests.support.shots import shots_dir


# Stand-in for the resumed process that spawn returns: a fixed pid that never exits.
class _Proc:
    pid = 4545

    # Returns None: the process is still running.
    def poll(self):
        return None


# A UIState over scratch config and state folders with stand-in routes, a spawn that
# records its argv instead of starting a process, and no working-copy block on resume.
# Returns: a dict with the state, the recorded argv list and the runs folder.
@pytest.fixture
def ui(tmp_path, monkeypatch):
    from harness.ui import server

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    tw.routes(monkeypatch)
    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs"})
    state = server.UIState(config, CONFIG, tmp_path / "tickets")
    spawned: list = []
    state.spawn = lambda argv, **kw: (spawned.append(list(argv)), _Proc())[1]
    from harness.ui import working_copy

    monkeypatch.setattr(working_copy, "blocks_resume", lambda *a, **kw: None)
    return {"state": state, "spawned": spawned, "runs": tmp_path / "runs"}


# Writes a saved workflow.json for run: a ChatGPT team with required ChatGPT search.
# Returns: the saved definition.
def _saved(run: Path) -> dict:
    p = {"stack": ["prepare", "implement", "independent-review"],
         "agents": {"research": {"profile": "research", "chain": [tw.sel("chatgpt", tw.GPT)]},
                    "builder-a": {"profile": "builder", "chain": [tw.sel("chatgpt", tw.GPT)]}},
         "run_usd": 3.0, "search_connection": "chatgpt", "search_required": True}
    d = {"version": 4, "parameters": sp.attach(p, task_text="cite the latest release")}
    (run / "workflow.json").write_text(json.dumps(d))
    return d


# Returns the argument that follows flag in argv.
def _after(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


# A paused run resumed with another search connection passes the connection, who chose
# it and the reason to the resumed command, and records one approved decision.
@pytest.mark.usefixtures("web_search_on")
def test_a_paused_run_resumes_on_the_search_connection_the_person_chose(ui, monkeypatch):
    from harness.subscription import continuation

    run = paused_run(ui["runs"], "run-paused", reset_at=None)
    _saved(run)
    monkeypatch.setattr(continuation, "refusal_for", lambda *a, **kw: "")
    got = ui["state"].continuation_action("run-paused", {
        "action": "resume", "key": "k1", "search_connection": "glm-coding",
        "search_reason": "ChatGPT refused search"})
    assert got["ok"] and got.get("run_id"), got
    [argv] = ui["spawned"]
    assert _after(argv, "--search-connection") == "glm-coding"
    assert _after(argv, "--search-by") == "the run page"
    assert _after(argv, "--search-reason") == "ChatGPT refused search"
    assert "--search-approve-usd" not in argv
    # The decision is the person's, recorded once, as any resume's.
    assert [r["state"] for r in checkpoints.records(run)] == ["approved"]


# A paid search route without its approval, or the connection the run already uses, is
# refused; nothing is spawned and no decision is recorded.
@pytest.mark.usefixtures("web_search_on")
def test_a_choice_that_may_not_be_made_starts_nothing_and_decides_nothing(ui, monkeypatch):
    from harness.subscription import continuation

    run = paused_run(ui["runs"], "run-paused2", reset_at=None)
    _saved(run)
    monkeypatch.setattr(continuation, "refusal_for", lambda *a, **kw: "")
    # The paid route without its own approval (and paid search off): refused.
    got = ui["state"].continuation_action("run-paused2", {
        "action": "resume", "key": "k2", "search_connection": "kimi"})
    assert not got["ok"] and "Kimi Platform web search (paid API) cannot be chosen" in got["error"]
    # The connection the run already uses: refused too.
    got = ui["state"].continuation_action("run-paused2", {
        "action": "resume", "key": "k3", "search_connection": "chatgpt"})
    assert not got["ok"] and "already this run's search connection" in got["error"]
    assert ui["spawned"] == [] and checkpoints.records(run) == []


# A stopped run refuses an unknown search connection and resumes with a valid one passed
# as --search-* arguments; another stopped run resumed without a choice starts as before,
# with no --search-* argument.
@pytest.mark.usefixtures("web_search_on")
def test_a_stopped_run_resumes_with_the_choice_and_without_one_as_before(ui):
    from harness.record import events
    from tests.support import trouble_world as tw_

    log, _ = tw_.start(ui["runs"], "run-stopped")
    log.record(events.RunInterrupted())
    _saved(ui["runs"] / "run-stopped")
    refused = ui["state"].resume_run("run-stopped", request_id="r-1",
                                     search={"connection": "nowhere", "reason": ""})
    assert refused["started"] is False and "not a search connection" in refused["error"]
    assert ui["spawned"] == []
    got = ui["state"].resume_run("run-stopped", request_id="r-2",
                                 search={"connection": "claude-code", "reason": "quota used up"})
    assert got["started"], got
    [argv] = ui["spawned"]
    assert _after(argv, "--search-connection") == "claude-code"
    assert _after(argv, "--search-reason") == "quota used up"
    log2, _ = tw_.start(ui["runs"], "run-stopped-plain")
    log2.record(events.RunInterrupted())
    _saved(ui["runs"] / "run-stopped-plain")
    plain = ui["state"].resume_run("run-stopped-plain", request_id="r-3")
    assert plain["started"], plain
    [_, argv2] = ui["spawned"]
    assert "run-stopped-plain" in " ".join(argv2)
    assert not [a for a in argv2 if a.startswith("--search-")], argv2


# The search choices offered for a paused run come from its saved workflow: the current
# ChatGPT search and the eligible Claude Code and GLM Coding Plan searches.
@pytest.mark.usefixtures("web_search_on")
def test_the_live_view_offers_the_choices_for_a_resumable_run(ui):
    from harness.research import search_switch
    from harness.ui import server

    run = paused_run(ui["runs"], "run-paused3", reset_at=None)
    d = _saved(run)
    view = search_switch.choices(server.workflow_def_saved(run))
    assert view == search_switch.choices(d)
    assert view["current"]["connection"] == "chatgpt" and [
        c["connection"] for c in view["choices"] if c["eligible"]] == ["claude-code", "glm-coding"]


# ------------------------------------------------------------------ the run page, in Chrome

# In Chrome: a stopped run's page shows "Search connection" beside Resume (kept unless
# changed, paid Kimi search disabled); picking the GLM Coding Plan and a reason makes
# Resume pass exactly those.
# Serves its own UI server with a recording spawn; screenshots (stand-in record) go to
# HASKAP_TEST_SHOTS when it is set.
@pytest.mark.usefixtures("web_search_on")
@pytest.mark.browser
@pytest.mark.parametrize("size", ["desktop"])
def test_the_run_page_offers_the_choice_and_resume_carries_it(tmp_path, monkeypatch, size):
    import threading
    import time

    from harness.record import events
    from harness.ui import server, working_copy
    from tests.support import signin
    from tests.support import trouble_world as tw_
    from tests.support.browser import Page

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    tw.routes(monkeypatch)
    runs = tmp_path / "runs"
    log, run = tw_.start(runs, "run-stopped-page")
    log.record(events.RunInterrupted())
    _saved(run)
    config = load_config(CONFIG).model_copy(update={"runs_root": runs})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    spawned: list = []
    monkeypatch.setattr(state, "spawn", lambda argv, **kw: spawned.append(list(argv)) or _Proc())
    monkeypatch.setattr(working_copy, "blocks_resume", lambda *a, **kw: None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    try:
        signin.open_signed_in(page, {"base": base, "session": signin.owner_session(base)},
                              "/#run/run-stopped-page")
        page.js("await until(() => document.querySelector('[data-part=resume-search]')"
                " && document.querySelector('[data-part=resume-run]'), 30000); return 1", timeout=60)
        summary = page.js("return document.querySelector('[data-part=resume-search] summary').textContent")
        assert summary == "Search connection: ChatGPT plan search (Codex)"
        opts = page.js("return [...document.querySelectorAll('#resume-search option')]"
                       ".map(o => [o.value, o.disabled, o.textContent])")
        assert opts[0] == ["", False, "Keep ChatGPT plan search (Codex)"]
        assert ["glm-coding", False, "GLM Coding Plan search (Z.ai Web Search MCP)"] in opts
        assert [o[1] for o in opts if o[0] == "kimi"] == [True]       # paid: not offered here
        page.js("const d = document.querySelector('[data-part=resume-search]'); d.open = true;"
                " const s = document.getElementById('resume-search'); s.value = 'glm-coding';"
                " s.dispatchEvent(new Event('change'));"
                " document.getElementById('resume-search-reason').value = 'ChatGPT refused search';"
                " d.scrollIntoView({block: 'center'}); return 1")
        shots = shots_dir("resume-search-switch")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            time.sleep(0.4)
            page.shot(Path(shots) / f"resume-search-choice-{size}-standin.png")
        page.js("document.querySelector('[data-part=resume-run]').click(); return 1")
        deadline = time.monotonic() + 15
        while not spawned and time.monotonic() < deadline:
            time.sleep(0.05)
        [argv] = spawned
        assert _after(argv, "--search-connection") == "glm-coding"
        assert _after(argv, "--search-reason") == "ChatGPT refused search"
        assert _after(argv, "--search-by") == "the run page"
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
