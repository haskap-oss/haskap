# harness/decide/archive.py
# Purpose: Copies one run's artifacts to the durable archive, refusing when a secret or a required record is found or missing.
# Used by: harness.cli, scripts.negative_control.run.
# Run artifacts live under runs_root, kept out of git on purpose: spans carry prompts and
# responses in full, so they contain the source of the repository under maintenance.
# Durability is a copy to destination_root, and the secret scan runs over the source files
# before anything is written there. It refuses rather than redacts: a refusal names the file
# and writes nothing, and the run's post-run checks then report that no archive was recorded.
# Only the files directly in the run folder, delegations/*.json and the immutable snapshots
# named by artifacts.jsonl are archived (and scanned); subfolders such as conversations/ and
# loop/ are not copied. Deterministic: no SDK, litellm or HTTP imports.

from __future__ import annotations

import json
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from harness.decide.checks.secrets import scan_lines
from harness.paths import guard_write
from harness.record import artifacts
from harness.record.events import SCHEMA

# Artifacts an archived run must contain (else MissingArtifactError).
# `hooks.jsonl` is absent when no role with tools ran, so it is not required,
# but its absence is reported as a note rather than assumed benign.
EXPECTED = ("audit.jsonl", "spans.jsonl")
# `spec_session.jsonl` is absent when a run was started from an objective
# rather than from a spec agent's ticket, and `proxy.jsonl` when no model call
# was made. Absent, not optional in the sense of unimportant: each absence is
# reported so it is a fact about the run rather than a gap nobody noticed.
OPTIONAL = ("hooks.jsonl", "proxy.jsonl", "spec_session.jsonl", "workflow.json")

# Written into the destination so an archived run carries proof of its own
# archival. The `archived` audit event cannot do that job: it is recorded after
# the copy, into the live audit.jsonl that was already copied, so the archived
# copy never contains it.
#
# A separate file rather than an append to the copied audit: appending would
# make the archived audit differ from the live one, and anyone diffing the two
# to check the copy is faithful would find a discrepancy that is not a fault.
MARKER = "archive.json"


# A run lacks an EXPECTED artifact (audit.jsonl or spans.jsonl, the run's record); the
# archive is refused before anything is copied.
class MissingArtifactError(RuntimeError):
    pass


# A file about to be archived holds a configured credential value, a secret-shaped string
# (harness.decide.checks.secrets.scan_lines) or could not be read at all; nothing is written.
class SecretInArtifactError(RuntimeError):
    pass


# What an archive wrote: its folder, the files copied, bytes written, missing expected files,
# the number of non-empty credential values given (one under 8 characters is counted but not
# matched: _offending_names), and notes on absent optional files.
@dataclass(frozen=True)
class ArchiveResult:
    path: Path
    files: tuple[str, ...] = ()
    bytes_written: int = 0
    missing: tuple[str, ...] = ()
    scanned_values: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)


# Returns: The names of credentials whose value (8 or more characters) appears in `text`;
#   never a value.
def _offending_names(text: str, secrets: Mapping[str, str]) -> list[str]:
    found = []
    for name, value in secrets.items():
        # A short or empty value would match everywhere and is not a credential
        # worth scanning for; matching on it would make every archive fail.
        if not value or len(value) < 8:
            continue
        if value in text:
            found.append(name)
    return found


# Recorded against a file that could not be read at all. Not a credential, but
# the same consequence: this file cannot be certified clean, so the archive
# does not go.
UNSCANNABLE = "<could not be read, so could not be scanned>"


# Scans files that are about to be archived, by two detectors: by identity (the configured
#   credential values, compared exactly) and by shape (the pattern set and entropy test the
#   gate applies to diffs, which catches a secret of the repository under maintenance).
#   Invalid UTF-8 is replaced and scanned anyway (an ASCII credential survives replacement).
# Returns: {file name: reasons it must not be archived}; empty means clean. Reasons name a
#   credential or a pattern kind and line, never the matched text. A file that cannot be read
#   at all is a reason (UNSCANNABLE): an unscannable file never passes as scanned.
def scan_for_secrets(paths: Iterable[Path], secrets: Mapping[str, str]) -> dict[str, list[str]]:
    hits: dict[str, list[str]] = {}
    for p in paths:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            hits[p.name] = [UNSCANNABLE]
            continue
        names = _offending_names(text, secrets)
        # Kind, file and line, never `excerpt`, which is the matched text.
        names += sorted({
            f"{f.kind} (line {f.line_no})"
            for f in scan_lines(text, file=p.name)
        })
        if names:
            hits[p.name] = names
    return hits


# Copies one run's artifacts to destination_root/run_id and writes the archive.json marker.
# Inputs: secrets maps credential names to values; summary is the caller's row for list
#   views (names and numbers only), written into the marker when given.
# Returns: ArchiveResult.
# Errors: FileNotFoundError when the run folder does not exist; SecretInArtifactError when the
#   scan finds anything; MissingArtifactError when an EXPECTED file is absent. Both refusals
#   happen before anything is written, so an earlier archive of the run stays as it was;
#   harness.paths.RealDataRefused under a test for a destination outside the test's own
#   root, before anything is read or written; OSError from the copy.
# Side effects: Creates the destination folder, copies the files (with metadata) and writes
#   the marker (schema version, files, bytes, notes, number of values scanned, summary).
def archive_run(
    *,
    runs_root: Path,
    run_id: str,
    destination_root: Path,
    secrets: Mapping[str, str],
    summary: Mapping | None = None,
) -> ArchiveResult:
    guard_write(Path(destination_root) / run_id)
    source = Path(runs_root) / run_id
    if not source.is_dir():
        raise FileNotFoundError(f"no run artifacts at {source}")

    # The run's files, delegated helper records and exact artifact snapshots named by its
    # journal are scanned and copied the same way. No other subfolder is included.
    try:
        snapshots = sorted(artifacts.snapshot_paths(source))
    except (OSError, ValueError) as exc:
        raise MissingArtifactError(f"refusing to archive {run_id}: {exc}. Nothing was written.") \
            from None
    present = (sorted(p for p in source.iterdir() if p.is_file())
               + sorted(p for p in (source / "delegations").glob("*.json") if p.is_file())
               + snapshots)
    hits = scan_for_secrets(present, secrets)
    if hits:
        detail = "; ".join(f"{f}: {', '.join(names)}" for f, names in sorted(hits.items()))
        raise SecretInArtifactError(
            f"refusing to archive {run_id}: {detail}. Nothing was written. A "
            "credential in an artifact needs to be traced back to how it got "
            "there before the artifact is persisted anywhere durable; a file "
            "that could not be read needs to be readable before its contents "
            "can be called safe."
        )

    # Checked before anything is copied: a half-archive is worse than none,
    # because it looks like a whole one, and an archive made earlier of this
    # run stays as it was.
    names = [p.relative_to(source).as_posix() for p in present]
    missing = tuple(n for n in EXPECTED if n not in names)
    if missing:
        raise MissingArtifactError(
            f"refusing to archive {run_id}: missing {', '.join(missing)}. "
            "These are the run's record; an archive without them is not an "
            "archive of it."
        )

    dest = Path(destination_root) / run_id
    dest.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    total = 0
    for p in present:
        rel = p.relative_to(source)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        written.append(rel.as_posix())
        total += target.stat().st_size
    notes = tuple(
        f"{n} absent" for n in OPTIONAL if n not in written
    )

    # After the scan and the copy, so it describes what was actually written.
    # It carries names, sizes and paths, never file content, so it cannot
    # reintroduce what the scan just refused.
    (dest / MARKER).write_text(
        json.dumps(
            {
                "schema_version": SCHEMA,
                "run_id": run_id,
                "ts": datetime.now(UTC).isoformat(),
                "source": str(source),
                "files": written,
                "bytes_written": total,
                "missing": list(missing),
                "notes": list(notes),
                "secret_values_scanned": len([v for v in secrets.values() if v]),
                # Absent rather than empty when no summary was supplied, so a
                # reader can tell "no summary given" from "an empty summary".
                **({"summary": dict(summary)} if summary is not None else {}),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    return ArchiveResult(
        path=dest, files=tuple(written), bytes_written=total,
        missing=missing, scanned_values=len([v for v in secrets.values() if v]),
        notes=notes,
    )
