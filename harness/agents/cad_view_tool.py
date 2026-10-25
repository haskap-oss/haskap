# harness/agents/cad_view_tool.py
# Purpose: The CAD Reviewer's bounded 3D tool: views, parts, sections, picking and exact measurements of the submitted model.
# Used by: harness.agents.roles (CAD_VIEW_TOOL for a visual CAD review); the OpenHands SDK tool
#   registry through register_tool.
#
# One tool, one operation per call. It shows the candidate's exported model, as the CAD check
# bound it (harness.cad.check.bound), in a headless three-cad-viewer
# (harness.specialists.cad_viewer) and answers every change of view with a new picture, so the
# reviewer chooses the views it needs. Measurements and picking come from the CAD kernel's exact
# geometry, never from pixels. The tool changes only what is shown; it has no operation that
# writes the model, its exports or Haskap's evidence. The export is copied before the kernel
# reads it and the copy's digest is checked against the record, so everything the tool says is
# about those exact bytes. Captures and the measurements made are written into the reviewer's
# own findings folder (CAPTURES, which harness.ui.cad_model reads), bound to the candidate (id,
# commit, tree) and the export's digest. A model client that is not sent images gets every call
# refused: a text-only model cannot do a visual review with this tool.

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from openhands.sdk.llm import ImageContent, TextContent
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

CAD_VIEW_TOOL = "HaskapCadViewTool"
# The record of captures in the findings folder, and the folder of pictures.
CAPTURES = "cad-views.json"
VIEWS_DIR = "cad-views"
RECORD_FORMAT = "haskap-cad-review-views/1"
# Defaults and ceilings of one review.
MAX_CALLS, MAX_CAPTURES = 40, 12
CALLS_CEILING, CAPTURES_CEILING = 80, 24
SIZE = (960, 720)
OPS = ("view", "frame", "parts", "show", "section", "pick", "measure", "checks", "check", "capture")
NO_IMAGES = ("This tool is for a visual review, and this model is not sent images, so it cannot "
             "look at the model. Nothing was done. Say that the model cannot be verified visually "
             "with this model (verdict cannot_verify).")

_DESCRIPTION = """Look at the submitted CAD model in a 3D viewer and measure it exactly.

One operation per call. Every operation that changes the view answers with a new
picture of it: choose the views you need to compare the model with the
requirements. Measurements come from the CAD kernel's exact geometry, never from
the picture. You cannot change the model.

* view: view = iso, front, rear, left, right, top or bottom (whole model in view).
  Optional: azimuth and elevation (degrees) turn the camera around its target,
  zoom multiplies the zoom (2 = twice as large), pan = [dx, dy] moves the view by
  fractions of its width and height, target = [x, y, z] looks at that point (mm).
* frame: fit one part in view (part), or the whole model (no part).
* parts: list the parts with their exact volume, bounding box and validity.
* show: mode isolate, hide or show for parts = [names]; mode all shows every part.
* section: cut the view with a plane: axis x, y or z (or normal [a, b, c]) and
  at (mm); the side where the coordinate is larger than at is removed. off = true
  removes the cut.
* pick: x, y in the picture's pixels: the exact part, face (reference part/f<n>),
  point and normal there.
* measure: what = distance (a, b), radius (a face or edge: part/f<n>, part/e<n>),
  bbox, volume or area (a). a and b are a part name or part/f<n>.
* checks: the CAD check's results for this candidate. check: run one by id.
* capture: keep the current picture as evidence for your findings (name, note);
  cite its id (V1, V2, ...) in your findings.

Calls and captures are limited; each answer says how many are left."""


# One call: op plus the fields that op uses.
class HaskapCadViewAction(Action):
    op: Literal[OPS] = Field(description="The operation.")  # type: ignore[valid-type]
    view: str | None = Field(default=None, description="view: iso, front, rear, left, right, top "
                                                       "or bottom.")
    azimuth: float | None = Field(default=None, description="view: turn around the up axis, degrees.")
    elevation: float | None = Field(default=None, description="view: turn up or down, degrees.")
    zoom: float | None = Field(default=None, description="view: zoom factor (2 = twice as large).")
    pan: list[float] | None = Field(default=None, description="view: [dx, dy], fractions of the "
                                                              "view's width and height.")
    target: list[float] | None = Field(default=None, description="view: [x, y, z] in mm to look at.")
    part: str | None = Field(default=None, description="frame: the part to fit; none = all.")
    parts: list[str] | None = Field(default=None, description="show: the part names.")
    mode: str | None = Field(default=None, description="show: isolate, hide, show or all.")
    axis: str | None = Field(default=None, description="section: x, y or z.")
    normal: list[float] | None = Field(default=None, description="section: the plane's normal.")
    at: float | None = Field(default=None, description="section: the plane's position, mm.")
    off: bool | None = Field(default=None, description="section: true removes the cut.")
    x: int | None = Field(default=None, description="pick: pixels from the picture's left edge.")
    y: int | None = Field(default=None, description="pick: pixels from the picture's top edge.")
    what: str | None = Field(default=None, description="measure: distance, radius, bbox, volume "
                                                       "or area.")
    a: str | None = Field(default=None, description="measure: a part name, part/f<n> or part/e<n>.")
    b: str | None = Field(default=None, description="measure: the second reference (distance).")
    id: str | None = Field(default=None, description="check: the check's id (from checks).")
    name: str | None = Field(default=None, description="capture: a short name for the view.")
    note: str | None = Field(default=None, description="capture: what the view shows, briefly.")


# The tool's answer: text and, for a view, one picture returned to the model as an image.
class HaskapCadViewObservation(Observation):
    view_path: str | None = None
    # Whether the picture may go to the model (harness.agents.image_gate).
    images: bool = True

    # Returns the text followed by the picture as a PNG data URL when its file exists; without
    # images, image_gate.NOTE in its place.
    # Side effects: reads the picture file.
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


# Returns the tool's parameters for a review of the model the CAD check bound to candidate in a
# run, or None when the run has no such record (none, one of another candidate or tree, one
# whose files changed since the check, or one without an exact model export).
# Inputs: run_dir is the run's records folder; candidate {"id", "commit", "tree"}; artifacts is
#   the reviewer's own findings folder.
def review_params(run_dir: Path | str, candidate: dict, artifacts: Path | str,
                  max_calls: int = MAX_CALLS, max_captures: int = MAX_CAPTURES,
                  size=SIZE) -> dict | None:
    from harness.specialists import cad_viewer as cv

    rec = cv.bound_record(Path(run_dir), candidate)
    if rec is None or not cv.model_export(rec)[0]:
        return None
    return {"candidate": {k: str(candidate.get(k) or "") for k in ("id", "commit", "tree")},
            "run": str(run_dir), "artifacts": str(artifacts),
            "max_calls": int(max_calls), "max_captures": int(max_captures), "size": list(size)}


# Runs the tool's calls for one review: one viewer and one kernel, opened on first use, closed
# with the conversation. State: the calls and captures made, under a lock.
class CadViewExecutor(ToolExecutor[HaskapCadViewAction, HaskapCadViewObservation]):
    # Inputs: review as review_params gives it.
    def __init__(self, review: dict) -> None:
        self.cand = dict(review.get("candidate") or {})
        self.run = Path(str(review.get("run") or ""))
        self.art = Path(str(review.get("artifacts") or ""))
        self.max_calls = max(1, min(int(review.get("max_calls") or MAX_CALLS), CALLS_CEILING))
        self.max_captures = max(0, min(int(review.get("max_captures") or MAX_CAPTURES),
                                       CAPTURES_CEILING))
        self.size = tuple(review.get("size") or SIZE)
        # Whether pictures may go to the model (image_gate); set by create.
        self.images = False
        self.calls = 0
        self.captures: list[dict] = []
        self.measured: list[dict] = []
        self.renders = 0
        self.review = None
        self.digest = ""
        self.last: dict = {}
        self._failed = ""
        self._lock = threading.Lock()

    # Opens the review (cad_viewer.open_bound): the bound export, copied and its digest checked.
    # Returns: the cad_viewer.Review, or None when it cannot start (self._failed says why).
    def _open(self):
        from harness.specialists import cad_viewer

        if self.review is None and not self._failed:
            review, said = cad_viewer.open_bound(self.run, self.cand, self.size)
            if review is None:
                self._failed = said
            else:
                self.review, self.digest = review, said
        return self.review

    # Wraps text as an error observation.
    def _refuse(self, text: str) -> HaskapCadViewObservation:
        return HaskapCadViewObservation.from_text(text=text, is_error=True)

    # Copies a viewer picture into the findings folder on a white ground, with a cross at mark.
    # Returns: its path.
    def _keep(self, picture: str, stem: str, mark: tuple[int, int] | None = None) -> Path:
        from PIL import Image, ImageDraw

        out = self.art / VIEWS_DIR
        out.mkdir(parents=True, exist_ok=True)
        im = Image.open(picture).convert("RGBA")
        ground = Image.new("RGBA", im.size, (255, 255, 255, 255))
        ground.alpha_composite(im)
        pic = ground.convert("RGB")
        if mark is not None:
            d, (x, y) = ImageDraw.Draw(pic), mark
            for w, c in ((5, (255, 255, 255)), (2, (200, 0, 160))):
                d.line([(x - 12, y), (x + 12, y)], fill=c, width=w)
                d.line([(x, y - 12), (x, y + 12)], fill=c, width=w)
        path = out / f"{stem}.png"
        pic.save(path, "PNG")
        return path

    # Says how many calls (and, with captures, captures) are left.
    def _left(self, captures: bool = False) -> str:
        n = self.max_calls - self.calls
        text = f"{n} call{'' if n == 1 else 's'} left"
        if captures:
            c = self.max_captures - len(self.captures)
            text += f", {c} capture{'' if c == 1 else 's'} left"
        return text + "."

    # Describes what is shown: parts shown and hidden, the section.
    @staticmethod
    def _shown(state: dict) -> str:
        shown = state.get("shown") or {}
        on = [n for n, v in shown.items() if v]
        off = [n for n, v in shown.items() if not v]
        sec = state.get("section")
        return ("Shown: " + (", ".join(on) or "nothing") + (f"; hidden: {', '.join(off)}" if off else "")
                + (f". Section: kept where {_plane(sec)}" if sec else "") + ".")

    # A viewer call that answers with a new picture.
    # Returns: the observation with the picture, or an error observation.
    def _view(self, steps: list[tuple], said: str, mark=None) -> HaskapCadViewObservation:
        got: dict = {}
        for fn, *args in steps:
            got = self.review.call(fn, *args, picture=False)
            if not got.get("ok"):
                return self._refuse(f"{fn}: {got.get('error')}")
        got = self.review.viewer_worker().request({"op": "picture"})
        if not got.get("ok"):
            return self._refuse(str(got.get("error")))
        self.last = got.get("state") or {}
        self.renders += 1
        path = self._keep(got["picture"], f"R{self.renders:03d}", mark)
        return HaskapCadViewObservation.from_text(
            text=f"{said} {self._shown(self.last)} Picture {self.size[0]} by {self.size[1]} "
                 f"pixels. {self._left()}", view_path=str(path), images=self.images)

    # Runs one call under the lock.
    # Returns: the observation; a refusal for a model without images, past the call limit, or
    #   for a call the viewer or kernel refused.
    # Side effects: opens the review on first use; writes pictures and captures into the
    #   findings folder.
    def __call__(self, action: HaskapCadViewAction, conversation=None) -> HaskapCadViewObservation:
        from harness.specialists.cad_viewer import ViewerError

        with self._lock:
            if not self.images:
                return self._refuse(NO_IMAGES)
            if self.calls >= self.max_calls:
                return self._refuse(f"The limit of {self.max_calls} calls of this tool is reached. "
                                    "Give your findings with the evidence you have.")
            self.calls += 1
            try:
                if self._open() is None:
                    return self._refuse(f"The model cannot be shown: {self._failed}.")
                return self._do(action)
            except ViewerError as exc:
                return self._refuse(f"The viewer could not do that: {exc}.")

    # Carries out one operation (the lock is held and the review is open).
    def _do(self, a: HaskapCadViewAction) -> HaskapCadViewObservation:
        op = a.op
        if op == "view":
            steps: list[tuple] = []
            if a.view:
                steps.append(("view", a.view))
            if a.azimuth or a.elevation:
                steps.append(("orbit", float(a.azimuth or 0), float(a.elevation or 0)))
            if a.target:
                if len(a.target) != 3:
                    return self._refuse("target needs [x, y, z] in mm.")
                steps.append(("target", [float(v) for v in a.target]))
            if a.zoom:
                if not 0.05 <= float(a.zoom) <= 50:
                    return self._refuse("zoom must be between 0.05 and 50.")
                steps.append(("zoom", float(a.zoom)))
            if a.pan:
                if len(a.pan) != 2:
                    return self._refuse("pan needs [dx, dy], fractions of the view.")
                steps.append(("pan", float(a.pan[0]), float(a.pan[1])))
            if not steps:
                return self._refuse("view needs a view, or azimuth, elevation, zoom, pan or target.")
            return self._view(steps, "View changed.")
        if op == "frame":
            return self._view([("frame", a.part or "")],
                              f"Framed {a.part}." if a.part else "Framed the whole model.")
        if op == "show":
            mode = a.mode or ""
            if mode not in ("isolate", "hide", "show", "all"):
                return self._refuse("show needs mode isolate, hide, show or all.")
            if mode != "all" and not a.parts:
                return self._refuse(f"show {mode} needs parts = [names].")
            return self._view([("show", mode, list(a.parts or []))], f"Parts: {mode}.")
        if op == "section":
            if a.off:
                return self._view([("section", None, 0)], "Section removed.")
            n = ({"x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}.get((a.axis or "").lower())
                 or (list(map(float, a.normal)) if a.normal and len(a.normal) == 3 else None))
            if n is None or a.at is None or not any(n):
                return self._refuse("section needs axis x, y or z (or normal [a, b, c]) and at "
                                    "(mm), or off = true.")
            return self._view([("section", n, float(a.at))], "Section set.")
        if op == "parts":
            got = self.review.ask({"op": "parts"})
            if not got.get("ok"):
                return self._refuse(str(got.get("error")))
            lines = [f"{p['name']}: {'valid' if p['valid'] else 'NOT valid'} solid"
                     f"{'' if p['solids'] == 1 else ' x' + str(p['solids'])}, volume {p['volume']} mm3, "
                     f"bounding box {p['bbox']['min']} to {p['bbox']['max']} mm, {p['faces']} faces "
                     f"(f0..f{p['faces'] - 1}), {p['edges']} edges" for p in got["parts"]]
            return HaskapCadViewObservation.from_text(
                text="Parts (exact, from the kernel):\n" + "\n".join(lines) + "\n" + self._left())
        if op == "pick":
            if a.x is None or a.y is None:
                return self._refuse("pick needs x and y in the picture's pixels.")
            if not (0 <= a.x < self.size[0] and 0 <= a.y < self.size[1]):
                return self._refuse(f"x and y must lie in the picture: 0..{self.size[0] - 1} and "
                                    f"0..{self.size[1] - 1}.")
            ray = self.review.call("ray", a.x, a.y)
            if not ray.get("ok"):
                return self._refuse(str(ray.get("error")))
            state = ray.get("state") or {}
            shown = [n for n, v in (state.get("shown") or {}).items() if v]
            sec = state.get("section")
            hit = self.review.ask({"op": "raycast", **ray["result"], "parts": shown,
                                   "clip": [sec] if sec else []})
            if not hit.get("ok"):
                return self._refuse(str(hit.get("error")))
            if not hit.get("hit"):
                said = f"Nothing of the shown parts is at ({a.x}, {a.y})."
            elif hit["face"] < 0:
                said = (f"At ({a.x}, {a.y}): the section cut of {hit['part']}, point {hit['point']} mm.")
            else:
                said = (f"At ({a.x}, {a.y}): {hit['ref']} (part {hit['part']}, face {hit['face']}, "
                        f"a {hit['face_type']} face"
                        + (f", radius {hit['radius']} mm" if "radius" in hit else "")
                        + f"), point {hit['point']} mm, normal {hit['normal']}.")
            return self._view([], said + " Exact, from the kernel; the cross marks the point.",
                              mark=(a.x, a.y))
        if op == "measure":
            got = self.review.ask({"op": "measure", "what": a.what or "", "a": a.a or "",
                                   "b": a.b or ""})
            if not got.get("ok"):
                return self._refuse(f"measure: {got.get('error')}")
            detail = got.get("detail")
            self._save(measured={k: got.get(k) for k in ("what", "of", "value", "units", "detail")})
            return HaskapCadViewObservation.from_text(
                text=f"{got['what']} of {' and '.join(got['of'])}: {got['value']} {got['units']} "
                     f"(exact, from the kernel{'; ' + json.dumps(detail) if isinstance(detail, dict) else ''}). "
                     + self._left())
        if op in ("checks", "check"):
            return self._checks(a)
        if op == "capture":
            return self._capture(a)
        return self._refuse(f"no operation {op!r}")

    # Lists the CAD check's results for this candidate and the checks that can run again here, or
    # runs one of those on the export (in the kernel).
    def _checks(self, a: HaskapCadViewAction) -> HaskapCadViewObservation:
        if a.op == "checks":
            from harness.specialists import cad_viewer

            rec = cad_viewer.bound_record(self.run, self.cand) or {}
            lines = [f"Haskap's CAD check of this candidate: {rec.get('state') or 'no result'}."]
            for c in rec.get("checks") or []:
                ok = c.get("ok")
                lines.append(f"- {c.get('id')}: {'passed' if ok else 'failed' if ok is False else 'no result'}"
                             + (f" ({c.get('label')})" if c.get("label") else "")
                             + (f": {c.get('detail')}" if c.get("detail") else ""))
            for k, v in (rec.get("criteria") or {}).items():
                lines.append(f"- criterion {k}: {v.get('result')}" + (f": {v.get('detail')}" if v.get("detail") else ""))
            got = self.review.ask({"op": "checks"})
            if got.get("ok"):
                lines.append("Checks you can run again on the export (op check, id): "
                             + "; ".join(f"{k}: {v}" for k, v in got["checks"].items()) + ".")
            return HaskapCadViewObservation.from_text(text="\n".join(lines) + "\n" + self._left())
        if not a.id:
            return self._refuse("check needs the id of a check (from checks).")
        got = self.review.ask({"op": "check", "id": a.id})
        if not got.get("ok"):
            return self._refuse(f"check {a.id}: {got.get('error')}")
        r = got["result"]
        return HaskapCadViewObservation.from_text(
            text=f"Check {r['id']} ({r['label']}): {'passed' if r['ok'] else 'FAILED'}.\n"
                 + "\n".join("- " + i for i in r["items"]) + "\nExact, from the kernel. " + self._left())

    # Keeps the current picture as evidence: V<n>.png and a record in CAPTURES.
    def _capture(self, a: HaskapCadViewAction) -> HaskapCadViewObservation:
        from harness.specialists import cad_viewer

        if len(self.captures) >= self.max_captures:
            return self._refuse(f"The limit of {self.max_captures} captures is reached.")
        got = self.review.viewer_worker().request({"op": "picture"})
        if not got.get("ok"):
            return self._refuse(str(got.get("error")))
        vid = f"V{len(self.captures) + 1}"
        path = self._keep(got["picture"], vid)
        state = got.get("state") or {}
        rec = {"id": vid, "name": str(a.name or vid)[:80], "note": str(a.note or "")[:400],
               "path": f"{VIEWS_DIR}/{vid}.png", "sha256": cad_viewer.sha256(path),
               "view": state}
        self._save(capture=rec)
        return HaskapCadViewObservation.from_text(
            text=f"Captured {vid} ({rec['name']}), bound to candidate "
                 f"{self.cand.get('id') or self.cand.get('commit', '')[:12]}. {self._shown(state)} "
                 + self._left(captures=True), view_path=str(path), images=self.images)

    # Adds a capture or a measurement to the findings folder's record (CAPTURES): the candidate
    # and the export's digest once, then the captures and the measurements in order.
    # Side effects: rewrites CAPTURES (a temporary file, then a rename).
    def _save(self, capture: dict | None = None, measured: dict | None = None) -> None:
        if capture is not None:
            self.captures.append(capture)
        if measured is not None:
            self.measured.append(measured)
        self.art.mkdir(parents=True, exist_ok=True)
        doc = {"format": RECORD_FORMAT, "candidate": dict(self.cand), "model_sha256": self.digest,
               "captures": self.captures, "measurements": self.measured}
        tmp = self.art / (CAPTURES + ".tmp")
        tmp.write_text(json.dumps(doc, indent=1))
        tmp.replace(self.art / CAPTURES)

    # Stops the viewer and kernel, if they were started.
    def close(self) -> None:
        with self._lock:
            if self.review is not None:
                self.review.close()
                self.review = None


# Says where a section keeps the model, e.g. "y <= 20".
def _plane(sec: dict) -> str:
    n, at = sec.get("normal") or [0, 0, 0], sec.get("at")
    axes = {(1, 0, 0): "x", (0, 1, 0): "y", (0, 0, 1): "z"}
    key = tuple(round(v, 6) for v in n)
    return (f"{axes[key]} <= {at} mm" if key in axes
            else f"{n[0]:.3g}x + {n[1]:.3g}y + {n[2]:.3g}z <= {at} mm")


# Registers the CAD view tool with the SDK.
class HaskapCadViewTool(ToolDefinition[HaskapCadViewAction, HaskapCadViewObservation]):
    # Returns the tool bound to one review (review_params); pictures go to the model only when
    # the agent's model client takes images (image_gate.of_agent_holder).
    # Errors: ValueError without a review's model folder and findings folder.
    @classmethod
    def create(cls, conv_state, review: dict | None = None  # type: ignore[override]
               ) -> Sequence[ToolDefinition]:
        if not review or not review.get("run") or not review.get("artifacts"):
            raise ValueError("a CAD view tool needs the run's folder and a findings folder")
        from harness.agents import image_gate

        executor = CadViewExecutor(dict(review))
        executor.images = image_gate.of_agent_holder(conv_state)
        return [cls(description=_DESCRIPTION, action_type=HaskapCadViewAction,
                    observation_type=HaskapCadViewObservation, executor=executor)]


register_tool(CAD_VIEW_TOOL, HaskapCadViewTool)
