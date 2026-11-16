# tests/spending/test_checkpoint_names.py
# Purpose: Checks that a spending checkpoint names agents and stages as a person
#   reads them on the run page, while the record keeps the role ids.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A real sandboxed run on the scripted models (tests/support/workcopy_world.py)
# pauses at its review threshold, and the record states the reason with role ids
# ("security_reviewer or architecture_reviewer call(s) cannot start"). The run page
# shows the same stop with the names the rest of the page uses
# (harness.ui.troubleshooting.budget_text), on desktop and phone, and no raw role
# id appears in the page's normal view.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import re

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.storage.test_moved_working_copy_run import (  # noqa: F401 - fixture
    run_page,
    ui,
)
from tests.storage.test_origin_moved_during_pause import jsonl, shot
from tests.support import workcopy_world as ww

# Role and agent ids as records write them (harness.models.Role values, the
# saved definition's slot ids, compiled builder ids): none belongs in prose.
RAW = re.compile(r"(?<![\w/.-])(security_reviewer|architecture_reviewer|rnd_compare|"
                 r"dependency_check|test_engineer|browser_acceptance|visual_inspector|"
                 r"simulated_user|synthesizer|security-reviewer|design-reviewer|"
                 r"dependency-check|builder-[a-z0-9-]+)(?![\w/-])")


# Checks that budget_text replaces role ids, the stage key and the model id with
# names, makes the call count grammatical, and leaves an unknown id as words.
def test_budget_text_names_agents_stages_and_models_and_counts_calls():
    from harness.ui.run_troubleshooting import budget_text

    said = budget_text("4 security_reviewer or architecture_reviewer call(s) cannot start: "
                       "$1.50 is left in the stage 'review' allowance, and each needs a ceiling "
                       "of at least $0.32 (the cheapest security_reviewer call in this run cost "
                       "$0.32) plus $0.32 for one request beyond it (the largest request on "
                       "openai/gpt-5.6-terra in this run)")
    assert not RAW.search(said), said
    assert said.startswith("4 Security reviewer or Architecture reviewer calls cannot start")
    assert "stage 'review'" not in said and "openai/gpt-5.6-terra" not in said
    one = budget_text("1 rnd_compare call(s) cannot start: $0.10 is left in the run allowance")
    assert one.startswith("1 Research call cannot start"), one
    # An id nobody names is not guessed at: its words, as written.
    assert budget_text("a mystery_role call cannot start") == "A mystery role call cannot start"


# Checks a real paused run: the budget_checkpoint record keeps role ids, the run
# page's checkpoint panel and its Files and Activity tabs show no raw id on
# desktop or phone, and reading the page does not change the record.
@pytest.mark.slow
@pytest.mark.browser
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_a_paused_runs_checkpoint_reads_with_names_and_records_keep_ids(ui, tmp_path):  # noqa: F811
    w = ui["w"]
    run_id, _copy, _err = ww.pause(w)
    run_dir = w.runs / run_id
    [cp] = [e for e in jsonl(run_dir / "audit.jsonl") if e["event"] == "budget_checkpoint"]
    # The record keeps its own words, ids included.
    assert RAW.search(cp["detail"]), cp["detail"]
    assert "call(s) cannot start" in cp["detail"], cp["detail"]
    roles = sorted(set(RAW.findall(cp["detail"])))

    for size in ("desktop", "phone"):
        page = run_page(ui, tmp_path, run_id, size, f"checkpoint-{size}")
        try:
            page.js("await until(() => document.getElementById('checkpoint'), 30000); return 1")
            panel = page.js("return document.getElementById('checkpoint').innerText")
            shot(page, f"checkpoint-names-{size}.png", "#checkpoint")
            # The same stop, by name: the agents, the stage, the count.
            assert not RAW.search(panel), panel
            assert "cannot start" in panel and "call(s) cannot start" not in panel, panel
            assert "Security reviewer" in panel and "Architecture reviewer" in panel, panel
            # Nowhere in the page's normal view either (the technical details
            # are a separate dialog, not opened here).
            for tab in ("files", "activity"):
                page.js(f"await until(() => document.getElementById('tab-{tab}'), 30000);"
                        f" document.getElementById('tab-{tab}').click();"
                        f" const p = () => document.getElementById('panel-{tab}');"
                        " await until(() => p() && !p().hidden && p().innerText.trim()"
                        " && !/Loading/.test(p().innerText), 30000); return 1")
                visible = page.js("return document.body.innerText")
                leaks = sorted(set(RAW.findall(visible)))
                assert not leaks, (tab, leaks,
                                   [ln for ln in visible.splitlines() if RAW.search(ln)][:8])
            assert not page.errors, page.errors
        finally:
            page.close()
    # And the record is unchanged by being read.
    [again] = [e for e in jsonl(run_dir / "audit.jsonl") if e["event"] == "budget_checkpoint"]
    assert again == cp and roles
