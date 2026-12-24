# harness/haskap_agents/merge_workflow.py
# Purpose: What Haskap knows of the saved workflow a project's changes go through before they are
#   merged (harness.record.before_merge): told once, and again when it changes, so no plan does its
#   steps a second time; and the tool that sets or ends it when the person asks in the chat.
# Used by: harness.haskap_agents.planner (turn_note, tools), tests/haskap_agents/
#   test_merge_workflow.py. What runs it: harness.ui.before_merge.

from __future__ import annotations

from pathlib import Path

from harness.haskap_agents import tools
from harness.record import before_merge as store

SCHEMA = tools._obj({
    "asked": {**tools._STR, "description": "The person's own words asking for it, exactly as in one "
                                           "of their messages"},
    "workflow": {**tools._STR, "description": "The saved workflow's id or name (left out with off)"},
    "inputs": {"type": "object", "additionalProperties": {"type": "string"},
               "description": "Its inputs by name, used every time"},
    "pushes": {"type": "boolean", "description": "Also on pull requests the person pushes "
                                                 "themselves (true unless they say otherwise)"},
    "off": {"type": "boolean", "description": "true: none runs any more"}}, ["asked"])


# Returns: The GitHub repository of conversation ``conv``'s project ("owner/name") and its folder,
#   ("", "") for one with none.
def _project(conv) -> tuple[str, str]:
    from harness.github.remote import repo_of

    project = conv.doc.get("project")
    path = str(project.get("path") or "") if isinstance(project, dict) else ""
    if not path or not Path(path).is_dir():
        return "", ""
    try:
        return repo_of(Path(path)) or "", path
    except (OSError, ValueError):
        return "", path


# Returns: What conversation ``conv`` is told this turn of the workflow before its project's merges:
#   which it is, its steps, and what a plan leaves to it; that there is none any more, when it was
#   told of one; "" when nothing changed.
def note(conv) -> str:
    from harness.haskap_agents import workflow_recipes
    from harness.record import saved_workflows

    told = conv.given.notes.get("before_merge") or ""
    full, _path = _project(conv)
    setting = store.of(full) if full else None
    rec = next((r for r in saved_workflows.every() if r["id"] == setting["workflow"]), None) \
        if setting else None
    if rec is None:
        return conv.given.once("before_merge", (
            f"[Before merge] No workflow runs before {full or 'this project'}'s changes are merged "
            "any more: a plan does all its work itself.\n\n")) if told else ""
    steps = "; ".join(f"{s.get('entry') or 'a step'}: {s.get('does') or ''}".rstrip(": ")
                      for s in rec["steps"] or workflow_recipes.steps_of(rec["workflow"]))
    return conv.given.once("before_merge", (
        f"[Before merge] The person's saved workflow \"{rec['name']}\" ({steps}) runs by itself on "
        f"every pull request of {full} once GitHub's checks pass, on what the change touches, and "
        "the merge waits for it. Leave its work to it: do not plan those steps, or the same review, "
        "scan or translation, again, unless the person asks for it now or this change cannot be "
        "judged without it. Still plan what the change itself needs, its own tests among them. The "
        "project's own files stay the source: change those, never what that workflow makes from "
        "them. Mention it only when it explains what you left out.\n\n"))


# Returns: The tool that sets or ends the workflow before the merges of conversation ``conv``'s
#   project, only on the person's own words.
def specs(conv) -> list[tools.Spec]:
    def set_before_merge(a: dict) -> tuple[str, bool]:
        from harness.haskap_agents import standing, workflow_recipes
        from harness.record import saved_workflows

        full, path = _project(conv)
        if not full:
            return "This conversation's project is not on GitHub, so nothing is merged there.", True
        if standing.person_source(conv, str(a.get("asked") or "")) is None:
            return ("Not set: only the person decides this. Give their exact words asking for it "
                    "from one of their messages."), True
        if a.get("off") is True:
            had = store.clear(full)
            return (f"No workflow runs before {full}'s merges any more." if had
                    else f"None ran before {full}'s merges."), False
        rec = saved_workflows.find(str(a.get("workflow") or ""))
        if rec is None:
            return workflow_recipes.not_found(a.get("workflow")), True
        inputs = a.get("inputs") if isinstance(a.get("inputs"), dict) else {}
        _values, missing = store.filled(rec, inputs)
        if missing:
            return (f"{rec['name']} asks for {', '.join(missing)}: ask the person, then call this "
                    "again with inputs."), True
        store.choose(full, rec["id"], inputs, path=path, pushes=a.get("pushes") is not False)
        return (f"Set: {rec['name']} runs on each pull request of {full} once its checks pass, and "
                "the merge waits for it. It is on the workflow's card (Agents and workflows, "
                "Workflows), where they can change it. Confirm it in a sentence."), False

    return [tools.Spec("set_before_merge", (
        "Have one of the person's saved workflows run on every pull request of this project once "
        "it is green, before it is merged, or stop that; only when they ask."),
        SCHEMA, set_before_merge)]


__all__ = ("note", "specs")
