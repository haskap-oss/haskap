# harness/agents/archive_tool.py
# Purpose: The inspect_archive tool: lists what a ZIP archive in the repository holds without
#   extracting it.
# Used by: harness.agents.roles (imports ARCHIVE_TOOL and names "HaskapArchiveTool" in role tool
#   lists, and imports the module in _readable so recorded events of it are read); the
#   OpenHands SDK tool registry through register_tool at import. Its confined worker request
#   (inspect) is harness.runtime.archive_reader's, which Haskap's own inspect_archive uses.
#
# Haskap (which cannot otherwise see inside an input archive) and every
# agent with a workspace get it. Two commands: list (entries with sizes,
# compressed sizes and dates) and read (a bounded excerpt of one entry). Each call
# (harness.runtime.archive_reader.inspect) runs harness/runtime/archive_inspect.py as
# its own process through harness.runtime.confine with only an empty scratch directory
# writable and no
# network; the worker sets its own memory, CPU, file-size and process limits and
# extracts or executes nothing it reads. Only an archive inside the agent's
# workspace is opened: archive_inspect.resolve_archive checks the path again after
# resolving links. Haskap's may also open an archive attached to its
# conversation, named @attachments/<id>/<name> (harness.runtime.tool_paths.attached_file),
# from the folder of their copies given as `attached`.

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from openhands.sdk.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

# inspect: the confined worker's request (harness.runtime.archive_reader, shared with Haskap's
# own inspect_archive), so this tool reads an archive as Haskap's does.
from harness.runtime import archive_inspect
from harness.runtime.archive_reader import inspect

ARCHIVE_TOOL = "HaskapArchiveTool"
TOOL_NAME = "inspect_archive"

_DESCRIPTION = f"""Look inside a ZIP archive in the repository without extracting it.

* `list`: the archive's entries with size, compressed size and date (the first
  {archive_inspect.MAX_ENTRIES_LISTED}). Entries flagged "unsafe name", "symbolic link",
  "encrypted" or "possible zip bomb" are not read.
* `read`: the first `max_kb` kilobytes of one entry (at most
  {archive_inspect.MAX_EXCERPT // 1024}), as text, or as a hex head when it is binary.
  Use it for headers and manifests (a STEP file's HEADER section, a CSV's first rows).
* A ZIP inside a ZIP: name it as `inner.zip`, or `inner.zip!part.step` for an entry in it.

`path` is the archive, relative to the repository root (or absolute inside it); an archive
attached to the conversation is named @attachments/<id>/<name>, as the message names it.
Nothing is extracted to disk and nothing in the archive is run."""


# The tool's arguments: a command, the archive path, and for read the entry and size.
class HaskapArchiveAction(Action):
    command: Literal["list", "read"] = Field(
        description="`list` the entries, or `read` an excerpt of one entry.")
    path: str = Field(description="The archive, relative to the repository root.")
    entry: str = Field(default="", description="For `read`: the entry's name as listed. "
                                               "For a nested archive: `inner.zip` or "
                                               "`inner.zip!name`.")
    max_kb: int = Field(default=16, description="For `read`: how many kilobytes to read, 1 to "
                                                f"{archive_inspect.MAX_EXCERPT // 1024}.")


# The tool's result: rendered text, or an error observation for a refusal.
class HaskapArchiveObservation(Observation):
    pass


# Runs inspect_archive calls for one workspace.
class ArchiveExecutor(ToolExecutor[HaskapArchiveAction, HaskapArchiveObservation]):
    # Binds the executor to the agent's working directory, where archives must resolve, and
    # to the folder of the conversation's attached files ("" for none).
    def __init__(self, workspace: str, attached: str = "") -> None:
        self.workspace = Path(workspace)
        self.attached = attached

    # Resolves the archive inside the workspace and returns the worker's rendered answer.
    # Returns: a text observation; a path outside the workspace, a worker refusal or a
    #   confinement refusal comes back as an error observation. Nothing is raised for those.
    # Side effects: starts one confined worker process (through inspect).
    def __call__(self, action: HaskapArchiveAction, conversation=None) -> HaskapArchiveObservation:
        # Wraps text as an error observation.
        def refuse(text: str) -> HaskapArchiveObservation:
            return HaskapArchiveObservation.from_text(text=text, is_error=True)

        from harness.runtime.tool_paths import attached_file

        found = attached_file(action.path, self.attached)
        if isinstance(found, str):
            return refuse(found[1:])
        try:
            archive = (found if found is not None
                       else archive_inspect.resolve_archive(action.path, self.workspace))
        except archive_inspect.ArchiveRefused as exc:
            return refuse(str(exc))
        answer = inspect(archive, command=action.command, entry=action.entry,
                         max_bytes=max(1, int(action.max_kb or 16)) * 1024)
        if "refused" in answer:
            return refuse(f"{action.path}: {answer['refused']}")
        result = answer["result"]
        # Shown by the path the agent named, not where it resolved.
        result["archive"] = action.path
        return HaskapArchiveObservation.from_text(text=archive_inspect.render(result))


# Registers inspect_archive as a read-only, closed-world SDK tool.
class HaskapArchiveTool(ToolDefinition[HaskapArchiveAction, HaskapArchiveObservation]):
    name = TOOL_NAME

    # Returns the one tool instance, bound to the conversation's working directory (and the
    # folder of attached files, attached, for Haskap call).
    @classmethod
    def create(cls, conv_state, attached: str = "",  # type: ignore[override]
               **_params) -> Sequence[ToolDefinition]:
        workspace = conv_state.workspace.working_dir
        return [cls(description=_DESCRIPTION + f"\n\nThe repository root is {workspace}.",
                    action_type=HaskapArchiveAction, observation_type=HaskapArchiveObservation,
                    annotations=ToolAnnotations(title=TOOL_NAME, readOnlyHint=True,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    executor=ArchiveExecutor(workspace, attached))]


register_tool(ARCHIVE_TOOL, HaskapArchiveTool)
