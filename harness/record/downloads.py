# harness/record/downloads.py
# Purpose: Reads a run's download journal (downloads.jsonl): the files a run fetched, with their
#   provenance.
# Used by: harness.record.library (a run's downloads listed in the Library).

from __future__ import annotations

from pathlib import Path

from harness.record import jsonl

FILE = "downloads.jsonl"


class DownloadError(ValueError):
    pass


# Returns: Every record of run_dir's download journal, in order ([] when it has none).
# Errors: DownloadError when the journal cannot be read safely.
def listing(run_dir: Path) -> list[dict]:
    try:
        return jsonl.read_jsonl(Path(run_dir) / FILE)
    except (OSError, ValueError) as exc:
        raise DownloadError(f"the download journal cannot be read safely: {exc}") from None
