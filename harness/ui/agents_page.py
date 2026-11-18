# harness/ui/agents_page.py
# Purpose: What Agents and workflows shows that no other answer has: the agents that join
#   conversations (each with its @ handle and its maker), for the composer's @ list.
# Used by: harness.ui.server (GET /api/agents/joiners), page/composer.js.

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
    guest_frame = _skill_text("guest.md")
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
            "instructions": guest_frame.replace("{name}", g.name),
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
#   one), newest first, each with its steps in order, Haskap's checks, what it delivers and its
#   graph (harness.ui.plan_graph).
def workflows(state, you: str = "@you") -> list[dict]:
    from harness.haskap_agents import planner
    from harness.ui import plan_runs

    out = []
    try:
        rows = planner.listing()
    except Exception:  # noqa: BLE001 - no conversations can be read: none listed
        return out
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
    return out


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
