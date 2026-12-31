# harness/entries/overlaps.py
# Purpose: The needs more than one catalog entry serves, chosen by hand: an entry's manifest names
#   the ones it serves (choose.for) with what tells it apart from the others that do, so Haskap can
#   choose between entries whose summaries read alike (Strix and ARTEX both test a running app).
#   The list and the rule are Rust: harness/platform/shared/native/src/entries/overlaps.rs.
# Used by: harness.entries.manifest (the closed set choose.for is checked against),
#   harness.haskap_agents.entry_choice (what the planner compares), tests/entries/test_choose_facts.py
#   (every entry has its facts, or is named there as one with nothing like it).

from __future__ import annotations

from harness.platform import native

_RULES = native.part("overlaps")

# Each need, and what a person asks for when they have it (read by a model: English).
NEEDS: dict[str, str] = _RULES.needs()


# Returns: The needs the entry of manifest ``m`` serves.
def _serves(m) -> list[str]:
    return list(m.choose.needs) if m.choose is not None else []


# Returns: The entries of ``manifests`` ({id: manifest}) that serve a need ``m`` serves too, in
#   catalog order, without ``m`` itself; [] for an entry with nothing like it.
def near(m, manifests: dict) -> list[str]:
    return _RULES.near(m.id, _serves(m), {i: _serves(x) for i, x in manifests.items()})
