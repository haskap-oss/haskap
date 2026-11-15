# harness/entries/tiers.py
# Purpose: The risk tier of a catalog entry and of a run: the highest tier of the entries it
#   ran, from their pinned manifests.
# Used by: harness.host.apply (a host run's tier, for its approval mode),
#   harness.ui.entries_routes (an entry's page), harness.ui.approval_mode (which re-exports
#   these for a loop run's approval).
#
# Moved from harness.ui.approval_mode unchanged, so the host reads a run's tier without the
# loop run's approval code. An entry this build does not list is R3 (its tier cannot be read,
# so the run always asks).

from __future__ import annotations

# The risk tiers, lowest first.
_TIERS = ("R0", "R1", "R2", "R3")


# Returns: The risk tier of manifest m: its own, or for a skill pack the highest of its own and
#   its skills'.
def risk_tier(m) -> str:
    tiers = [m.risk.tier]
    pack = getattr(m, "pack", None)
    if pack is not None:
        tiers.append(pack.tier)
    return max(tiers, key=_TIERS.index)


# Returns: (the run's risk tier, the catalog entries it ran): the highest tier of its entries
#   from their pinned manifests; R3 for an entry this build does not list (its tier cannot be
#   read, so the run always asks); R0 for a run with no entry.
def risk_of(raw: list[dict]) -> tuple[str, list[str]]:
    from harness.entries import registry

    ids = sorted({str(r.get("entry_id")) for r in raw if r.get("event") == "adapter_started"})
    tier = "R0"
    for i in ids:
        try:
            entry = registry.get(i)
        except ValueError:
            entry = None
        t = risk_tier(entry.manifest) if entry is not None else "R3"
        if _TIERS.index(t) > _TIERS.index(tier):
            tier = t
    return tier, ids
