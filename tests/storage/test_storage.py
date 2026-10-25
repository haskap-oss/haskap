# tests/storage/test_storage.py
# Purpose: Checks the one data root and its resolver (harness.paths), and how a recorded
#   path is read after Haskap's folder moved (harness.runtime.storage.current_path).
# Used by: pytest (scripts/run_tests.py collects it).
# Records are never rewritten: a recorded path under an earlier path of the folder is read
#   at the folder's current place when that exists. The journals of data moves made by
#   unsupported development versions are not read: a path they name stays as recorded. A
#   sandboxed command, which cannot read the root marker, is handed the pairs and reads the
#   same.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import legacy_names, root_move, storage

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ the resolver

# Checks that every data kind resolves under one data root whatever the working directory,
#   that the default setting values mean the default place, that HASKAP_DATA_HOME moves all
#   of them, and that custom locations stay as given (absolute, home-relative, or under the
#   checkout).
def test_every_kind_resolves_under_one_data_root_never_the_working_directory(
        tmp_path, monkeypatch):
    monkeypatch.delenv("HASKAP_DATA_HOME", raising=False)
    monkeypatch.delenv("HASKAP_ARCHIVE_ROOT", raising=False)
    monkeypatch.delenv("HASKAP_ROOTS_HOME", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    seen = {}
    for where in (tmp_path, ROOT, Path("/")):
        monkeypatch.chdir(where)
        seen[str(where)] = {k: paths.resolve(k) for k in paths.DATA_KINDS}
    assert len({json.dumps({k: str(v) for k, v in s.items()}) for s in seen.values()}) == 1
    got = next(iter(seen.values()))
    assert got["projects"] == tmp_path / "xdg" / "haskap" / "projects"
    assert got["copies"] == tmp_path / "xdg" / "haskap" / "copies"
    assert {k: v.parent for k, v in got.items()} == {k: tmp_path / "xdg" / "haskap" for k in got}
    # The settings' default values mean the default place.
    assert paths.resolve("copies", "haskap-copies") == got["copies"]
    assert paths.resolve("runs", "runs") == got["runs"]
    assert paths.resolve("archive", "haskap-runs") == tmp_path / "xdg" / "haskap" / "runs-archive"
    # The one setting moves all of it.
    monkeypatch.setenv("HASKAP_DATA_HOME", str(tmp_path / "big-disk"))
    assert paths.resolve("projects") == tmp_path / "big-disk" / "projects"
    assert paths.clones_root() == tmp_path / "big-disk" / "clones"
    # Custom locations stay where they are: absolute as given, other relative
    # values where earlier builds put them (home; the checkout), never cwd.
    assert paths.resolve("copies", tmp_path / "mine") == tmp_path / "mine"
    assert paths.resolve("copies", "~/my-copies") == tmp_path / "home" / "my-copies"
    assert paths.resolve("copies", "my-copies") == tmp_path / "home" / "my-copies"
    assert paths.resolve("runs", ".scratch/runs") == ROOT / ".scratch" / "runs"


# Checks that a reference relative to a data kind's root finds the place after the data root
#   moves, that a custom place gets no reference, and that malformed references resolve to
#   None.
def test_a_root_relative_reference_finds_the_place_after_the_data_root_moves(
        tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_DATA_HOME", str(tmp_path / "a"))
    ref = paths.ref(tmp_path / "a" / "copies" / "notes-0123456789", "copies")
    assert ref == {"root": "copies", "rel": "notes-0123456789"}
    assert paths.ref(tmp_path / "custom" / "x", "copies") is None, "a custom place is absolute"
    monkeypatch.setenv("HASKAP_DATA_HOME", str(tmp_path / "b"))
    assert paths.from_ref(ref) == tmp_path / "b" / "copies" / "notes-0123456789"
    for bad in ({"root": "copies", "rel": "../x"}, {"root": "nope", "rel": "x"},
                {"root": "copies", "rel": "/etc"}, "copies/x", None):
        assert paths.from_ref(bad) is None


# Checks that the loaded configuration's runs, worktree and copy roots are absolute under
#   the data root from any directory, dump as written, and give the same workflow settings
#   digest whatever the data root.
def test_the_configuration_places_its_roots_and_binds_the_same_digest_anywhere(
        tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.workflow import v4

    cfg_path = ROOT / "config" / "pipeline.yaml"
    digests = set()
    for n, where in enumerate((tmp_path, Path("/"))):
        monkeypatch.chdir(where)
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / f"data{n}"))
        monkeypatch.delenv("HASKAP_DATA_HOME", raising=False)
        cfg = load_config(cfg_path, repo_path=tmp_path)
        assert cfg.runs_root == tmp_path / f"data{n}" / "haskap" / "runs"
        assert cfg.worktree_root == tmp_path / f"data{n}" / "haskap" / "worktrees"
        assert cfg.resolved_copy_root == tmp_path / f"data{n}" / "haskap" / "copies"
        dumped = cfg.model_dump(mode="json")
        assert (dumped["runs_root"], dumped["worktree_root"]) == ("runs", "worktrees")
        digests.add(v4.settings_sha256({"models": {"builder-a": "openai/gpt-5.6-terra"}}, cfg,
                                       cfg_path))
    assert len(digests) == 1
    # A copy with another runs_root dumps that one.
    other = cfg.model_copy(update={"runs_root": tmp_path / "else"})
    assert other.model_dump(mode="json")["runs_root"] == str(tmp_path / "else")


# Checks that harness weekly started from an unrelated directory uses the checkout's
#   configuration and the data root's runs and tickets and creates nothing where it ran.
def test_the_command_line_from_another_directory_finds_its_config_runs_and_tickets(
        tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    data = tmp_path / "data"
    env = {**os.environ, "XDG_DATA_HOME": str(data), "OPENHANDS_SUPPRESS_BANNER": "1",
           "HASKAP_LOCAL_ONLY": "1"}
    env.pop("HASKAP_DATA_HOME", None)
    proc = subprocess.run([sys.executable, "-m", "harness.cli", "weekly"], cwd=elsewhere, env=env,
                          capture_output=True, text=True, timeout=300, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"no runs found under {data / 'haskap' / 'runs'}" in proc.stdout
    from harness.cli import build_parser

    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.delenv("HASKAP_DATA_HOME", raising=False)
    args = build_parser().parse_args(["weekly"])
    assert Path(args.config) == ROOT / "config" / "pipeline.yaml"
    assert Path(args.tickets_root) == data / "haskap" / "tickets"
    assert list(elsewhere.iterdir()) == []


# ------------------------------------------------------------------ recorded paths

# Journals of data moves made by unsupported development versions, each finished, as they
# named them: (journal path under root, (from, to)).
def _old_journals(root: Path, a: str, b: str) -> dict[str, tuple[Path, tuple[str, str]]]:
    return {"renamed": (root / "config" / f".migration-from-{legacy_names.LEGACY}" / "journal.json",
                        (a, b)),
            "moved": (root / "config" / ".migration-storage" / "journal.json", (a, b)),
            "home": (root / ".migration" / "xdg" / "journal.json", (a, b))}


# Per test: a root (HASKAP_HOME) whose folder was moved from E (its marker names E as an
#   earlier path), holding the journals an unsupported development version left of a move
#   from A to B. Clears the resolver cache.
@pytest.fixture
def moved(tmp_path, monkeypatch):
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.delenv("HASKAP_SANDBOX", raising=False)
    monkeypatch.delenv(storage.MOVES_ENV, raising=False)
    root = tmp_path / "root"
    monkeypatch.setenv("HASKAP_HOME", str(root))
    a, b, e = (str(tmp_path / n) for n in "ABE")
    journals = _old_journals(root, a, b)
    for path, pair in journals.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": 1, "state": "complete",
                                    "items": {"a": {"state": "done", "finished": True}},
                                    "pairs": [list(pair)]}))
    (root / root_move.MARKER).write_text(json.dumps(
        {"version": 1, "id": "x", "path": str(root), "previous": [{"path": e, "until": 1}]}))
    root_move._PAIRS_CACHE.clear()
    return {"root": root, "journals": journals, "a": a, "b": b, "e": e}


# Returns: current_path of recorded, with the resolver cache cleared first.
def _now(recorded: str) -> str:
    root_move._PAIRS_CACHE.clear()
    return str(paths.current_path(recorded))


# Checks that a path recorded under an earlier path of the folder resolves to the folder's
#   current place when that exists, and that a path no relocation names, or whose new place
#   does not exist, stays as recorded.
def test_a_recorded_path_is_read_at_the_folders_current_place(moved):
    recorded = moved["e"] + "/copies/x"
    assert _now(recorded) == recorded
    target = moved["root"] / "copies" / "x"
    target.mkdir(parents=True)
    assert _now(recorded) == str(target)
    assert _now("/elsewhere/y") == "/elsewhere/y"


# Checks that the journals of data moves made by unsupported development versions map
#   nothing (a path they name stays as recorded, even where their new place exists), are
#   left on disk unchanged, and are not handed to a sandboxed command.
def test_journals_of_unsupported_data_moves_are_not_read_and_are_kept(moved):
    Path(moved["b"] + "/copies/x").mkdir(parents=True)
    before = {k: p.read_bytes() for k, (p, _) in moved["journals"].items()}
    recorded = moved["a"] + "/copies/x"
    assert _now(recorded) == recorded
    assert {k: p.read_bytes() for k, (p, _) in moved["journals"].items()} == before
    assert set(json.loads(storage.moves_env()[storage.MOVES_ENV])) == {"relocated"}


# Checks that inside the sandbox, with the root marker not readable, the pairs handed in the
#   environment give the same resolution, and without them the path stays as recorded.
def test_a_sandboxed_command_reads_the_same_through_the_pairs_it_is_handed(moved, monkeypatch):
    target = moved["root"] / "copies" / "x"
    target.mkdir(parents=True)
    handed = storage.moves_env()
    (moved["root"] / root_move.MARKER).unlink()
    monkeypatch.setenv("HASKAP_SANDBOX", "1")
    monkeypatch.setenv(storage.MOVES_ENV, handed[storage.MOVES_ENV])
    recorded = moved["e"] + "/copies/x"
    assert _now(recorded) == str(target)
    monkeypatch.delenv(storage.MOVES_ENV)
    assert _now(recorded) == recorded
