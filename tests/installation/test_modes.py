# tests/installation/test_modes.py
# Purpose: Checks that a mode is only a committed budget overlay (allowance
#   ceiling, stage ceilings and rounds).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A mode never chooses a model (each agent's model chain comes from the saved
# agent profile) and never changes policy or containment: the gate, the denylist
# and the roots are the same in every mode. A mode file that sets anything else is
# refused at load.

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from harness.config import DEFAULT_MODE, MODE_KEYS, available_modes, load_config

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Checks that the default mode is listed first, is what load_config uses without a
# mode, and that the committed modes are the default and "trial".
def test_the_default_is_first_and_unloaded_by_any_overlay():
    modes = available_modes(CONFIG)
    assert modes[0] == DEFAULT_MODE == load_config(CONFIG).mode
    assert set(modes) == {DEFAULT_MODE, "trial"}


# Checks, field by field against the committed configuration, that each mode moves
# only MODE_KEYS (and "mode"); a field added to PipelineConfig is covered too.
@pytest.mark.parametrize("mode", available_modes(CONFIG))
def test_a_mode_changes_only_its_budget_and_rounds(mode):
    base = load_config(CONFIG).model_dump(mode="json")
    got = load_config(CONFIG, mode=mode).model_dump(mode="json")
    moved = {k for k in base.keys() | got.keys() if base.get(k) != got.get(k)}
    assert moved <= set(MODE_KEYS) | {"mode"}, (mode, sorted(moved))


# Checks that load_config raises ValueError for a mode file that also sets agents,
# gate, roles or test_command.
@pytest.mark.parametrize("body", [
    "agents: ../agents.yaml\n",
    "gate:\n  require_human_approval: false\n",
    "roles: {}\n",
    "test_command: 'true'\n",
])
def test_a_mode_that_sets_anything_but_its_budget_is_refused(tmp_path, body):
    cfg_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", cfg_dir)
    (cfg_dir / "modes" / "sneaky.yaml").write_text("max_rounds: 1\n" + body)
    with pytest.raises(ValueError, match="a mode may set only"):
        load_config(cfg_dir / "pipeline.yaml", mode="sneaky")


# Checks that load_config names an unknown mode in its ValueError.
def test_an_unknown_mode_is_refused_by_name():
    with pytest.raises(ValueError, match="no such mode 'turbo'"):
        load_config(CONFIG, mode="turbo")


# Checks that the mode in RunStart reaches the UI run view and its summary row.
def test_the_mode_is_recorded_on_the_run_and_shown_on_the_row(tmp_path):
    from harness.record import events
    from harness.ui import reader
    from tests.support import audit_fixture as F

    run = tmp_path / "run-m"
    start = events.RunStart(objective="x", ticket_path="", config="c",
                            resumed_from="", mode="trial")
    F.write(run, start, F.outcome("ready_for_pr"), F.run_end())
    view = reader.build_view(run)
    assert view.mode == "trial"
    assert reader.summary_of(view)["mode"] == "trial"


# Checks that a RunStart without a mode field reads as the default mode.
def test_a_log_written_before_modes_existed_reads_as_the_default():
    from harness.record import events

    e = events.RunStart(objective="x", ticket_path="", config="c", resumed_from="")
    assert e.mode == DEFAULT_MODE


# Checks that UIState.start_run raises ValueError for a mode with no committed file.
def test_a_run_cannot_be_started_under_a_mode_that_is_not_committed(tmp_path):
    from harness.ui import server

    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs"})
    state = server.UIState(config=config, config_path=CONFIG,
                           tickets_root=tmp_path / "tickets")
    with pytest.raises(ValueError, match="no such mode"):
        state.start_run(objective="x", mode="turbo")
