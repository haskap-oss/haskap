# tests/ui/test_entry_start_second_ui.py
# Purpose: Checks in a real Chrome the start form's second connection (page/catalog.js,
#   data-part=entry-start-model-2): on Ralph Orchestrator's page it offers None and each
#   connection the entry works on (not one it does not), and Start with a second connection
#   chosen sends it in the start request (second_model) and starts the host with
#   --second-model; on an entry that takes one connection (GPT Researcher) or none (gitleaks)
#   it is not shown. The host itself is not run (a stand-in records what it was given).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_run_ui import _fake_host, _page
from tests.ui.test_entry_start import CONNS, _arg
from tests.ui.test_entry_start_second import OPENAI, RALPH

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# Opens entry's catalog page and waits for its start form. Returns: 1.
OPEN = ("location.hash = '#catalog/{entry}';"
        " await until(() => document.querySelector('[data-part=entry-start] [data-part=entry-start-go]'), 20000);"
        " return 1")


# Ralph's form offers a second connection; the one chosen goes with Start to the host. GPT
# Researcher's and gitleaks' forms have no second connection.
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
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    host_runs._REQUESTS.clear()
    page = _page(journey, tmp_path)
    try:
        for entry, model in (("gpt-researcher", True), ("gitleaks", False)):
            page.js(OPEN.format(entry=entry))
            got = page.js("""const s = document.querySelector('[data-part=entry-start]');
                return {model: !!s.querySelector('[data-part=entry-start-model]'),
                  second: !!s.querySelector('[data-part=entry-start-model-2]'),
                  text: s.innerText}""")
            assert got["model"] is model and not got["second"], (entry, got)
            assert "second connection" not in got["text"], entry
        page.js(OPEN.format(entry=RALPH))
        form = page.js("""const s = document.querySelector('[data-part=entry-start]');
            const two = s.querySelector('[data-part=entry-start-model-2]');
            return {first: s.querySelector('[data-part=entry-start-model]').value,
              options: [...two.options].map(o => [o.value, o.textContent]), value: two.value,
              off: [...two.options].filter(o => o.disabled).map(o => o.value),
              shown: !!(two.offsetWidth || two.offsetHeight) && !two.closest('[hidden]'),
              label: two.closest('label').innerText, disabled: s.querySelector('[data-part=entry-start-go]').disabled}""")
        assert form["shown"] and not form["disabled"], form
        assert form["first"] == CONNS[0]["ref"] and form["value"] == ""
        assert form["options"] == [["", "None"], [CONNS[0]["ref"], "Anthropic: claude-haiku-4-5"],
                                   [OPENAI["ref"], "OpenAI: gpt-6-luna"]], form["options"]
        # The first connection's own route cannot be chosen again (the server refuses it).
        assert form["off"] == [CONNS[0]["ref"]], form["off"]
        assert "second connection" in form["label"] and "gate" not in form["label"].lower()
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        # The start request is noted on its way out, then sent as it was.
        page.js("""window.__starts = [];
            const real = window.fetch;
            window.fetch = (url, init) => { if (String(url).includes('/start') && init && init.body) window.__starts.push(JSON.parse(init.body)); return real(url, init); };
            const s = document.querySelector('[data-part=entry-start]');
            s.querySelector('[data-part=entry-start-task]').value = 'Review this change.';
            s.querySelector('[data-part=entry-start-works] input[value=project]').click();
            const two = s.querySelector('[data-part=entry-start-model-2]');
            two.value = 'SECOND'; two.dispatchEvent(new Event('change', {bubbles: true}));
            return 1""".replace("SECOND", OPENAI["ref"]))
        page.click("[data-part=entry-start] [data-part=entry-start-go]")
        page.js("await until(() => location.hash.startsWith('#entryrun/'), 15000); return 1")
        starts = page.js("return window.__starts || []")
        assert len(starts) == 1, starts
        assert starts[0]["second_model"] == OPENAI["ref"]
        assert starts[0]["model"] == CONNS[0]["ref"] and starts[0]["works_on"] == "project"
        [argv] = seen
        assert _arg(argv, "--model") == CONNS[0]["ref"]
        assert _arg(argv, "--second-model") == OPENAI["ref"]
        assert not page.errors, page.errors
    finally:
        page.close()
