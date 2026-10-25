# tests/storage/test_retention.py
# Purpose: Checks the run archive as a directory a person owns (harness.decide.retention,
#   harness.ui.reader): findable, prunable only by an explicit plan, and tolerant of runs
#   deleted or markers edited by hand.
# Used by: pytest (scripts/run_tests.py collects it).
# Each test is about a state a person-curated directory can reach: a run removed with rm
#   -rf, a marker edited by hand, a listing racing a deletion.

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import retention
from harness.ui import reader

ROOT = Path(__file__).resolve().parents[2]


# Writes an archived run under root: an audit log with the given outcome, a spans file of
#   size_kb kilobytes, and an archive.json marker dated age_days ago, with or without its
#   summary.
# Returns: the run directory.
def _archived(root: Path, run_id: str, *, status="escalated_gate",
              age_days=0.0, size_kb=1, summary=True) -> Path:
    from tests.support import audit_fixture

    d = root / run_id
    d.mkdir(parents=True, exist_ok=True)
    audit_fixture.write(d, audit_fixture.run_start(), audit_fixture.outcome(status))
    (d / "spans.jsonl").write_text(("x" * 1000 + "\n") * size_kb)
    from datetime import UTC, datetime, timedelta

    archived_at = (datetime.now(UTC) - timedelta(days=age_days)).isoformat()
    marker = {"run_id": run_id, "ts": archived_at, "files": ["audit.jsonl"],
              "bytes_written": size_kb * 1000, "missing": [], "notes": []}
    if summary:
        marker["summary"] = {
            "run_id": run_id, "objective": "o", "status": status, "reason": "",
            "cost_usd": 1.0, "started": "", "ended": "", "rounds": 1,
            "alerts": 0, "has_spec": False}
    (d / "archive.json").write_text(json.dumps(marker))
    return d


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

# Checks that building the view of a deleted run raises UnreadableRun ("does not exist")
#   rather than reading as running.
def test_a_hand_deleted_run_reads_as_absent_not_as_running(tmp_path):
    with pytest.raises(reader.UnreadableRun, match="does not exist"):
        reader.build_view(tmp_path / "run-gone", source="archive")


# Checks that a run deleted after listing gives no summary rather than a partial one.
def test_a_run_deleted_between_listing_and_reading_yields_no_summary(tmp_path):
    d = _archived(tmp_path, "run-a")
    assert reader.summary_from_marker(d) is not None
    shutil.rmtree(d)
    assert reader.summary_from_marker(d) is None, (
        "a deleted run must produce no row rather than a partial one")


# Checks that a malformed marker gives no summary instead of an error.
def test_a_malformed_marker_is_unreadable_rather_than_fatal(tmp_path):
    d = _archived(tmp_path, "run-a")
    (d / "archive.json").write_text("{ not json")
    assert reader.summary_from_marker(d) is None


# Checks that a marker without a summary (written before summaries existed) gives no summary
#   rather than empty fields.
def test_a_marker_without_a_summary_is_unreadable_rather_than_blank(tmp_path):
    d = _archived(tmp_path, "run-a", summary=False)
    assert reader.summary_from_marker(d) is None


# Checks that a summary missing a required field is refused.
def test_a_partial_summary_is_refused(tmp_path):
    d = _archived(tmp_path, "run-a")
    marker = json.loads((d / "archive.json").read_text())
    del marker["summary"]["cost_usd"]
    (d / "archive.json").write_text(json.dumps(marker))
    assert reader.summary_from_marker(d) is None


# Checks that the stored summary holds every required field and only the allowed extra ones,
#   and no prompt text from the spans (the marker is written after the secret scan).
def test_the_stored_summary_carries_no_payload_text(tmp_path):
    d = _archived(tmp_path, "run-a")
    (d / "spans.jsonl").write_text(
        json.dumps({"stage": "review", "prompt": "SECRET SOURCE CODE",
                    "cost_usd": 1.0}) + "\n")
    summary = reader.summary_of(reader.build_view(d, source="archive"))
    blob = json.dumps(summary)
    assert "SECRET SOURCE CODE" not in blob
    # Every required field, and nothing carrying a prompt, a response or a
    # diff. `label` is extra on purpose: markers written before it existed are
    # still complete, so it cannot be required of them. `spec_turn_of` is a
    # session id, not text from the session.
    assert set(reader.SUMMARY_FIELDS) <= set(summary)
    assert set(summary) - set(reader.SUMMARY_FIELDS) <= {"label", "efficacy_exempt", "mode",
                                                          "spec_turn_of"}


# --------------------------------------------------------------------------
# Retention
# --------------------------------------------------------------------------

# Checks that a retention plan without a policy proposes nothing.
def test_no_policy_deletes_nothing(tmp_path):
    for i in range(3):
        _archived(tmp_path, f"run-{i}", age_days=900)
    p = retention.plan(archive_root=tmp_path)
    assert p.scanned == 3
    assert p.candidates == []


# Checks that planning on a missing archive directory proposes and scans nothing.
def test_a_missing_archive_directory_is_not_an_error(tmp_path):
    p = retention.plan(archive_root=tmp_path / "nope", older_than_days=1)
    assert p.candidates == [] and p.scanned == 0


# Checks that the age and size policies select exactly the runs they describe.
@pytest.mark.parametrize("policy,expect", [
    ({"older_than_days": 30}, {"run-old"}),
    ({"larger_than_mb": 0.005}, {"run-big"}),
])
def test_each_policy_selects_what_it_says(tmp_path, policy, expect):
    _archived(tmp_path, "run-old", age_days=90, size_kb=1)
    _archived(tmp_path, "run-new", age_days=1, size_kb=1)
    _archived(tmp_path, "run-big", age_days=1, size_kb=50)
    p = retention.plan(archive_root=tmp_path, **policy)
    assert {c.run_id for c in p.candidates} == expect


# Checks that keep_newest proposes every run beyond the newest ones.
def test_keep_newest_bounds_the_directory_by_count(tmp_path):
    for i in range(5):
        _archived(tmp_path, f"run-{i}", age_days=5 - i)
    p = retention.plan(archive_root=tmp_path, keep_newest=2)
    assert len(p.candidates) == 3


# Checks that a run whose marker cannot be described is protected, not proposed.
def test_a_run_this_version_cannot_describe_is_never_proposed(tmp_path):
    _archived(tmp_path, "run-odd", age_days=900, summary=False)
    p = retention.plan(archive_root=tmp_path, older_than_days=1)
    assert p.candidates == []
    assert any("cannot describe" in why for _, why in p.protected)


# Checks that a successful run is protected by its status.
def test_a_successful_run_is_protected_by_default(tmp_path):
    _archived(tmp_path, "run-good", status="ready_for_pr", age_days=900)
    p = retention.plan(archive_root=tmp_path, older_than_days=1)
    assert p.candidates == []
    assert p.protected[0][1].startswith("status")


# Checks that a run named in protect is never proposed.
def test_a_named_run_is_never_proposed(tmp_path):
    _archived(tmp_path, "run-keep", age_days=900)
    p = retention.plan(archive_root=tmp_path, older_than_days=1,
                       protect=["run-keep"])
    assert p.candidates == []


# Checks that delete removes exactly the plan's candidates (it takes a plan, not a policy,
#   so what is deleted is what was shown).
def test_delete_removes_exactly_what_the_plan_named(tmp_path):
    _archived(tmp_path, "run-old", age_days=90)
    _archived(tmp_path, "run-new", age_days=1)
    p = retention.plan(archive_root=tmp_path, older_than_days=30)

    deleted, failed = retention.delete(p)
    assert deleted == ["run-old"] and not failed
    assert not (tmp_path / "run-old").exists()
    assert (tmp_path / "run-new").exists()


# Checks that a candidate deleted before delete runs is reported as failed, not raised.
def test_deleting_a_run_that_vanished_first_is_reported_not_raised(tmp_path):
    _archived(tmp_path, "run-old", age_days=90)
    p = retention.plan(archive_root=tmp_path, older_than_days=30)
    shutil.rmtree(tmp_path / "run-old")
    deleted, failed = retention.delete(p)
    assert not deleted and len(failed) == 1


# Checks in harness/cli.py that cmd_prune prints the plan before the branch that deletes.
def test_the_plan_is_printed_whether_or_not_delete_was_asked_for():
    import ast
    src = (ROOT / "harness/cli.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "cmd_prune")
    body = fn.body
    printed = next(i for i, n in enumerate(body)
                   if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                   and getattr(n.value.func, "id", "") == "print")
    guarded = next(i for i, n in enumerate(body)
                   if isinstance(n, ast.If) and "delete" in ast.dump(n.test))
    assert printed < guarded, (
        "cmd_prune can delete without having printed the plan first")


# Checks through a real server that the runs list serves an archived run's status, cost and
#   liveness from its marker, with its spans made unparseable.
def test_the_list_serves_archived_rows_from_the_marker(tmp_path):
    import json as _json
    import threading
    import urllib.request

    archive = tmp_path / "archive"
    _archived(archive, "run-a", status="escalated_gate")
    (archive / "run-a" / "spans.jsonl").write_text("<<< not json at all >>>\n")

    cfg = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"archive_root": archive, "runs_root": tmp_path / "runs"})
    (tmp_path / "runs").mkdir()
    from harness.ui import server as server_mod
    srv = server_mod.serve(config=cfg, config_path=ROOT / "config/pipeline.yaml",
                           tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        from tests.support import signin

        base = f"http://{srv.server_address[0]}:{srv.server_address[1]}"
        signed = signin.headers(signin.owner_session(base))
        rows = _json.loads(urllib.request.urlopen(urllib.request.Request(
            base + "/api/runs", headers=signed)).read())["runs"]
    finally:
        srv.shutdown()
        srv.server_close()

    row = next(r for r in rows if r["run_id"] == "run-a")
    assert row["status"] == "escalated_gate", (
        f"the list did not read the stored summary: {row}")
    assert row["cost_usd"] == 1.0
    assert row["liveness"] == "finished"


# Checks that an archive's age comes from the marker's recorded time, so a back-dated
#   directory is not pruned.
def test_an_archives_age_is_its_recorded_time_not_its_mtime(tmp_path):
    import os

    recent = _archived(tmp_path, "run-recent", age_days=1)
    os.utime(recent, (0, 0))                      # 1970, as an agent could set it
    p = retention.plan(archive_root=tmp_path, older_than_days=30)
    assert not [c for c in p.candidates if c.run_id == "run-recent"]
    _archived(tmp_path, "run-old", age_days=90)
    p = retention.plan(archive_root=tmp_path, older_than_days=30)
    assert [c.run_id for c in p.candidates] == ["run-old"]


# Checks that HASKAP_ARCHIVE_ROOT replaces the default archive root.
def test_an_isolated_process_names_its_own_archive_in_place_of_the_default(monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_ARCHIVE_ROOT", str(tmp_path / "own"))
    assert load_config(ROOT / "config/pipeline.yaml").resolved_archive_root == tmp_path / "own"
