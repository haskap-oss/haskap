# harness/agents/board_tool.py
# Purpose: The shared_board tool: Shared-board agents post typed artifacts and read the run's board.
# Used by: harness.agents.roles and the OpenHands SDK registry.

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

from harness.record import board

BOARD_TOOL = "HaskapBoardTool"
TOOL_NAME = "shared_board"


class HaskapBoardAction(Action):
    command: Literal["post", "read"] = Field(description="Post a typed artifact, or read board posts.")
    artifact_kind: Literal["data", "figure", "note", "decision"] = Field(
        default="note", description="For post: the typed artifact being shared.")
    text: str = Field(default="", description="For post: the finding, result or decision to share.")
    data: dict | list | str | int | float | bool | None = Field(
        default=None, description="For post: structured data for a data or figure post.")
    attachment: dict | None = Field(default=None, description=(
        "For post: an optional recorded attachment {name, store, sha256?, commit?, tree?, from?, source_version?}."))
    request_id: str = Field(default="", description="For post: an optional idempotency key.")
    after: str = Field(default="", description="For read: return only posts after this post id.")


class HaskapBoardObservation(Observation):
    pass


class BoardExecutor(ToolExecutor[HaskapBoardAction, HaskapBoardObservation]):
    def __init__(self, run_dir: str, slot: str) -> None:
        self.run_dir, self.slot = Path(run_dir), slot

    def __call__(self, action: HaskapBoardAction, conversation=None) -> HaskapBoardObservation:
        if action.command == "post":
            made = board.post(self.run_dir, author=self.slot, step=self.slot, kind=action.artifact_kind,
                              text=action.text, data=action.data, attachment=action.attachment,
                              request_id=action.request_id)
            return HaskapBoardObservation.from_text(text="Posted on the shared board:\n"
                                                    + _render([made]))
        rows = board.listing(self.run_dir)
        if action.after:
            ids = [r["id"] for r in rows]
            rows = rows[ids.index(action.after) + 1:] if action.after in ids else []
        return HaskapBoardObservation.from_text(text=_render(rows) if rows else "The shared board is empty.")


def _render(rows: list[dict]) -> str:
    import json

    return "\n\n".join(json.dumps({k: r.get(k) for k in (
        "id", "at", "author", "step", "kind", "text", "data", "artifact")}, sort_keys=True,
        default=str) for r in rows)


class HaskapBoardTool(ToolDefinition[HaskapBoardAction, HaskapBoardObservation]):
    name = TOOL_NAME

    @classmethod
    def create(cls, conv_state, run_dir: str = "", slot: str = "", **_params) -> Sequence[ToolDefinition]:
        if not run_dir or not slot:
            raise ValueError("shared_board needs its run directory and agent slot")
        return [cls(description="Post typed artifacts and read the run's shared board. Every post is recorded.",
                    action_type=HaskapBoardAction, observation_type=HaskapBoardObservation,
                    annotations=ToolAnnotations(title=TOOL_NAME, readOnlyHint=False,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    executor=BoardExecutor(run_dir, slot))]


register_tool(BOARD_TOOL, HaskapBoardTool)
