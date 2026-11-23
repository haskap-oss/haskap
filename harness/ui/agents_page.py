# harness/ui/agents_page.py
# Purpose: What Agents and workflows shows that no other answer has: the agents that join
#   conversations (each with its @ handle and its maker), for the composer's @ list; every agent
#   and workflow as a card, each agent with its roster and its own Spread models pill (both shown
#   in its View agent), each workflow step with the agent it is when it is one; Export all
#   agents; and Export all workflows and Import a workflow,
#   whose imported workflows are kept in a small store of their own beside the custom agents'
#   (<config dir>/imported-workflows, one JSON file each).
# Used by: harness.ui.server (GET /api/agents/joiners, GET /api/agents/library, POST
#   /api/agents/export-all, /api/agents/export-workflows, /api/agents/import-workflows; GET
#   /api/agents/trash, POST /api/agents/<id>/trash, /restore and /purge), page/composer.js,
#   page/myagents.js, page/trash.js.

from __future__ import annotations

# Haskap's own agents are made by Haskap OSS; a person's are by their GitHub user.
MAKER = "@haskap-oss"


# Returns: The @ handle a conversation knows guest ``g`` by, always lowercase: its name when it
#   is one word (@critic), else its id (@red-team), the two names groupchat.mentioned matches
#   (it ignores case, so @Critic typed by hand still reaches it).
def handle_of(g) -> str:
    return (g.name if len(g.name.split()) == 1 else g.id).lower()


# Returns: {"agents": [{"id", "name", "handle", "by", "does"}]}: every agent that joins a
#   conversation when it is @mentioned (harness.haskap_agents.groupchat.GUESTS), less the ones
#   this person deleted (harness.catalog.agent_trash).
#   With ``saved`` (the composer's @ list: GET /api/agents/joiners?saved=1), then the person's own
#   saved agents that may be @mentioned (harness.catalog.custom.mentionable), each with "kind":
#   "agent" and its handle (groupchat.agent_handle); one whose name a built-in guest has is left
#   out (the built-in one answers to it).
def joiners(saved: bool = False) -> dict:
    from harness.catalog import agent_trash

    out = [{"id": g.id, "name": g.name, "handle": handle_of(g), "by": MAKER,
            "does": g.does} for g in agent_trash.guests()]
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


# Answers Delete, Trash and Restore of an agent (harness.catalog.agent_trash): GET
#   /api/agents/trash {"items"}; POST /api/agents/<id>/trash, /restore and /purge {confirm:
#   true} {"ok", "item"} or 409 {"ok": False, "error"} in plain words.
# Returns: (status, answer).
def trash_answer(action: str, aid: str = "", body: dict | None = None) -> tuple[int, dict]:
    from harness.catalog import agent_trash

    if action == "list":
        return 200, {"items": agent_trash.items()}
    do = {"trash": agent_trash.trash, "restore": agent_trash.restore,
          "purge": agent_trash.purge}.get(action)
    if do is None:
        return 404, {"ok": False, "error": "no such action"}
    if action == "purge" and (body or {}).get("confirm") is not True:
        return 400, {"ok": False, "error": "Deleting permanently needs your confirmation."}
    try:
        return 200, {"ok": True, "item": do(aid)}
    except agent_trash.TrashRefused as exc:
        return 409, {"ok": False, "error": str(exc)}


# Haskap's checks on every workflow, when it names none of its own.
DEFAULT_CHECKS = ("Every step runs in its own sandbox, with Haskap's command check and limits",
                  "What each step made is checked before the next one starts",
                  "You approve the result")


# Returns: An agent's model line from its profile view (``v``, agent_profiles.view): its first
#   model and where it runs ("Claude Opus 5.5 · Claude plan"), "; then N backups" when it has
#   them; "No model chosen yet" when none is saved.
def _model_line(v: dict | None) -> str:
    rows = [f"{c.get('name') or c.get('model')} · {c.get('route_name') or c.get('route')}"
            for c in ((v or {}).get("chain") or [])]
    if not rows:
        return "No model chosen yet"
    more = len(rows) - 1
    return rows[0] + (f"; then {more} backup" + ("s" if more > 1 else "") if more else "")


# A guest's model, in words, when the person emptied its list: it is chosen in the conversation
# it joins.
GUEST_MODEL = "Another model family than Haskap's, chosen when you invite it"
# A guest's model when its default list is empty: no plan or local model is connected.
GUEST_NONE = "No plan or local model connected yet"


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
#   (``default``), else GUEST_MODEL.
def _guest_model(rows: list[dict], default: bool = False) -> str:
    if not rows:
        return GUEST_NONE if default else GUEST_MODEL
    more = len(rows) - 1
    return f"{rows[0]['name']} · {rows[0]['plan']}" + (f"; then {more} more" if more else "")


# Returns: Whether ``aid``'s roster follows what is connected (spread.follows_default); False
#   when it cannot be read.
def _follows(aid: str) -> bool:
    from harness.haskap_agents import spread

    try:
        return spread.follows_default(aid)
    except Exception:  # noqa: BLE001 - unreadable: said as the person's own
        return False


# Returns: Agent ``aid``'s own Spread pill (spread.takes_part; on when it cannot be read).
def _pill(aid: str) -> bool:
    from harness.haskap_agents import spread

    try:
        return spread.takes_part(aid)
    except Exception:  # noqa: BLE001 - unreadable: on, the default
        return True


# Returns: What guest ``g`` runs, as View agent's Runs row says it: [{"name", "repo",
#   "pinned_url", "detail"}] for the catalog skill it runs ("its premortem skill · MIT"), or
#   [{"text", "detail"}] for an entry this build does not list.
def _guest_runs(g) -> list[dict]:
    from harness.haskap_agents import groupchat

    if g.kind == "researcher":
        # Haskap's own short skill over the catalog entries it runs (Vane, GPT Researcher).
        from harness.entries import registry
        from harness.haskap_agents import catalog_view

        rows = []
        for eid, how in ((g.entry, "quick answers"), *((e, "research in depth") for e in g.also)):
            e = registry.get(eid)
            if e is None:
                rows.append({"text": eid, "detail": "not listed in this catalog"})
                continue
            c = catalog_view.credit(e)
            rows.append({"name": str(c.get("name") or eid), "repo": str(c.get("repo") or ""),
                         "pinned_url": str(c.get("pinned_url") or c.get("repo") or ""),
                         "detail": f"its {how} · {c.get('licence_short') or c.get('licence')}"})
        return rows
    src = groupchat.source_of(g)
    if src.get("missing"):
        return [{"text": g.entry, "detail": "not listed in this catalog"}]
    return [{"name": str(src.get("name") or g.entry), "repo": str(src.get("repo") or ""),
             "pinned_url": str(src.get("pinned_url") or src.get("repo") or ""),
             "detail": f"its {g.skill} skill · {src.get('licence_short') or src.get('licence')}"}]


# Returns: What custom agent ``a`` runs: its own instructions, with the tools its capabilities
#   give it in words ("with Read files, Edit files").
def _custom_runs(a) -> list[dict]:
    from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps

    names = [caps[c].label if c in caps else str(c) for c in a.capabilities]
    return [{"text": "Its own instructions",
             "detail": ("with " + ", ".join(names)) if names else "with no tools"}]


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
#   pill, default on), and for an agent of the person's "mention" and "mention_handle"
#   (_mention_of)}. A deleted agent is not listed. "spread": {"agents": {id: bool}} is every
#   agent's pill (harness.haskap_agents.spread.state), which the page's button for all counts.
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
        "does": ("Talks with you about what you want, then makes the plan and the workflow that "
                 "runs it, from the catalog's open-source projects; nothing starts until you "
                 "say so."),
        "model": _model_line(views.get("spec")),
        "runs": [{"text": "Plans with every catalog entry"}],
        "joins": False, "handle": "", "profile": "spec", "own": False,
        "deletable": False, "roster": _roster("haskap"), "follows_default": False,
        "spread": _pill("haskap")}]
    from harness.catalog import agent_trash

    # The models the guests' default lists are built from, read once for the page.
    options = spread.default_options()
    for g in agent_trash.guests():
        rows, default = _roster(g.id, options), _follows(g.id)
        agents.append({
            "id": g.id, "name": g.name, "by": MAKER, "version": 0, "does": g.does,
            "model": _guest_model(rows, default), "runs": _guest_runs(g),
            "joins": True, "handle": handle_of(g), "profile": "", "own": False,
            "deletable": True, "roster": rows, "follows_default": default,
            "spread": _pill(g.id)})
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
            "spread": _pill(a.id), **_mention_of(a)})
    pills = {"agents": {a["id"]: a["spread"] for a in agents}}
    ids = set(pills["agents"])
    flows = workflows(state, you)
    for w in flows:
        for st in w.get("steps") or []:
            st["agent"] = st.get("agent") if st.get("agent") in ids else ""
    return {"agents": agents, "workflows": flows, "spread": pills}


# Returns: The workflows of Haskap's plans, one per conversation that has a plan (its current
#   one), newest first, then the imported ones (imported_cards), each with its steps in order,
#   Haskap's checks, what it delivers and its graph (harness.ui.plan_graph).
def workflows(state, you: str = "@you") -> list[dict]:
    from harness.haskap_agents import planner
    from harness.ui import plan_runs

    out = []
    try:
        rows = planner.listing()
    except Exception:  # noqa: BLE001 - no conversations can be read: only the imported ones
        return imported_cards(you)
    for row in rows[:40]:
        cid = str(row.get("id") or "")
        try:
            status, form = plan_runs.plan_form(state, cid)
        except Exception:  # noqa: BLE001,S112 - a conversation that cannot be read is left out
            continue
        if status != 200 or not form.get("workflows"):
            continue
        wf = next((w for w in form["workflows"] if w.get("current")), form["workflows"][0])
        doc = wf.get("workflow") or {}
        checks = [str(n.get("name") or n.get("id")) for n in doc.get("nodes") or []
                  if n.get("type") == "check"]
        out.append({
            "id": cid, "name": str(form.get("title") or wf.get("name") or "A plan"), "by": you,
            "does": str(form.get("goal") or wf.get("text") or ""),
            "model": str((form.get("model") or {}).get("ref") if isinstance(form.get("model"),
                                                                             dict)
                         else form.get("model") or ""),
            "steps": [{"name": str(s.get("name") or s.get("entry")), "does": str(s.get("does") or ""),
                       "agent": str(s.get("agent") or "")}
                      for s in form.get("steps") or []],
            "checks": checks or list(DEFAULT_CHECKS),
            "delivers": [str(s.get("name") or s.get("entry")) + ": " + ", ".join(
                str(o) for o in (s.get("outputs") or []))
                for s in form.get("steps") or [] if s.get("outputs")]
            or ["What the last step makes, after your approval"],
            "graph": wf.get("graph")})
    return out + imported_cards(you)


# Returns: {"files": [{"name", "file"}]}: every agent of the person's, each as its own export
#   file (harness.catalog.custom.export_agent: structure and words only).
def export_all() -> dict:
    from harness.catalog import custom
    from harness.workflow import custom_workflows as cw

    files = []
    for a in (custom.listing().get("agents") or {}).values():
        try:
            files.append({"name": cw.file_name(a.name, "agent"), "file": custom.export_agent(a.id)})
        except Exception:  # noqa: BLE001,S112 - one that cannot be exported is left out
            continue
    return {"files": files}


# ------------------------------------------------------------------ workflow files

# The file of Export all workflows and Import a workflow: {"format": WORKFLOWS_FORMAT,
# "version": 1, "workflows": [haskap-host/1 documents]}, the plan workflow's own format.
WORKFLOWS_FORMAT = "haskap-workflows"
WORKFLOWS_VERSION = 1
MAX_WORKFLOWS = 20
# Where imported workflows are kept, in the config dir beside the custom agents' store.
IMPORTED_DIR = "imported-workflows"
# A workflow's node fields that a run sets (harness.host.modifiers: the model and the machine
# of a step, tests that must pass, the reviewers' models) or that hold a project's own memory
# (notes). A saved or exported workflow never holds them: they are left out, and said.
RUN_ONLY = {"model": "its model", "machine": "its machine", "notes": "its project notes",
            "reviewers": "its reviewers' models", "tests": "its test command",
            "fail_to_pass": "the tests that must pass"}


# Returns: (workflow ``doc`` without RUN_ONLY's fields, what was left out in words).
def strip_run_only(doc: dict) -> tuple[dict, list[str]]:
    out = {**doc, "nodes": []}
    said = []
    for n in doc.get("nodes") or []:
        if not isinstance(n, dict):
            out["nodes"].append(n)
            continue
        gone = [k for k in RUN_ONLY if n.get(k) not in (None, "", [])]
        if gone:
            said.append(f"{n.get('label') or n.get('id')}: "
                        + ", ".join(RUN_ONLY[k] for k in gone))
        out["nodes"].append({k: v for k, v in n.items() if k not in RUN_ONLY})
    return out, said


# Returns: The imported workflows' folder (not created).
def _imported_dir():
    from harness.runtime import private_json

    return private_json.config_dir() / IMPORTED_DIR


# Returns: Every imported workflow record ({"id", "workflow", "imported_at"}), oldest first; a
#   file that cannot be read is left out.
def imported() -> list[dict]:
    import json

    d = _imported_dir()
    out = []
    for p in sorted(d.glob("wi-*.json")) if d.is_dir() else []:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and isinstance(rec.get("workflow"), dict):
            out.append(rec)
    return sorted(out, key=lambda r: r.get("imported_at") or 0)


# Returns: The cards of the imported workflows, as workflows() makes the plans'.
def imported_cards(you: str = "@you") -> list[dict]:
    from harness.ui import plan_graph

    out = []
    for rec in imported():
        doc = rec["workflow"]
        nodes = [n for n in doc.get("nodes") or [] if isinstance(n, dict)]
        try:
            graph = plan_graph.of_workflow(doc)
        except Exception:  # noqa: BLE001 - its steps below still say it
            graph = None
        out.append({
            "id": str(rec.get("id")), "name": str(doc.get("name") or "A workflow"), "by": you,
            "does": str(doc.get("description") or ""), "model": "", "imported": True,
            "steps": [{"name": str(n.get("label") or n.get("entry") or n.get("agent") or n.get("id")),
                       "does": str(n.get("task") or ""),
                       "agent": str(n.get("agent") or "") if n.get("type") == "agent" else ""}
                      for n in nodes if n.get("type") in ("entry", "agent", "extracted")],
            "checks": [str(n.get("label") or n.get("id")) for n in nodes if n.get("type") == "check"]
            or list(DEFAULT_CHECKS),
            "delivers": ["What the last step makes, after your approval"], "graph": graph})
    return out


# Returns: The documents of the workflows the Workflows tab lists: each plan's current workflow
#   (harness.ui.plan_runs.plan_form), named by its plan's title as its card is, then the
#   imported ones.
def _listed_docs(state) -> list[dict]:
    from harness.haskap_agents import planner
    from harness.ui import plan_runs

    docs = []
    try:
        rows = planner.listing()
    except Exception:  # noqa: BLE001 - no conversations can be read: only the imported ones
        rows = []
    for row in rows[:40]:
        try:
            status, form = plan_runs.plan_form(state, str(row.get("id") or ""))
        except Exception:  # noqa: BLE001,S112 - a conversation that cannot be read is left out
            continue
        if status != 200 or not form.get("workflows"):
            continue
        wf = next((w for w in form["workflows"] if w.get("current")), form["workflows"][0])
        doc = dict(wf.get("workflow") or {})
        if doc:
            doc["name"] = str(form.get("title") or doc.get("name") or "A plan")
            docs.append(doc)
    return docs + [r["workflow"] for r in imported()]


# Returns: {"name", "file", "left_out"}: every workflow the Workflows tab lists in one file,
#   each without what a run sets or a project's memory (strip_run_only, said in left_out).
def export_workflows(state) -> dict:
    from harness.workflow import custom_workflows as cw

    docs, said = [], []
    for doc in _listed_docs(state):
        clean, gone = strip_run_only(doc)
        docs.append(clean)
        said += [f"{doc.get('name')}, {x}" for x in gone]
    return {"name": cw.file_name("workflows", "workflows"),
            "file": {"format": WORKFLOWS_FORMAT, "version": WORKFLOWS_VERSION, "workflows": docs},
            "left_out": said}


# Reads an import file of workflows and, with ``confirm``, keeps them. The file must be exactly
# WORKFLOWS_FORMAT: no other keys, 1 to MAX_WORKFLOWS workflows, each a haskap-host/1 workflow
# that Haskap's own check accepts (harness.haskap_agents.planner.checked: its shape, its graph
# and its catalog entries) once what a run sets is left out (strip_run_only); a key the format
# does not have (a run's modifiers, say) refuses it. One refused workflow refuses the file, and
# nothing is written.
# Returns: (status, {"ok", "preview": {"names", "lines"}} | {"ok", "workflows": [cards]} |
#   {"ok": False, "problems"}).
def import_workflows(body: dict) -> tuple[int, dict]:
    import secrets
    import time

    from harness.haskap_agents import planner
    from harness.runtime import private_json
    from harness.ui import custom_routes

    if body.get(custom_routes._TOO_LARGE):
        return 413, {"ok": False, "problems": ["The file is larger than 256 KB."]}
    doc = body.get("file")
    if not isinstance(doc, dict) or doc.get("format") != WORKFLOWS_FORMAT:
        return 422, {"ok": False, "problems": ["This is not a Haskap workflows file."]}
    extra = sorted(set(doc) - {"format", "version", "workflows"})
    if extra:
        return 422, {"ok": False, "problems": [f"A workflows file cannot hold {k!r}."
                                               for k in extra]}
    if doc.get("version") != WORKFLOWS_VERSION:
        return 422, {"ok": False, "problems": [
            f"Only version {WORKFLOWS_VERSION} of a workflows file is read."]}
    wfs = doc.get("workflows")
    if not isinstance(wfs, list) or not 1 <= len(wfs) <= MAX_WORKFLOWS:
        return 422, {"ok": False, "problems": [
            f"The file must hold 1 to {MAX_WORKFLOWS} workflows."]}
    good, problems, said = [], [], []
    for i, w in enumerate(wfs, 1):
        if not isinstance(w, dict):
            problems.append(f"Workflow {i} is not an object.")
            continue
        clean, gone = strip_run_only(w)
        data, _sha, found = planner.checked(clean)
        if found:
            problems += [f"Workflow {i} ({w.get('name') or 'no name'}): {p}" for p in found]
            continue
        # Kept as checked, without the run's fields its check put back as their defaults.
        good.append(strip_run_only(data)[0])
        said += [f"{data['name']}, {x}" for x in gone]
    if problems:
        return 422, {"ok": False, "problems": problems}
    lines = ["Each is listed on the Workflows tab. Nothing runs from an import."]
    if said:
        lines.insert(0, "Left out, as a run sets them: " + "; ".join(said) + ".")
    if body.get("confirm") is not True:
        return 200, {"ok": True, "preview": {"names": [w["name"] for w in good], "lines": lines}}
    made = []
    for w in good:
        wid = "wi-" + secrets.token_hex(5)
        private_json.write_json(_imported_dir() / f"{wid}.json",
                                {"id": wid, "workflow": w, "imported_at": time.time()})
        made.append(wid)
    return 200, {"ok": True, "workflows": [c for c in imported_cards() if c["id"] in made]}
