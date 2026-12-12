# harness/ui/agents_page.py
# Purpose: What Agents and workflows shows that no other answer has: the agents that join
#   conversations (each with its @ handle and its maker), for the composer's @ list; every agent
#   and workflow as a card, each agent with its roster and its own Spread models pill (both shown
#   in its View agent), each workflow step with the agent it is when it is one; Export all
#   agents; and the Workflows tab: the person's saved workflows and the imported ones (only
#   those: a conversation's plan is listed once it is saved), each with the inputs it asks for
#   and how often it was used, with Export all workflows and Import a workflow (both kept by
#   harness.record.saved_workflows, <config dir>/saved-workflows and imported-workflows).
# Used by: harness.ui.server (GET /api/agents/joiners, GET /api/agents/library, POST
#   /api/agents/export-all, /api/agents/export-workflows, /api/agents/import-workflows; GET
#   /api/agents/trash, POST /api/agents/<id>/trash, /restore and /purge), page/composer.js,
#   page/myagents.js, page/trash.js.

from __future__ import annotations

from harness.record.saved_workflows import strip_run_only
from harness.ui.words import tr, tr_n

# Haskap's own agents are made by Haskap OSS; a person's are by their GitHub user.
MAKER = "@haskap-oss"


# Returns: The @ handle a conversation knows guest ``g`` by, always lowercase: its name when it
#   is one word (@critic), else its id (@red-team), the two names groupchat.mentioned matches
#   (it ignores case, so @Critic typed by hand still reaches it).
def handle_of(g) -> str:
    return (g.name if len(g.name.split()) == 1 else g.id).lower()


# Returns: {"agents": [{"id", "name", "handle", "by", "does", "search"? (what its web search needs
#   or the key it will bill: harness.haskap_agents.paid_search.search_line)}]}: every agent that joins a
#   conversation when it is @mentioned (harness.haskap_agents.groupchat.GUESTS), less the ones
#   this person deleted (harness.catalog.agent_trash).
#   With ``saved`` (the composer's @ list: GET /api/agents/joiners?saved=1), then the person's own
#   saved agents that may be @mentioned (harness.catalog.custom.mentionable), each with "kind":
#   "agent" and its handle (groupchat.agent_handle); one whose name a built-in guest has is left
#   out (the built-in one answers to it).
def joiners(saved: bool = False) -> dict:
    from harness.catalog import agent_trash
    from harness.haskap_agents import paid_search

    out = []
    for g in agent_trash.guests():
        line = paid_search.search_line(g)
        out.append({"id": g.id, "name": g.name, "handle": handle_of(g), "by": MAKER,
                    "does": g.does, **({"search": line} if line else {})})
    if saved:
        out += _saved_joiners({x["handle"] for x in out} | {x["id"] for x in out})
    return {"agents": out}


# Returns: The person's saved agents that may be @mentioned, as joiners() lists them, less any
#   whose handle is in ``taken``.
def _saved_joiners(taken: set[str]) -> list[dict]:
    from harness.haskap_agents import groupchat

    try:
        from harness.catalog import custom

        rows = custom.mentionable()
    except Exception:  # noqa: BLE001 - an unreadable store: the built-in guests only
        return []
    return [{"id": a.id, "name": a.name, "handle": groupchat.agent_handle(a.name), "by": YOU,
             "does": a.description or a.purpose, "kind": "agent"}
            for a in rows if groupchat.agent_handle(a.name) not in taken
            and not groupchat.builtin_name(a.name.lower())]


# Returns: Trash's agent ``item``, an agent of the person's with "used_in": the names of the
#   saved and imported workflows with a step it does (harness.record.saved_workflows.users_of),
#   which its Delete permanently names first: deleting it is allowed (as Delete is), and those
#   workflows cannot get it back. A built-in guest's item is as it is.
def _with_users(item: dict) -> dict:
    if item.get("kind") != "custom":
        return item
    from harness.record import saved_workflows

    try:
        users = saved_workflows.users_of(str(item.get("id") or ""))
    except Exception:  # noqa: BLE001 - the warning is a convenience
        users = []
    return {**item, "used_in": users}


# Answers Delete, Trash and Restore of an agent (harness.catalog.agent_trash): GET
#   /api/agents/trash {"items"} (an agent of the person's with "used_in", _with_users); POST /api/agents/<id>/trash, /restore and /purge {confirm:
#   true} {"ok", "item"} or 409 {"ok": False, "error"} in plain words.
# Returns: (status, answer).
def trash_answer(action: str, aid: str = "", body: dict | None = None) -> tuple[int, dict]:
    from harness.catalog import agent_trash

    if action == "list":
        return 200, {"items": [_with_users(x) for x in agent_trash.items()]}
    do = {"trash": agent_trash.trash, "restore": agent_trash.restore,
          "purge": agent_trash.purge}.get(action)
    if do is None:
        return 404, {"ok": False, "error": tr("no such action")}
    if action == "purge" and (body or {}).get("confirm") is not True:
        return 400, {"ok": False, "error": tr("Deleting permanently needs your confirmation.")}
    try:
        return 200, {"ok": True, "item": do(aid)}
    except agent_trash.TrashRefused as exc:
        return 409, {"ok": False, "error": str(exc)}


# Haskap's checks on every workflow, when it names none of its own (the page is given them
#   through tr, in _default_checks).
DEFAULT_CHECKS = ("Every step runs in its own sandbox, with Haskap's command check and limits",
                  "What each step made is checked before the next one starts",
                  "You approve the result")


# Returns: DEFAULT_CHECKS in the language in force.
def _default_checks() -> list[str]:
    return [tr("Every step runs in its own sandbox, with Haskap's command check and limits"),
            tr("What each step made is checked before the next one starts"),
            tr("You approve the result")]


# Returns: An agent's model line from its profile view (``v``, agent_profiles.view): its first
#   model and where it runs ("Claude Opus 5.5 · Claude plan"), "; then N backups" when it has
#   them; "No model chosen yet" when none is saved.
def _model_line(v: dict | None) -> str:
    rows = [f"{c.get('name') or c.get('model')} · {c.get('route_name') or c.get('route')}"
            for c in ((v or {}).get("chain") or [])]
    if not rows:
        return tr("No model chosen yet")
    more = len(rows) - 1
    return tr_n(more, "{model}; then {n} backup", "{model}; then {n} backups",
                model=rows[0]) if more else rows[0]


# A guest's model, in words, when the person emptied its list: it is chosen in the conversation
# it joins. (These three are given to the page through tr, in _guest_model.)
GUEST_MODEL = "Another model family than Haskap's, chosen when you invite it"
# A guest's model when its default list is empty: no plan or local model is connected.
GUEST_NONE = "No plan or local model connected yet"
# The same, when only paid API keys are connected: a guest's default never runs on those.
GUEST_API_ONLY = "Not on your API keys by default; connect a plan or local model"


# Returns: Agent ``aid``'s roster of models as View agent shows it
#   (harness.haskap_agents.spread.roster_view; ``options`` read once for the page); [] when it
#   cannot be read.
def _roster(aid: str, options=None) -> list[dict]:
    from harness.haskap_agents import spread

    try:
        return spread.roster_view(aid, options=options)
    except Exception:  # noqa: BLE001 - an unreadable roster: the agent is still listed
        return []


# Returns: A guest's model line from its roster ``rows``: its first model and its plan ("; then
#   N more" when it has more), else GUEST_NONE while its default follows what is connected
#   (``default``; GUEST_API_ONLY when ``api_only``: paid API keys are connected, which a default
#   never uses), else GUEST_MODEL.
def _guest_model(rows: list[dict], default: bool = False, api_only: bool = False) -> str:
    if not rows:
        if default:
            return tr("Not on your API keys by default; connect a plan or local model") \
                if api_only else tr("No plan or local model connected yet")
        return tr("Another model family than Haskap's, chosen when you invite it")
    more = len(rows) - 1
    first = f"{rows[0]['name']} · {rows[0]['plan']}"
    return tr("{model}; then {n} more", model=first, n=more) if more else first


# Returns: Whether ``aid``'s roster follows what is connected (spread.follows_default); False
#   when it cannot be read.
def _follows(aid: str) -> bool:
    from harness.haskap_agents import spread

    try:
        return spread.follows_default(aid)
    except Exception:  # noqa: BLE001 - unreadable: said as the person's own
        return False


# Returns: How agent ``aid`` takes part in group chats (harness.haskap_agents.acting.level: ask,
#   join or team; ask when it cannot be read).
def _acting(aid: str) -> str:
    from harness.haskap_agents import acting

    return acting.level(aid)


# Returns: Agent ``aid``'s own Spread pill (spread.takes_part; on when it cannot be read).
def _pill(aid: str) -> bool:
    from harness.haskap_agents import spread

    try:
        return spread.takes_part(aid)
    except Exception:  # noqa: BLE001 - unreadable: on, the default
        return True


# Returns: What guest ``g`` runs, as View agent's Runs row says it: [{"name", "repo",
#   "pinned_url", "detail"}] for the catalog skill it runs ("its premortem skill · MIT"), or
#   [{"text", "detail"}] for an entry this build does not list. An entry it runs that has a build
#   for this computer and is not installed has "problem" (catalog_view.not_installed), shown as a
#   skill's is.
def _guest_runs(g) -> list[dict]:
    from harness.haskap_agents import groupchat

    if g.kind == "researcher":
        # Haskap's own short skill over the catalog entries it runs (GPT Researcher).
        from harness.entries import install, registry
        from harness.haskap_agents import catalog_view, researcher

        rows = []
        for eid in (g.entry, *g.also):
            how = " and ".join(use for entry, use in researcher.USES if entry == eid)
            e = registry.get(eid)
            if e is None:
                rows.append({"text": eid, "detail": tr("not listed in this catalog")})
                continue
            c = catalog_view.credit(e)
            rows.append({"name": str(c.get("name") or eid), "repo": str(c.get("repo") or ""),
                         "pinned_url": str(c.get("pinned_url") or c.get("repo") or ""),
                         "detail": tr("its {use} · {licence}", use=how,
                                      licence=c.get("licence_short") or c.get("licence")),
                         "problem": catalog_view.not_installed(e)
                         if install.platform_key() in e.manifest.platforms else ""})
        return rows
    src = groupchat.source_of(g)
    if src.get("missing"):
        return [{"text": g.entry, "detail": tr("not listed in this catalog")}]
    return [{"name": str(src.get("name") or g.entry), "repo": str(src.get("repo") or ""),
             "pinned_url": str(src.get("pinned_url") or src.get("repo") or ""),
             "detail": tr("its {skill} skill · {licence}", skill=g.skill,
                          licence=src.get("licence_short") or src.get("licence"))}]


# Returns: The line of what guest ``g`` needs to search the web, as a catalog card's feature needs
#   are ([harness.ui.catalog_needs.search_need], drawn by the same code), when an entry it runs
#   searches through Haskap; [] for one that never searches. ``plans``: the plans that can search;
#   ``paid``: the API keys that can (harness.entries.search_service.plans, ways).
def _guest_feature_needs(g, plans, paid: dict | None = None) -> list[dict]:
    from harness.haskap_agents import agent_entries
    from harness.ui import catalog_needs

    try:
        found = [m for m in agent_entries.runs(g) if m.network.search == "haskap"]
    except Exception:  # noqa: BLE001 - an unreadable catalog: the agent is still listed
        return []
    if not found or not plans:
        return []
    return [catalog_needs.search_need(g.name, plans, paid=paid,
                                      required=g.kind == "researcher" or any(m.network.search_required for m in found))]


# Returns: What custom agent ``a`` runs: its own instructions, with the tools its capabilities
#   give it in words ("with Read files, Edit files").
def _custom_runs(a) -> list[dict]:
    from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps

    names = [caps[c].label if c in caps else str(c) for c in a.capabilities]
    return [{"text": tr("Its own instructions"),
             "detail": tr("with {tools}", tools=", ".join(names)) if names
             else tr("with no tools")}]


# Returns: The skills custom agent ``a`` carries, as View agent's Skills row shows them: one
#   {"entry", "skill", "pack", "repo", "pinned_url", "licence", "risk", "installed", "problem"}
#   each (harness.haskap_agents.catalog_view.skill_facts), in its order.
def _custom_skills(a) -> list[dict]:
    from harness.haskap_agents import catalog_view

    return [catalog_view.skill_facts(s.entry, s.skill) for s in a.skills]


# Returns: How custom agent ``a`` is brought into a conversation, for its View agent's "How to use
#   it": {"mention" (its "Available to @mention in chats" switch), "mention_handle" (the @ handle
#   it answers to, harness.haskap_agents.groupchat.agent_handle)}.
def _mention_of(a) -> dict:
    from harness.haskap_agents import groupchat

    return {"mention": bool(a.mention), "mention_handle": groupchat.agent_handle(a.name)}


# The maker of the person's own agents and workflows as the server says it; the page puts in
#   their GitHub user's @handle when GitHub is connected (it already reads GET /api/github).
YOU = "@you"


# Returns: Agents and workflows' data: {"agents": [...], "workflows": [...]}. An agent, as its
#   card and View agent (the mockup's A1) show it: {"id", "name", "by", "version" (a custom
#   agent's, else 0), "does", "model" (its model line), "runs": [{"name", "repo", "pinned_url",
#   "detail"} | {"text", "detail"}], "skills" (an agent of the person's: the skills it carries,
#   _custom_skills), "joins", "handle", "profile" (the agent profile whose model
#   View agent's Change sets: "spec" for Haskap, a custom agent's own id; "" for a guest, whose
#   model is chosen when it is invited), "own" (a custom agent, which Duplicate and Export work
#   on), "deletable" (every agent but Haskap: Delete moves it to Trash, agent_trash), "roster"
#   (its models in order, which View agent edits: _roster), "follows_default" (a built-in
#   guest's list is its default, following what is connected), "spread" (its own Spread models
#   pill, default on), "feature_needs" (a built-in guest: what its web search needs,
#   _guest_feature_needs), and for an agent of the person's "mention" and
#   "mention_handle" (_mention_of)}. A deleted agent is not listed. "spread": {"agents": {id:
#   bool}} is every agent's pill (harness.haskap_agents.spread.state), which the page's button for all counts.
#   workflow: {"id", "name", "by", "does", "model", "steps": [{"name", "does", "agent" (the id of
#   the agent the step is, when it is one listed here, else "")}], "checks": [str],
#   "delivers": [str], "graph"}.
def library(state) -> dict:
    from harness.haskap_agents import spread
    from harness.runtime import agent_profiles

    views = {}
    try:
        views = {v["id"]: v for v in agent_profiles.views()}
    except Exception:  # noqa: BLE001 - a broken profile file: the agents are still listed
        views = {}
    agents = [{
        "id": "haskap", "name": "Haskap", "by": MAKER, "version": 0,
        "does": tr("Talks with you about what you want, then makes the plan and the workflow "
                   "that runs it, from the catalog's open-source projects; nothing starts until "
                   "you say so."),
        "model": _model_line(views.get("spec")),
        "runs": [{"text": tr("Plans with every catalog entry")}],
        "joins": False, "handle": "", "profile": "spec", "own": False,
        "deletable": False, "roster": _roster("haskap"), "follows_default": False,
        "spread": _pill("haskap"), "acting": _acting("haskap"), "color": "", "avatar": ""}]
    from harness.haskap_agents import avatars, colors

    palette = colors.all_colors()
    from harness.catalog import agent_trash

    # The models the guests' default lists are built from, read once for the page.
    options = spread.default_options()
    api_only = any(getattr(o, "available", False) for o in options)
    # The plans that can search the web, for the guests that search.
    from harness.entries import search_service

    ways = search_service.ways()
    for g in agent_trash.guests():
        rows, default = _roster(g.id, options), _follows(g.id)
        agents.append({
            "id": g.id, "name": g.name, "by": MAKER, "version": 0, "does": g.does,
            "model": _guest_model(rows, default, api_only), "runs": _guest_runs(g),
            "joins": True, "handle": handle_of(g), "profile": "", "own": False,
            "deletable": True, "roster": rows, "follows_default": default, "api_only": api_only,
            "spread": _pill(g.id), "acting": _acting(g.id), "color": palette.get(g.id, ""),
            "avatar": avatars.version(g.id),
            "feature_needs": _guest_feature_needs(g, ways["plans"], ways)})
    you = YOU
    try:
        from harness.catalog import custom

        mine = list((custom.listing().get("agents") or {}).values())
    except Exception:  # noqa: BLE001 - an unreadable store: the built-in agents still show
        mine = []
    for a in mine:
        agents.append({
            "id": a.id, "name": a.name, "by": you, "version": a.version,
            "does": a.purpose or a.description, "model": _model_line(views.get(a.id)),
            "runs": _custom_runs(a), "skills": _custom_skills(a),
            "joins": False, "handle": "", "profile": a.id, "own": True,
            "deletable": True, "roster": _roster(a.id), "follows_default": False,
            "spread": _pill(a.id), "acting": _acting(a.id), "color": palette.get(a.id, ""),
            "avatar": avatars.version(a.id),
            **_mention_of(a),
            # The saved workflows with a step it does: its Delete names them first.
            "used_in": _used_in(a.id)})
    pills = {"agents": {a["id"]: a["spread"] for a in agents}}
    acting = {"agents": {a["id"]: a["acting"] for a in agents}}
    ids = set(pills["agents"])
    flows = workflows(state, you)
    for w in flows:
        for st in w.get("steps") or []:
            st["agent"] = st.get("agent") if st.get("agent") in ids else ""
    return {"agents": agents, "workflows": flows, "spread": pills, "acting": acting}


# Returns: The workflows the Workflows tab lists: the person's saved workflows, newest first,
#   then the imported ones (harness.record.saved_workflows.every), each as card_of makes it. A
#   conversation's plan is not listed until it is saved (Save as workflow on its card).
def workflows(state, you: str = "@you") -> list[dict]:
    from harness.record import saved_workflows

    try:
        rows = saved_workflows.every()
    except Exception:  # noqa: BLE001 - an unreadable store: an empty tab, not a broken page
        return []
    return [card_of(r, you) for r in rows]


# Returns: The name of catalog entry ``eid`` as its card says it; for one no longer in the
#   catalog (removed: Unity), its id and that it is not ("unity (no longer in the catalog)").
def _entry_name(eid: str) -> str:
    from harness.entries import registry

    try:
        e = registry.get(eid)
    except ValueError:
        return eid
    return e.manifest.name if e is not None else eid


# Returns: The names of the saved workflows that use agent ``aid`` (harness.ui.agent_details:
#   the person's saved and imported workflows, and the earlier Designer's).
def _used_in(aid: str) -> list[str]:
    from harness.ui import agent_details

    return agent_details._workflows_using(aid)


# Returns: A workflow card's step done by the person's saved agent ``ref`` ({"id", "version",
#   "name"}) that does ``does``: {"name" (the agent's), "does", "agent" (its id: View agent),
#   "your_agent": True, "missing" (why it cannot do the step now, "" when it can)}; None when
#   ``ref`` names no saved agent.
def _saved_agent_step(ref, does: str) -> dict | None:
    if not isinstance(ref, dict) or not ref.get("id"):
        return None
    from harness.host import saved_agents

    why = saved_agents.problem(str(ref["id"]), int(ref.get("version") or 0),
                               str(ref.get("name") or ""))
    return {"name": str(ref.get("name") or ref["id"]), "does": does, "agent": str(ref["id"]),
            "your_agent": True, "missing": why}


# Returns: Workflow ``r``'s card (saved_workflows.every's shape): {"id", "name", "by", "does",
#   "model" (""), "saved" | "imported", "inputs" ([{name, hint, default}]), "asks" (their names),
#   "used" (the conversations that used it for a plan), "source" ({"conversation", "from"}),
#   "steps": [{"name", "does", "agent"}], "checks", "delivers", "graph" (harness.ui.
#   plan_graph)}.
def card_of(r: dict, you: str = "@you") -> dict:
    from harness.ui import plan_graph

    doc = r["workflow"]
    nodes = [n for n in doc.get("nodes") or [] if isinstance(n, dict)]
    try:
        graph = plan_graph.of_workflow(doc)
    except Exception:  # noqa: BLE001 - its steps below still say it
        graph = None
    if r.get("steps"):
        steps = [_saved_agent_step(s.get("saved_agent"), str(s.get("does") or ""))
                 or {"name": _entry_name(str(s.get("entry") or "")),
                     "does": str(s.get("does") or ""), "agent": ""} for s in r["steps"]]
    else:
        steps = [_saved_agent_step(n.get("saved_agent"), str(n.get("task") or ""))
                 or {"name": str(n.get("label") or n.get("entry") or n.get("agent")
                                 or n.get("id")),
                     "does": str(n.get("task") or ""),
                     "agent": str(n.get("agent") or "") if n.get("type") == "agent" else ""}
                 for n in nodes if n.get("type") in ("entry", "agent", "extracted")]
    kind = r.get("kind") or "saved"
    return {
        "id": str(r.get("id")),
        "name": str(r.get("name") or doc.get("name") or tr("A workflow")),
        "by": you, "does": str(r.get("description") or doc.get("description") or ""),
        "model": "", kind: True, "inputs": list(r.get("inputs") or []),
        "asks": [str(i.get("name")) for i in r.get("inputs") or []],
        "used": int(r.get("used") or 0),
        "source": {k: (r.get("source") or {}).get(k) for k in ("conversation", "from")},
        "steps": steps,
        "checks": list(r.get("checks") or []) or [
            str(n.get("label") or n.get("id")) for n in nodes if n.get("type") == "check"]
        or _default_checks(),
        "delivers": list(r.get("delivers") or [])
        or [tr("What the last step makes, after your approval")], "graph": graph}


# Returns: {"files": [{"name", "file"}]}: every agent of the person's, each as its own export
#   file (harness.catalog.custom.export_agent: structure and words only).
def export_all() -> dict:
    from harness.catalog import custom

    files = []
    for a in (custom.listing().get("agents") or {}).values():
        try:
            files.append({"name": custom.file_name(a.name, "agent"),
                          "file": custom.export_agent(a.id)})
        except Exception:  # noqa: BLE001,S112 - one that cannot be exported is left out
            continue
    return {"files": files}


# ------------------------------------------------------------------ workflow files

# The file of Export all workflows and Import a workflow: {"format": WORKFLOWS_FORMAT,
# "version": 1, "workflows": [haskap-host/1 documents]}, the plan workflow's own format.
WORKFLOWS_FORMAT = "haskap-workflows"
WORKFLOWS_VERSION = 1
MAX_WORKFLOWS = 20
# Where imported workflows are kept, in the config dir beside the saved workflows'
# (harness.record.saved_workflows, which keeps both).
IMPORTED_DIR = "imported-workflows"
# A workflow's node fields that a run sets (harness.host.modifiers: the model and the machine
# of a step, tests that must pass, the reviewers' models), that hold a project's own memory
# (notes) or that name the person's Library items for one run. A saved or exported workflow
# never holds them: they are left out, and said (harness.record.saved_workflows.RUN_ONLY,
# strip_run_only).


# Returns: Every imported workflow record ({"id", "workflow", "imported_at", "inputs"?}), oldest
#   first; a file that cannot be read is left out (harness.record.saved_workflows.imported).
def imported() -> list[dict]:
    from harness.record import saved_workflows

    return saved_workflows.imported()


# Returns: The cards of the imported workflows, as workflows() makes every card (card_of).
def imported_cards(you: str = "@you") -> list[dict]:
    from harness.record import saved_workflows

    return [card_of(r, you) for r in saved_workflows.every() if r["kind"] == "imported"]


# Returns: The documents of the workflows the Workflows tab lists: the saved ones, newest
#   first, then the imported ones.
def _listed_docs(state) -> list[dict]:
    return [r["workflow"] for r in _listed()]


# Returns: The workflows the Workflows tab lists (harness.record.saved_workflows.every); none
#   when the store cannot be read.
def _listed() -> list[dict]:
    from harness.record import saved_workflows

    try:
        return saved_workflows.every()
    except Exception:  # noqa: BLE001 - an unreadable store exports nothing
        return []


# Returns: {"name", "file", "left_out"}: every workflow the Workflows tab lists in one file,
#   each without what a run sets or a project's memory (strip_run_only, said in left_out), with
#   the inputs each asks for each time in the file's "inputs" (one list per workflow, in order)
#   when any asks for one.
def export_workflows(state) -> dict:
    from harness.catalog import custom

    docs, said = [], []
    for doc in _listed_docs(state):
        clean, gone = strip_run_only(doc)
        docs.append(clean)
        said += [f"{doc.get('name')}, {x}" for x in gone]
    file = {"format": WORKFLOWS_FORMAT, "version": WORKFLOWS_VERSION, "workflows": docs}
    rows = _listed()
    asks = [list(r.get("inputs") or []) for r in rows]
    if len(rows) == len(docs) and any(asks) \
            and all(r["workflow"].get("name") == d.get("name") for r, d in zip(rows, docs,
                                                                                strict=True)):
        file["inputs"] = asks
    return {"name": custom.file_name("workflows", "workflows"), "file": file, "left_out": said}


# Reads an import file of workflows and, with ``confirm``, keeps them. The file must be exactly
# WORKFLOWS_FORMAT: no other keys (but "inputs": one list per workflow, in order, of the inputs
# it asks for each time, harness.record.saved_workflows.check_inputs), 1 to MAX_WORKFLOWS
# workflows, each a haskap-host/1 workflow that Haskap's own check accepts (harness.
# haskap_agents.planner.checked: its shape, its graph and its catalog entries) once what a run
# sets is left out (strip_run_only); a key the format does not have (a run's modifiers, say)
# refuses it. One refused workflow refuses the file, and nothing is written.
# Returns: (status, {"ok", "preview": {"names", "lines"}} | {"ok", "workflows": [cards]} |
#   {"ok": False, "problems"}).
def import_workflows(body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import planner
    from harness.record import saved_workflows
    from harness.ui import custom_routes

    if body.get(custom_routes._TOO_LARGE):
        return 413, {"ok": False, "problems": [tr("The file is larger than 256 KB.")]}
    doc = body.get("file")
    if not isinstance(doc, dict) or doc.get("format") != WORKFLOWS_FORMAT:
        return 422, {"ok": False, "problems": [tr("This is not a Haskap workflows file.")]}
    extra = sorted(set(doc) - {"format", "version", "workflows", "inputs"})
    if extra:
        return 422, {"ok": False, "problems": [tr("A workflows file cannot hold {key}.",
                                                  key=repr(k)) for k in extra]}
    if doc.get("version") != WORKFLOWS_VERSION:
        return 422, {"ok": False, "problems": [
            tr("Only version {n} of a workflows file is read.", n=WORKFLOWS_VERSION)]}
    wfs = doc.get("workflows")
    if not isinstance(wfs, list) or not 1 <= len(wfs) <= MAX_WORKFLOWS:
        return 422, {"ok": False, "problems": [
            tr("The file must hold 1 to {n} workflows.", n=MAX_WORKFLOWS)]}
    asks = doc.get("inputs") if doc.get("inputs") is not None else [[]] * len(wfs)
    if not isinstance(asks, list) or len(asks) != len(wfs):
        return 422, {"ok": False, "problems": [
            tr("The file's inputs must be one list per workflow, in order.")]}
    good, problems, said, given = [], [], [], []
    for i, w in enumerate(wfs, 1):
        if not isinstance(w, dict):
            problems.append(tr("Workflow {n} is not an object.", n=i))
            continue
        got, why = saved_workflows.check_inputs(asks[i - 1])
        if why:
            problems += [tr("Workflow {n} ({name}): {problem}", n=i,
                            name=w.get("name") or tr("no name"), problem=p) for p in why]
            continue
        clean, gone = strip_run_only(w)
        data, _sha, found = planner.checked(clean)
        if found:
            problems += [tr("Workflow {n} ({name}): {problem}", n=i,
                            name=w.get("name") or tr("no name"), problem=p) for p in found]
            continue
        # Kept as checked, without the run's fields its check put back as their defaults.
        good.append(strip_run_only(data)[0])
        given.append(got)
        said +=[f"{data['name']}, {x}" for x in gone]
    if problems:
        return 422, {"ok": False, "problems": problems}
    lines = [tr("Each is listed on the Workflows tab. Nothing runs from an import.")]
    if said:
        lines.insert(0, tr("Left out, as a run sets them: {what}.", what="; ".join(said)))
    if body.get("confirm") is not True:
        return 200, {"ok": True, "preview": {"names": [w["name"] for w in good], "lines": lines}}
    made = [saved_workflows.add_imported(w, got)["id"] for w, got in zip(good, given,
                                                                          strict=True)]
    return 200, {"ok": True, "workflows": [c for c in imported_cards() if c["id"] in made]}
