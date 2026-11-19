# harness/haskap_agents/catalog_view.py
# Purpose: What Haskap's own agents (Haskap's planner, guests) may know about the
#   catalog, in plain data: the listed entries with where each works, one entry's page
#   (credit, pinned version, entry points, skills), the extracted agents, whether each entry
#   is installed on this computer (and its size when it is not), and the checks a proposed plan
#   or workflow must pass (every step names a listed entry and one of its entry points).
#   Read-only: nothing here installs, runs or changes anything.
# Used by: harness.haskap_agents.tools (the MCP tools), harness.haskap_agents.conversation
#   and harness.haskap_agents.groupchat, tests/haskap_agents.

from __future__ import annotations

from pathlib import Path

from harness.entries import areas, registry, support, tiers


# Returns: A port as "name (kind)", marking an optional one.
def _port(p) -> str:
    return f"{p.name} ({p.kind}{'' if p.required else ', optional'})"


# Returns: The entry points of manifest ``m`` as plain data.
def _entry_points(m) -> list[dict]:
    return [{"id": ep.id, "summary": ep.summary,
             "inputs": [_port(p) for p in ep.inputs],
             "outputs": [_port(p) for p in ep.outputs],
             "acts_as_check": ep.check is not None} for ep in m.entry_points]


# Returns: The address of upstream ``up``'s repository at its pinned tag or commit, where its
#   host's addresses can say one (GitHub's /tree/<ref>, GitLab's /-/tree/<ref>, Codeberg's
#   /src/tag/<tag> or /src/commit/<commit>); the repository's own address otherwise, and for a
#   binary pinned by its hash (no commit: its version need not be a tag of the repository).
def pinned_url(up) -> str:
    repo = str(up.repo or "").rstrip("/")
    repo = repo[:-4] if repo.endswith(".git") else repo
    if not up.commit:
        return repo
    host = repo.split("/")[2] if repo.count("/") >= 4 else ""
    if host == "github.com":
        return f"{repo}/tree/{up.tag or up.commit}"
    if host == "gitlab.com":
        return f"{repo}/-/tree/{up.tag or up.commit}"
    if host == "codeberg.org":
        return f"{repo}/src/tag/{up.tag}" if up.tag else f"{repo}/src/commit/{up.commit}"
    return repo


# Returns: The credit an entry is shown with: its name, repository, pinned version
#   (tag, else the commit's first 12 characters), licence, its area, its licence line ("CC
#   BY-NC 4.0 · non-free"), the licence in short ("MIT", "Proprietary · non-free"), what the
#   licence allows (harness.entries.areas), and the repository at that version (pinned_url).
def credit(entry) -> dict:
    m = entry.manifest
    lic = areas.facts(m)
    return {"entry": m.id, "name": m.name, "repo": m.upstream.repo,
            "version": m.upstream.tag or m.upstream.commit[:12],
            "commit": m.upstream.commit, "licence": m.upstream.licence,
            "area": lic["area"], "licence_line": lic["licence_line"], "allows": lic["allows"],
            "licence_short": areas.licence_short(m), "pinned_url": pinned_url(m.upstream)}


# Returns: Whether ``entry`` is installed on this computer, as Haskap is told it:
#   {"installed": True}, or {"installed": False, "size": its size in words ("about 2.1 GB", or
#   "size not known"), "installing": its install's state when one is under way or failed
#   ("queued", "installing" with its percent, "failed")} (harness.entries.install_queue).
def install_state(entry) -> dict:
    from harness.entries import install_queue

    st = install_queue.state_of(entry)
    if st["installed"]:
        return {"installed": True}
    out = {"installed": False, "size": st["size"]["words"] or "size not known"}
    job = st["job"]
    if job and job["state"] != "installed":
        out["installing"] = job["state"] + (f" {job['percent']}%" if job["state"] == "installing"
                                            and job.get("percent") is not None else "")
    return out


# Returns: Whether entry ``m`` works on ``connection`` (a support.CONNECTIONS kind) on
#   this computer: "yes", or the reason it does not.
def works_on(m, connection: str) -> str:
    try:
        why = support.refusal(m, connection, "local")
    except ValueError as exc:
        return str(exc)
    return why or "yes"


# Returns: Every listed entry, short: id, name, kind, what it is for, its entry points, its
#   licence line and what it allows when it is not in main (harness.entries.areas), whether it
#   is installed here (install_state), and whether it works on ``connection`` (omitted when
#   None). An entry that fails to load is left out (the catalog's own tests name it).
def listing(connection: str | None = None, base: Path | None = None) -> list[dict]:
    out = []
    for e in registry.entries(base).values():
        m = e.manifest
        row = {"id": m.id, "name": m.name, "kind": m.kind, "outcome": m.outcome,
               "summary": " ".join(m.summary.split()),
               "entry_points": [{"id": ep.id, "summary": ep.summary,
                                 **({"acts_as_check": True} if ep.check is not None else {})}
                                for ep in m.entry_points]}
        lic = areas.facts(m)
        if lic["area"] != areas.MAIN:
            # Non-free, or needing a non-free entry: its licence line and what it allows
            # (Haskap asks before a plan uses an entry whose licence limits its use).
            row.update(licence_line=lic["licence_line"], allows=lic["allows"])
        # Installed here or not, with its size (Haskap asks before a plan uses one that is not).
        row.update(install_state(e))
        if connection:
            row["works_here"] = works_on(m, connection)
        out.append(row)
    return out


# Returns: One entry's page: everything in its listing row, plus credit, its entry points'
#   inputs and outputs, a skill pack's hosts and skills, its risk tier, whether it is installed
#   here (install_state) and where it works on every connection; None when it is not listed.
def page(entry_id: str, base: Path | None = None) -> dict | None:
    e = registry.get(entry_id, base)
    if e is None:
        return None
    m = e.manifest
    out = {"id": m.id, "name": m.name, "kind": m.kind, "outcome": m.outcome,
           "summary": " ".join(m.summary.split()), "credit": credit(e),
           # Its risk as a person is told it (never the tier's code: Haskap's words reach
           # the person).
           "entry_points": _entry_points(m), "risk": tiers.RISK_WORDS[m.risk.tier],
           "risk_reasons": list(m.risk.reasons),
           "works_on": {c: works_on(m, c) for c in support.AVAILABLE_CONNECTIONS},
           **install_state(e)}
    if m.pack is not None:
        out["hosts"] = list(m.pack.hosts)
        out["skills"] = [{"name": s.name, "risk": tiers.risk_name(s.risk), **({"note": s.note} if s.note else {})}
                         for s in m.pack.skills]
    return out


# Returns: The agents extracted from listed entries (adapters/<id>_adapter/extraction/
#   *.agentspec.json): entry, id (what an extracted node's `agent` names), file name, name
#   and description of each, whether the host runs it ("yes", or why not:
#   harness.host.extracted.problem), and whether its entry is installed here (install_state).
def extracted_agents(base: Path | None = None) -> list[dict]:
    from harness.host import extracted as hx

    out = []
    for e in registry.entries(base).values():
        found = hx.agents_of(e)
        state = install_state(e) if found else {}
        for a in found:
            out.append({"entry": e.id, "id": a.id, "file": a.path.name, "name": a.name,
                        "description": str(a.doc.get("description") or ""),
                        "runs_on_host": hx.problem(a) or "yes", **state})
    return out


# Returns: Why the extracted agent ``agent_id`` of ``entry_id`` cannot be a step (no such
#   entry or agent, the host does not run it, a setting refused), or "".
def agent_refusal(entry_id: str, agent_id: str, settings: dict | None = None,
                  base: Path | None = None) -> str:
    from harness.host import extracted as hx

    try:
        a = hx.find(entry_id, agent_id, base)
    except ValueError as exc:
        return str(exc)
    why = hx.problem(a)
    if why:
        return f"{a.id} does not run on the host: {why}"
    return "; ".join(hx.settings_problems(a, settings or {}))


# Returns: Why ``entry_id`` / ``entry_point`` is not a listed entry's entry point, or "".
def step_refusal(entry_id: str, entry_point: str, base: Path | None = None) -> str:
    e = registry.get(entry_id, base)
    if e is None:
        known = ", ".join(registry.entries(base))
        return f"there is no catalog entry {entry_id!r} (listed: {known})"
    ids = [ep.id for ep in e.manifest.entry_points]
    if entry_point and entry_point not in ids:
        return (f"{e.manifest.name} has no entry point {entry_point!r} "
                f"(it has: {', '.join(ids)})")
    return ""


# Returns: Why ``entry_id``'s ``entry_point`` cannot act as a check (its manifest declares
#   no check for it), or "".
def check_refusal(entry_id: str, entry_point: str, base: Path | None = None) -> str:
    e = registry.get(entry_id, base)
    point = next((p for p in e.manifest.entry_points if p.id == entry_point), None) \
        if e is not None else None
    if point is None or point.check is not None:
        return ""
    can = [f"{x.id} {p.id}" for x in registry.entries(base).values()
           for p in x.manifest.entry_points if p.check is not None]
    return (f"{e.manifest.name}'s {entry_point} cannot act as a check (entry points that can: "
            f"{', '.join(can) or 'none'})")


# Checks a proposed plan's steps: each names a listed entry and one of its entry points (the
#   only one is taken when none is given); ``uses`` names only earlier steps; a step run as a
#   check (``check``: {"fail_at"}) names an entry point that can act as one.
# Returns: (the steps, numbered from 1, with each one's credit and whether it works on
#   ``connection``; the problems, [] when there are none).
def check_plan(steps, connection: str | None = None,
               base: Path | None = None) -> tuple[list[dict], list[str]]:
    if not isinstance(steps, list) or not steps:
        return [], ["the plan needs at least one step"]
    out, problems = [], []
    for n, s in enumerate(steps, 1):
        if not isinstance(s, dict):
            problems.append(f"step {n} is not an object")
            continue
        eid, ep = str(s.get("entry") or ""), str(s.get("entry_point") or "")
        if s.get("agent"):
            # A step done by an agent extracted from the entry.
            agent = str(s["agent"])
            why = agent_refusal(eid, agent, base=base)
            uses = s.get("uses") or []
            if not why and not (isinstance(uses, list) and all(
                    isinstance(u, int) and 0 < u < n for u in uses)):
                why = "'uses' must list earlier step numbers"
            if why:
                problems.append(f"step {n}: {why}")
                continue
            from harness.host import extracted as hx

            a = hx.find(eid, agent, base)
            row = {"n": n, "entry": eid, "entry_point": a.entry_point, "agent": a.id,
                   "does": str(s.get("does") or ""), "uses": list(uses),
                   "credit": {**credit(a.entry), "extracted": hx.credit(a)}}
            if connection:
                row["works_here"] = works_on(a.entry.manifest, connection)
            out.append(row)
            continue
        why = step_refusal(eid, ep)
        if why:
            problems.append(f"step {n}: {why}")
            continue
        e = registry.get(eid, base)
        if not ep:
            eps = [x.id for x in e.manifest.entry_points]
            if len(eps) != 1:
                problems.append(f"step {n}: name one of {e.manifest.name}'s entry points "
                                f"({', '.join(eps)})")
                continue
            ep = eps[0]
        uses = s.get("uses") or []
        if not isinstance(uses, list) or not all(isinstance(u, int) and 0 < u < n
                                                 for u in uses):
            problems.append(f"step {n}: 'uses' must list earlier step numbers")
            continue
        row = {"n": n, "entry": eid, "entry_point": ep, "does": str(s.get("does") or ""),
               "uses": list(uses), "credit": credit(e)}
        if s.get("check") is not None:
            chk = s["check"] if isinstance(s["check"], dict) else {}
            fail_at = str(chk.get("fail_at") or "warning")
            why = check_refusal(eid, ep, base) or (
                "" if fail_at in ("error", "warning", "note")
                else f"check.fail_at must be error, warning or note, not {fail_at!r}")
            if why:
                problems.append(f"step {n}: {why}")
                continue
            row["check"] = {"fail_at": fail_at}
        if connection:
            row["works_here"] = works_on(e.manifest, connection)
        out.append(row)
    return out, problems


# Returns: The problems of a host workflow's catalog references: each entry node names a
#   listed entry and one of its entry points (one that can act as a check, for an entry node
#   run as one); each agent node a listed host agent; each
#   extracted node an agent extracted from a listed entry that the host runs, with settings
#   it has.
def workflow_problems(wf, base: Path | None = None) -> list[str]:
    problems = []
    for node in wf.nodes:
        if node.type == "entry":
            why = step_refusal(node.entry, node.entry_point, base) or (
                check_refusal(node.entry, node.entry_point, base)
                if node.check is not None else "")
            if why:
                problems.append(f"node {node.id}: {why}")
        elif node.type == "extracted":
            why = agent_refusal(node.entry, node.agent, node.settings, base)
            if why:
                problems.append(f"node {node.id}: {why}")
        elif node.type == "agent":
            e = registry.get(node.agent, base)
            if e is None or e.manifest.kind != "host-agent":
                hosts = [i for i, x in registry.entries(base).items()
                         if x.manifest.kind == "host-agent"]
                problems.append(f"node {node.id}: {node.agent!r} is not a host agent of the "
                                f"catalog ({', '.join(hosts)})")
            elif node.entry_point:
                why = step_refusal(node.agent, node.entry_point, base)
                if why:
                    problems.append(f"node {node.id}: {why}")
    return problems
