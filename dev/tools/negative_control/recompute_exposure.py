# dev/tools/negative_control/recompute_exposure.py
# Purpose: Recomputes each negative-control verdict's exposure from its archived tool spans, without model calls.
# Used by: run directly (`.venv/bin/python scripts/negative_control/recompute_exposure.py ...`); no Makefile
#   target. tests/review_gate/test_negative_control_report.py imports it.
#
# Exposure is derived from the trace and decides nothing, so it can be redone
# without a model call when the derivation changes. The original exposure on
# each verdict is kept as written; the recomputed one is stored beside it as
# exposure_recomputed, with exposure_recomputed_by naming the code that
# produced it (the first 12 hex digits of the sha256 of
# harness/review/exposure.py).
#
# Usage:
#     python scripts/negative_control/recompute_exposure.py <results.json> <out.json>

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from harness.review.exposure import derive_exposure


# Returns: The tool calls in the archive's spans.jsonl made by role in
#   round_no on candidate_id, in the shape derive_exposure() reads.
def _spans_for(archive: Path, role: str, round_no: int, candidate_id: str) -> list[dict]:
    rows =[json.loads(line) for line in (archive / "spans.jsonl").read_text().splitlines() if line.strip()]
    return [
        {"tool_name": r.get("tool_name"), "tool_input": r.get("tool_input"),
         "tool_output": r.get("tool_output"), "outcome": r.get("outcome", "ok"),
         "attributes": r.get("attributes") or {}}
        for r in rows
        if r.get("tool_name") and r.get("role") == role
        and r.get("round") == round_no and r.get("candidate_id") == candidate_id
    ]


# Reads the trial records in src, adds exposure_recomputed and
# exposure_recomputed_by to every verdict whose run archive exists (looking up
# candidate-a only: the control stages one candidate), writes all records to
# dst and prints the before and after counts.
# Returns: 0.
def main(src: str, dst: str) -> int:
    records =json.loads(Path(src).read_text())
    code_digest = hashlib.sha256(
        (ROOT / "harness/review/exposure.py").read_bytes()).hexdigest()[:12]
    before = Counter()
    after = Counter()
    missing = 0
    for r in records:
        # A record without an archive path has none: Path("") would be the
        # current directory.
        where = (r.get("archive") or {}).get("path") or ""
        archive = Path(where) if where else None
        for v in r.get("verdicts", []):
            orig = v.get("exposure")
            if orig:
                before["verdicts"] += 1
                before["confirmed"] += orig.get("test_runs_confirmed", 0) > 0
                before["attempted"] += orig.get("test_runs_attempted", 0) > 0
            if archive is None or not archive.exists():
                missing += 1
                continue
            spans = _spans_for(archive, v["role"], v["round"], "candidate-a")
            new = derive_exposure(spans).model_dump()
            v["exposure_recomputed"] = new
            v["exposure_recomputed_by"] = code_digest
            after["verdicts"] += 1
            after["confirmed"] += new["test_runs_confirmed"] > 0
            after["attempted"] += new["test_runs_attempted"] > 0
    Path(dst).write_text(json.dumps(records, indent=2))
    print(f"original:   {dict(before)}")
    print(f"recomputed: {dict(after)}  (exposure.py {code_digest}; archives missing for {missing} verdicts)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
