# dev/tools/negative_control/provenance.py
# Purpose: Defines which provenance fields make two negative-control records the same experiment.
# Used by: scripts.negative_control.run, scripts.negative_control.report.
#
# run.py writes a provenance block on every trial. Two records may be pooled
# into one rate only if they agree on every field in PROVENANCE_KEYS.
# harness_commit and harness_dirty are deliberately not in the key: the same
# source content committed under a new sha is the same experiment, and a dirty
# tree whose digest matches a clean one ran the same code. They are recorded
# and printed; they do not partition.
#
# Shared by the runner (which refuses to resume an output file whose records
# came from a different experiment) and the report (which partitions records
# by this key and refuses to pool across partitions), so the two cannot
# disagree about what "different" means.

from __future__ import annotations

import json
from typing import Any

PROVENANCE_KEYS = (
    "source_digest",
    "corpus_digest",
    "config_digest",
    "agents_config_digest",
    "prompt_digest",
    # How the prompts in prompt_digest reached the models; absent from older
    # records (harness.record.events.ROLE_INSTRUCTIONS).
    "role_instructions",
    "models",
    "decision_policy",
    "audit_schema",
)

MISSING = "unrecorded (pre-provenance record)"


# Returns: A stable string identifying the experiment a record belongs to;
#   MISSING for a record without provenance, which is its own partition and
#   compatible with nothing, not even another record without provenance.
def provenance_key(prov: dict[str, Any] | None) -> str:
    if not prov:
        return MISSING
    return json.dumps({k: prov.get(k) for k in PROVENANCE_KEYS}, sort_keys=True)


# Returns: One readable line describing a record's provenance, for the report
#   and the runner's refusal.
def describe(prov: dict[str, Any] | None) -> str:
    if not prov:
        return MISSING
    return (
        f"commit {str(prov.get('harness_commit', ''))[:12]}"
        f"{' DIRTY' if prov.get('harness_dirty') else ''}, "
        f"source {str(prov.get('source_digest', ''))[:12]}, "
        f"corpus {str(prov.get('corpus_digest', ''))[:12]}, "
        f"config {str(prov.get('config_digest', ''))[:12]}, "
        f"prompts {str(prov.get('prompt_digest', ''))[:12]}"
        f" ({'recorded as given to the models' if given(prov) else 'not recorded as given'}), "
        f"policy {prov.get('decision_policy')}, "
        f"models {json.dumps(prov.get('models'), sort_keys=True)}"
    )


# Returns: True when the experiment records that its role instructions reached
#   its models (role_instructions equals ROLE_INSTRUCTIONS); older records read
#   as not.
def given(prov: dict[str, Any] | None) -> bool:
    from harness.record.events import ROLE_INSTRUCTIONS

    return bool(prov) and prov.get("role_instructions") == ROLE_INSTRUCTIONS


# Returns: Descriptions of every completed record's provenance that is not the
#   current one (one per distinct key); empty means the file may be resumed. A
#   record without provenance is incompatible.
def incompatible(records: list[dict], current: dict[str, Any]) -> list[str]:
    want = provenance_key(current)
    seen: dict[str, str] = {}
    for r in records:
        if not r.get("verdicts"):
            continue
        key = provenance_key(r.get("provenance"))
        if key != want:
            seen[key] = describe(r.get("provenance"))
    return list(seen.values())
