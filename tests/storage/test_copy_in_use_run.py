# tests/storage/test_copy_in_use_run.py
# Purpose: Checks end to end that runs of one repository never wait for each other's working copy:
#   a run started while another run holds the copy works in a copy of its own, and a paused run
#   whose copy another run holds continues from its verified snapshot in a folder of its own,
#   asking no builder again.
# Used by: pytest (scripts/run_tests.py collects it).
# A real sandboxed run on the scripted models (tests/support/workcopy_world.py) pauses at its
#   spending threshold with its builders' work done. Another run's hold on the copy is taken
#   here as repo_copy.prepare takes it (the same flock a live run holds). Every model request is
#   logged by the stand-in; no provider is called.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.runtime import confine, repo_copy, workcopy_state
from tests.journeys.test_ui_journey import CAN, WHY
from tests.storage.test_moved_working_copy_run import resumed_cleanly, state_of
from tests.support import workcopy_world as ww

pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Run A pauses with work in the repository's copy; a later run then holds that copy. Run B,
# started now, is not refused: it works in a sibling copy and pauses as A did, its output names
# no process id and no command-line flag. A's resume, with the copy still held, continues in a
# new folder restored from A's verified snapshot, with A's exact work and no builder asked
# again; the holder's copy is left as it was.
def test_runs_never_wait_for_another_runs_copy(tmp_path, monkeypatch):
    w = ww.make(tmp_path)
    for k, v in w.env.items():
        if k.startswith(("XDG_", "HASKAP_")):
            monkeypatch.setenv(k, v)
    run_a, copy, _err = ww.pause(w)
    before = state_of(copy, w.runs / run_a)
    holder = repo_copy.prepare(origin=w.clone, copy_root=w.copy_root, run_id="run-holder00001")
    try:
        assert holder.path == copy
        held = state_of(copy, w.runs / run_a)
        run_b, copy_b, err_b = ww.pause(w)
        assert copy_b != copy and copy_b.parent == copy.parent, (copy_b, copy)
        assert "pid" not in err_b and "--fresh-copy" not in err_b
        approval = ww.approve(w, run_a)
        # Where workcopy_state.restore puts it: the first free folder of that name.
        restored = copy.parent / f"{repo_copy.key_for(w.clone)}-restored-{run_a}"
        resumed = resumed_cleanly(w, run_a, "run-a-continued", approval, before,
                                  copy_expected=restored)
        assert "is working in this run's working copy; its verified snapshot was restored" \
            in resumed.stdout + resumed.stderr
        rel = workcopy_state._read(w.runs / run_a, workcopy_state.RELOCATIONS)
        assert [x["action"] for x in rel] == ["restored"] and Path(rel[0]["path"]) == restored
        assert repo_copy.lock_holder(copy)["run_id"] == "run-holder00001"
        assert state_of(copy, w.runs / run_a) == held          # the holder's copy untouched
        assert run_b != run_a
    finally:
        repo_copy.release(holder.path)
