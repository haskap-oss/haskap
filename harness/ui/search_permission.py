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
# Returns: the words for reason in the language in force, or "" for an unknown reason.
def _why(reason: str) -> str:
    from harness.ui.words import tr

    words = {
        sp.RUN_ENABLED: lambda: tr("enabled for this run"),
        sp.PROFILE_ON: lambda: tr("its profile has web search On"),
        sp.OVERRIDE: lambda: tr("its profile has web search Off; you allowed it for this run"),
        sp.AUTO_TASK: lambda: tr("Auto, this task can use current information from the web"),
        sp.GLOBAL_OFF: lambda: tr("web search is turned off in Settings"),
        sp.RUN_OFF: lambda: tr("disabled for this run"),
        sp.PROFILE_OFF: lambda: tr("its profile has web search Off"),
        sp.PARENT_DENIED: lambda: tr("the agent it helps may not search"),
        sp.NO_WEB_TOOLS: lambda: tr("the agent does not have Web access"),
    }.get(reason)
    return words() if words else ""


# Words one agent's row of the kept search record.
# Returns: {"state", "line"}: state is "allowed", "not_needed" (Auto decided this task
#   needs no search; the Dependency check's line says it searches when a dependency is
#   added or upgraded) or "off"; line says it with the reason, without the route.
def of(row: Mapping) -> dict:
    from harness.ui.words import tr

    reason = str(row.get("reason") or "")
    if row.get("search"):
        why = _why(reason)
        return {"state": ALLOWED,
                "line": tr("Allowed: {why}.", why=why) if why else tr("Allowed.")}
    if reason == sp.AUTO_NOT_NEEDED:
        # The Dependency check's Auto decides at its call (search_policy.dependency_auto).
        dep = str(row.get("profile") or "").split("@")[0] == "dependency-check"
        return {"state": NOT_NEEDED, "line": tr(
            "Not needed for this task (Auto); it searches when the change adds or upgrades a "
            "dependency.") if dep else tr("Not needed for this task (Auto).")}
    why = _why(reason)
    return {"state": OFF, "line": tr("Off: {why}.", why=why) if why else tr("Off.")}


# Words a run's agents' search permissions in one line: how many may search, how many
# Auto leaves out, the agents whose profile has it Off by name, and the agents off for
# another reason with that reason. Helpers that may not search are not counted.
# Returns: a fixed "No agent searches: ..." line when enabled is false (the global
#   switch) or mode is search_policy.DISABLE; "" when no row is left to count.
def summary(rows: Sequence[Mapping], *, mode: str = sp.PROFILE) -> str:
    from harness.ui.words import tr, tr_n

    if mode == sp.DISABLE:
        return tr("No agent searches: web search is disabled for this run.")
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
    parts = []
    if kinds[ALLOWED]:
        parts.append(tr_n(len(kinds[ALLOWED]), "Search allowed for {n} agent",
                          "Search allowed for {n} agents"))
    if kinds[NOT_NEEDED]:
        count = len(kinds[NOT_NEEDED])
        parts.append(tr_n(count, "not needed for this task for {n} agent (Auto)",
                          "not needed for this task for {n} agents (Auto)") if parts
                     else tr_n(count, "Search not needed for this task for {n} agent (Auto)",
                               "Search not needed for this task for {n} agents (Auto)"))
    if not parts:
        parts.append(tr("No agent searches"))
    if by_profile:
        parts.append(tr("off by profile: {names}", names=", ".join(
            str(r.get("name") or r.get("agent")) for r in by_profile)))
    if other:
        parts.append(tr("off: {names}", names=", ".join(
            tr("{name} ({why})", name=r.get("name") or r.get("agent"),
               why=_why(str(r.get("reason"))) or tr("not allowed"))
            for r in other)))
    return "; ".join(parts) + "."
