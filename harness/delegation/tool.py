# harness/delegation/tool.py
# Purpose: The delegate tool: how an agent asks the harness for help.
# Used by: harness.agents.roles.
#
# One tool with four operations, so a model has one place to look:
#   * assign: a task for a helper, what is expected back, the context it needs,
#     the checks it must run and, for a builder's helper, the paths it may
#     change; optionally which configured helper (agent, default the first),
#     the helpers it waits for (depends_on) or the one it follows up. With wait
#     (the default) the call returns the helper's result; without it, the
#     helper's id.
#   * results: the status and results of this agent's helpers, waiting for the
#     ones still running unless wait is false.
#   * cancel: stop a helper and everything it started.
#   * integrate: a builder takes a finished helper's changes into its own
#     working tree; conflicts are left marked and listed.
# The harness admits or refuses each assignment (harness.delegation); the tool
# only carries the request. Its parameters hold a handle into this process,
# never a live object, because the SDK saves tool parameters with the
# conversation. The SDK classes below have no class docstrings, so none is
# added (a docstring would become schema text).

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import ClassVar, Literal

from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

DELEGATE_TOOL = "HaskapDelegateTool"
# Each assignment admitted, by (handle, the runtime's tool call id): a runtime
# that sends the same call again (a retried request) gets the helper it
# already has, never a second one.
_ASSIGNED: dict[tuple[str, str], dict] = {}

_DESCRIPTION = """Ask the harness for a helper to do part of your work, then collect what it found.

operation "assign": give `task` (what to do, concretely), `expected_output` (what
you need back), `context` (what the helper needs to know: it sees only this, the
assignment, the accepted task and its own copy of your workspace, never your
conversation), and `checks` (commands or checks it must run and report). Builders
give `scope`: the paths the helper may change; changes elsewhere are reported.
`agent` names which of your configured helpers does it (see below); leave it empty for
the first. Use `depends_on` to start it after other helpers you asked for. With wait true
(default) you get its result back; with wait false you get its id and collect later
with "results". Ask for separable parts; do not ask a helper to repeat what another
is doing.
operation "results": the status and results of your helpers (`ids`, or all). Asking
for one helper gives its whole result; unfinished work and uncertainties are never cut.
operation "cancel": stop helper `id` and anything it started.
operation "integrate": builders only, take helper `id`'s changes into your working
tree; conflicts are marked in the files and listed for you to resolve, and changes
outside its scope are flagged.

The harness may refuse an assignment (no helper configured for you, a limit on helpers,
depth or time, or the run stopping); the answer says why. A helper runs as it was
configured for this run, on its own model and connection, and only the helpers
configured for you can be asked for. Helpers share this run's limits and time; a
helper never gets more permissions than you have."""


# A lead's own description of the tool, by its agent profile, where the generic one would
# tell it of what it cannot do: the Task Planner's only helper is Haskap's read-only
# repository reader (harness.agents.repository_reader).
LEAD_DESCRIPTIONS = {
    "spec": ("Send a read-only repository reader with a question; it reads in its own context "
             "and returns findings with file:line references. Use for large repositories or "
             "questions needing many files.\n\n"
             'operation "assign": your question in `task` (and in `context` what it needs to '
             "know: it never sees this conversation); with wait true (default) you get its "
             'findings back. operation "results": the findings of readers you sent. operation '
             '"cancel": stop reader `id`. The harness may refuse an assignment (a limit on '
             "readers per turn, or the turn stopping); the answer says why."),
}


# The delegate tool's parameters (an SDK Action; the Field descriptions are
# the schema the model reads).
class HaskapDelegateAction(Action):
    operation: Literal["assign", "results", "cancel", "integrate"] = Field(
        description="assign, results, cancel or integrate")
    task: str = Field(default="", description="For assign: what the helper should do.")
    agent: str = Field(default="", description="For assign: which configured helper to ask for "
                                               "(its id); empty for the first.")
    expected_output: str = Field(default="",
                                 description="For assign: what the helper should hand back.")
    context: str = Field(default="", description="For assign: what the helper needs to know.")
    scope: list[str] = Field(default_factory=list,
                             description="For assign, builders: paths the helper may change.")
    checks: list[str] = Field(default_factory=list,
                              description="For assign: commands or checks the helper must run.")
    depends_on: list[str] = Field(default_factory=list,
                                  description="For assign: helper ids to wait for first.")
    follow_up_of: str = Field(default="", description="For assign: a helper id this continues.")
    wait: bool = Field(default=True, description="Wait for results (assign and results).")
    ids: list[str] = Field(default_factory=list, description="For results: helper ids, or empty for all.")
    id: str = Field(default="", description="For cancel and integrate: the helper id.")


# The delegate tool's result (an SDK Observation, text only).
class HaskapDelegateObservation(Observation):
    pass


# Runs delegate operations for the agent behind handle (a key into
# harness.delegation's process-local registry).
class HaskapDelegateExecutor(ToolExecutor[HaskapDelegateAction, HaskapDelegateObservation]):
    # Stores the delegation handle.
    def __init__(self, handle: str) -> None:
        self.handle = handle

    # Called when the agent's conversation is interrupted (its run stopping): sets
    # the tree's stopping event, so a wait for helpers ends now.
    def interrupt(self) -> None:
        from harness.delegation import lookup

        found = lookup(self.handle)
        if found is not None:
            found[1].stopping.set()

    # Runs one delegate operation. assign asks the tree for a helper; the same
    # runtime tool call id asked again returns the first admitted answer
    # (_ASSIGNED), so a retried call never admits a second helper. With wait it
    # returns the helper's result. results, cancel and integrate go to the tree.
    # Returns: An observation: helper results fitted to the output limit
    #   (handoff.fit(), blockers and unfinished work kept whole) or the JSON
    #   answer; is_error unless the answer is ok. An unknown handle is an error
    #   observation.
    def __call__(self, action: HaskapDelegateAction, conversation=None) -> HaskapDelegateObservation:
        from harness.delegation import lookup

        found = lookup(self.handle)
        if found is None:
            return HaskapDelegateObservation.from_text(
                text="Delegation is not available here any more.", is_error=True)
        tree = found[0]
        op = action.operation
        if op == "assign":
            from harness.context.continuity import TOOL_CALL_ID

            call_id = TOOL_CALL_ID.get()
            out = dict(_ASSIGNED.get((self.handle, call_id)) or {}) if call_id else {}
            if not out:
                out = tree.request(self.handle, action.task, action.context, action.depends_on,
                                   action.follow_up_of, expected_output=action.expected_output,
                                   scope=action.scope, checks=action.checks, agent=action.agent)
                if call_id and out.get("ok") and out.get("id"):
                    _ASSIGNED[(self.handle, call_id)] = dict(out)
            if out.get("ok") and action.wait:
                out = {"ok": True, "helpers": tree.results(self.handle, [out["id"]])}
        elif op == "results":
            out = {"ok": True, "helpers": tree.results(self.handle, action.ids, wait=action.wait)}
        elif op == "cancel":
            out = tree.cancel(self.handle, action.id)
        else:
            out = tree.integrate(self.handle, action.id)
        if "helpers" in out:
            # Within the limit, with blockers and unfinished work whole.
            from harness.delegation.handoff import fit

            text = '{"ok": true, "helpers": ' + fit(out["helpers"]) + "}"
        else:
            text = json.dumps(out, ensure_ascii=False, indent=1)
        return HaskapDelegateObservation.from_text(text=text, is_error=not out.get("ok", False))


# The delegate tool definition (an SDK ToolDefinition), registered under
# DELEGATE_TOOL; the model calls it "delegate".
class HaskapDelegateTool(ToolDefinition[HaskapDelegateAction, HaskapDelegateObservation]):
    # What the model calls it. The class name stays distinct from the SDK's
    # own DelegateTool (see tests/delegation/test_delegation.py).
    name: ClassVar[str] = "delegate"

    # Returns: The delegate tool bound to handle, its description the lead's own
    #   (LEAD_DESCRIPTIONS, by the lead's profile), else the generic one listing the
    #   helpers configured for the agent (by id and kind, never a model or
    #   connection).
    # Errors: Raises ValueError without a handle.
    @classmethod
    def create(cls, conv_state, handle: str = "") -> Sequence[ToolDefinition]:  # type: ignore[override]
        if not handle:
            raise ValueError("the delegate tool needs a delegation handle")
        from harness.delegation import lookup

        description = _DESCRIPTION
        found = lookup(handle)
        lead = found[0].roster.get(found[1].agent_id) if found is not None and getattr(
            found[0], "roster", None) is not None and found[1].agent_id else None
        own = LEAD_DESCRIPTIONS.get(getattr(lead, "profile", "") or "")
        if own is not None:
            description = own
        elif found is not None:
            # The helpers configured for this agent, by id and kind: never a
            # model or a connection, which are the person's to choose.
            helpers = found[0].helpers_text(found[1])
            description += ("\n\nHelpers configured for you (`agent`):\n" + helpers if helpers
                            else "")
        return [cls(description=description, action_type=HaskapDelegateAction,
                    observation_type=HaskapDelegateObservation, executor=HaskapDelegateExecutor(handle))]


register_tool(DELEGATE_TOOL, HaskapDelegateTool)
