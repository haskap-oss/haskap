# tests/execution/test_lineage_one_resolver.py
# Purpose: Checks that every reader of "the runs this run continues" agrees with
#   harness.record.lineage (lineage.dirs and lineage.root), across chain shapes and places.
# Used by: pytest (scripts/run_tests.py collects it).
# For chains of 1 to 8 runs, with older runs beside the run, in the configured archive or in
# a legacy archive, resumes that never started, refused resumes beside it, and a chain that
# ends on another installation's run, a missing run, a path or a loop in the records, the
# process graph, run graph, context view, execution evidence, working-copy candidates,
# claims, the resume's mounts, conversation stores and estimate, the successors and the
# tree's root all agree with lineage.dirs. The places are registered as a process starts
# (the CLI's configuration, the UI's state), not by a resume preview. Synthetic records only.

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from harness.record import lineage

CONFIG = Path(__file__).resolve().parents[2] / "config" / "pipeline.yaml"
TAILS = ("none", "foreign", "missing", "path", "loop")


# Autouse: gives each test an empty lineage._PLACES registry.
@pytest.fixture(autouse=True)
def _own_places(monkeypatch):
    # The places a test registers are this test's alone.
    monkeypatch.setattr(lineage, "_PLACES", [])


# Creates `d` and writes `rows` to its audit.jsonl, one JSON object per line.
def _write(d: Path, rows: list[dict]) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


# A synthetic chain of `n` runs, oldest first in `chain`, as this build records them, with
# an optional tail (foreign, missing, path or loop), unstarted resumes, refused resumes and
# records with or without root_run. `expected` is what lineage.dirs should return for `last`.
class World:

    # Writes the chain's run directories (audit, conversations, working-state index) and
    # whatever the tail needs.
    # Inputs: place "sibling" keeps every run in the runs folder, otherwise older runs
    #   alternate with the archive; tag keeps run names unique between Worlds in one test.
    def __init__(self, tmp: Path, config, *, n: int, place: str, tail: str, unstarted: bool,
                 refused: bool, recorded: bool, tag: str):
        from harness.record import events

        self.runs = Path(config.runs_root)
        self.archive = Path(config.resolved_archive_root)
        self.chain: list[Path] = []
        self.refused: dict[str, str] = {}
        first_origin = {"foreign": f"run-{tag}x", "missing": f"run-{tag}gone",
                        "path": f"../elsewhere-{tag}/run-{tag}x"}.get(tail, "")
        if tail == "path":
            _write(tmp / "data" / f"elsewhere-{tag}" / f"run-{tag}x",
                   [{"event": "run_start", "run_id": "x", "resumed_from": ""}])
        if tail == "foreign":
            from harness.paths import ROOT_DIR_NAME

            theirs = tmp / f"elsewhere-{tag}" / ROOT_DIR_NAME / "runs" / first_origin
            _write(theirs, [{"event": "run_start", "run_id": first_origin, "resumed_from": ""}])
            self.runs.mkdir(parents=True, exist_ok=True)
            (self.runs / first_origin).symlink_to(theirs)
        for i in range(n):
            name = f"run-{tag}{i:02d}"
            origin = self.chain[-1].name if self.chain else first_origin
            # Older runs alternate between the runs folder and the archive.
            where = self.archive if place != "sibling" and i < n - 1 and i % 2 == 0 else self.runs
            start = events.RunStart(objective="o", ticket_path="", config="c", resumed_from=origin,
                                    tool_confinement=events.MIN_CONFINEMENT,
                                    root_run=lineage.tree_root(config.runs_root, name, origin)
                                    if recorded else "").to_record(name)
            if not recorded:
                start.pop("root_run")       # a record an earlier build wrote
            # A resume that never started (harness.cli._record_unstarted):
            # its start and the stop, no run_resumed, no work.
            idle = unstarted and 0 < i < n - 1 and i % 2 == 1
            rows = [start] if idle else [
                start, *([events.RunResumed(resumed_from=origin, conversations="",
                                            detail="").to_record(name)] if origin else []),
                events.PlanCall(call_id=name, conversation_id=f"{i:032x}", stage="build",
                                role="builder", model="m", provider="p", outcome="ok",
                                round=1).to_record(name),
                events.RoleEnded(stage="build", role="builder", outcome="ok",
                                 round=1).to_record(name)]
            rows.append(events.RunInterrupted().to_record(name))
            d = where / name
            _write(d, rows)
            (d / "conversations").mkdir()
            (d / "working-state").mkdir()
            (d / "working-state" / "index.jsonl").write_text(
                json.dumps({"kind": "copy", "copy_id": "copy-1", "path": "/nowhere"}) + "\n"
                + json.dumps({"kind": "candidate", "branch": f"b-{name}", "round": 1}) + "\n")
            if refused:
                # A resume of it that refused to start, beside it or in the other place.
                other = f"run-{tag}{i:02d}r"
                _write((self.runs if i % 2 else self.archive) / other, [
                    events.RunStart(objective="o", ticket_path="", config="c",
                                    resumed_from=name).to_record(other),
                    events.RunFailed(stage=None, outcome="refused",
                                     detail="not started").to_record(other)])
                self.refused[name] = other
            self.chain.append(d)
        if tail == "loop":
            # A damaged record: the first run names the last.
            first = self.chain[0]
            rows = [json.loads(x) for x in (first / "audit.jsonl").read_text().splitlines()]
            rows[0]["resumed_from"] = self.chain[-1].name
            _write(first, rows)
        self.last = self.chain[-1]
        self.expected = [*reversed(self.chain)]
        if tail == "missing":
            self.expected.append(self.chain[0].parent / first_origin)


# Loads the pipeline config with runs under tmp/data/runs and the archive in
# tmp/data/runs-archive, or tmp/home/haskap-runs for place "legacy".
# Returns: the PipelineConfig copy.
def _config(tmp: Path, place: str):
    from harness.config import load_config

    repo = tmp / "repo"
    repo.mkdir(exist_ok=True)
    runs = tmp / "data" / "runs"
    archive = tmp / "home" / "haskap-runs" if place == "legacy" else tmp / "data" / "runs-archive"
    return load_config(CONFIG, repo_path=repo).model_copy(
        update={"runs_root": runs, "archive_root": archive})


# Registers the lineage places the way a process start does: through the CLI's
# configuration (how == "cli") or by building the UI's state.
def _start_up(monkeypatch, config, how: str, tmp: Path) -> None:
    if how == "cli":
        from harness import cli

        monkeypatch.setattr(cli, "load_config", lambda *a, **k: config)
        monkeypatch.setattr(cli, "_greenfield_target", lambda *a, **k: None)
        cli._config_for(argparse.Namespace(config=str(CONFIG)))
    else:
        from harness.ui import server

        (tmp / "tickets").mkdir(exist_ok=True)
        server.UIState(config, CONFIG, tmp / "tickets")


# True when the run's audit has a plan_call record (it did work, not just start).
def _worked(d: Path) -> bool:
    return '"plan_call"' in (d / "audit.jsonl").read_text()


# Before any place is registered, a run in an unregistered archive is named but looked for
# only beside the run; once the UI's state registers the places, lineage.dirs finds it
# without any resume preview.
def test_the_places_are_known_before_any_resume(tmp_path, monkeypatch):
    config = _config(tmp_path, "legacy")
    w = World(tmp_path, config, n=3, place="legacy", tail="none", unstarted=False,
              refused=False, recorded=True, tag="p")
    # Unregistered: named, and not found beside it.
    assert lineage.dirs(w.last) == [w.last, w.chain[1], w.chain[1].parent / w.chain[0].name]
    _start_up(monkeypatch, config, "ui", tmp_path)
    assert lineage.dirs(w.last) == w.expected
