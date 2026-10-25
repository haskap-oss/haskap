# tests/spending/test_spent_by_lineage.py
# Purpose: Checks the API spend a resume carries from its lineage (cli._spent_by).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Over random synthetic lineages, the carried spend must be the sum of each run's
# own spend, nearest run first, up to and including the nearest run whose run_end
# recorded its ledger (that ledger already holds the runs before it). The lineage
# is read through the shared lineage resolver (harness.record.lineage.dirs).

from __future__ import annotations

import json
import random

import pytest


# Checks that a resume counts each lineage run's spend once and stops at the
# nearest run_end ledger, over 20 random lineages of ended, charged and span-only runs.
@pytest.mark.parametrize("seed", range(20))
def test_a_resume_carries_its_lineages_spend_once(tmp_path, seed):
    from harness.cli import _spent_by
    from harness.record.jsonl import read_jsonl

    rng = random.Random(seed)
    runs = tmp_path / "runs"
    n = rng.randint(1, 6)
    ids = [f"run-{seed:02d}{i:02d}aaaa" for i in range(n)]
    kinds: list[tuple[str, float]] = []
    for i, rid in enumerate(ids):            # oldest first; the last is the nearest
        d = runs / rid
        d.mkdir(parents=True)
        rows = [{"event": "run_start", "run_id": rid, "resumed_from": ids[i - 1] if i else ""}]
        kind = rng.choice(["ended", "charged", "charged", "spans"])
        own = round(rng.uniform(0, 3), 4)
        if kind == "ended":
            rows.append({"event": "run_end", "spend": {"usd": own, "tokens": 0, "usd_by_stage": {}}})
        elif kind == "charged":
            rows.append({"event": "call_charged", "call_id": f"c{i}", "stage": "build",
                         "role": "builder", "calculated_usd": own, "tokens": 5, "outcome": "ok"})
        else:
            (d / "spans.jsonl").write_text(json.dumps({"cost_usd": own, "stage": "build"}) + "\n")
        (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        kinds.append((kind, own))
    # Nearest first, up to and including the nearest run_end.
    expected = 0.0
    for kind, own in reversed(kinds):
        expected += own
        if kind == "ended":
            break
    last = runs / ids[-1]
    got = _spent_by(last, read_jsonl(last / "audit.jsonl"))
    assert got["usd"] == pytest.approx(expected), (kinds, got)
