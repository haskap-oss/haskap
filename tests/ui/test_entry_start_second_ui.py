# tests/ui/test_entry_start_second_ui.py
# Purpose: Checks in a real Chrome a run's second connection, which Haskap's questions set
#   (page/new_planner.js, page/plan.js, harness/ui/plan_runs.py): on a plan with Ralph
#   Orchestrator (an entry that takes two connections) the second chosen in the questions' panel
#   shows in the plan's setup line, goes with Start run, and starts the host with --second-model;
#   one on the first connection's own route is not taken (the server refuses it), and a plan whose
#   entry takes one connection (GPT Researcher) has none. The host itself is not run (a stand-in
#   records what it was given).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import planner_standin
from tests.ui.test_entry_run_ui import _fake_host, _page
from tests.ui.test_entry_start import CONNS, _arg
from tests.ui.test_entry_start_second import OPENAI, RALPH

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# Haskap's questions: the model, then the second connection (OpenAI, or the first's own route).
SURVEY = {"questions": [
    {"question": "Which model should it run on?", "sets": "model", "options": [
        {"label": "Claude Haiku 4.5 on your API key", "value": CONNS[0]["ref"]},
        {"label": "GPT-6 Luna on your API key", "value": OPENAI["ref"]}]},
    {"question": "Which second connection for the reviewers?", "sets": "second_model", "options": [
        {"label": "GPT-6 Luna on your API key", "value": OPENAI["ref"]},
        {"label": "Claude Haiku 4.5 again", "value": CONNS[0]["ref"]}]}]}

# Starts a conversation, answers Haskap's questions in the panel with options ``picks`` (1-based),
# and waits for the plan's setup line. Returns: the setup line.
TALK = """const r = await post('/api/agents/planner', {request: 'Review my change', connection: 'CONN'});
  location.hash = '#planner/' + r.id;
  for (const n of PICKS) {
    const b = await until(() => document.querySelector('#np-survey .np-survey-opt[data-n="' + n + '"]'), 30000);
    const count = document.querySelector('#np-survey [data-part=np-survey-count]').innerText;
    b.click();
    await until(() => !document.getElementById('np-survey')
      || document.querySelector('#np-survey [data-part=np-survey-count]').innerText !== count, 30000);
  }
  const s = await until(() => document.querySelector('#plan-card [data-part=plan-setup]'), 30000);
  await until(() => document.getElementById('plan-start') && !document.getElementById('plan-start').disabled, 30000);
  return s.innerText"""


def _plan(entry: str, entry_point: str) -> dict:
    return {"title": "Review my change", "goal": "A verdict on the change",
            "kill_criteria": ["the change breaks the build"],
            "plan": [{"entry": entry, "entry_point": entry_point, "does": "review the change"}]}


# Ralph's run takes the second connection chosen in the questions and starts the host with it; one
# on the first's own route is not taken, and GPT Researcher's run (one connection) has none.
def test_a_second_connection_is_chosen_and_sent_only_where_it_is_taken(journey, tmp_path,
                                                                     monkeypatch):
    from harness.entries import install
    from harness.runtime import child_reaper

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    seen = _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(host_runs, "connections_for",
                        lambda m: [dict(c) for c in (*CONNS, OPENAI)])
    # The same connections are the models Haskap's questions may offer.
    from harness.haskap_agents import hosting

    monkeypatch.setattr(hosting, "offered_refs", lambda: [c["ref"] for c in (*CONNS, OPENAI)])
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    host_runs._REQUESTS.clear()
    standin = planner_standin.install(monkeypatch)
    for entry, point in ((RALPH, "review"), ("gpt-researcher", "research"), (RALPH, "review")):
        standin.queue += [[("call", "ask_questions", SURVEY), ("text", "A few questions first.")],
                          [("call", "propose_task", _plan(entry, point)), ("text", "Here is the plan.")]]
    page = _page(journey, tmp_path)

    def talk(picks: list[int]) -> str:
        return page.js(TALK.replace("CONN", planner_standin.CONNECTION)
                       .replace("PICKS", repr(picks)), timeout=120)
    try:
        # Ralph, the second on the first connection's own route: not taken.
        same = talk([1, 2])
        # GPT Researcher takes one connection: no second, whatever the answer.
        one = talk([1, 1])
        # Ralph with OpenAI as the second: shown, sent and given to the host.
        two = talk([1, 1])
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("""window.__starts = [];
            const real = window.fetch;
            window.fetch = (url, init) => { if (String(url).includes('/start') && init && init.body) window.__starts.push(JSON.parse(init.body)); return real(url, init); };
            document.getElementById('plan-start').click();
            await until(() => window.__starts.length && document.querySelector('[data-part=run-strip]:not([hidden])'), 15000); return 1""")
        starts = page.js("return window.__starts || []")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert same.startswith("claude-haiku-4-5 on Anthropic · "), same
    assert one.startswith("claude-haiku-4-5 on Anthropic · "), one
    assert "second" not in same.lower() and "gpt-6-luna" not in same + one
    assert two.startswith("claude-haiku-4-5 on Anthropic and gpt-6-luna on OpenAI · "), two
    assert two.endswith("from your answers") and "gate" not in two.lower()
    assert len(starts) == 1, starts
    [argv] = seen
    assert _arg(argv, "--model") == CONNS[0]["ref"]
    assert _arg(argv, "--second-model") == OPENAI["ref"]
