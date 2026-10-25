# tests/ui/test_planner_search_profile_ui.py
# Purpose: Checks in Chrome the Task Planner's Web search choice on its Agent profile,
#   and that choosing it starts no search and no runtime.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Task Planner offers Auto (the default), On and Off beside its models; the Picture
# reader keeps its "None" line because it does not search.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("planner-search-profile-ui")
OPUS = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}


# The Task Planner profile offers auto, on and off with auto checked and Off can be
# chosen; Designer shows "None" with no choice; no search class or claude,
# codex or kimi process is started.
# Search classes in harness.research.search and helper_search, and subprocess.Popen, are
# patched to record any start.
def test_the_task_planner_profile_has_auto_on_off_and_choosing_starts_no_search(
        journey, monkeypatch, tmp_path):
    from harness.research import helper_search, search
    from tests.support.browser import Page

    rts = tw.routes(monkeypatch, connected=("claude-code",))
    for pid in ("spec", "designer"):
        ap.save(pid, OPUS, [], rts=rts)
    started: list = []
    for mod in (search, helper_search):
        for name in dir(mod):
            cls = getattr(mod, name)
            if isinstance(cls, type) and cls.__module__ == mod.__name__ and "search" in vars(cls):
                monkeypatch.setattr(cls, "search", lambda *a, **k: started.append(a))
    real = subprocess.Popen.__init__

    # Records a start of a claude, codex or kimi executable, then runs the real
    # Popen.__init__.
    def popen(self, args, *a, **k):
        argv = [args] if isinstance(args, (str, bytes)) else list(args or [])
        if argv and Path(str(argv[0])).name.startswith(("claude", "codex", "kimi")):
            started.append(argv[0])
        return real(self, args, *a, **k)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles/spec")
        page.js("await until(() => document.getElementById('aprof-ws-spec'), 30000); return 1")
        got = page.js("const b = document.getElementById('aprof-ws-spec');"
                      " return {values: [...b.querySelectorAll('input[type=radio]')].map(r => r.value),"
                      " checked: (b.querySelector('input:checked') || {}).value, text: b.innerText}")
        assert got["values"] == ["auto", "on", "off"] and got["checked"] == "auto", got
        assert "None:" not in got["text"], got
        page.click("label[for=aprof-ws-mode-spec-off]")
        assert page.js("return document.querySelector('#aprof-ws-spec input:checked').value") == "off"
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('aprof-ws-spec').scrollIntoView({block: 'center'});"
                    " await new Promise(r => setTimeout(r, 400)); return 1")
            time.sleep(0.2)
            page.shot(SHOTS / "profile-task-planner-web-search-desktop-standin.png")
        page.js("location.hash = '#agent-profiles/designer';"
                " await until(() => document.getElementById('aprof-ws-designer'), 30000); return 1")
        text = page.js("return document.getElementById('aprof-ws-designer').innerText")
        assert "None: it works before the run starts" in text, text
        assert not page.js("return document.querySelectorAll("
                           + json.dumps("#aprof-ws-designer input[type=radio]") + ").length")
        assert started == [], "choosing started no search and no runtime"
        assert page.errors == [], page.errors
    finally:
        page.quit()
