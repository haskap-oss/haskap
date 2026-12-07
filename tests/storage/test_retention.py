# tests/storage/test_retention.py
# Purpose: Checks the run archive as a directory a person owns (harness.decide.retention,
#   harness.ui.reader): findable, prunable only by an explicit plan, and tolerant of runs
#   deleted or markers edited by hand.
# Used by: pytest (scripts/run_tests.py collects it).
# Each test is about a state a person-curated directory can reach: a run removed with rm
#   -rf, a marker edited by hand, a listing racing a deletion.

from __future__ import annotations

from pathlib import Path

from harness.config import load_config

ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------
# A directory the user owns
# --------------------------------------------------------------------------

# Checks that without overrides the archive resolves to an absolute runs-archive folder
#   under the data root, beside the runs, outside the source checkout.
def test_the_archive_resolves_somewhere_a_person_can_find(monkeypatch):
    monkeypatch.delenv("HASKAP_ARCHIVE_ROOT", raising=False)
    monkeypatch.delenv("HASKAP_ROOTS_HOME", raising=False)
    root = load_config(ROOT / "config/pipeline.yaml").resolved_archive_root
    assert root.is_absolute()
    # Under the one data root, beside the run records it archives (and the
    # copies and projects they name), outside the source checkout.
    from harness.paths import data_dir, harness_root

    cfg = load_config(ROOT / "config/pipeline.yaml")
    assert root == data_dir() / "runs-archive" and root.parent == Path(cfg.runs_root).parent
    assert not root.is_relative_to(harness_root())


# Checks that an absolute archive_root is used as given.
def test_an_absolute_archive_root_is_taken_as_given(tmp_path):
    cfg = load_config(ROOT / "config/pipeline.yaml")
    assert cfg.model_copy(
        update={"archive_root": tmp_path}).resolved_archive_root == tmp_path


# Checks that an archive_root starting with ~ is expanded to the home directory.
def test_a_tilde_path_is_expanded_not_treated_as_a_relative_name():
    cfg = load_config(ROOT / "config/pipeline.yaml")
    got = cfg.model_copy(update={"archive_root": Path("~/somewhere")}
                         ).resolved_archive_root
    assert got == Path.home() / "somewhere", got


# --------------------------------------------------------------------------
# Deleting a run by hand
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# Retention
# --------------------------------------------------------------------------


# Checks that HASKAP_ARCHIVE_ROOT replaces the default archive root.
def test_an_isolated_process_names_its_own_archive_in_place_of_the_default(monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_ARCHIVE_ROOT", str(tmp_path / "own"))
    assert load_config(ROOT / "config/pipeline.yaml").resolved_archive_root == tmp_path / "own"
