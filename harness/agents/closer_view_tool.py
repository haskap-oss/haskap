# harness/agents/closer_view_tool.py
# Purpose: The visual inspector's tool: a closer view of a region of a screenshot tile.
# Used by: scripts.plan_probe, harness.agents.roles.
#
# Tiles are captured at inspection.CAPTURE_SCALE times the resolution they are
# sent at. A closer view cuts the region the inspector names from that capture,
# so it shows detail the tile did not. It opens no browser and reads no files but
# the run's own screenshots. At most `limit` closer views per inspection; each
# one is recorded in closer_views.json beside the screenshots.

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Sequence
from pathlib import Path

from openhands.sdk.llm import ImageContent, TextContent
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

from harness.specialists import inspection

CLOSER_VIEW_TOOL = "HaskapCloserViewTool"

_DESCRIPTION = """Look closer at part of a tile you were shown.

Name the tile and a region of it in the tile's own pixels (x, y, width and
height, as you see the image). You get that region at twice the detail the
tile showed. Use it for small text, icons or edges you cannot make out. Only
tiles can be looked at this way, not the overview; the number of closer views
is limited and each one says how many are left."""


# A region of one tile, in the tile's own pixels.
class HaskapCloserViewAction(Action):
    screenshot: str = Field(description="The id of the tile, for example S3.")
    x: int = Field(description="Left edge of the region, in the tile's pixels.")
    y: int = Field(description="Top edge of the region, in the tile's pixels.")
    width: int = Field(description="Width of the region, in the tile's pixels.")
    height: int = Field(description="Height of the region, in the tile's pixels.")


# The tool's answer: text plus the cut-out region, returned to the model as an image.
class HaskapCloserViewObservation(Observation):
    view_path: str | None = None
    # Whether the view may go to the model (harness.agents.image_gate): the executor
    # sets it on every answer with a view; a text-only answer (a refusal) keeps the
    # default, and the model client's own vision setting still holds.
    images: bool = True

    # Returns the text content followed by the closer view image as a PNG data URL, when its
    # file exists; without images, image_gate.NOTE in its place.
    # Side effects: reads the image file.
    @property
    def to_llm_content(self) -> Sequence[TextContent | ImageContent]:
        from harness.agents import image_gate

        out = list(super().to_llm_content)
        if self.view_path and Path(self.view_path).exists():
            if not self.images:
                return [*out, TextContent(text=image_gate.NOTE)]
            data = base64.b64encode(Path(self.view_path).read_bytes()).decode()
            out.append(ImageContent(image_urls=["data:image/png;base64," + data]))
        return out


# Cuts closer views from the tiles' full-resolution captures, at most `limit` per
# inspection. State: the tiles by id and the views made so far, guarded by a lock.
class CloserViewExecutor(ToolExecutor[HaskapCloserViewAction, HaskapCloserViewObservation]):
    # Inputs: tiles are the inspection's tile records (id, size, capture, scale, page_top,
    # viewport); artifacts is where views and closer_views.json are written.
    def __init__(self, tiles: list[dict], artifacts: str, limit: int) -> None:
        self.tiles = {t["id"]: t for t in tiles}
        self.art, self.limit = Path(artifacts), int(limit)
        self.made: list[dict] = []
        # Whether views may go to the model (image_gate); set by create.
        self.images = False
        self._lock = threading.Lock()

    # Cuts the named region from the tile's capture and returns it as an image.
    # Returns: an observation with the view; an unknown tile, a region outside the tile or a
    #   call past the limit gives an error observation instead.
    # Side effects: writes C<n>-<tile>.png and rewrites closer_views.json in the artifacts
    #   directory.
    def __call__(self, action: HaskapCloserViewAction,
                 conversation=None) -> HaskapCloserViewObservation:
        # Wraps text as an error observation.
        def refuse(text: str) -> HaskapCloserViewObservation:
            return HaskapCloserViewObservation.from_text(text=text, is_error=True)

        with self._lock:
            tile = self.tiles.get(action.screenshot)
            if tile is None:
                return refuse(f"There is no tile {action.screenshot!r}. The tiles are "
                              + ", ".join(sorted(self.tiles)) + ".")
            if len(self.made) >= self.limit:
                return refuse(f"The limit of {self.limit} closer views is reached.")
            box = inspection.region(action.x, action.y, action.width, action.height,
                                    (int(tile["size"][0]), int(tile["size"][1])))
            if isinstance(box, str):
                return refuse(box[0].upper() + box[1:] + ".")
            vid = f"C{len(self.made) + 1}"
            path = self.art / f"{vid}-{action.screenshot}.png"
            size = inspection.closer(Path(tile["capture"]), box, int(tile["scale"]), path)
            x, y, w, h = box
            top = int(tile["page_top"])
            rec = {"id": vid, "of": action.screenshot, "region": [x, y, w, h],
                   "page": [x, top + y, w, h], "size": list(size), "path": str(path),
                   "viewport": tile.get("viewport")}
            self.made.append(rec)
            (self.art / "closer_views.json").write_text(json.dumps(self.made, indent=1))
            left = self.limit - len(self.made)
            return HaskapCloserViewObservation.from_text(
                text=(f"closer view {vid} of {action.screenshot}: x {x}-{x + w}, page y "
                      f"{top + y}-{top + y + h}, shown at {size[0]} by {size[1]} pixels. "
                      f"{left} closer view{'' if left == 1 else 's'} left."),
                view_path=str(path), images=self.images)


# Registers the closer view tool with the SDK.
class HaskapCloserViewTool(ToolDefinition[HaskapCloserViewAction, HaskapCloserViewObservation]):
    # Returns the tool bound to one inspection's tiles; views go to the model only when the
    # agent's model client takes images (image_gate.of_agent_holder).
    # Errors: ValueError without tiles or an artifacts directory.
    @classmethod
    def create(cls, conv_state, tiles: list[dict] | None = None,  # type: ignore[override]
               artifacts: str = "", limit: int = inspection.MAX_CLOSER_VIEWS
               ) -> Sequence[ToolDefinition]:
        if not tiles or not artifacts:
            raise ValueError("a closer view needs the tiles and an artifacts directory")
        from harness.agents import image_gate

        executor = CloserViewExecutor(list(tiles), artifacts, limit)
        executor.images = image_gate.of_agent_holder(conv_state)
        return [cls(description=_DESCRIPTION, action_type=HaskapCloserViewAction,
                    observation_type=HaskapCloserViewObservation, executor=executor)]



register_tool(CLOSER_VIEW_TOOL, HaskapCloserViewTool)
