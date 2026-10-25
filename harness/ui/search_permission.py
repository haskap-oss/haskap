# harness/ui/search_permission.py
# Purpose: Words each agent's effective web search permission the same way on every page that shows a team.
# Used by: harness.ui.review_graph, harness.ui.search_view.
#
# An agent's web search before Start, said the same way on every page that shows a team
# (the setup page's agent cards, team review, the run's Web search section and the
# preview graph). The effective permission comes first, from the run's kept record
# (harness.research.search_policy: one row per agent with "search" and "reason"):
# allowed, not needed for this task, or off with the reason. The route an agent searches
# through is said only when it may search: a route is not a permission.

from __future__ import annotations

from collections.abc import Mapping, Sequence

from harness.research import search_policy as sp

ALLOWED, NOT_NEEDED, OFF = "allowed", "not_needed", "off"

# Why it may search, or why not, in a few words after "Allowed:" or "Off:".
_WHY = {
    sp.RUN_ENABLED: "enabled for this run",
    sp.PROFILE_ON: "its profile has web search On",
    sp.OVERRIDE: "its profile has web search Off; you allowed it for this run",
    sp.AUTO_TASK: "Auto, this task can use current information from the web",
    sp.GLOBAL_OFF: "web search is turned off in Settings",
    sp.RUN_OFF: "disabled for this run",
    sp.PROFILE_OFF: "its profile has web search Off",
    sp.PARENT_DENIED: "the agent it helps may not search",
    sp.NO_WEB_TOOLS: "the agent does not have Web access",
}


# Words one agent's row of the kept search record.
# Returns: {"state", "line"}: state is "allowed", "not_needed" (Auto decided this task
#   needs no search; the Dependency check's line says it searches when a dependency is
#   added or upgraded) or "off"; line says it with the reason, without the route.
def of(row: Mapping) -> dict:
    reason = str(row.get("reason") or "")
    if row.get("search"):
        why = _WHY.get(reason, "")
        return {"state": ALLOWED, "line": "Allowed" + (": " + why if why else "") + "."}
    if reason == sp.AUTO_NOT_NEEDED:
        # The Dependency check's Auto decides at its call (search_policy.dependency_auto).
        dep = str(row.get("profile") or "").split("@")[0] == "dependency-check"
        return {"state": NOT_NEEDED, "line": "Not needed for this task (Auto)"
                + ("; it searches when the change adds or upgrades a dependency." if dep else ".")}
    why = _WHY.get(reason, "")
    return {"state": OFF, "line": "Off" + (": " + why if why else "") + "."}


# Words a run's agents' search permissions in one line: how many may search, how many
# Auto leaves out, the agents whose profile has it Off by name, and the agents off for
# another reason with that reason. Helpers that may not search are not counted.
# Returns: a fixed "No agent searches: ..." line when enabled is false (the global
#   switch) or mode is search_policy.DISABLE; "" when no row is left to count.
def summary(rows: Sequence[Mapping], *, mode: str = sp.PROFILE, enabled: bool = True) -> str:
    if not enabled:
        return "No agent searches: web search is turned off in Settings."
    if mode == sp.DISABLE:
        return "No agent searches: web search is disabled for this run."
    rows = [r for r in rows if r.get("search") or not r.get("helper")]
    if not rows:
        return ""
    kinds = {ALLOWED: [], NOT_NEEDED: [], OFF: []}
    by_profile, other = [], []
    for r in rows:
        k = of(r)["state"]
        kinds[k].append(r)
        if k == OFF:
            (by_profile if r.get("reason") == sp.PROFILE_OFF else other).append(r)

    # Returns "<count> agent" or "<count> agents".
    def n(count: int) -> str:
        return f"{count} agent" + ("" if count == 1 else "s")
    parts = []
    if kinds[ALLOWED]:
        parts.append("Search allowed for " + n(len(kinds[ALLOWED])))
    if kinds[NOT_NEEDED]:
        parts.append(("not needed" if parts else "Search not needed") + " for this task for "
                     + n(len(kinds[NOT_NEEDED])) + " (Auto)")
    if not parts:
        parts.append("No agent searches")
    if by_profile:
        parts.append("off by profile: " + ", ".join(str(r.get("name") or r.get("agent")) for r in by_profile))
    if other:
        parts.append("off: " + ", ".join(f"{r.get('name') or r.get('agent')} ({_WHY.get(str(r.get('reason')), 'not allowed')})"
                                         for r in other))
    return "; ".join(parts) + "."
