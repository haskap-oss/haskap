# tests/ui/test_run_help_ui.py
# Purpose: Checks in a real Chrome the two helps around a host run (page/run_help.js): the
#   estimate line on an entry's start form; on a run that waits for you, the "needs you" card
#   (what happened, why, the options) with Explain this, which starts `harness host explain`
#   at the chosen level and shows its answer, and the estimate against what the run used; and
#   Settings > Approval's "Before and after a run" card saving its choices. Nothing scrolls
#   sideways on a phone. A host-written run folder and a stand-in for `harness host` stand in
#   for the host.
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
            with open(d / "host" / "explanations.jsonl", "a") as fh:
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
                                               "status": 200}) + "\n")
    ui = host_runs._ui_dir(state, "host-help1")
    ui.mkdir(parents=True, exist_ok=True)
    (ui / "estimate.json").write_text(json.dumps({"total": {"requests": {
        "low": 1, "median": 1, "high": 2}}, "words": "x"}))
    run_help_settings.save({"explain": {"level": "detailed"}})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/gitleaks';"
                " await until(() => { const p = document.querySelector('[data-part=estimate]'); return p && !p.hidden; }, 20000);"
                " return 1")
        line = page.js("return document.querySelector('[data-part=estimate]').innerText")
        assert line.startswith("Estimate: It calls no model; Haskap's own:"), line
        page.js("location.hash = '#entryrun/host-help1';"
                " await until(() => document.querySelector('[data-part=needs-you]'), 20000); return 1")
        got = page.js("""const c = document.querySelector('[data-part=needs-you]');
            return {text: c.innerText, level: c.querySelector('[data-part=needs-you-level]').value,
              est: document.querySelector('[data-part=estimate-actual]').innerText}""")
        assert got["text"].startswith("Waiting for you") and "Keep it?" in got["text"]
        assert "Options: approve, ask for changes, reject." in got["text"]
        assert got["level"] == "detailed"
        assert got["est"] == "Estimated 1–2 requests; used so far 1 (Haskap’s own: 1)."
        page.js("const s = document.querySelector('[data-part=needs-you-level]'); s.value = 'beginner';"
                " document.querySelector('[data-part=needs-you-ask]').click();"
                " await until(() => document.querySelector('[data-part=needs-you-said]'), 20000); return 1")
        assert _arg(seen[-1], "--level") == "beginner" and "explain" in seen[-1]
        assert "Your approval is needed" in page.js(
            "return document.querySelector('[data-part=needs-you-said]').innerText")
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("location.hash = '#settings/approval';"
                " await until(() => document.querySelector('[data-part=run-help-settings]'), 20000);"
                " const c = document.querySelector('[data-part=run-help-estimates]'); c.click();"
                " await until(() => /Saved/.test(document.querySelector('[data-part=run-help-status]').innerText), 10000);"
                " return 1")
        assert run_help_settings.current()["estimates"]["show"] is False
        assert not page.errors, page.errors
    finally:
        page.close()
