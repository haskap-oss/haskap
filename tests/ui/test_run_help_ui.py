# tests/ui/test_run_help_ui.py
# Purpose: Checks in a real Chrome the helps around a host run (page/entry_run.js, page/run_help.js):
#   on a run that waits for you, Haskap's message in its Chat (what happened, why, the options as buttons) with
#   Explain this, which starts `harness host explain` at the level chosen beside it on the card
#   and shows its answer, and the estimate against what the run used; Settings keeps no "Before
#   and after a run" card (it went: Explain this is always on the card). Nothing scrolls
#   sideways on a phone. A host-written run folder and a stand-in for `harness host` stand in
#   for the host. (The estimate line of the Catalog's start form went with that form: a run now
#   starts from Haskap's plan, which shows no estimate.)
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, run_help_settings
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_entry_start import _arg, _Proc, _waiting

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# A stand-in for `harness host`: an explain writes the run's explanation. Returns: the argvs.
def _fake_host(state, root) -> list[list[str]]:
    seen: list[list[str]] = []

    def spawn(argv, **kw):
        seen.append(list(argv))
        if argv[argv.index("host") + 1] == "explain":
            d = root / argv[argv.index("explain") + 1]
            with open(d / "host" / "explanations.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": 1, "level": _arg(argv, "--level"),
                                     "status": "explained", "model": "claude-code/x",
                                     "text": "Your approval is needed because ..."}) + "\n")
        return _Proc(argv)

    state.host_spawn = spawn
    return seen


def test_the_needs_you_card_explain_this_and_the_estimate(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.runtime import child_reaper

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    seen = _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "p"})
    d = _waiting(state.host_runs_root, "host-help1")
    (d / "proxy.jsonl").write_text(json.dumps({"grant_id": "g", "call_id": "review-check-x",
                                               "status": 200}) + "\n", encoding="utf-8")
    ui = host_runs._ui_dir(state, "host-help1")
    ui.mkdir(parents=True, exist_ok=True)
    (ui / "estimate.json").write_text(json.dumps({"total": {"requests": {
        "low": 1, "median": 1, "high": 2}}, "words": "x"}), encoding="utf-8")
    run_help_settings.save({"explain": {"level": "detailed"}})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#entryrun/host-help1';"
                " await until(() => document.querySelector('[data-part=run-state-card] [data-part=entry-run-state] [data-part=rc-more]'), 20000); return 1")
        # (The estimate is in the Workspace's Activity.)
        page.js("document.querySelector('[data-part=ws-open]').click(); document.getElementById('ws-tab-activity').click();"
                " await until(() => (document.querySelector('[data-part=estimate-actual]') || {}).textContent, 20000); return 1")
        got = page.js("""const c = document.querySelector('[data-part=entry-run-state]');
            return {text: c.innerText, buttons: [...c.querySelectorAll('button')].filter(b => b.offsetParent).map(b => b.innerText),
              est: document.querySelector('[data-part=estimate-actual]').textContent}""")
        # Haskap's last card in the run's chat is the finish card: what it made, its checks, Approve
        # and Ask for changes; Reject and Explain this are in ⋯. The estimate against what it used
        # is with the Activity totals.
        assert got["text"].startswith("“gitleaks” is done. Everything passed."), got["text"]
        assert got["buttons"] == ["Approve", "Ask for changes", "See the change", "⋯"], got["buttons"]
        assert got["est"] == "Estimated 1–2 requests; used so far 1 (Haskap’s own: 1)."
        page.js("document.querySelector('[data-part=rc-more]').click();"
                " document.querySelector('[data-part=rc-explain-open]').click(); return 1")
        # Explain this asks at the level chosen beside it (the one saved earlier, at first).
        assert page.js("return document.querySelector('[data-part=needs-you-level]').value") == "detailed"
        page.js("document.querySelector('[data-part=needs-you-ask]').click();"
                " await until(() => document.querySelector('[data-part=needs-you-said]'), 20000); return 1")
        assert _arg(seen[-1], "--level") == "detailed" and "explain" in seen[-1]
        assert "Your approval is needed" in page.js(
            "return document.querySelector('[data-part=needs-you-said]').innerText")
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        # The old address of "Before and after a run" opens Models, with no such card.
        page.js("location.hash = '#settings/models/run-help';"
                " await until(() => document.getElementById('key-cap'), 20000); return 1")
        assert page.js("return location.hash") == "#settings/models"
        assert not page.js("return !!document.querySelector('[data-part=run-help-settings]')")
        assert not page.errors, page.errors
    finally:
        page.close()
