# harness/haskap_agents/catalog_view.py
# Purpose: What Haskap's own agents (Haskap's planner, guests) may know about the
#   catalog, in plain data: the listed entries with where each works, one entry's page
#   (credit, pinned version, entry points, skills), the extracted agents, whether each entry
#   is installed on this computer (and its size when it is not), and the checks a proposed plan
#   or workflow must pass (every step names a listed entry and one of its entry points a plan
#   may use: never a long-lived service, a scheduled entry point or a setup step, which only
#   Haskap starts, in the background).
#   Read-only: nothing here installs, runs or changes anything.
# Used by: harness.haskap_agents.tools (the MCP tools), harness.haskap_agents.conversation
#   and harness.haskap_agents.groupchat, tests/haskap_agents.

from __future__ import annotations

import threading
from pathlib import Path

from harness.entries import areas, manifest, overlaps, registry, support, target, tiers
from harness.ui.words import in_english

# What the input that takes the person's own app is said to be (harness.entries.target).
_APP = ("target (the address of the person's own app, such as http://127.0.0.1:3000/, written out "
        "in the step's \"does\" and confirmed by them before the run")

# Returns: A port as "name (kind)", marking an optional one.
def _port(p) -> str:
    return f"{p.name} ({p.kind}{'' if p.required else ', optional'})"


# Returns: The entry points of manifest ``m`` a plan may use as steps: never its long-lived
#   service, its scheduled entry point or its setup step, which only Haskap starts, in the
#   background (harness.entries.setup.background_point), nor one this computer cannot run
#   whatever is connected (support.point_refusal: an entry point that drives an iPhone or iPad
#   with Xcode, off a Mac).
def plannable(m) -> list:
    from harness.entries import setup

    return [ep for ep in m.entry_points
            if not setup.background_point(ep) and not support.point_refusal(m, ep.id)]


# Returns: Whether entry point ``ep`` of manifest ``m`` does its work without the person: not a
#   terminal, a page or a skill pack's own program, which they work in themselves. The one such
#   entry point an entry has is the one a step means that names none.
def _works_alone(m, ep) -> bool:
    return not (ep.terminal or ep.exposes or manifest.own_point(m, ep))


# Returns: The entry points of manifest ``m`` a plan may use, as plain data.
def _entry_points(m) -> list[dict]:
    return [{"id": ep.id, "summary": ep.summary,
             "inputs": [_port(p) if p.name != target.INPUT or not target.takes(m, ep) else
                        _APP + (")" if p.required else ", optional: on a line \"target: <address>\")")
                        for p in ep.inputs],
             "outputs": [_port(p) for p in ep.outputs],
             "acts_as_check": ep.check is not None} for ep in plannable(m)]


# Returns: The address of upstream ``up``'s repository at its pinned tag or commit, where its
#   host's addresses can say one (GitHub's /tree/<ref>, GitLab's /-/tree/<ref>, Codeberg's
#   /src/tag/<tag> or /src/commit/<commit>); the repository's own address otherwise, and for a
#   binary pinned by its hash (no commit: its version need not be a tag of the repository).
def pinned_url(up) -> str:
    repo = str(up.repo or "").rstrip("/")
    repo = repo.removesuffix(".git")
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
    # (In English, as Haskap's agents read the catalog: the page shows it in the person's language.)
    with in_english():
        lic = areas.facts(m)
        short = areas.licence_short(m)
    out = {"entry": m.id, "name": m.name, "repo": m.upstream.repo,
           "version": m.upstream.tag or m.upstream.commit[:12],
           "commit": m.upstream.commit, "licence": m.upstream.licence,
           "area": lic["area"], "licence_line": lic["licence_line"], "allows": lic["allows"],
           "licence_short": short, "pinned_url": pinned_url(m.upstream)}
    if getattr(entry, "custom", False):
        # One of the person's custom entries: no repository, and always said to be custom, with
        # who made it.
        from harness.custom_entries import registry as custom_registry

        out.update(repo="", pinned_url="", custom=True, made_by=custom_registry.maker(entry))
    return out


# Returns: Whether ``entry`` is installed on this computer, as Haskap is told it:
#   {"installed": True}, or {"installed": False, "size": its size in words ("about 2.1 GB", or
#   "size not known"; with what its machine pulls for an entry that has an appliance: "about
#   23 MB here, about 9.5 GB on its machine"), "installing": its install's state when one is
#   under way or failed ("queued", "installing" with its percent, "failed")} (harness.entries.install_queue).
def install_state(entry) -> dict:
    from harness.entries import install_queue

    st = install_queue.state_of(entry)
    if st["installed"]:
        return {"installed": True}
    size = st["size"]
    out = {"installed": False, "size": (size["words"] or "size not known")
           + (f" here, {size['machine_words']} on its machine" if size.get("machine_words") else "")}
    job = st["job"]
    if job and job["state"] != "installed":
        out["installing"] = job["state"] + (f" {job['percent']}%" if job["state"] == "installing"
                                            and job.get("percent") is not None else "")
    return out


# Returns: The third-party accounts entry manifest ``m`` uses (harness.entries.accounts.uses: a
#   service's key, a bot's token, a sign-in), each {"name", "required", "for", "connected"} and
#   "billed" when its use is billed to the person's own account; ``required`` only: just the
#   ones its main work needs. Never a value: only whether each is connected. [] when none.
def accounts_of(m, required: bool = False) -> list[dict]:
    from harness.entries import accounts

    try:
        rows = accounts.uses(m)
    except Exception:  # noqa: BLE001 - accounts that cannot be read: its plan card says so
        return []
    return [{"name": a["name"], "required": a["required"], "for": a["why"],
             "connected": a["connected"], **({"billed": True} if a.get("billed") else {})}
            for a in rows if a["required"] or not required]


# Returns: For plan ``steps`` (check_plan's; those another Haskap runs left out), each account a
#   step's entry needs that the person has not connected: "Godogen needs Unity editors (for
#   what)". The plan card offers Connect for each, and Start waits for them.
def accounts_to_connect(steps) -> list[str]:
    out = []
    for eid in dict.fromkeys(str(s.get("entry") or "") for s in every_agent(steps) if not s.get("owner")):
        try:
            e = registry.get(eid) if eid else None
        except ValueError:
            e = None
        if e is None:
            continue
        for a in accounts_of(e.manifest, required=True):
            if not a["connected"]:
                out.append(f"{e.manifest.name} needs {a['name']} ({a['for']})")
    return out


# Returns: What runs what, for an entry that needs a vendor's program (packs.run_by), or "".
def _run_by(m) -> str:
    from harness.entries import packs

    return packs.run_by(m)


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
#   is installed here (install_state), the accounts its main work needs with whether each is
#   connected (accounts_of), and whether it works on ``connection`` (omitted when None). An entry that fails to load is left out (the catalog's own tests name it).
#   The person's custom entries follow, their makers' text told apart (harness.custom_entries
#   .planning).
def listing(connection: str | None = None, base: Path | None = None) -> list[dict]:
    from harness.custom_entries import planning
    from harness.runtime import once

    # (What is asked again for each entry, such as which entries use an account, is asked once.)
    with once.answer():
        out = _rows(registry.entries(base).values(), connection)
        own = planning.usable() if base is None else {}
        return out + [planning.marked(own[r["id"]], r) for r in _rows(own.values(), connection)]


# Returns: ``entries`` as listing() tells each.
def _rows(entries, connection: str | None) -> list[dict]:
    out = []
    for e in entries:
        m = e.manifest
        row = {"id": m.id, "name": m.name, "kind": m.kind, "outcome": m.outcome,
               "summary": " ".join(m.summary.split()),
               "entry_points": [{"id": ep.id, "summary": ep.summary,
                                 **({"acts_as_check": True} if ep.check is not None else {})}
                                for ep in plannable(m)]}
        with in_english():
            lic = areas.facts(m)
        if lic["area"] != areas.MAIN:
            # Non-free, or needing a non-free entry: its licence line and what it allows
            # (Haskap asks before a plan uses an entry whose licence limits its use).
            row.update(licence_line=lic["licence_line"], allows=lic["allows"])
        said = _run_by(m)
        if said:
            row["run_by"] = said
        # Installed here or not, with its size (Haskap asks before a plan uses one that is not).
        row.update(install_state(e))
        # The accounts its main work needs, and whether each is connected (read_entry: all).
        needs = accounts_of(m, required=True)
        if needs:
            row["accounts"] = [{"name": a["name"], "connected": a["connected"]} for a in needs]
        if connection:
            row["works_here"] = works_on(m, connection)
        out.append(row)
    return out


# Returns: One entry's page: everything in its listing row, plus credit, its entry points'
#   inputs and outputs, a skill pack's hosts and skills, its risk tier, whether it is installed
#   here (install_state), the accounts it uses (accounts_of), where it works on every
#   connection and the entries close to it in purpose (harness.entries.overlaps.near), which
#   compare_entries sets beside it; None when it is not listed.
def page(entry_id: str, base: Path | None = None) -> dict | None:
    e = registry.get(entry_id, base)
    if e is None:
        return None
    if e.custom:
        from harness.custom_entries import planning

        if planning.refusal(entry_id):
            return None
        return {"note": planning.NOTE, **planning.marked(e, _page(e, base), whole=True)}
    return _page(e, base)


# Returns: Entry ``e``'s page (page).
def _page(e, base: Path | None) -> dict:
    m = e.manifest
    out = {"id": m.id, "name": m.name, "kind": m.kind, "outcome": m.outcome,
           "summary": " ".join(m.summary.split()), "credit": credit(e),
           # Its risk as a person is told it (never the tier's code: Haskap's words reach
           # the person).
           "entry_points": _entry_points(m), "risk": tiers.RISK_WORDS[m.risk.tier],
           "risk_reasons": list(m.risk.reasons),
           "works_on": {c: works_on(m, c) for c in support.AVAILABLE_CONNECTIONS},
           **install_state(e)}
    close = overlaps.near(m, {i: x.manifest for i, x in registry.entries(base).items()})
    if close:
        out["close_to"] = close
    used = accounts_of(m)
    if used:
        out["accounts"] = used
    if m.pack is not None:
        if _run_by(m):
            out["run_by"] = _run_by(m)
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
    if str(entry_id).startswith("custom-"):
        from harness.custom_entries import planning

        why = planning.refusal(entry_id)
        if why:
            return why
    e = registry.get(entry_id, base)
    if e is None:
        known = ", ".join(registry.entries(base))
        return f"there is no catalog entry {entry_id!r} (listed: {known})"
    ids = [ep.id for ep in plannable(e.manifest)]
    if entry_point and entry_point not in ids:
        if any(ep.id == entry_point for ep in e.manifest.entry_points):
            return (f"{e.manifest.name}'s {entry_point!r} is not a step a plan can run: Haskap "
                    f"runs it in the background itself (a plan can use: {', '.join(ids)})")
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
    from harness.custom_entries import planning

    listed = {**registry.entries(base), **planning.usable()}
    can = [f"{x.id} {p.id}" for x in listed.values()
           for p in x.manifest.entry_points if p.check is not None]
    return (f"{e.manifest.name}'s {entry_point} cannot act as a check (entry points that can: "
            f"{', '.join(can) or 'none'})")


# The longest short name a step is given, in characters.
TITLE_MAX = 70


# Returns: {"title": plan step ``s``'s short name, on one line and at most TITLE_MAX characters}, or
#   {} for a step with none.
def step_title(s: dict) -> dict:
    t = " ".join(str(s.get("title") or "").split())
    return {"title": t if len(t) <= TITLE_MAX else t[:TITLE_MAX - 1].rstrip() + "…"} if t else {}


# Returns: {"route": the name of the route plan step ``s`` runs in, beside other routes, on one
#   line and at most TITLE_MAX characters}, or {} for a step in none.
def step_route(s: dict) -> dict:
    r = " ".join(str(s.get("route") or "").split())[:TITLE_MAX]
    return {"route": r} if r else {}


# Returns: {"minutes": how long plan step ``s`` is expected to take, "whole": why it is not split
#   into routes though it takes long}, each only when it is given (and a number of minutes a step
#   can take).
def step_minutes(s: dict) -> dict:
    from harness.host import step_time

    m, whole = s.get("minutes"), " ".join(str(s.get("whole") or "").split())[:200]
    ok = isinstance(m, int | float) and not isinstance(m, bool) and 0 < m <= step_time.MAX_MINUTES
    return {**({"minutes": m} if ok else {}), **({"whole": whole} if whole else {})}


# Returns: Why steps ``rows`` (checked) cannot run in the routes they name: one takes what a step
#   of a route beside it makes, or there are too many routes side by side. The members of a team
#   are held to the same.
def route_problems(rows: list[dict]) -> list[str]:
    from harness.host import workflow as hw

    out, block = [], []
    for s in [*rows, {}]:
        if s.get("route") and (not block or s.get("led_by") == block[0].get("led_by")):
            block.append(s)
            continue
        names = {x["n"]: x["route"] for x in block}
        if len(set(names.values())) > hw.MAX_ROUTES:
            out.append(f"at most {hw.MAX_ROUTES} routes run at the same time, not "
                       f"{len(set(names.values()))}")
        out += [f"step {x['n']} uses step {u}, which runs at the same time in the route "
                f"{names[u]!r}: put both in one route, or this step after the routes, in none"
                for x in block for u in x.get("uses") or ()
                if u in names and names[u] != x["route"]]
        block = [s] if s.get("route") else []
    return out


# Puts on each step of ``rows`` (checked) the step that leads it ("led_by"), as ``given`` ({number:
#   the step as proposed}) names it, with the member it is ("route": its title, else its entry's name,
#   when it names none).
# Returns: Why that cannot be: the leader must be an agent that can lead (harness.host.workflow
#   .LEADERS, one of the person's agents with Edit files), working on this computer, in no route
#   and on no team itself, with its team's steps right after it.
def lead_problems(rows: list[dict], given: dict[int, dict]) -> list[str]:
    from harness.host import workflow as hw

    out, by, team = [], {r["n"]: r for r in rows}, {}
    for r in rows:
        n = given[r["n"]].get("led_by")
        if n is None or isinstance(n, bool) or not isinstance(n, int):
            continue
        boss = by.get(n)
        if boss is None or n >= r["n"]:
            out.append(f"step {r['n']}: led_by names an earlier step of the plan")
            continue
        r["led_by"] = n
        r.setdefault("route", (r.get("title") or r["entry"])[:TITLE_MAX])
        team.setdefault(n, []).append(r["n"])
    for n, mine in team.items():
        boss = by[n]
        if boss["entry"] not in hw.LEADERS or boss.get("agent") or boss.get("check") is not None:
            out.append(f"step {n} cannot lead a team: a leader is one of the person's agents or a "
                       f"turn of {', '.join(hw.LEADERS)}")
        elif boss.get("saved_agent") and (why := cannot_lead(boss["saved_agent"])):
            out.append(f"step {n}: {why}")
        if boss.get("route") or boss.get("led_by"):
            out.append(f"step {n} leads a team, so it is in no route and on no team itself (your own "
                       "workflow can nest them)")
        if boss.get("owner") or str(given[n].get("machine") or "local") != "local":
            out.append(f"step {n} leads a team, so it works on this PC; its members may each run on "
                       "a machine")
        if mine != list(range(n + 1, n + 1 + len(mine))):
            out.append(f"the steps step {n} leads come right after it, before any other step")
        for m in mine:
            if n in by[m].get("uses", ()):
                by[m]["uses"] = [u for u in by[m]["uses"] if u != n]
    return out


# Returns: Why the person's saved agent ``ref`` ({"id", "version"}) cannot lead a team, or "": what its
#   members make is merged into its copy of the project, which it works in only with Edit files.
def cannot_lead(ref: dict) -> str:
    from harness.host import saved_agents as sa

    a = sa.at_version(str(ref.get("id")), int(ref.get("version") or 0))
    return "" if a is None or sa.shares_copy(a, "shared") else (
        f"{a.name} cannot lead a team without Edit files among what it may do")


# Checks a proposed plan's steps: each names a listed entry and one of its entry points (the
#   only one is taken when none is given); ``uses`` names only earlier steps; a step run as a
#   check (``check``: {"fail_at"}) names an entry point that can act as one; a step done by one
#   of the person's saved agents (``saved_agent``) names one that is stored, turned on and usable,
#   at a version it still has (_saved_agent_step).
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
        if s.get("saved_agent"):
            # A step done by one of the person's saved agents, on the host agent that runs them.
            row, why = _saved_agent_step(n, s, connection, base)
            if why:
                problems.append(f"step {n}: {why}")
            else:
                out.append(row)
            continue
        eid, ep = str(s.get("entry") or ""), str(s.get("entry_point") or "")
        if not eid:
            problems.append(f"step {n} names no entry: give a catalog entry's id, or "
                            "saved_agent for one of the person's agents (list_saved_agents)")
            continue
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
                   **step_title(s), "does": str(s.get("does") or ""), "uses": list(uses),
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
            eps = [x.id for x in plannable(e.manifest)]
            alone = [x.id for x in plannable(e.manifest) if _works_alone(e.manifest, x)]
            if len(eps) != 1 and len(alone) != 1:
                problems.append(f"step {n}: name one of {e.manifest.name}'s entry points "
                                f"({', '.join(eps)})")
                continue
            ep = (alone if len(eps) != 1 else eps)[0]
        uses = s.get("uses") or []
        if not isinstance(uses, list) or not all(isinstance(u, int) and 0 < u < n
                                                 for u in uses):
            problems.append(f"step {n}: 'uses' must list earlier step numbers")
            continue
        row = {"n": n, "entry": eid, "entry_point": ep, "does": str(s.get("does") or ""),
               "uses": list(uses), "credit": credit(e), **step_title(s)}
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
    # (A step the plan expects, depending on what the ones before it find: harness.haskap_agents
    # .driving. Never the first.)
    given = {n: s for n, s in enumerate(steps, 1) if isinstance(s, dict)}
    for row in out:
        if row["n"] > 1 and given[row["n"]].get("expected") is True:
            row["expected"] = True
        row.update(step_route(given[row["n"]]), **step_minutes(given[row["n"]]))
        if given[row["n"]].get("race") not in (None, False):
            second, why = _second_agent(row, given[row["n"]]["race"], connection, base)
            problems += why
            row["race"] = second
    return out, problems or lead_problems(out, given) or route_problems(out)


# Returns: (the second agent that tries checked plan step ``row`` at the same time, from what the step's
#   "race" ``said``: {} for the step's own agent again; else its entry, entry_point, agent or
#   saved_agent, credit and works_here, as a step has them; with a "model" when it names one; the
#   problems).
def _second_agent(row: dict, said, connection: str | None, base: Path | None) -> tuple[dict, list[str]]:
    r = said if isinstance(said, dict) else {}
    if row.get("check") is not None:
        return {}, [f"step {row['n']}: two agents cannot race on a check, which makes nothing to pick from"]
    named = {k: r[k] for k in ("entry", "entry_point", "agent", "saved_agent") if r.get(k)}
    model = str(r.get("model") or "").strip()
    if not named:
        return {"model": model} if model else {}, []
    rows, why = check_plan([{"does": row["does"], **named}], connection, base)
    if why:
        return {}, [f"step {row['n']}, its second agent: {w.removeprefix('step 1: ').removeprefix('step 1 ')}"
                    for w in why]
    return {**{k: v for k, v in rows[0].items() if k in (
        "entry", "entry_point", "agent", "saved_agent", "credit", "works_here")},
        **({"model": model} if model else {})}, []


# Returns: Plan steps ``steps`` and, for each that two agents try, the second one's as a step of the same
#   number: what is asked of every agent of a plan (its licence, its install, its accounts) is asked of
#   both.
def every_agent(steps: list[dict]) -> list[dict]:
    return [*steps, *({**s["race"], "n": s.get("n"), "does": s.get("does") or "",
                       **({"owner": s["owner"]} if s.get("owner") else {})}
                      for s in steps if isinstance(s.get("race"), dict) and s["race"].get("entry"))]


# ----------------------------------------------------------------- the person's saved agents
# A step may be done by one of the person's saved agents (harness.catalog.custom): it runs as a
# turn of the host agent that runs saved agents (harness.host.workflow.SAVED_AGENT_HOST), its
# version pinned when the plan or workflow is made (harness.host.saved_agents).

# Returns: The person's saved agents as Haskap is told them (list_saved_agents): [{"id", "name",
#   "handle", "version", "purpose", "description", "capabilities" (their labels), "skills"
#   ([{"entry", "skill"}]), "usable" (it can do a step now), "why" (why not)}], in the order they
#   were made; [] when the store cannot be read.
def saved_agents() -> list[dict]:
    from harness.catalog import custom
    from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps
    from harness.haskap_agents import handles
    from harness.host import saved_agents as sa

    try:
        rows = list((custom.listing().get("agents") or {}).values())
    except Exception:  # noqa: BLE001 - an unreadable store: none listed
        return []
    out = []
    for a in rows:
        why = sa.problem(a.id, a.version, a.name)
        out.append({"id": a.id, "name": a.name, "handle": handles.of(a.id),
                    "version": a.version, "purpose": a.purpose or a.description,
                    "description": a.description,
                    "capabilities": [caps[c].label for c in a.capabilities if c in caps],
                    "skills": [{"entry": r.entry, "skill": r.skill} for r in a.skills],
                    "usable": not why, **({"why": why} if why else {})})
    return out


# Returns: (saved agent ``key`` names: {"id", "version", "name"} (its version now, or the one
#   ``version`` pins), the problem in words, "" when there is none). ``key`` is its id, name or
#   @handle (any case).
def saved_agent_ref(key, version=None) -> tuple[dict | None, str]:
    from harness.catalog import custom
    from harness.haskap_agents import handles
    from harness.host import saved_agents as sa

    try:
        rows = list((custom.listing().get("agents") or {}).values())
    except Exception:  # noqa: BLE001 - an unreadable store: no agent
        rows = []
    said = handles.named(str(key or ""), [n for n in handles.every() if n.own])
    a = next((x for x in rows if said is not None and x.id == said.id), None)
    if a is None:
        names = ", ".join(f"{x.name} ({x.id})" for x in rows) or "none"
        return None, (f"the person has no saved agent {key!r} (call list_saved_agents; their "
                      f"agents: {names})")
    pinned = version if isinstance(version, int) and not isinstance(version, bool) \
        and version >= 1 else a.version
    why = sa.problem(a.id, pinned, a.name)
    if why:
        return None, why
    named = sa.at_version(a.id, pinned)
    return {"id": a.id, "version": pinned, "name": named.name if named else a.name}, ""


# Returns: (plan step ``s`` (number ``n``) done by a saved agent as check_plan keeps it: {"n",
#   "entry" (the host agent that runs it), "entry_point", "saved_agent": {"id", "version",
#   "name"}, "does", "uses", "credit"}, the problem). Its saved_agent is the agent's id, name or
#   handle (its version now), or {"id", "version"} as a saved workflow keeps it (that version).
def _saved_agent_step(n: int, s: dict, connection: str | None,
                      base: Path | None) -> tuple[dict | None, str]:
    from harness.host import workflow as hw

    raw = s["saved_agent"]
    key, version = (raw.get("id"), raw.get("version")) if isinstance(raw, dict) else (raw, None)
    if s.get("agent") or s.get("check") is not None:
        return None, ("a step done by one of the person's agents names no extracted agent and "
                      "is not run as a check")
    if s.get("entry") and s["entry"] != hw.SAVED_AGENT_HOST:
        return None, (f"a step done by one of the person's agents runs on "
                      f"{hw.SAVED_AGENT_HOST}: leave its entry out")
    uses = s.get("uses") or []
    if not isinstance(uses, list) or not all(isinstance(u, int) and 0 < u < n for u in uses):
        return None, "'uses' must list earlier step numbers"
    ref, why = saved_agent_ref(key, version)
    if why:
        return None, why
    e = registry.get(hw.SAVED_AGENT_HOST, base)
    if e is None:
        return None, f"{hw.SAVED_AGENT_HOST}, which runs the person's agents, is not listed"
    point = (e.manifest.entry_points[0].id if e.manifest.entry_points else "")
    row = {"n": n, "entry": e.manifest.id, "entry_point": point, "saved_agent": ref,
           **step_title(s), "does": str(s.get("does") or ""), "uses": list(uses),
           "credit": {**credit(e), "saved_agent": dict(ref)}}
    if connection:
        row["works_here"] = works_on(e.manifest, connection)
    return row, ""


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
            if node.saved_agent is not None:
                # One of the person's saved agents: still stored, at the version pinned.
                from harness.host import saved_agents as sa

                ref = node.saved_agent
                why = sa.problem(ref.id, ref.version, ref.name) or (
                    cannot_lead({"id": ref.id, "version": ref.version}) if node.team else "")
                if why:
                    problems.append(f"node {node.id}: {why}")
    return problems


# ----------------------------------------------------------------- a skill pack's skills
# An agent given a skill from the catalog (a guest, harness.haskap_agents.groupchat; an agent of
# the person's, harness.catalog.custom) is given its SKILL.md, unmodified at the pack's pinned
# commit, with the pack's credit above it: the same text and the same check for both.

# Entries whose source was checked as the pinned commit in this process.
_CHECKED: set[str] = set()
# One fetch of a missing pinned source at a time (``_fetch_missing``).
_FETCHING = threading.Lock()


# A skill that cannot be given: ``kind`` is "unlisted" (no such listed skill pack), "source"
# (its source is not the pinned commit, or not fetched) or "offered" (the pack does not offer
# it); ``why`` the reason in words.
class SkillUnavailable(ValueError):
    def __init__(self, kind: str, why: str):
        super().__init__(why)
        self.kind, self.why = kind, why


# Returns: Whether entry ``e`` is installed on this computer (harness.entries.install.installed;
#   for a skill pack, its pinned source fetched here), or needs no installation here, being
#   installed on the machine it runs on at its first run (install.on_its_machine), or in this
#   computer's Linux VM (install.ready_in_linux_vm). An installation that cannot be read is not one.
def pack_installed(e) -> bool:
    from harness.entries import install

    if install.on_its_machine(e) or install.ready_in_linux_vm(e):
        return True
    try:
        return install.installed(e) is not None
    except Exception:  # noqa: BLE001 - an installation that cannot be read is not one
        return False


# Returns: Why ``skill`` of entry ``entry_id`` cannot be given to an agent of the person's, or
#   "": the entry must be a listed skill pack whose manifest offers the skill (pack.skills)
#   and, with ``installed``, be installed on this computer.
def skill_problem(entry_id, skill, *, installed: bool = True, base: Path | None = None) -> str:
    try:
        e = registry.get(str(entry_id), base)
    except ValueError:
        e = None
    if e is None:
        return f"{entry_id!r} is not in this catalog."
    m = e.manifest
    if m.pack is None:
        return f"{m.name} is not a skill pack."
    if not any(s.name == skill for s in m.pack.skills):
        return f"{m.name} does not offer the skill {skill!r}."
    return not_installed(e) if installed else ""


# Returns: Why an agent cannot use entry ``e`` now, or "": it is not installed on this computer.
def not_installed(e) -> str:
    return ("" if pack_installed(e) else
            f"{e.manifest.name} is not installed here. Install it from the Catalog first.")


# A skill pack whose pinned source is not fetched on this computer yet (a new installation,
# the native Mac app's fresh data folder, or the folder cleared) is fetched when a skill of it
# is first needed, the way an install fetches it (harness.entries.upstream.restore_from: the
# pinned commit, kept only when its tree hash is the pinned one). A source that is present but
# not the pinned one is never replaced here.
# Returns: True when the source was missing and is fetched now; False when it was not missing.
# Errors: SkillUnavailable("source") when it is missing and cannot be fetched (offline, say).
def _fetch_missing(e) -> bool:
    from harness.entries import upstream

    with _FETCHING:
        if not upstream.missing_source(e.source_dir):
            return False
        try:
            upstream.restore_from(e.source_dir)
        except Exception as exc:  # noqa: BLE001 - any failure is said, never a silent fallback
            raise SkillUnavailable("source", (
                f"{e.manifest.name}'s pinned source is not on this computer yet and could not be "
                f"fetched ({str(exc)[:300]}). Connect to the internet and try again, or install "
                f"{e.manifest.name} from the Catalog.")) from None
    return True


# Returns: ``skill``'s SKILL.md of skill pack ``entry_id``, unmodified at its pinned commit (the
#   entry's source checked once per process).
# Errors: SkillUnavailable.
def skill_text(entry_id: str, skill: str, base: Path | None = None) -> str:
    e = registry.get(entry_id, base)
    if e is None or e.manifest.pack is None or e.source_dir is None:
        raise SkillUnavailable("unlisted", f"{entry_id} is not a listed skill pack")
    if entry_id not in _CHECKED:
        why = e.source_refusal()
        if why and _fetch_missing(e):
            why = e.source_refusal()
        if why:
            raise SkillUnavailable("source", why)
        _CHECKED.add(entry_id)
    s = next((s for s in e.manifest.pack.skills if s.name == skill), None)
    if s is None:
        raise SkillUnavailable("offered", f"{e.manifest.name} does not offer the skill {skill}")
    from harness.entries import packs

    # (One of a companion's, from that entry's pinned source where it is installed.)
    root = packs.skill_root(e, s, e.source_dir)
    if root is None:
        raise SkillUnavailable("source", f"{e.manifest.name}'s {skill} is {s.source}'s, "
                               "which is not installed here")
    return (root / s.path / "SKILL.md").read_text(encoding="utf-8")


# Returns: What an agent is given for ``skill`` of skill pack ``entry_id``: a line naming the
#   skill and its pack's credit (repository, licence, pinned version), then its SKILL.md.
# Errors: SkillUnavailable.
def skill_block(entry_id: str, skill: str, base: Path | None = None) -> str:
    text = skill_text(entry_id, skill, base)
    e = registry.get(entry_id, base)
    c = credit(e)
    s = next((s for s in e.manifest.pack.skills if s.name == skill), None)
    # (A non-free part's skill names its part's own licence: manifest nonfree_parts.)
    lic = e.manifest.nonfree_parts[s.part].licence if s is not None and s.part else c["licence"]
    return (f"--- Skill from the catalog: {skill}, from {c['name']} ({c['repo']}, "
            f"{lic}, pinned {c['version']}) ---\n\n{text}")


# Returns: ``skill`` of skill pack ``entry_id`` as a person is shown it: {"entry", "skill",
#   "pack" (its name), "repo", "pinned_url", "licence" (in short), "risk" (a word: the higher of
#   the pack's own tier and the skill's), "installed", "problem" (skill_problem, "" when it can be
#   given)}; for an entry this catalog does not list, its ids and the problem only.
def skill_facts(entry_id: str, skill: str, base: Path | None = None) -> dict:
    out = {"entry": str(entry_id), "skill": str(skill), "pack": str(entry_id), "repo": "",
           "pinned_url": "", "licence": "", "risk": "", "installed": False,
           "problem": skill_problem(entry_id, skill, base=base)}
    try:
        e = registry.get(str(entry_id), base)
    except ValueError:
        e = None
    if e is None:
        return out
    m, c = e.manifest, credit(e)
    s = next((s for s in (m.pack.skills if m.pack else ()) if s.name == skill), None)
    order = ("R0", "R1", "R2", "R3")
    tier = max((m.risk.tier, s.risk if s is not None else m.risk.tier), key=order.index)
    lic = c["licence_short"] or c["licence"]
    if s is not None and s.part:
        # A skill of a non-free part (manifest nonfree_parts): its part's own licence.
        from harness.entries import areas

        lic = areas.licence_short(areas.part(m, s.part))
    out.update(pack=m.name, repo=c["repo"], pinned_url=c["pinned_url"],
               licence=lic, risk=tiers.risk_name(tier), installed=pack_installed(e))
    return out
