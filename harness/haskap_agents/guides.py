# harness/haskap_agents/guides.py
# Purpose: Haskap's guides: the parts of its instructions that only some conversations need (making an
#   agent, a workflow, placing a step on a machine, its workspace, what it does while a run goes, ...),
#   each in a file of its own (skills/guides/<topic>.md) and given to it when that job starts, once a
#   session, so its instructions stay short and a long chat does not carry what it never uses.
# Used by: harness.haskap_agents.planner (its tools, its turns), harness.haskap_agents.conversation
#   (Given, what a session was given), harness.ui.agent_details (whole), tests/haskap_agents/test_guides.py.
#
# How a guide reaches Haskap, first of these that comes:
#   * With a turn (due): what Haskap's code can see has started (New agent, New workflow or New entry, a
#     run of the plan, keys saved for runs).
#   * With a tool's answer (attach): the first answer of a tool that begins that job, or the first
#     refusal of one that ends it (propose_agent refused before its guide was read).
#   * read_guide: Haskap asks for it.
# Custom entries are one of the Experiments: while those are off, their guide is not there, the guide
# saving is without its part of programs, and says only what to answer who asks for one.
# When the session's client has condensed its thread, everything counts as not given (Given.forget),
# so a guide it may have lost comes again when it is due.

from __future__ import annotations

import json
import re

from harness.haskap_agents import tools
from harness.haskap_agents.conversation import Given, skill

TOPICS = ("choosing", "agents", "reusable_workflows", "saved_workflows", "own_workflow", "routes",
          "teams", "machines", "keys", "workspace", "run", "custom_entries", "saving")
# The guide that is there only while the Experiments are on, and the guide's part that is.
HIDDEN, PROGRAMS = "custom_entries", "saving_programs"
# What the guide saving says instead of that part while they are off.
NO_PROGRAMS = ("\n**A program** (a script, a tool, a service) cannot be kept in the Catalog now: that is one "
               "of Haskap's Experiments, and they are off. Only when the person asks outright to keep a "
               "program, or to add a script to the Catalog, say so in one sentence, with where they turn "
               "them on: Settings, System, Experiments. Never bring it up yourself.\n")
# The guide that comes with a tool's first answer.
WITH = {"compare_entries": "choosing", "list_machines": "machines", "check_fit": "machines",
        "list_saved_workflows": "saved_workflows", "read_saved_workflow": "saved_workflows",
        "propose_save": "saving", "use_custom_entry": "custom_entries",
        **dict.fromkeys(("workspace_list", "workspace_read", "workspace_search", "workspace_write",
                         "workspace_edit", "workspace_run", "workspace_extract", "workspace_copy_in",
                         "workspace_give"), "workspace")}
# The guide that comes with a tool's first refusal.
REFUSED = {"propose_agent": "agents", "propose_reusable_workflow": "reusable_workflows",
           "propose_workflow": "own_workflow", "propose_save": "saving",
           "schedule_workflow": "saved_workflows"}
# The guide a conversation is started for (its record's "intent").
INTENDED = {"agent": "agents", "edit_agent": "agents", "workflow": "reusable_workflows",
            "entry": "saving"}


# Returns: Whether custom entries are on (harness.custom_entries.registry).
def _on() -> bool:
    from harness.custom_entries import registry

    return registry.on()


# Returns: The guides there are now.
def topics() -> tuple[str, ...]:
    return TOPICS if _on() else tuple(t for t in TOPICS if t != HIDDEN)


# Returns: Haskap's instructions ``told`` with only the guides there are now in their list.
def listed(told: str) -> str:
    return told if _on() else re.sub(rf"(?m)^- `{HIDDEN}`:.*\n", "", told)


# Returns: What guide ``topic`` says: its file and, for saving, its part of programs; for making an agent,
#   the tools one may have, each with what it does (harness.catalog.enforcement).
def _said(topic: str) -> str:
    said = skill(f"guides/{topic}.md")
    if topic == "saving":
        return said + ("\n" + skill(f"guides/{PROGRAMS}.md") if _on() else NO_PROGRAMS)
    if topic != "agents":
        return said
    from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps

    return said + "\nThe tools it may have (`capabilities`):\n\n" + "".join(
        f"- `{k}`: {v.summary}\n" for k, v in caps.items())


# Returns: Guide ``topic`` as Haskap reads it.
def text(topic: str) -> str:
    return f"[Guide: {topic}. Follow it from here on.]\n{_said(topic)}"


# Returns: Every guide, for the page that shows Haskap's instructions.
def whole() -> str:
    return "\n".join(map(_said, topics()))


# Returns: Guide ``topic`` when this session was not given it yet (and marks it given), else "".
def _new(given: Given, topic: str) -> str:
    with given.mu:                     # (two tools called together: only one brings it)
        if not topic or topic in given.topics:
            return ""
        given.topics.add(topic)
    return text(topic)


# Returns: The guides due with this turn of conversation ``conv``: what its code can see has started;
#   "" when none. ``keys``: whether keys are saved for runs.
def due(conv, *, keys: bool = False) -> str:
    doc = conv.doc
    topics = [INTENDED.get(str(doc.get("intent") or ""), "")]
    if any(isinstance(r, dict) and r.get("run_id") for r in doc.get("runs") or []):
        topics.append("run")
    if keys:
        topics.append("keys")
    return "".join(x + "\n" for t in topics if (x := _new(conv.given, t)))


# Returns: Whether a tool's answer lists nothing ({"workflows": []}), so its guide can wait.
def _nothing(answer: str) -> bool:
    try:
        got = json.loads(answer)
    except ValueError:
        return False
    lists = [v for v in got.values() if isinstance(v, list)] if isinstance(got, dict) else [got]
    return bool(lists) and not any(lists)


# Returns: ``specs`` with each guide coming with the tool that starts its job, and read_guide.
def attach(conv, specs: list[tools.Spec]) -> list[tools.Spec]:
    def with_guide(tool: tools.Spec) -> tools.Spec:
        handler, first, refused = tool.handler, WITH.get(tool.name, ""), REFUSED.get(tool.name, "")

        def call(args: dict) -> tuple[str, bool]:
            answer, error = handler(args)
            topic = first if first and not (error or _nothing(answer)) else refused if error else ""
            more = _new(conv.given, topic)
            if more and tools.result_tokens(answer + more) > tools.RESULT_TOKENS:
                return f"{more}\n{answer}", error       # (a long answer is cut at its end)
            return (f"{answer}\n\n{more}" if more else answer), error

        return tools.Spec(tool.name, tool.description, tool.schema, call) if first or refused else tool

    def read(args: dict) -> tuple[str, bool]:
        topic = str(args.get("topic") or "")
        if topic not in topics():
            return f"There is no guide {topic!r}. They are: {', '.join(topics())}.", True
        conv.given.topics.add(topic)
        return text(topic), False

    return [*map(with_guide, specs), tools.Spec(
        "read_guide", "Read one of your guides before you start its job (your instructions' Guides "
        "say when), unless you were given it already.",
        tools._obj({"topic": {"type": "string", "enum": list(topics())}}, ["topic"]), read)]


__all__ = ("TOPICS", "attach", "due", "listed", "text", "topics", "whole")
