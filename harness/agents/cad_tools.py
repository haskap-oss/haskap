# harness/agents/cad_tools.py
# Purpose: The CAD tools an agent with the CAD capability holds: run a model's source, export STEP, measure, render.
# Used by: harness.agents.roles (tool_specs, for an agent with the cad_modeling capability), the SDK tool
#   registry (register_tool, at import). tool_specs adds the CAD reference tool
#   (harness.agents.cad_reference_tool).
#
# Each call runs the model's source again, as one new confined process tree (harness.cad.
# confined: no network, writes only where the tool allows, CPU, memory, time and output limits,
# the tree stopped at the end or on an interrupt), and answers from the kernel's exact geometry.
# The source is the agent's own file in its working copy; nothing it prints or writes is
# trusted by Haskap: the CAD check runs the submitted candidate again itself
# (harness.cad.check). Only the export tool writes into the working copy (its own folder
# there, and only for an agent that may edit files); the others write into the call's scratch
# folder. Rendered views go to the model only when its client takes images (image_gate).

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Literal

from openhands.sdk.llm import ImageContent, TextContent
from openhands.sdk.tool import (
    Action,
    Observation,
    Tool,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import BaseModel, Field

from harness.runtime.tool_paths import in_copy

RUN_TOOL, EXPORT_TOOL, MEASURE_TOOL, RENDER_TOOL = (
    "HaskapCadRunTool", "HaskapCadExportTool", "HaskapCadMeasureTool", "HaskapCadRenderTool")
REGISTRY = (RUN_TOOL, EXPORT_TOOL, MEASURE_TOOL, RENDER_TOOL)
DEFAULT_SOURCE = "cad/model.py"
DEFAULT_EXPORT = "cad/export"
# At most this many runs per tool and agent call (a loop of runs is a budget, not a model).
MAX_CALLS = 60

_SOURCE_HELP = ("The model's source: a Python file in your working copy, relative to it or "
                f"absolute inside it (default {DEFAULT_SOURCE}). It uses build123d and ends with PARTS = [part, ...], "
                "each part named with .label = \"...\"; optional PARAMS (dict), UNITS (\"mm\") "
                "and ASSEMBLY = {\"name\": ..., \"parent\": {part: parent}}.")


# One CAD call's settings: the agent's working copy, its scratch folder, whether it may write
# its working copy, and the limits.
class _Place:
    # Inputs: workspace and scratch are folders; can_write lets the export tool write into
    #   the working copy.
    def __init__(self, workspace: str, scratch: str, can_write: bool):
        self.workspace, self.scratch = Path(workspace), Path(scratch)
        self.can_write = bool(can_write)

    # Returns: The source path (relative to the workspace, or absolute inside it) relative to
    #   the workspace, or a refusal sentence (str starting with "!") when it leaves the
    #   workspace (harness.runtime.tool_paths.in_copy), is not a .py file or is missing.
    def source(self, raw: str) -> str:
        raw = (raw or DEFAULT_SOURCE).strip()
        rel = in_copy(self.workspace, raw, what="The source", example=DEFAULT_SOURCE)
        if rel.startswith("!"):
            return rel
        if PurePosixPath(rel).suffix != ".py":
            return (f"!The source must be a .py file inside your working copy, e.g. "
                    f"{DEFAULT_SOURCE} (not {raw!r}).")
        if not (self.workspace / rel).is_file():
            return f"!There is no file {rel} in your working copy."
        return rel


# The shared executor: runs one driver request confined, at most MAX_CALLS times, stoppable
# from another thread (interrupt).
class _CadExecutor(ToolExecutor):
    # Inputs: place is the call's _Place; images says whether views may go to the model.
    def __init__(self, place: _Place, images: bool = False):
        self.place, self.images, self.calls = place, images, 0
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    # Stops a running CAD process tree (the SDK calls it on a conversation interrupt).
    def interrupt(self) -> None:
        self._cancel.set()

    # Stops a running CAD process tree when the agent is closed.
    def close(self) -> None:
        self._cancel.set()

    # Sends one request (harness.cad.confined.request) with the workspace readable and only
    # writable writable.
    # Returns: The driver's answer, or {"ok": False, "error"} when the limit of calls is
    #   reached or the CAD tools are unavailable.
    def ask(self, req: dict, writable: list[Path]) -> dict:
        from harness.cad import confined

        with self._lock:
            if self.calls >= MAX_CALLS:
                return {"ok": False, "error": f"The limit of {MAX_CALLS} CAD runs for this task "
                                              "is reached."}
            self.calls += 1
            self._cancel = threading.Event()
            cancel = self._cancel
        for w in writable:
            w.mkdir(parents=True, exist_ok=True)
        try:
            return confined.request(req, cwd=self.place.workspace, writable=writable,
                                    cancel=cancel)
        except confined.Unavailable as exc:
            return {"ok": False, "error": str(exc)}

    # Returns: A new scratch folder for one call's output.
    def out_dir(self, what: str) -> Path:
        d = self.place.scratch / "cad" / f"{what}-{self.calls + 1}"
        d.mkdir(parents=True, exist_ok=True)
        return d


# Returns: An error observation with text.
def _refuse(cls, text: str):
    return cls.from_text(text=text, is_error=True)


# Returns: The parts of an answer as lines: name, valid, solids, volume, bbox, holes.
def _parts_text(parts: dict) -> list[str]:
    out = []
    for name, f in (parts or {}).items():
        if not isinstance(f, dict):
            continue
        holes = ", ".join(f"d{h['diameter']:g}" for h in f.get("holes") or [])
        out.append(f"- {name}: valid {f.get('valid')}, solids {f.get('solids')}, volume "
                   f"{f.get('volume')} mm3, area {f.get('area')} mm2, bbox {f.get('bbox')}"
                   + (f", holes {holes}" if holes else ""))
    return out


# Returns: The text of a failed answer: the error, its trace's last lines and what the source
#   printed.
def _failure(res: dict) -> str:
    lines = [f"The model did not build: {res.get('error') or 'no answer'}"]
    if res.get("trace"):
        lines += ["Trace (last lines):", *[str(x) for x in res["trace"]][-6:]]
    if res.get("printed"):
        lines += ["It printed:", str(res["printed"])[-2000:]]
    return "\n".join(lines)


# ------------------------------------------------------------------ run

# Runs the model's source.
class HaskapCadRunAction(Action):
    source: str = Field(default=DEFAULT_SOURCE, description=_SOURCE_HELP)


# The tool's answer (text).
class HaskapCadRunObservation(Observation):
    pass


# Runs the source confined and reports each part's exact facts.
class CadRunExecutor(_CadExecutor):
    # Returns: The parts' facts, or why the source did not build.
    def __call__(self, action: HaskapCadRunAction, conversation=None) -> HaskapCadRunObservation:
        rel = self.place.source(action.source)
        if rel.startswith("!"):
            return _refuse(HaskapCadRunObservation, rel[1:])
        res = self.ask({"op": "model", "source": rel}, [self.out_dir("run")])
        if not res.get("ok"):
            return _refuse(HaskapCadRunObservation, _failure(res))
        text = [(f"{rel} built {len(res.get('parts') or {})} part(s) in {res['run']['seconds']} s "
                 f"(units {res.get('units')}, assembly {res.get('name')}):"),
                *_parts_text(res.get("parts")),
                f"Parameters: {json.dumps(res.get('params') or {})}"]
        if res.get("printed"):
            text += ["It printed:", str(res["printed"])[-2000:]]
        return HaskapCadRunObservation.from_text(text="\n".join(text))


_RUN_DESCRIPTION = """Run your CAD model's source and get each part's exact facts.

The source runs in a separate confined process with the CAD kernel (build123d on OCCT/OCP): no
network, CPU, memory and time limits, and it can write nothing in your working copy. You get,
per part: valid solid or not, number of solids, volume, area, bounding box, holes found
(cylindrical faces with the material outside). Run it after every change to the source."""


# Registers the run tool with the SDK.
class HaskapCadRunTool(ToolDefinition[HaskapCadRunAction, HaskapCadRunObservation]):
    # Returns: The tool bound to one agent's working copy and scratch folder.
    @classmethod
    def create(cls, conv_state, workspace: str = "", scratch: str = "",  # type: ignore[override]
               can_write: bool = False) -> Sequence[ToolDefinition]:
        return [cls(description=_RUN_DESCRIPTION, action_type=HaskapCadRunAction,
                    observation_type=HaskapCadRunObservation,
                    executor=CadRunExecutor(_Place(workspace, scratch, can_write)))]


# ------------------------------------------------------------------ export

# Exports the model.
class HaskapCadExportAction(Action):
    source: str = Field(default=DEFAULT_SOURCE, description=_SOURCE_HELP)
    folder: str = Field(default=DEFAULT_EXPORT, description=(
        "Where in your working copy the files go (relative to it or absolute inside it; "
        "replaced on each export)."))


# The tool's answer (text).
class HaskapCadExportObservation(Observation):
    pass


# Writes the exports into the working copy.
class CadExportExecutor(_CadExecutor):
    # Returns: The files written with their sha256, or why not.
    def __call__(self, action: HaskapCadExportAction,
                 conversation=None) -> HaskapCadExportObservation:
        if not self.place.can_write:
            return _refuse(HaskapCadExportObservation, "You may not change files in this step, "
                           "so you cannot export into the working copy.")
        rel = self.place.source(action.source)
        if rel.startswith("!"):
            return _refuse(HaskapCadExportObservation, rel[1:])
        raw = (action.folder or DEFAULT_EXPORT).strip()
        got = in_copy(self.place.workspace, raw, what="The export folder", example=DEFAULT_EXPORT)
        if got.startswith("!"):
            return _refuse(HaskapCadExportObservation, got[1:])
        folder = PurePosixPath(got)
        if not folder.parts or folder.parts[0] == ".git":
            return _refuse(HaskapCadExportObservation, "The export folder must be a folder "
                           f"inside your working copy, not its root or .git, e.g. {DEFAULT_EXPORT} "
                           f"(not {raw!r}).")
        target = self.place.workspace / folder
        why = _replaceable(target, PurePosixPath(rel), folder)
        if why:
            return _refuse(HaskapCadExportObservation, why)
        import shutil

        # Replaced whole: files from an earlier export never stay beside new ones.
        shutil.rmtree(target, ignore_errors=True)
        res = self.ask({"op": "export", "source": rel, "out": str(target)}, [target])
        if not res.get("ok"):
            return _refuse(HaskapCadExportObservation, _failure(res))
        files = [f"- {folder}/{f['path']} ({f['kind']}, {f['bytes']} bytes, sha256 "
                 f"{f['sha256'][:16]})" for f in res.get("files") or []]
        return HaskapCadExportObservation.from_text(text="\n".join([
            f"Exported {len(res.get('parts') or {})} part(s) from {rel} into {folder}:", *files,
            ("assembly.step holds every part as a named body; the hierarchy and units are in "
             "assembly.json (STEP keeps no construction history). Commit these files with the "
             "source.")]))


# Returns: Why the export folder may not be replaced ("" when it may): it holds the source, is
#   a file, or holds files an earlier export did not make (no assembly.json of ours).
def _replaceable(target: Path, source: PurePosixPath, folder: PurePosixPath) -> str:
    if source.is_relative_to(folder):
        return f"{folder} holds the source {source}; export into a folder of its own."
    if target.exists() and not target.is_dir():
        return f"{folder} is a file, not a folder."
    if target.is_dir() and any(target.iterdir()):
        try:
            made = json.loads((target / "assembly.json").read_text()).get("format", "")
        except (OSError, ValueError, AttributeError):
            made = ""
        if not str(made).startswith("haskap-cad-assembly/"):
            return (f"{folder} already holds files that no export made; export into an empty "
                    "folder or the one an earlier export wrote.")
    return ""


_EXPORT_DESCRIPTION = """Export your CAD model into your working copy.

Runs the source (confined, as cad_run does) and writes, into the folder you name: one STEP
file per part (parts/<name>.step), all parts as named bodies in assembly.step,
assembly.json (parts, parent, transform, units, the source's sha256), and a parameter-linked
engineering drawing as drawing.svg and drawing.pdf. STEP is the only interchange model format.
The folder is replaced whole."""


# Registers the export tool with the SDK.
class HaskapCadExportTool(ToolDefinition[HaskapCadExportAction, HaskapCadExportObservation]):
    # Returns: The tool bound to one agent's working copy and scratch folder.
    @classmethod
    def create(cls, conv_state, workspace: str = "", scratch: str = "",  # type: ignore[override]
               can_write: bool = False) -> Sequence[ToolDefinition]:
        return [cls(description=_EXPORT_DESCRIPTION, action_type=HaskapCadExportAction,
                    observation_type=HaskapCadExportObservation,
                    executor=CadExportExecutor(_Place(workspace, scratch, can_write)))]


# ------------------------------------------------------------------ measure

# One geometry query.
class CadQuery(BaseModel):
    q: Literal["volume", "area", "bbox", "local", "solids", "valid", "mass", "radii", "holes",
               "faces", "distance", "overlap", "raycast"] = Field(description=(
                   "volume, area, bbox, local (extents in the part's own coordinates: the frame "
                   "ASSEMBLY['frame'] declares for it, else its minimal oriented box), solids, "
                   "valid, mass (volume, area, centre), radii (of circular edges), holes (each "
                   "separate hole, with its axis and span), faces (index, type, area, radius): "
                   "of `part`. "
                   "distance (minimum) and overlap (shared volume): between `part` and `other`. "
                   "raycast: hits of the ray from `origin` along `direction` (of `part`, or of "
                   "the whole model)."))
    part: str = Field(default="", description="The part's name.")
    other: str = Field(default="", description="The other part, for distance and overlap.")
    origin: list[float] = Field(default_factory=list, description="Ray origin [x, y, z].")
    direction: list[float] = Field(default_factory=list, description="Ray direction [x, y, z].")


# Measures the model.
class HaskapCadMeasureAction(Action):
    source: str = Field(default=DEFAULT_SOURCE, description=_SOURCE_HELP)
    queries: list[CadQuery] = Field(description="Up to 40 queries.", max_length=40)


# The tool's answer (text).
class HaskapCadMeasureObservation(Observation):
    pass


# Answers geometry queries from the kernel.
class CadMeasureExecutor(_CadExecutor):
    # Returns: One line per query with its value or error.
    def __call__(self, action: HaskapCadMeasureAction,
                 conversation=None) -> HaskapCadMeasureObservation:
        rel = self.place.source(action.source)
        if rel.startswith("!"):
            return _refuse(HaskapCadMeasureObservation, rel[1:])
        res = self.ask({"op": "measure", "source": rel,
                        "queries": [q.model_dump() for q in action.queries]},
                       [self.out_dir("measure")])
        if not res.get("ok"):
            return _refuse(HaskapCadMeasureObservation, _failure(res))
        lines = [f"Measured {rel} (parts: {', '.join(res.get('parts') or [])}; mm):"]
        for a in res.get("answers") or []:
            what = a.get("q") + (f" {a['part']}" if a.get("part") else "") \
                + (f" to {a['other']}" if a.get("other") else "")
            lines.append(f"- {what}: " + (f"ERROR {a['error']}" if "error" in a
                                          else json.dumps(a.get("value"))[:3000]))
        return HaskapCadMeasureObservation.from_text(text="\n".join(lines))


_MEASURE_DESCRIPTION = """Measure your CAD model exactly (the kernel's geometry, never a picture).

Runs the source (confined) and answers each query: volume, area, bounding box, solid count,
validity, mass properties, circular edge radii, holes, faces; the minimum distance and the
shared volume between two parts; and ray casts (exact face hits). Use it to check dimensions,
clearances and features against the task before you export."""


# Registers the measure tool with the SDK.
class HaskapCadMeasureTool(ToolDefinition[HaskapCadMeasureAction, HaskapCadMeasureObservation]):
    # Returns: The tool bound to one agent's working copy and scratch folder.
    @classmethod
    def create(cls, conv_state, workspace: str = "", scratch: str = "",  # type: ignore[override]
               can_write: bool = False) -> Sequence[ToolDefinition]:
        return [cls(description=_MEASURE_DESCRIPTION, action_type=HaskapCadMeasureAction,
                    observation_type=HaskapCadMeasureObservation,
                    executor=CadMeasureExecutor(_Place(workspace, scratch, can_write)))]


# ------------------------------------------------------------------ render

# Renders views of the model.
class HaskapCadRenderAction(Action):
    source: str = Field(default=DEFAULT_SOURCE, description=_SOURCE_HELP)
    views: list[Literal["iso", "front", "back", "left", "right", "top", "bottom"]] = Field(
        default_factory=lambda: ["iso", "front", "top", "right"], max_length=7,
        description="Standard views, orthographic, Z up.")
    section: bool = Field(default=True, description="Add a section view.")
    section_point: list[float] = Field(default_factory=list, description=(
        "A point of the section plane [x, y, z] (default: the model's centre)."))
    section_normal: list[float] = Field(default_factory=list, description=(
        "The section plane's normal [x, y, z] (default: [0, 1, 0])."))


# The tool's answer: text plus the rendered images.
class HaskapCadRenderObservation(Observation):
    view_paths: list[str] = Field(default_factory=list)
    images: bool = False

    # Returns: The text, then each view as a PNG (image_gate.NOTE in its place when the model
    #   takes no images).
    @property
    def to_llm_content(self) -> Sequence[TextContent | ImageContent]:
        from harness.agents import image_gate

        out = list(super().to_llm_content)
        for p in self.view_paths:
            if not Path(p).is_file():
                continue
            if not self.images:
                out.append(TextContent(text=image_gate.NOTE))
                continue
            data = base64.b64encode(Path(p).read_bytes()).decode()
            out.append(ImageContent(image_urls=["data:image/png;base64," + data]))
        return out


# Renders views from the model's geometry (the kernel's CPU renderer).
class CadRenderExecutor(_CadExecutor):
    # Returns: The views as images with a line each, or why not.
    def __call__(self, action: HaskapCadRenderAction,
                 conversation=None) -> HaskapCadRenderObservation:
        rel = self.place.source(action.source)
        if rel.startswith("!"):
            return _refuse(HaskapCadRenderObservation, rel[1:])
        section: bool | dict = bool(action.section)
        if action.section and (action.section_point or action.section_normal):
            section = {"point": action.section_point[:3] or None,
                       "normal": action.section_normal[:3] or None}
        out = self.out_dir("render")
        res = self.ask({"op": "render", "source": rel, "out": str(out),
                        "views": list(dict.fromkeys(action.views)), "section": section}, [out])
        if not res.get("ok"):
            return _refuse(HaskapCadRenderObservation, _failure(res))
        views = res.get("views") or []
        lines = [f"Rendered from {rel}'s geometry (orthographic, Z up): "
                 + ", ".join(v["name"] for v in views)]
        sec = next((v for v in views if v.get("plane")), None)
        if sec:
            lines.append(f"Section plane: point {sec['plane']['point']}, normal "
                         f"{sec['plane']['normal']}.")
        return HaskapCadRenderObservation.from_text(
            text="\n".join(lines), view_paths=[v["path"] for v in views], images=self.images)


_RENDER_DESCRIPTION = """Render pictures of your CAD model from its geometry.

Runs the source (confined) and renders standard views (orthographic, Z up) and, by default, a
section through the model's centre (or the plane you give). Pictures are for looking; take
dimensions with cad_measure, never from a picture."""


# Registers the render tool with the SDK.
class HaskapCadRenderTool(ToolDefinition[HaskapCadRenderAction, HaskapCadRenderObservation]):
    # Returns: The tool bound to one agent's working copy and scratch folder; views go to the
    #   model only when its client takes images.
    @classmethod
    def create(cls, conv_state, workspace: str = "", scratch: str = "",  # type: ignore[override]
               can_write: bool = False) -> Sequence[ToolDefinition]:
        from harness.agents import image_gate

        executor = CadRenderExecutor(_Place(workspace, scratch, can_write),
                                     images=image_gate.of_agent_holder(conv_state))
        return [cls(description=_RENDER_DESCRIPTION, action_type=HaskapCadRenderAction,
                    observation_type=HaskapCadRenderObservation, executor=executor)]


for _name, _cls in ((RUN_TOOL, HaskapCadRunTool), (EXPORT_TOOL, HaskapCadExportTool),
                    (MEASURE_TOOL, HaskapCadMeasureTool), (RENDER_TOOL, HaskapCadRenderTool)):
    register_tool(_name, _cls)


# Returns: The SDK tool specs of the CAD tools for one agent: its working copy, its scratch
#   folder and whether it may write the working copy (the export tool), and the CAD reference
#   tool (harness.agents.cad_reference_tool) when the reference is built. [] when the CAD tools
#   are not installed here (a step that needs them is refused before it starts).
def tool_specs(*, workspace: Path | str, scratch: Path | str, can_write: bool) -> list:
    from harness.agents.cad_reference_tool import REFERENCE_TOOL
    from harness.agents.roles import sdk
    from harness.cad import reference, runtime

    if runtime.find() is None:
        return []
    params = {"workspace": str(workspace), "scratch": str(scratch), "can_write": bool(can_write)}
    # Through roles.sdk, the factory that checks each SDK model's fields as it is built.
    specs = [sdk(Tool, name=n, params=dict(params)) for n in REGISTRY]
    if reference.find() is not None:
        specs.append(sdk(Tool, name=REFERENCE_TOOL))
    return specs
