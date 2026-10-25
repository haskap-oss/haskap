# harness/runtime/editor_worker.py
# Purpose: Runs the SDK file editor as a confined process that answers one JSON line per action.
# Used by: started as a process by harness.agents.confined_tools (not imported).
# The SDK's file editor would otherwise execute inside the orchestrator, with the
# orchestrator's write access (audit log, conversation store). Here it runs as its own
# process, started through confine.command by ConfinedEditorExecutor: Landlock allows
# writes only beneath the role's writable paths and a scratch directory, and no network.
# Inside a run's sandbox its reads are restricted too (confined_tools.read_scope). One
# process per conversation, so the editor's undo history lasts as long as the conversation.
# Started as `python -I <this file> <workspace>`: isolated mode keeps a planted
# harness/ or openhands/ package in the workspace off the import path.

from __future__ import annotations

import json
import sys


# Serves file editor actions read as JSON lines on stdin until EOF.
# Inputs: workspace is the editor's root; each stdin line is an object with command,
#   path and the editor's optional fields (file_text, view_range, old_str, new_str,
#   insert_line).
# Returns: 0 at EOF.
# Side effects: Changes files through the SDK FileEditor (within what Landlock allows);
#   writes one answer line per request to stdout: the observation as JSON (an error
#   observation for the editor's ToolError or a PermissionError), or
#   {"__error__": "<type>: <message>"} for any other failure, including bad JSON.
# A relative path (one not starting with "~" or "$") is joined to workspace and
# normalised; ".." is not rejected here, so Landlock is the write boundary.
def main(workspace: str) -> int:
    import os

    from openhands.tools.file_editor.definition import FileEditorObservation
    from openhands.tools.file_editor.editor import FileEditor
    from openhands.tools.file_editor.exceptions import ToolError

    editor = FileEditor(workspace_root=workspace)
    for line in sys.stdin:
        try:
            a = json.loads(line)
            # A relative path is the workspace's (the path guard judged it so):
            # "." lists the workspace instead of failing as "not absolute".
            p = str(a.get("path") or "").strip()
            if not p.startswith(("~", "$")) and not os.path.isabs(p):
                a["path"] = os.path.normpath(os.path.join(workspace, p or "."))
            try:
                obs = editor(command=a["command"], path=a["path"],
                             file_text=a.get("file_text"), view_range=a.get("view_range"),
                             old_str=a.get("old_str"), new_str=a.get("new_str"),
                             insert_line=a.get("insert_line"))
            except ToolError as e:
                obs = FileEditorObservation.from_text(text=e.message, command=a["command"],
                                                      is_error=True)
            except PermissionError as e:
                # Landlock's refusal: for a view, a path this process may not read; else
                # one outside what it may change.
                what = "readable" if a["command"] == "view" else "writable"
                obs = FileEditorObservation.from_text(
                    text=f"{a.get('path')}: not {what} here ({e.strerror})",
                    command=a["command"], is_error=True)
            out = obs.model_dump_json()
        except Exception as e:  # noqa: BLE001 - every request gets an answer
            out = json.dumps({"__error__": f"{type(e).__name__}: {e}"})
        sys.stdout.write(out + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
