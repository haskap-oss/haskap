# harness/host/saved_agents.py
# Purpose: A person's saved agent (harness.catalog.custom) as a step of a host workflow: an agent
#   node with "saved_agent" ({id, version, name}: harness.host.workflow.SavedAgentRef). Finds the
#   version pinned when the workflow was made (the agent now, or that version from its history),
#   says plainly why a step cannot use it (deleted, that version no longer kept, turned off, or
#   unusable in this build), and says how the step runs it: its purpose, instructions, expected
#   inputs and outputs and the skills it carries as the turn's own notes file (a host agent's
#   appended system prompt, never the working copy: harness.entries.step._notes), in the words a
#   workflow step and an @mentioned agent are given them in (harness.haskap_agents.groupchat
#   AGENT_WORDS, AGENT_SKILLS); its capabilities narrowing the turn's tools (harness.entries.run,
#   the host agent's adapter) and choosing where it works (the run's working copy only with Edit
#   files; else its own copy of the work, read-only to the run); its limits lowering the step's
#   time limit and requests, never raising one.
# Used by: harness.host.graph (a saved agent's turn), harness.haskap_agents.catalog_view (the
#   plan's and a workflow's checks), harness.haskap_agents.planner, harness.ui.plan_graph,
#   harness.ui.agent_details, tests/host/test_saved_agent_steps.py.
#
# Nothing here weakens a control: a saved agent's turn is an agent node's turn, under the run's
# sandbox, budget, command check, approvals and Haskap's checks, with fewer tools than the host
# agent has and limits no higher than the step's.

from __future__ import annotations

# The capability that lets a saved agent change the run's working copy; without it the turn works
# in a copy of its own (harness.host.graph).
EDITS = "edit_files"
# The capability that lets it read files: with it (and without EDITS) its own folder holds a copy
# of the run's working copy; without it, the folder is empty.
READS = "read_files"
# The capability that gives it Haskap's web search and page reading on the run's grant.
WEB = "web_access"
# The most a saved agent's skills and instructions may be, in characters, in its notes file.
NOTES_MAX = 400_000

STEP_FRAME = ("You are {name}, an agent the person saved in Haskap, doing one step of a workflow "
              "Haskap runs. Do this step as yourself, following the instructions below; the step's "
              "own task follows them. When you finish, end with your answer or what you did, in "
              "plain words: it is handed to the next step.")


# Returns: Saved agent ``aid`` at ``version``, as a harness.catalog.custom.CustomAgent: the
#   stored record when that is its version, else that version from its history; None when the
#   agent is deleted or unreadable, or that version is no longer kept.
def at_version(aid: str, version: int):
    from harness.catalog import custom

    try:
        a = custom.get(str(aid or ""))
    except Exception:  # noqa: BLE001 - an unreadable record: no agent
        return None
    if a is None:
        return None
    if a.version == version:
        return a
    for h in a.history:
        if h.version == version:
            try:
                return custom.CustomAgent.model_validate({**h.record, "history": []})
            except ValueError:
                return None
    return None


# Returns: Why a step cannot use saved agent ``aid`` at ``version`` (named ``name`` when the step
#   was made), in the person's words; "" when it can: it is stored, that version is kept, it is
#   turned on, and this build can use it.
def problem(aid: str, version: int, name: str = "") -> str:
    from harness.catalog import custom

    who = name or aid
    try:
        now = custom.get(str(aid or ""))
    except Exception:  # noqa: BLE001 - unreadable: said as deleted
        now = None
    if now is None:
        return (f"Your agent {who} was deleted, so its step cannot run. Make the agent again and "
                "ask Haskap to use it, or ask Haskap to change the step.")
    who = name or now.name
    a = at_version(aid, version)
    if a is None:
        return (f"Your agent {who} no longer has version {version}, the one this workflow uses "
                f"(an agent keeps its last {custom.HISTORY_KEEP} versions). Ask Haskap to use "
                f"its current version, {now.version}.")
    if not now.enabled:
        return (f"Your agent {who} is turned off. Turn it on in Agents and workflows to use it in "
                "a workflow.")
    why = custom.unusable(a, custom._library())
    if why:
        return f"Your agent {who} cannot be used: {why[0]}"
    return ""


# Returns: The step's notes for saved agent ``a`` (a CustomAgent): Haskap's frame for a step, then
#   its purpose, instructions and expected inputs and outputs in the person's words, then the
#   skills it carries, each the pack's credit and its SKILL.md unmodified at the pinned commit
#   (harness.haskap_agents.catalog_view.skill_block, as an @mentioned agent is given them).
# Errors: ValueError naming the skill when one cannot be read, or when they are too long.
def notes(a) -> str:
    from harness.haskap_agents import catalog_view
    from harness.haskap_agents.groupchat import AGENT_SKILLS, AGENT_WORDS

    parts = [f"Purpose: {a.purpose.strip()}" if a.purpose.strip() else "",
             a.instructions.strip(),
             f"Expected inputs: {a.inputs_note.strip()}" if a.inputs_note.strip() else "",
             f"Expected outputs: {a.outputs_note.strip()}" if a.outputs_note.strip() else ""]
    body = "\n\n".join(p for p in parts if p)
    out = [STEP_FRAME.format(name=a.name)]
    if body:
        out.append(AGENT_WORDS.format(name=a.name) + "\n" + body)
    blocks = []
    for ref in a.skills:
        try:
            blocks.append(catalog_view.skill_block(ref.entry, ref.skill))
        except (catalog_view.SkillUnavailable, OSError) as exc:
            raise ValueError(f"{a.name}'s skill {ref.skill} from {ref.entry} cannot be used: "
                             f"{exc}") from None
    if blocks:
        out.append(AGENT_SKILLS.format(name=a.name) + "\n\n" + "\n\n".join(blocks))
    text = "\n\n".join(out) + "\n"
    if len(text) > NOTES_MAX:
        raise ValueError(f"{a.name}'s instructions and skills are too long for one step "
                         f"({len(text)} characters; at most {NOTES_MAX})")
    return text


# Returns: Saved agent ``a``'s limits for one step: (its requests per call or None, its seconds
#   per call or None). The step takes the lower of each and its own (harness.host.graph).
def limits(a) -> tuple[int | None, int | None]:
    t = a.limits.timeout_minutes
    return a.limits.requests_per_call, (t * 60 if t else None)


# Returns: Whether saved agent ``a``'s turn works in the run's working copy: only with Edit files,
#   and only when its node says "shared" (a node's "own" keeps it in its own copy).
def shares_copy(a, workspace: str) -> bool:
    return EDITS in a.capabilities and workspace == "shared"


# Returns: The agent's capabilities, as the run narrows the turn's tools to them.
def capabilities(a) -> frozenset[str]:
    return frozenset(a.capabilities)
