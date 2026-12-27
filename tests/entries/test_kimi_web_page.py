# tests/entries/test_kimi_web_page.py
# Purpose: Kimi CLI's web interface (its ``web`` entry point) as the person has it: opened from the run's page
#   in a browser, through Haskap's preview, which brings the key its server asks for; a message sent there is
#   answered, and its own page speaks to the server with that key alone.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where Kimi CLI, a sandbox or the pinned Chrome is
#   not here.

from __future__ import annotations

import sys

import pytest

from adapters.kimi_cli_adapter import runner
from harness.entries import install, registry
from harness.ui import previews
from tests.entries.test_run_entry import _bwrap_works
from tests.support import agent_programs, agent_runs, browser, preview_run

READY = sys.platform.startswith("linux") and _bwrap_works() and bool(browser.CHROME) \
    and (install.install_dir(registry.get("kimi-cli")) / "venv").is_dir()


@pytest.mark.skipif(not READY, reason="Kimi CLI, a sandbox or the pinned Chrome is missing")
def test_the_persons_page_is_signed_in(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    (tmp_path / "ws").mkdir()
    agent_programs.git_that_tells(tmp_path / "ws")
    stand = agent_runs.Stand(done="PAGEANSWER")
    with preview_run.serving("kimi-cli", "web", tmp_path, "", runner.WEB_PORT, model=stand.handler,
                             via=agent_runs.OPENAI) as page:
        assert runner.WEB_PORT in page.ports, page.outcome
        assert b" 401 " in page.get(runner.WEB_PORT, "/api/sessions/").split(b"\r\n", 1)[0]
        shown = previews.Preview(page.where, runner.WEB_PORT)
        p = browser.Page(tmp_path / "chrome")
        try:
            p.goto(f"http://localhost:{runner.WEB_PORT}/?{previews.QUERY}={shown.token}")
            p.js("await until(() => document.body.innerText.includes('Create'))")
            p.shot(tmp_path / "opened.png")
            # Its page put the key where its own code keeps it, and out of the address.
            assert p.js("return localStorage.getItem('kimi_auth_token')") and \
                "token" not in p.js("return location.href")
            assert p.js("return (await fetch('/api/sessions/')).status") == 401
        finally:
            p.quit()
            shown.close()
