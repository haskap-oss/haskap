# harness/ui/agents_page.py
# Purpose: What Agents and workflows shows that no other answer has: the agents that join
#   conversations (each with its @ handle and its maker), for the composer's @ list; every agent
#   and workflow as a card; Export all agents; and Export all workflows and Import a workflow,
#   whose imported workflows are kept in a small store of their own beside the custom agents'
#   (<config dir>/imported-workflows, one JSON file each).
# Used by: harness.ui.server (GET /api/agents/joiners, GET /api/agents/library, POST
#   /api/agents/export-all, /api/agents/export-workflows, /api/agents/import-workflows),
#   page/composer.js, page/myagents.js.

from __future__ import annotations

# Haskap's own agents are made by Haskap OSS; a person's are by their GitHub user.
MAKER = "@haskap-oss"


# Returns: The @ handle a conversation knows guest ``g`` by: its name when it is one word
#   (@Critic), else its id (@red-team), the two names groupchat.mentioned matches.
def handle_of(g) -> str:
    return g.name if len(g.name.split()) == 1 else g.id


# Returns: {"agents": [{"id", "name", "handle", "by", "does"}]}: every agent that joins a
#   conversation when it is @mentioned (harness.haskap_agents.groupchat.GUESTS).
def joiners() -> dict:
    from harness.haskap_agents import groupchat

    return {"agents": [{"id": g.id, "name": g.name, "handle": handle_of(g), "by": MAKER,
                        "does": g.does} for g in groupchat.GUESTS.values()]}


# The words of what an agent may do: [(what, how far)].
_CAN_GUEST = [("Read files", "only what it is shown: the task, its plan and the alternatives"),
              ("Change files", "no"), ("Run commands", "no"), ("Web", "no"),
              ("Web search", "no")]
_CAN_HASKAP = [("Read files", "your project, read only"), ("Change files", "no"),
               ("Run commands", "no"), ("Web", "through Haskap only"),
               ("Web search", "yes, within your limit")]


# Haskap's checks on every workflow, when it names none of its own.
DEFAULT_CHECKS = ("Every step runs in its own sandbox, with Haskap's command check and limits",
                  "What each step made is checked before the next one starts",
                  "You approve the result")


# Returns: Guest ``g``'s frame as its session is given it (harness.haskap_agents.groupchat.frame);
#   "" when it cannot be read.
def _guest_frame(g) -> str:
    from harness.haskap_agents import groupchat

    try:
        return groupchat.frame(g).strip()
    except OSError:
        return ""


def _skill_text(name: str) -> str:
    from harness.paths import harness_root

    p = harness_root() / "harness" / "haskap_agents" / "skills" / name
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return ""
    # The file's own header comment is not its instructions.
    if text.startswith("<!--"):
        text = text.split("-->", 1)[-1]
    return text.strip()


# Returns: An agent's model line and chain from its profile view (``v``, agent_profiles.view):
#   ("Claude Opus 5.5 on your Claude plan", [each entry in words]).
def _chain(v: dict | None) -> tuple[str, list[str]]:
    rows = [f"{c.get('name') or c.get('model')} on {c.get('route_name') or c.get('route')}"
            for c in ((v or {}).get("chain") or [])]
    if not rows:
        return "No model chosen yet", []
    return rows[0] + (f"; then {len(rows) - 1} backup" + ("s" if len(rows) > 2 else "")
                      if len(rows) > 1 else ""), rows


# The maker of the person's own agents and workflows as the server says it; the page puts in
#   their GitHub user's @handle when GitHub is connected (it already reads GET /api/github).
YOU = "@you"


# Returns: Agents and workflows' data: {"agents": [...], "workflows": [...]}. An agent:
#   {"id", "name", "by", "made", "does", "model", "chain", "instructions", "entries": [[name,
#   what]], "tools": [[name, what, tag]], "can": [[what, how]], "fits", "there", "limits",
#   "used", "joins", "handle", "change" (where its models are changed: a profile's page), "own"
#   (a custom agent, which Duplicate and Export work on)}. A workflow: {"id", "name", "by",
#   "does", "model", "steps": [{"name", "does"}], "checks": [str], "delivers": [str],
#   "graph"}.
def library(state) -> dict:
    from harness.haskap_agents import groupchat
    from harness.runtime import agent_profiles

    views = {}
    try:
        views = {v["id"]: v for v in agent_profiles.views()}
    except Exception:  # noqa: BLE001 - a broken profile file: the agents are still listed
        views = {}
    agents = []
    line, chain = _chain(views.get("spec"))
    agents.append({
        "id": "haskap", "name": "Haskap", "by": MAKER, "made": "Built into Haskap OSS",
        "does": ("Talks with you about what you want, then makes the plan and the workflow that "
                 "runs it, from the catalog's open-source projects; nothing starts until you "
                 "say so."),
        "model": line, "chain": chain, "instructions": _skill_text("task_planner.md"),
        "entries": [], "tools": [["The catalog", "finds the projects a plan is made of",
                                  "read only"],
                                 ["Project memory", "what you decided before", "read only"]],
        "can": [list(x) for x in _CAN_HASKAP], "fits": "Every conversation",
        "there": "Proposes the task, the plan and its workflow for you to start",
        "limits": "Within each conversation's spending limit", "used": ["Every conversation"],
        "joins": False, "handle": "", "change": "#agent-profiles/spec", "own": False})
    for g in groupchat.GUESTS.values():
        src = groupchat.source_of(g)
        entries = ([] if g.is_placeholder else
                   [[str(src.get("name") or g.entry), f"its {g.skill} skill, run unmodified"]])
        agents.append({
            "id": g.id, "name": g.name, "by": MAKER, "made": "Built into Haskap OSS",
            "does": g.does,
            "model": "Another model family than Haskap's, when one is connected",
            "chain": ["Another model family than Haskap's, when one is connected",
                      "Chosen in the conversation it is invited to"],
            "instructions": _guest_frame(g),
            "entries": entries, "tools": [], "can": [list(x) for x in _CAN_GUEST],
            "fits": "In a conversation", "there": "Gives a verdict: agrees, concerns or "
            "disagrees, with its reasons", "limits": "One verdict each time it is asked",
            "used": [], "joins": True, "handle": handle_of(g), "change": "", "own": False})
    you = YOU
    try:
        from harness.catalog import custom

        mine = list((custom.listing().get("agents") or {}).values())
    except Exception:  # noqa: BLE001 - an unreadable store: the built-in agents still show
        mine = []
    for a in mine:
        line, chain = _chain(views.get(a.id))
        agents.append({
            "id": a.id, "name": a.name, "by": you, "made": f"Made with Haskap · version {a.version}",
            "does": a.purpose or a.description, "model": line, "chain": chain,
            "instructions": a.instructions, "entries": [],
            "tools": [[str(c), "", ""] for c in a.capabilities], "can": [],
            "fits": "Where a workflow puts it", "there": "", "limits": "", "used": [],
            "joins": False, "handle": "", "change": f"#agent-profiles/{a.id}", "own": True})
    return {"agents": agents, "workflows": workflows(state, you)}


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
            "steps": [{"name": str(s.get("name") or s.get("entry")), "does": str(s.get("does") or "")}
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
                       "does": str(n.get("task") or "")}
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
