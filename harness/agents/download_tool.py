# harness/agents/download_tool.py
# Purpose: The download tool: fetches a vetted URL into a run and returns provenance only.
# Used by: harness.agents.roles and the OpenHands SDK registry.

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

from openhands.sdk.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

from harness.record import downloads
from harness.runtime import terminal_net

DOWNLOAD_TOOL = "HaskapDownloadTool"
TOOL_NAME = "download"

_DESCRIPTION = """Download one public HTTP(S) URL into this run.

Registry-only network mode reaches only the terminal's allowed registry hosts and ports;
open mode reaches public addresses. Every redirect is vetted again. The answer contains
only the download id, path and provenance metadata, never the downloaded page text. A
valid cached copy is reused without network access."""


class HaskapDownloadAction(Action):
    url: str = Field(description="The public HTTP(S) URL to download.", min_length=1,
                     max_length=8192)


class HaskapDownloadObservation(Observation):
    pass


class DownloadExecutor(ToolExecutor[HaskapDownloadAction, HaskapDownloadObservation]):
    def __init__(self, run_dir: str, slot: str, mode: str = terminal_net.REGISTRIES,
                 approval: Callable | None = None, checker: Callable | None = None,
                 interrupts: str = "") -> None:
        self.run_dir, self.slot, self.mode = Path(run_dir), slot, mode
        self.approval, self.checker = approval, checker
        self.interrupts = interrupts

    def __call__(self, action: HaskapDownloadAction, conversation=None) -> HaskapDownloadObservation:
        try:
            record = downloads.download(
                self.run_dir, action.url, slot=self.slot, mode=self.mode,
                approval=self.approval, checker=self.checker, interrupts=self.interrupts)
        except downloads.DownloadError as exc:
            return HaskapDownloadObservation.from_text(text=str(exc), is_error=True)
        return HaskapDownloadObservation.from_text(text=json.dumps(record, sort_keys=True))


class HaskapDownloadTool(ToolDefinition[HaskapDownloadAction, HaskapDownloadObservation]):
    name = TOOL_NAME

    @classmethod
    def create(cls, conv_state, run_dir: str = "", slot: str = "",
               mode: str = terminal_net.REGISTRIES, approval: Callable | None = None,
               checker: Callable | None = None, interrupts: str = "", **_params) -> Sequence[ToolDefinition]:
        if not run_dir or not slot:
            raise ValueError("download needs its run directory and agent slot")
        if mode not in (terminal_net.REGISTRIES, terminal_net.OPEN):
            raise ValueError("download needs registries or open network mode")
        from harness.runtime import download_scope

        bound = download_scope.callbacks(run_dir, slot)
        approval = approval or bound.get("approval")
        checker = checker or bound.get("checker")
        return [cls(description=_DESCRIPTION, action_type=HaskapDownloadAction,
                    observation_type=HaskapDownloadObservation,
                    annotations=ToolAnnotations(title=TOOL_NAME, readOnlyHint=False,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=True),
                    executor=DownloadExecutor(run_dir, slot, mode, approval, checker, interrupts))]


register_tool(DOWNLOAD_TOOL, HaskapDownloadTool)
