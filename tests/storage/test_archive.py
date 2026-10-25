# tests/storage/test_archive.py
# Purpose: Checks durable run archives (harness.decide.archive) and the secret scan that
#   gates them, and the post-run check of the archive record
#   (harness.decide.postrun.check_archive).
# Used by: pytest (scripts/run_tests.py collects it).
# runs_root is gitignored because spans carry prompts and responses in full, including
#   source of the repository under maintenance. Durability is a copy outside the repository,
#   and that copy is where Haskap checks that no credential value, known or of a known
#   shape, is about to be written somewhere that outlives the session.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import archive
from harness.decide.archive import (
    SecretInArtifactError,
    archive_run,
    scan_for_secrets,
)
from harness.record.events import SCHEMA


# Writes a run run-abc under tmp_path/runs with every expected and optional artifact
#   (spans_text as its spans).
# Returns: the runs root.
def _run(tmp_path: Path, *, spans_text: str = '{"stage":"review"}\n') -> Path:
    runs = tmp_path / "runs" / "run-abc"
    runs.mkdir(parents=True)
    (runs / "audit.jsonl").write_text('{"event":"run_start"}\n')
    (runs / "spans.jsonl").write_text(spans_text)
    (runs / "hooks.jsonl").write_text('{"tool_name":"finish","decision":"allow"}\n')
    (runs / "proxy.jsonl").write_text('{"token":"hx-a","status":200}\n')
    (runs / "spec_session.jsonl").write_text('{"session_id":"spec-a"}\n')
    (runs / "workflow.json").write_text('{"id": "coding/pipeline"}\n')
    return tmp_path / "runs"


SECRET = "sk-ant-" + "q" * 60


# Checks that a clean run is archived with every expected and optional file (from the
#   module's own tables), bytes written and nothing missing.
def test_a_clean_run_is_archived(tmp_path):
    runs = _run(tmp_path)
    result = archive_run(
        runs_root=runs, run_id="run-abc",
        destination_root=tmp_path / "durable", secrets={"ANTHROPIC_API_KEY": SECRET},
    )
    # Derived from the module's own table: adding a required artifact
    # extends this instead of silently escaping it.
    assert set(result.files) == set(archive.EXPECTED) | set(archive.OPTIONAL)
    assert result.bytes_written > 0
    assert result.missing == ()
    assert (tmp_path / "durable" / "run-abc" / "spans.jsonl").exists()


# Checks that a known secret value in spans raises SecretInArtifactError naming the file,
#   and nothing is written.
def test_a_secret_in_an_artifact_refuses_the_archive(tmp_path):
    runs = _run(tmp_path, spans_text=json.dumps({"prompt": f"key={SECRET}"}) + "\n")
    dest = tmp_path / "durable"
    with pytest.raises(SecretInArtifactError, match="spans.jsonl"):
        archive_run(runs_root=runs, run_id="run-abc", destination_root=dest,
                    secrets={"ANTHROPIC_API_KEY": SECRET})
    assert not (dest / "run-abc").exists(), "a refusal must write nothing"


# Checks that the refusal names the variable whose value leaked and never prints the value.
def test_the_refusal_names_the_variable_but_never_the_value(tmp_path):
    runs = _run(tmp_path, spans_text=f"leaked {SECRET}\n")
    with pytest.raises(SecretInArtifactError) as exc:
        archive_run(runs_root=runs, run_id="run-abc",
                    destination_root=tmp_path / "d", secrets={"OPENAI_API_KEY": SECRET})
    assert "OPENAI_API_KEY" in str(exc.value)
    assert SECRET not in str(exc.value), "the refusal must not reprint the secret"


# Checks that a one-character secret value is not scanned for, so it cannot refuse every
#   archive.
def test_short_values_are_not_scanned_for(tmp_path):
    runs = _run(tmp_path, spans_text="the letter x appears here\n")
    result = archive_run(runs_root=runs, run_id="run-abc",
                         destination_root=tmp_path / "d", secrets={"K": "x"})
    assert result.bytes_written > 0


# Checks that scan_for_secrets reports every file that holds the value.
def test_scan_reports_every_offending_file(tmp_path):
    runs = _run(tmp_path, spans_text=f"{SECRET}\n")
    (runs / "run-abc" / "audit.jsonl").write_text(f"also {SECRET}\n")
    hits = scan_for_secrets(
        sorted((runs / "run-abc").iterdir()), {"GEMINI_API_KEY": SECRET}
    )
    assert set(hits) == set(archive.EXPECTED)


# Checks that a missing expected artifact (the trace) raises MissingArtifactError naming it
#   and writes no partial copy.
def test_a_missing_expected_artifact_refuses_the_archive(tmp_path):
    runs = tmp_path / "runs" / "run-abc"
    runs.mkdir(parents=True)
    (runs / "audit.jsonl").write_text("{}\n")
    with pytest.raises(archive.MissingArtifactError) as caught:
        archive_run(runs_root=tmp_path / "runs", run_id="run-abc",
                    destination_root=tmp_path / "d", secrets={})
    assert "spans.jsonl" in str(caught.value)
    assert not (tmp_path / "d" / "run-abc").exists(), (
        "a refused archive left a half-copy behind, which looks like a whole one")


# Checks that a refused archive leaves an earlier archive of the same run unchanged.
def test_a_refused_archive_leaves_an_earlier_archive_of_the_run_as_it_was(tmp_path):
    runs = tmp_path / "runs" / "run-abc"
    runs.mkdir(parents=True)
    (runs / "audit.jsonl").write_text("{}\n")
    (runs / "spans.jsonl").write_text("{}\n")
    first = archive_run(runs_root=tmp_path / "runs", run_id="run-abc",
                        destination_root=tmp_path / "d", secrets={})
    kept = {p.name: p.read_bytes() for p in first.path.iterdir()}
    (runs / "spans.jsonl").unlink()
    with pytest.raises(archive.MissingArtifactError):
        archive_run(runs_root=tmp_path / "runs", run_id="run-abc",
                    destination_root=tmp_path / "d", secrets={})
    assert {p.name: p.read_bytes() for p in first.path.iterdir()} == kept


# Checks that a run with both expected artifacts archives, so the refusal above comes from
#   the absence and not from the check.
def test_a_complete_run_still_archives(tmp_path):
    runs = tmp_path / "runs" / "run-abc"
    runs.mkdir(parents=True)
    (runs / "audit.jsonl").write_text("{}\n")
    (runs / "spans.jsonl").write_text("{}\n")
    result = archive_run(runs_root=tmp_path / "runs", run_id="run-abc",
                         destination_root=tmp_path / "d", secrets={})
    assert result.missing == ()
    assert set(result.files) >= {"audit.jsonl", "spans.jsonl"}


# Checks that a config whose archive_root is inside repo_path is rejected (ValueError
#   "inside repo_path").
def test_archive_root_must_not_be_inside_the_repo(config, tmp_path):
    with pytest.raises(ValueError, match="inside repo_path"):
        type(config).model_validate({
            **config.model_dump(),
            "repo_path": tmp_path,
            "archive_root": tmp_path / "archived",
        })


# Checks that an archive in the checkout's haskap-data is allowed only while the checkout's
#   .gitignore excludes that folder, and any other place inside the repository is refused.
def test_haskap_data_inside_the_repo_is_allowed_only_while_git_ignores_it(
        config, tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "checkout"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    home = repo / "haskap-data"
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))

    # Returns: the config validated with repo as repo_path and archive_root.
    # Errors: Raises ValueError through model validation.
    def load(archive_root):
        return type(config).model_validate({**config.model_dump(), "repo_path": repo,
                                            "archive_root": archive_root})

    with pytest.raises(ValueError, match="inside repo_path"):
        load(home / "runs-archive")
    (repo / ".gitignore").write_text("/haskap-data/\n")
    assert load(home / "runs-archive").resolved_archive_root == home / "runs-archive"
    with pytest.raises(ValueError, match="inside repo_path"):
        load(repo / "archived")


# Checks that in an unpacked release (not a git repository) the data folder inside it may
#   hold the archive, while any other place inside it is refused.
def test_haskap_data_inside_an_unpacked_release_archive_is_allowed(config, tmp_path, monkeypatch):
    repo = tmp_path / "haskap"
    repo.mkdir()
    home = repo / "haskap-data"
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))

    # Returns: the config validated with repo as repo_path and archive_root.
    # Errors: Raises ValueError through model validation.
    def load(archive_root):
        return type(config).model_validate({**config.model_dump(), "repo_path": repo,
                                            "archive_root": archive_root})

    assert load(home / "runs-archive").resolved_archive_root == home / "runs-archive"
    with pytest.raises(ValueError, match="inside repo_path"):
        load(repo / "archived")


# Creates an archive directory with its marker (check_archive verifies the marker in the
#   copy) and returns a complete archive record for it, with overrides applied.
# Returns: the record dict.
def _archived(tmp_path, **overrides):
    dest = tmp_path / "run-abc"
    dest.mkdir(exist_ok=True)
    (dest / archive.MARKER).write_text("{}")
    rec = {"path": str(dest), "files": ["audit.jsonl"],
           "bytes_written": 10, "missing": []}
    rec.update(overrides)
    return rec


# Checks that a record missing any required field is the archive-record-incomplete
#   violation, while the complete record passes.
def test_an_incomplete_archive_record_is_a_violation(tmp_path):
    from harness.decide.postrun import REQUIRED_ARCHIVE_FIELDS, check_archive

    complete = _archived(tmp_path)
    assert check_archive(complete) == []

    for field in REQUIRED_ARCHIVE_FIELDS:
        partial = {k: v for k, v in complete.items() if k != field}
        got = [v.invariant for v in check_archive(partial)]
        assert got == ["archive-record-incomplete"], (
            f"a record missing {field!r} was accepted: {got}"
        )


# Checks that files [] with bytes_written 0 is archive-empty and a non-empty missing list is
#   archive-incomplete, not absence.
def test_meaningful_empty_values_are_not_mistaken_for_absence(tmp_path):
    from harness.decide.postrun import check_archive

    assert [v.invariant for v in check_archive(
        _archived(tmp_path, files=[], bytes_written=0)
    )] == ["archive-empty"]
    assert [v.invariant for v in check_archive(
        _archived(tmp_path, files=["a"], bytes_written=9,
                  missing=["spans.jsonl"])
    )] == ["archive-incomplete"]


# Checks that no record is archive-not-written, a complete record passes, and a record with
#   missing files is archive-incomplete.
def test_postrun_flags_a_run_that_was_never_archived(tmp_path):
    from harness.decide.postrun import check_archive

    assert [v.invariant for v in check_archive(None)] == ["archive-not-written"]
    # The records here are complete: a partial one is its own violation,
    # asserted in test_an_incomplete_archive_record_is_a_violation.
    assert check_archive(_archived(tmp_path)) == []
    assert [v.invariant for v in check_archive(
        _archived(tmp_path, missing=["spans.jsonl"])
    )] == ["archive-incomplete"]


# --------------------------------------------------------------------------
# The archive records its own archival, durably
# --------------------------------------------------------------------------

# Checks that the archived copy carries a marker with the run id, files, bytes, time and
#   schema version (the archived audit event is written after the copy, so the copy cannot
#   hold it).
def test_an_archived_run_contains_proof_it_was_archived(tmp_path):
    runs = tmp_path / "runs"
    (runs / "run-x").mkdir(parents=True)
    for name in ("audit.jsonl", "spans.jsonl"):
        (runs / "run-x" / name).write_text('{"event": "run_start"}\n')

    result = archive.archive_run(
        runs_root=runs, run_id="run-x", destination_root=tmp_path / "durable",
        secrets={"ANTHROPIC_API_KEY": SECRET})

    marker = result.path / archive.MARKER
    assert marker.exists(), "the archived run carries no proof of its archival"
    record = json.loads(marker.read_text())
    assert record["run_id"] == "run-x"
    assert set(record["files"]) == {"audit.jsonl", "spans.jsonl"}
    assert record["bytes_written"] > 0
    assert record["ts"]
    assert record["schema_version"] == SCHEMA


# Checks that the marker, written after the scan, holds no secret.
def test_the_marker_never_carries_a_credential(tmp_path):
    runs = tmp_path / "runs"
    (runs / "run-x").mkdir(parents=True)
    (runs / "run-x" / "audit.jsonl").write_text('{"event": "run_start"}\n')
    (runs / "run-x" / "spans.jsonl").write_text("{}\n")

    result = archive.archive_run(
        runs_root=runs, run_id="run-x", destination_root=tmp_path / "durable",
        secrets={"ANTHROPIC_API_KEY": SECRET})
    assert SECRET not in (result.path / archive.MARKER).read_text()


# Checks that a refused archive writes no marker.
def test_a_refused_archive_leaves_no_marker(tmp_path):
    runs = tmp_path / "runs"
    (runs / "run-x").mkdir(parents=True)
    (runs / "run-x" / "audit.jsonl").write_text(f'{{"key": "{SECRET}"}}\n')
    (runs / "run-x" / "spans.jsonl").write_text("{}\n")

    with pytest.raises(archive.SecretInArtifactError):
        archive.archive_run(
            runs_root=runs, run_id="run-x",
            destination_root=tmp_path / "durable",
            secrets={"ANTHROPIC_API_KEY": SECRET})
    assert not (tmp_path / "durable" / "run-x" / archive.MARKER).exists()


# --------------------------------------------------------------------------
# The archived copy carries the run's verdict on itself
# --------------------------------------------------------------------------

# Checks that archiving again copies audit events appended after the first copy, such as the
#   post-run verdict (postrun.verify reads the archive, so the first copy must come before
#   it).
def test_re_archiving_captures_events_appended_after_the_first_copy(tmp_path):
    runs = _run(tmp_path)
    dest = tmp_path / "durable"
    archive_run(runs_root=runs, run_id="run-abc", destination_root=dest,
                secrets={"ANTHROPIC_API_KEY": SECRET})
    first = (dest / "run-abc" / "audit.jsonl").read_text()
    assert "postrun_failed" not in first, "fixture already contains the verdict"

    (runs / "run-abc" / "audit.jsonl").write_text(
        first + json.dumps({"event": "postrun_failed",
                            "violations": [{"invariant": "stage-ceiling-unused",
                                            "detail": "d"}]}) + "\n")
    archive_run(runs_root=runs, run_id="run-abc", destination_root=dest,
                secrets={"ANTHROPIC_API_KEY": SECRET})

    archived = (dest / "run-abc" / "audit.jsonl").read_text()
    assert "postrun_failed" in archived, (
        "the durable copy is still missing the run's own post-run verdict")
    assert "stage-ceiling-unused" in archived, "the violation detail was lost"


# Checks that postrun's ARCHIVE_MARKER equals archive.MARKER (the name is duplicated so
#   postrun does not import what it audits).
def test_postrun_and_the_archiver_agree_on_the_marker_name():
    from harness.decide.postrun import ARCHIVE_MARKER
    assert archive.MARKER == ARCHIVE_MARKER


# Checks that an archive directory without a marker is archive-unverified.
def test_an_archive_without_a_marker_is_reported_as_unverified(tmp_path):
    from harness.decide.postrun import check_archive

    dest = tmp_path / "run-old"
    dest.mkdir()
    got = [v.invariant for v in check_archive(
        {"path": str(dest), "files": ["audit.jsonl"], "bytes_written": 10,
         "missing": []})]
    assert got == ["archive-unverified"], got


# Checks that a record with an empty path is archive-record-incomplete.
def test_a_record_naming_no_path_cannot_be_verified(tmp_path):
    from harness.decide.postrun import check_archive

    got = [v.invariant for v in check_archive(
        {"path": "", "files": ["audit.jsonl"], "bytes_written": 10,
         "missing": []})]
    assert got == ["archive-record-incomplete"], got


# Checks that an invalid byte in a file does not stop the scan from finding a secret later
#   in it, by value and by pattern.
def test_one_undecodable_byte_does_not_hide_the_rest_of_the_file(tmp_path):
    f = tmp_path / "spans.jsonl"
    f.write_bytes(b'{"response":"\xe2\x82"}\n'
                  + f'{{"prompt":"key is {SECRET}"}}\n'.encode())
    # Found twice now, by identity and by shape, which is the point of having
    # both: the value check knows it is ours, the pattern check would have
    # caught it even if it were not.
    found = scan_for_secrets([f], {"ANTHROPIC_API_KEY": SECRET})
    assert "ANTHROPIC_API_KEY" in found["spans.jsonl"]
    # A pattern hit as well, though not necessarily labelled `anthropic_key`:
    # the `openai_key` pattern (`sk-` + 32 chars) matches an Anthropic key too
    # and is tried first, so ours is detected under the other name. Detection
    # is what matters here; the label is cosmetic and is not what this asserts.
    assert any("(line " in n for n in found["spans.jsonl"]), found


# Checks that an unreadable file is reported as UNSCANNABLE, never clean (skipped where
#   permissions are ignored).
def test_a_file_that_cannot_be_read_is_never_treated_as_clean(tmp_path):
    import os

    f = tmp_path / "locked.jsonl"
    f.write_text("whatever")
    os.chmod(f, 0)
    try:
        if os.access(f, os.R_OK):
            pytest.skip("running as a user that ignores file permissions")
        hits = scan_for_secrets([f], {"ANTHROPIC_API_KEY": SECRET})
    finally:
        os.chmod(f, 0o644)
    assert hits == {"locked.jsonl": [archive.UNSCANNABLE]}


# Checks that an unreadable artifact refuses the archive ("could not be read") and nothing
#   is written.
def test_an_unscannable_artifact_refuses_the_whole_archive(tmp_path):
    import os

    runs = _run(tmp_path)
    locked = runs / "run-abc" / "spans.jsonl"
    os.chmod(locked, 0)
    try:
        if os.access(locked, os.R_OK):
            pytest.skip("running as a user that ignores file permissions")
        with pytest.raises(archive.SecretInArtifactError, match="could not be read"):
            archive_run(runs_root=runs, run_id="run-abc",
                        destination_root=tmp_path / "durable",
                        secrets={"ANTHROPIC_API_KEY": SECRET})
    finally:
        os.chmod(locked, 0o644)
    assert not (tmp_path / "durable" / "run-abc").exists()


# --------------------------------------------------------------------------
# Secrets we were never configured with
# --------------------------------------------------------------------------
# The identity check knows our provider values and nothing else. The spec agent
# reads the repository under maintenance and can quote it into a ticket, and
# tickets and transcripts are archived: a committed secrets file, a private key
# in fixtures or credentials in test data would be copied into the archive
# unnoticed. "Not our key" is not "not a secret".

FOREIGN = {
    "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
    "github_fine_grained": "github_pat_" + "a" * 62,
    "stripe_key": "sk_live_" + "b" * 24,
    "google_api_key": "AIza" + "c" * 35,
    "private_key_block": "-----BEGIN RSA PRIVATE KEY-----",
    "slack_token": "xoxb-" + "1" * 20,
}


# Checks that a credential of a known format that Haskap was never given refuses the archive
#   and nothing is written.
@pytest.mark.parametrize("kind,value", sorted(FOREIGN.items()))
def test_a_secret_we_were_never_configured_with_refuses_the_archive(
        tmp_path, kind, value):
    runs = _run(tmp_path)
    (runs / "run-abc" / "spans.jsonl").write_text(
        json.dumps({"stage": "review", "prompt": f"DIFF:\n+{value}\n"}) + "\n")

    with pytest.raises(archive.SecretInArtifactError) as caught:
        archive_run(runs_root=runs, run_id="run-abc",
                    destination_root=tmp_path / "durable",
                    secrets={"ANTHROPIC_API_KEY": SECRET})
    assert "spans.jsonl" in str(caught.value)
    assert not (tmp_path / "durable" / "run-abc").exists(), (
        "a refused archive still wrote something")


# Checks that a credential of a known format in a tool's output in spans refuses the archive
#   without printing it, and nothing is written.
@pytest.mark.parametrize("kind,value", sorted(FOREIGN.items()))
def test_a_secret_in_a_tool_payload_refuses_the_archive(tmp_path, kind, value):
    runs = _run(tmp_path)
    (runs / "run-abc" / "spans.jsonl").write_text(
        json.dumps({
            "stage": "build", "role": "builder-a", "tool_name": "terminal",
            "tool_input": "how do I authenticate",
            "tool_output": f"Search results:\nuse {value} as the key\n",
        }) + "\n")

    with pytest.raises(archive.SecretInArtifactError) as caught:
        archive_run(runs_root=runs, run_id="run-abc",
                    destination_root=tmp_path / "durable",
                    secrets={"ANTHROPIC_API_KEY": SECRET})
    assert "spans.jsonl" in str(caught.value)
    assert value not in str(caught.value), "the refusal printed the secret"
    assert not (tmp_path / "durable" / "run-abc").exists()


# Checks that a pattern refusal names the kind and never prints the matched text.
def test_the_refusal_never_prints_the_matched_text(tmp_path):
    runs = _run(tmp_path)
    planted = "AKIAIOSFODNN7EXAMPLE"
    (runs / "run-abc" / "spans.jsonl").write_text(
        json.dumps({"prompt": f"+{planted}"}) + "\n")

    with pytest.raises(archive.SecretInArtifactError) as caught:
        archive_run(runs_root=runs, run_id="run-abc",
                    destination_root=tmp_path / "durable",
                    secrets={"ANTHROPIC_API_KEY": SECRET})
    message = str(caught.value)
    assert planted not in message, "the refusal printed the secret"
    assert "aws_access_key_id" in message, "the refusal does not say what it found"


# Checks that a configured value matching no known pattern is still caught by its exact
#   value, naming its variable.
def test_our_own_key_is_still_caught_by_identity_not_only_by_shape(tmp_path):
    from harness.decide.checks.secrets import scan_lines

    unusual = "zzzz-not-a-known-format-1234567890"
    assert scan_lines(f"key = {unusual}") == [], (
        "the fixture is pattern-detectable, so it tests nothing")

    runs = _run(tmp_path)
    (runs / "run-abc" / "spans.jsonl").write_text(f'{{"prompt":"{unusual}"}}\n')
    with pytest.raises(archive.SecretInArtifactError, match="MY_KEY"):
        archive_run(runs_root=runs, run_id="run-abc",
                    destination_root=tmp_path / "durable",
                    secrets={"MY_KEY": unusual})


# Checks that ordinary spans with code, verdicts, costs and grant tokens are archived
#   without a finding.
def test_ordinary_artifacts_are_not_flagged(tmp_path):
    runs = _run(tmp_path)
    (runs / "run-abc" / "spans.jsonl").write_text("\n".join(
        json.dumps(s) for s in [
            {"stage": "review", "prompt": "DIFF:\n+def median(v):\n+    return v[0]\n",
             "response": '{"verdict":"pass","reasoning":"looks right"}'},
            {"stage": "build", "prompt": "TICKET T-1: fix the off-by-one",
             "response": '{"summary":"changed the bound"}'},
            {"stage": "synthesize", "cost_usd": 0.42, "grant_token": "hx-abc123"},
        ]) + "\n")
    result = archive_run(runs_root=runs, run_id="run-abc",
                         destination_root=tmp_path / "durable",
                         secrets={"ANTHROPIC_API_KEY": SECRET})
    assert "spans.jsonl" in result.files


# Checks in harness/decide/checks/secrets.py that the pattern table is defined once and both
#   scan_secrets and scan_lines use the shared _match_line.
def test_both_scanners_share_one_pattern_set():
    import ast

    src = (Path(__file__).resolve().parents[2]
           / "harness/decide/checks/secrets.py").read_text()
    tree = ast.parse(src)
    compiled = [
        n for n in ast.walk(tree)
        if isinstance(n, (ast.Assign, ast.AnnAssign))
        and "_PATTERNS" in {
            getattr(t, "id", "")
            for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
        }
    ]
    assert len(compiled) == 1, "the pattern table is defined more than once"
    for fn in ("scan_secrets", "scan_lines"):
        f = next(n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name == fn)
        called = {getattr(c.func, "id", "") for c in ast.walk(f)
                  if isinstance(c, ast.Call)}
        assert "_match_line" in called, f"{fn} does not use the shared matcher"
