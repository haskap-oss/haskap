# harness/cad/driver.py
# Purpose: Haskap's CAD driver: runs a model's source or opens exported STEP files, and exports, measures, renders and checks them.
# Used by: run confined by harness.cad.confined (a copy, on the CAD tools' Python:
#   [python, -I, haskap_cad_driver.py], the request as JSON on stdin).
#
# Runs on the CAD tools' Python (build123d/OCP through haskap_cad_kernel), never on Haskap's:
# it imports nothing of Haskap. It reads one request,
# lowers its own limits to the request's (CPU seconds, memory MB, largest file MB; no core
# files), which nothing it runs can raise again, then answers it:
#   {"op": "model"|"export"|"measure"|"render"|"inspect", "limits": [cpu, mb, file mb],
#    "source": <path of the
#    model's source, relative to the working folder>, "steps": <folder of exported STEP files>
#    (instead of source: the model is what those files hold), "out": <folder to write into>,
#    ...op fields}
# A source is a Python file that sets PARTS (a list of named shapes, or {name: shape}),
# optionally PARAMS (a dict), UNITS ("mm") and ASSEMBLY ({"name", "parent": {part: parent},
# "frame": {part: its own coordinate frame, a Location, Plane or 4x4 matrix from the part's
# own coordinates to the world's}}).
# Its prints are captured (at most 20000 characters kept). The answer is the last line on
# stdout: RESULT_MARK followed by JSON ({"ok": bool, "error": str, ...}).
# Numbers are the kernel's exact geometry (haskap_cad_kernel integrates volume and area itself), never
# a picture's. Parts are placed in world coordinates: a part's transform is the identity. A
# part's extents in its own coordinates are measured in the frame the model declares for it,
# else in its minimal oriented box (local_extents).

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import os
import resource
import runpy
import signal
import sys
import traceback

RESULT_MARK = "HASKAP_CAD_RESULT "
VIEWS = ("iso", "front", "top", "right")
MAX_PARTS = 64


# Lowers this process's limits to limits ([cpu seconds, memory MB, largest file MB]; defaults
# 120, 4096, 512); no core files. Applied to itself, so they hold for the source it runs and
# every process that starts.
def _limit(limits) -> None:
    try:
        cpu, mem, fsize = (int(x) for x in limits)
    except (TypeError, ValueError):
        cpu, mem, fsize = 120, 4096, 512
    # CPU: SIGXCPU at the limit, which ends the process at once with status 128 + SIGXCPU;
    # SIGKILL a second later if the source replaced that handler.
    signal.signal(signal.SIGXCPU, lambda *_: os._exit(128 + signal.SIGXCPU))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    for which, value in ((resource.RLIMIT_AS, mem * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, fsize * 1024 * 1024), (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            # macOS cannot lower RLIMIT_AS (the memory cap holds on Linux only); every other
            # limit must still apply, and any failure elsewhere is raised as before.
            if not (sys.platform == "darwin" and which == resource.RLIMIT_AS):
                raise


# Returns: The sha256 hex digest of a file.
def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# Returns: The sha256 of a STEP file's DATA section only (the header holds the time it was
#   written, so two exports of the same geometry differ there alone).
def _data_sha(path: str) -> str:
    with open(path, "rb") as fh:
        text = fh.read()
    at = text.find(b"\nDATA;")
    return hashlib.sha256(text[at:] if at >= 0 else text).hexdigest()


# Returns: A float rounded for a record (6 decimals), 0.0 for -0.0.
def _r(x) -> float:
    return round(float(x), 6) + 0.0


# Returns: [xmin, ymin, zmin, xmax, ymax, zmax] of a shape.
def _box(shape) -> list[float]:
    b = shape.bbox()
    return [_r(v) for v in (b.min.x, b.min.y, b.min.z, b.max.x, b.max.y, b.max.z)]


# Returns: A safe file name for a part name (letters, digits, - and _ kept).
def _file_name(name: str) -> str:
    out = "".join(c if c.isalnum() or c in "-_" else "_" for c in name).strip("_")
    return out[:60] or "part"


# The model: named parts in order, its parameters, units and assembly (name, parents).
class Model:
    # Inputs: parts is [(name, shape)]; frames is {part: 4x4 matrix from its own coordinates
    #   to the world's} for the parts whose model declares one.
    def __init__(self, parts, *, params=None, units="mm", name="assembly", parents=None,
                 frames=None):
        self.parts, self.params, self.units = parts, params or {}, units
        self.name, self.parents = name, parents or {}
        self.frames = frames or {}

    # Returns: {name: shape}.
    def by_name(self) -> dict:
        return dict(self.parts)

    # Returns: The shape named name.
    # Errors: ValueError naming the parts there are.
    def part(self, name: str):
        found = self.by_name().get(str(name))
        if found is None:
            raise ValueError(f"there is no part {name!r}; the parts are "
                             + ", ".join(n for n, _ in self.parts))
        return found


# Returns: [(name, shape)] from PARTS: names from a dict's keys or each shape's label (part<n>
#   when it has none; #2, #3 for repeats).
# Errors: ValueError when PARTS is missing, empty, too long, or holds something that is not
#   a shape.
def _named(parts) -> list:
    from haskap_cad_kernel import adapt

    if parts is None:
        raise ValueError("the source sets no PARTS: end it with PARTS = [part, ...] (each part "
                         "named with .label = \"...\")")
    items = list(parts.items()) if isinstance(parts, dict) else \
        [(getattr(p, "label", "") or "", p) for p in parts]
    if not items:
        raise ValueError("PARTS is empty: the model has no parts")
    if len(items) > MAX_PARTS:
        raise ValueError(f"PARTS holds {len(items)} parts; at most {MAX_PARTS}")
    out, seen = [], set()
    for i, (name, shape) in enumerate(items, 1):
        if not hasattr(shape, "volume") or not hasattr(shape, "faces"):
            raise ValueError(f"PARTS item {i} is a {type(shape).__name__}, not a shape")
        shape = adapt(shape)
        key, n = str(name or f"part{i}"), 1
        while key in seen:
            n += 1
            key = f"{name or 'part'}#{n}"
        seen.add(key)
        out.append((key, shape.named(key)))
    return out


# Runs the model's source in the working folder with its prints captured.
# Returns: (Model, printed text).
# Errors: Whatever the source raises; ValueError for its PARTS (_named).
def from_source(path: str):
    captured = io.StringIO()
    sys.argv = [path]
    with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
        ns = runpy.run_path(path, run_name="__main__")
    asm = ns.get("ASSEMBLY") if isinstance(ns.get("ASSEMBLY"), dict) else {}
    model = Model(_named(ns.get("PARTS", ns.get("parts"))),
                  params=ns.get("PARAMS") if isinstance(ns.get("PARAMS"), dict) else {},
                  units=str(ns.get("UNITS") or "mm"), name=str(asm.get("name") or "assembly"),
                  parents={str(k): str(v) for k, v in (asm.get("parent") or {}).items()},
                  frames=_frames(asm.get("frame")))
    return model, captured.getvalue()[-20000:]


# Returns: {part: 4x4 matrix (rows of floats)} of the frames a model declares (a Location, a
#   Plane or a 4x4 matrix each); an entry that is none of these, or not a rigid placement, is
#   left out.
def _frames(given) -> dict:
    from haskap_cad_kernel import matrix_of

    out = {}
    for name, f in (given.items() if isinstance(given, dict) else ()):
        try:
            rows = [[float(x) for x in row] for row in matrix_of(f)]
        except (TypeError, ValueError):
            continue
        if len(rows) == 4 and all(len(r) == 4 for r in rows) and _rigid(rows):
            out[str(name)] = [[_r(x) for x in r] for r in rows]
    return out


# Returns: Whether a 4x4 matrix is a rigid placement: orthonormal rotation, last row 0 0 0 1.
def _rigid(m) -> bool:
    cols = [[m[i][j] for i in range(3)] for j in range(3)]
    ortho = all(abs(sum(a * b for a, b in zip(cols[i], cols[j], strict=True))
                    - (1.0 if i == j else 0.0)) < 1e-6 for i in range(3) for j in range(3))
    return ortho and all(abs(m[3][k] - (1.0 if k == 3 else 0.0)) < 1e-9 for k in range(4))


# Returns: The bodies haskap_cad_kernel's import_step read, as a list: it gives a single shape, not a
#   list, for a file holding one body.
def bodies(got) -> list:
    return list(got) if isinstance(got, list) else [got]


# Opens the exported STEP files of a folder: assembly.step (named multi-body), else each
# parts/*.step.
# Returns: A Model of the parts the files hold, names as written.
# Errors: ValueError when the folder holds neither; whatever the STEP reader raises.
def from_steps(folder: str):
    from haskap_cad_kernel import import_step

    asm = os.path.join(folder, "assembly.step")
    if os.path.isfile(asm):
        shapes = bodies(import_step(asm))
    else:
        files = sorted(f for f in os.listdir(os.path.join(folder, "parts")) if f.endswith(".step")) \
            if os.path.isdir(os.path.join(folder, "parts")) else []
        if not files:
            raise ValueError(f"{folder} holds no assembly.step and no parts/*.step")
        shapes = [s for f in files for s in bodies(import_step(os.path.join(folder, "parts", f)))]
    # The names, units and hierarchy the export wrote beside the files (data only).
    try:
        with open(os.path.join(folder, "assembly.json")) as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        meta = {}
    meta = meta if isinstance(meta, dict) else {}
    declared_names = [str(p.get("name") or "") for p in meta.get("parts") or []
                      if isinstance(p, dict) and p.get("name")]
    if len(declared_names) == len(shapes) and declared_names:
        # STEP normalises some labels (spaces, punctuation and non-ASCII); the manifest restores
        # the exact source-level names in export order.
        shapes = [shape.named(name) for shape, name in zip(shapes, declared_names, strict=True)]
    parents = {str(p.get("name")): str(p.get("parent"))
               for p in [*(meta.get("parts") or []), *(meta.get("assemblies") or [])]
               if isinstance(p, dict)}
    frames = _frames({str(p.get("name")): p.get("frame") for p in meta.get("parts") or []
                      if isinstance(p, dict) and p.get("frame") is not None})
    return Model(_named(shapes), params=meta.get("params") if isinstance(meta.get("params"), dict) else {},
                 units=str(meta.get("units") or "mm"), name=str(meta.get("name") or "assembly"),
                 parents=parents, frames=frames), ""


# Returns: The facts of one part: valid, solids, faces, edges, volume, area, bbox, centre of
#   mass, the radii of its circular edges, its holes, its extents in its own coordinates
#   (local_extents; frame is the one its model declares, or None), its walls' thicknesses
#   (walls) and the round loops of its flat faces (round_loops).
def facts(shape, frame=None) -> dict:
    mp = shape.mass_properties()
    return {"valid": bool(shape.is_valid()), "solids": len(shape.solids()),
            "faces": len(shape.faces()), "edges": len(shape.edges()),
            "volume": _r(shape.volume), "area": _r(shape.area), "bbox": _box(shape),
            "center": [_r(c) for c in tuple(mp.center)],
            "radii": sorted({_r(e.radius) for e in shape.edges().circles()}),
            "holes": holes(shape), "local": local_extents(shape, frame),
            "walls": walls(shape), "loops": round_loops(shape)}


# How far inside a face a wall's ray starts (mm), and the most faces/wires read. These bounds
# keep detailed helices and knurls from quadratic raycast costs; ordinary parts are well below them.
_WALL_START = 1e-4
_WALL_FACES = 60
_ROUND_WIRES = 80


# Measures the thickness of a part's walls: from just inside each flat or cylindrical face, at
# its interior point, a ray along its inward normal; where the ray leaves the solid through a
# face whose outward normal there is opposite to the first face's (a parallel flat face, or a
# coaxial cylinder, behind it), the distance between them is the wall's thickness at that face.
# A face whose ray leaves through any other face gives no reading (a slanted or freeform wall,
# a hole's side, an end face along a leg). Each reading counts the area of its face.
# Returns: [{"thickness", "share"}]: each thickness read (to 1e-4 mm) with the share of the
#   part's whole surface area its faces have, largest share first, at most 8; [] when no face
#   reads (or the kernel cannot cast the rays).
def walls(shape) -> list[dict]:
    total = float(shape.area)
    if total <= 0:
        return []
    got: dict[float, float] = {}
    try:
        faces = sorted((f for f in shape.faces() if str(f.geom_type) in ("plane", "cylinder")),
                       key=lambda f: -float(f.area))[:_WALL_FACES]
        for f in faces:
            p = f.interior_point()
            n = _unit(f.normal_at(p))
            if n is None:
                continue
            start = (p.x - n[0] * _WALL_START, p.y - n[1] * _WALL_START, p.z - n[2] * _WALL_START)
            for h in shape.raycast(start, tuple(-c for c in n)):
                m = _unit(h.normal)
                dot = sum(a * b for a, b in zip(m, n, strict=True)) if m else 0.0
                if float(h.distance) <= 1e-7 or dot >= 0:
                    continue                   # not where the ray leaves the solid
                if dot < -1 + 1e-6:
                    t = round(float(h.distance) + _WALL_START, 4)
                    got[t] = got.get(t, 0.0) + float(f.area)
                break
    except Exception:  # noqa: BLE001 - a part the kernel cannot cast rays through reads none
        return []
    return [{"thickness": t, "share": _r(a / total)}
            for t, a in sorted(got.items(), key=lambda x: (-x[1], x[0]))[:8]]


# Returns: (diameter, centre) of the circle the points lie on in the plane of normal n, when
#   every point lies on it within 1e-4 of its size (and 1e-5 mm), with its in-plane axis u;
#   None otherwise (a straight or freeform loop) or for fewer than 6 distinct points.
def _circle(points, n) -> tuple[float, tuple, tuple] | None:
    import numpy as np

    a = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _unit((a[1] * n[2] - a[2] * n[1], a[2] * n[0] - a[0] * n[2], a[0] * n[1] - a[1] * n[0]))
    v = (n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0])
    pts = {(p.x, p.y, p.z) for p in points}
    xy = np.array(sorted({(round(sum(c * k for c, k in zip(q, u, strict=True)), 9),
                           round(sum(c * k for c, k in zip(q, v, strict=True)), 9)) for q in pts}))
    if len(xy) < 6:
        return None
    x, y = xy[:, 0], xy[:, 1]
    sol = np.linalg.lstsq(np.c_[x, y, np.ones(len(x))], -(x * x + y * y), rcond=None)[0]
    cx, cy = -sol[0] / 2, -sol[1] / 2
    r2 = cx * cx + cy * cy - sol[2]
    if r2 <= 0:
        return None
    r = math.sqrt(r2)
    if float(np.max(np.abs(np.hypot(x - cx, y - cy) - r))) > max(1e-5, 1e-4 * r):
        return None
    h = sum(sum(c * k for c, k in zip(q, n, strict=True)) for q in pts) / len(pts)
    centre = tuple(cx * u[i] + cy * v[i] + h * n[i] for i in range(3))
    return 2 * r, centre, u


# Three slanted directions, none along an axis or a diagonal (a ray along one may pass through
# a model's edge exactly).
_RAYS = ((0.267261, 0.534522, 0.801784), (-0.801784, 0.267261, 0.534522),
         (0.534522, -0.801784, 0.267261))


# Returns: Whether point q lies inside the solid shape: most of three rays from it (_RAYS) cross
#   its faces an odd number of times.
def _inside(shape, q) -> bool:
    odd = sum(len([h for h in shape.raycast(tuple(q), d) if float(h.distance) > 1e-9]) % 2
              for d in _RAYS)
    return odd >= 2


# Finds the round loops of a part's flat faces: the rim of a round opening or hole, the edge of
# a turned end, whatever curves the kernel made them of (a loft's circle is a freeform curve,
# not a circle). Points are sampled along each loop's edges; a loop is round when they lie on
# one circle (_circle). A loop with the part's material just outside it, just under the face,
# bounds an opening (an inner diameter); one with none there bounds the part (an outer one).
# Returns: [{"diameter", "inner"}], each distinct pair once, sorted; [] when none.
def round_loops(shape) -> list[dict]:
    found: set[tuple[float, bool]] = set()
    read = 0
    try:
        for f in shape.faces().planar():
            n = _unit(f.normal_at(f.interior_point()))
            if n is None:
                continue
            for w in (f.outer_wire(), *f.inner_wires()):
                read += 1
                if read > _ROUND_WIRES:
                    break
                got = _circle([e.point_at(i / 16) for e in w.edges() for i in range(17)], n)
                if got is None:
                    continue
                d, c, u = got
                step = max(1e-3, 1e-3 * d)
                q = [c[i] + (d / 2 + step) * u[i] - step / 3 * n[i] for i in range(3)]
                found.add((_r(d), _inside(shape, q)))
            if read >= _ROUND_WIRES:
                break
    except Exception:  # noqa: BLE001 - a part the kernel cannot read loops of has none here
        return []
    return [{"diameter": d, "inner": inner} for d, inner in sorted(found)]


# Returns: The unit vector of v (a Vector or 3 numbers); None for a zero vector.
def _unit(v):
    c = (v.x, v.y, v.z) if hasattr(v, "x") else tuple(float(x) for x in v)
    n = math.sqrt(sum(x * x for x in c))
    return tuple(x / n for x in c) if n > 1e-12 else None


# Returns: The extents [x, y, z] of shape's box in the frame whose X and Z axes are x and z
#   (unit, perpendicular) through the origin.
def _extents_in(shape, x, z) -> list[float]:
    from haskap_cad_kernel import Location, Plane

    b = shape.moved(Location(Plane((0, 0, 0), x_dir=x, z_dir=z)).inverse()).bbox()
    return [b.max.x - b.min.x, b.max.y - b.min.y, b.max.z - b.min.z]


# Measures a part's extents in its own coordinates: in the frame its model declares (frame,
# local to world), else in its minimal oriented box: the smallest box among the frames of its
# principal axes of inertia and of each two perpendicular normals of its largest flat faces
# (a part turned in the model measures as it was made).
# Returns: {"extents": [a, b, c] sorted, "frame": "declared"|"oriented", and for a declared
#   frame "axes": [x, y, z] (its own X, Y and Z extents)}; None when it cannot be measured.
def local_extents(shape, frame=None) -> dict | None:
    try:
        if frame:
            from haskap_cad_kernel import Location

            b = shape.moved(Location(_np_matrix(frame)).inverse()).bbox()
            axes = [_r(b.max.x - b.min.x), _r(b.max.y - b.min.y), _r(b.max.z - b.min.z)]
            return {"extents": sorted(axes), "frame": "declared", "axes": axes}
        mp = shape.mass_properties()
        pa = [_unit(a) for a in mp.principal_axes]
        frames = [(pa[0], pa[2])] if pa[0] and pa[2] else []
        normals: list = []
        flat = sorted(shape.faces().planar(), key=lambda f: -float(f.area))[:12]
        for f in flat:
            n = _unit(f.normal_at(f.interior_point()))
            if n and not any(abs(abs(sum(a * b for a, b in zip(n, m, strict=True))) - 1) < 1e-6
                             for m in normals):
                normals.append(n)
        frames += [(a, b) for i, a in enumerate(normals) for b in normals[i + 1:]
                   if abs(sum(x * y for x, y in zip(a, b, strict=True))) < 1e-6]
        best = None
        for x, z in frames[:40]:
            ext = sorted(_extents_in(shape, x, z))
            if best is None or ext[0] * ext[1] * ext[2] < best[0] * best[1] * best[2] - 1e-9:
                best = ext
        if best is None:
            return None
        return {"extents": [_r(v) for v in best], "frame": "oriented"}
    except Exception:  # noqa: BLE001 - a part the kernel cannot place is not measured so
        return None


# Returns: A 4x4 matrix as numpy wants it for a Location.
def _np_matrix(rows):
    import numpy as np

    return np.array(rows, dtype=float)


# Returns: The axial span (t0, t1) of a face along an axis line (origin o, unit direction d):
#   where its vertices lie on it, else its box's corners.
def _span(face, o, d) -> tuple[float, float]:
    pts = [(v.x, v.y, v.z) for v in face.vertices()]
    if not pts:
        b = face.bbox()
        pts = [(x, y, z) for x in (b.min.x, b.max.x) for y in (b.min.y, b.max.y)
               for z in (b.min.z, b.max.z)]
    ts = [(p[0] - o[0]) * d[0] + (p[1] - o[1]) * d[1] + (p[2] - o[2]) * d[2] for p in pts]
    return min(ts), max(ts)


# The degrees round an axis a hole's faces are counted in (one bin each).
_TURN_BINS = 360


# Returns: The degrees (bins of _TURN_BINS) a cylindrical face of radius r covers round its
#   axis line (origin o, unit direction d), from its circular edges of that radius (each
#   edge's start, middle and length); every degree when it has none (its ends are not circles,
#   as where a hole meets a slanted face).
def _turn(face, r: float, o, d) -> set[int]:
    a = (1.0, 0.0, 0.0) if abs(d[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _unit((a[1] * d[2] - a[2] * d[1], a[2] * d[0] - a[0] * d[2], a[0] * d[1] - a[1] * d[0]))
    v = (d[1] * u[2] - d[2] * u[1], d[2] * u[0] - d[0] * u[2], d[0] * u[1] - d[1] * u[0])

    # Returns: The angle of point p round the axis, in radians.
    def angle(p) -> float:
        q = (p.x - o[0], p.y - o[1], p.z - o[2])
        return math.atan2(sum(x * y for x, y in zip(q, v, strict=True)),
                          sum(x * y for x, y in zip(q, u, strict=True)))
    out: set[int] = set()
    seen = False
    for e in face.edges():
        if str(e.geom_type) != "circle" or abs(float(e.radius) - r) > 1e-6 * max(1.0, r):
            continue
        seen = True
        sweep = min(float(e.length) / r, 2 * math.pi)
        a0, am = angle(e.start), angle(e.point_at(0.5))
        # The arc runs from its start the way its middle lies.
        ahead = abs(math.remainder(am - (a0 + sweep / 2), 2 * math.pi)) < 1e-3 + sweep / 4
        lo = a0 if ahead else a0 - sweep
        first = math.ceil(math.degrees(lo) - 1e-6)
        out |= {k % _TURN_BINS for k in range(first, first + int(math.degrees(sweep) + 1e-6) + 1)}
    return out if seen else set(range(_TURN_BINS))


# Finds holes: cylindrical faces whose outward normal points at their own axis (the material
# is outside the cylinder). Faces on the same axis line with the same radius are one hole
# where their spans along the axis meet or overlap (a kernel may split one hole's face in
# two); spans with a gap between them (an open space or other material between, such as the
# two ear holes of a clevis on one pin's axis) are separate holes when each goes all the way
# round. Faces that together go less than half way round their axis (a concave fillet, a cut
# grazing an edge) are no hole; a part-way cut on the axis of a whole hole is that hole's (its
# drill grazing other material); one that goes at least half way round on an axis with no
# whole hole is a hole (the kernel may give the other half of a hole as a freeform face).
# Returns: [{"diameter", "axis": [x, y, z, dx, dy, dz], "span": [t0, t1]}] sorted by diameter
#   then position; span is along the axis from its canonical origin.
def holes(shape) -> list[dict]:
    groups: dict = {}
    for f in shape.faces().cylinders():
        try:
            ax, r = f.axis, float(f.radius)
            p = f.interior_point()
            n = f.normal_at(p)
        except Exception:  # noqa: BLE001, S112 - a face the kernel cannot evaluate is no hole
            continue
        o, d = ax.origin, ax.direction
        # The point's distance along the axis, and the foot of the perpendicular on it.
        t = (p.x - o.x) * d.x + (p.y - o.y) * d.y + (p.z - o.z) * d.z
        foot = (o.x + t * d.x, o.y + t * d.y, o.z + t * d.z)
        toward = (foot[0] - p.x, foot[1] - p.y, foot[2] - p.z)
        if toward[0] * n.x + toward[1] * n.y + toward[2] * n.z <= 0:
            continue                      # a boss or pin: the material is inside
        # The axis line, made canonical: direction with a positive leading component, origin
        # where the line meets the plane through the origin perpendicular to it.
        dv = (d.x, d.y, d.z)
        if next((c for c in dv if abs(c) > 1e-9), 1) < 0:
            dv = tuple(-c for c in dv)
        k = o.x * dv[0] + o.y * dv[1] + o.z * dv[2]
        base = (o.x - k * dv[0], o.y - k * dv[1], o.z - k * dv[2])
        key = (round(r, 4), *(round(c, 3) + 0.0 for c in base), *(round(c, 4) + 0.0 for c in dv))
        groups.setdefault(key, (r, base, dv, []))[3].append(
            (*_span(f, base, dv), _turn(f, r, base, dv)))
    out = []
    for r, base, dv, spans in groups.values():
        merged: list[list[float]] = []
        for t0, t1, turn in sorted(spans, key=lambda s: (s[0], s[1])):
            if merged and t0 <= merged[-1][1] + 1e-6 * max(1.0, abs(t0)):
                merged[-1][1] = max(merged[-1][1], t1)
                merged[-1][2] = merged[-1][2] | turn
            else:
                merged.append([t0, t1, set(turn)])
        whole = [m for m in merged if len(m[2]) >= _TURN_BINS - 2]
        out += [{"diameter": _r(2 * r), "axis": [_r(c) for c in (*base, *dv)],
                 "span": [_r(t0), _r(t1)]}
                for t0, t1, _turn_ in (whole or [m for m in merged
                                                 if len(m[2]) >= _TURN_BINS // 2 - 2])]
    return sorted(out, key=lambda h: (h["diameter"], h["axis"], h["span"]))


# Returns: The volume two parts share (0.0 when their boxes do not overlap; None when the
#   kernel could not intersect them).
def overlap(a, b) -> float | None:
    ba, bb = _box(a), _box(b)
    if any(ba[i + 3] < bb[i] or bb[i + 3] < ba[i] for i in range(3)):
        return 0.0
    try:
        both = a & b
        return _r(both.volume) if both is not None and both.faces() else 0.0
    except Exception:  # noqa: BLE001 - the kernel's failure to intersect is "not known"
        return None


# Writes per-part STEP files, the named multi-body assembly.step and the manifest into out.
# The manifest (assembly.json) holds what STEP does not keep here: each part's parent and
# transform, the sub-assemblies with their parents, the units, the source's digest and, when
# given, the candidate the export was made of.
# Inputs: source is the model's source path (its sha256 goes into the manifest); candidate is
#   {id, commit, tree} (Haskap's CAD check gives it; a builder's own export has none).
# Returns: The files written: [{"path" (relative to out), "kind", "sha256", "bytes"}], the
#   STEP files with data_sha256 too.
def export(model: Model, out: str, source: str = "",
           candidate: dict | None = None) -> list[dict]:
    from haskap_cad_kernel import export_step

    os.makedirs(os.path.join(out, "parts"), exist_ok=True)
    files: list[dict] = []

    # Records a written file.
    def add(rel: str, kind: str) -> None:
        full = os.path.join(out, rel)
        rec = {"path": rel, "kind": kind, "sha256": _sha(full), "bytes": os.path.getsize(full)}
        if rel.endswith(".step"):
            rec["data_sha256"] = _data_sha(full)
        files.append(rec)

    entries = []
    for name, shape in model.parts:
        rel = f"parts/{_file_name(name)}.step"
        export_step(shape, os.path.join(out, rel), unit=model.units, name=name)
        add(rel, "cad-model")
        entries.append({"name": name, "parent": model.parents.get(name, model.name),
                        "transform": [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0],
                                      [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]],
                        # The part's own coordinates, when its model declares them: the
                        # matrix from them to the world's (the part itself is in world
                        # coordinates, so its transform stays the identity).
                        **({"frame": model.frames[name]} if name in model.frames else {}),
                        "file": rel, "sha256": files[-1]["sha256"]})
    # build123d makes each child belong to the exported assembly and cannot export it again
    # afterwards, so every per-part STEP is written before the assembly.
    shapes = [s for _, s in model.parts]
    export_step(shapes, os.path.join(out, "assembly.step"), unit=model.units, name=model.name)
    add("assembly.step", "cad-model")
    manifest = {"format": "haskap-cad-assembly/1", "name": model.name, "units": model.units,
                "placement": "world coordinates (each part's transform is the identity)",
                "parts": entries,
                # Groups of parts: every parent named that is neither a part nor the root.
                "assemblies": [{"name": g, "parent": model.parents.get(g, model.name)}
                               for g in dict.fromkeys(model.parents.values())
                               if g != model.name and g not in model.by_name()],
                "params": _plain(model.params),
                "source": {"path": source, "sha256": _sha(source) if source and
                           os.path.isfile(source) else ""},
                "note": "STEP holds the parts as named bodies; the hierarchy is this file's."}
    if candidate:
        manifest["candidate"] = {k: str(candidate.get(k) or "") for k in ("id", "commit", "tree")}
    with open(os.path.join(out, "assembly.json"), "w") as fh:
        json.dump(manifest, fh, indent=1)
    add("assembly.json", "cad-assembly")
    from haskap_cad_drawing import generate

    details = {name: facts(shape, model.frames.get(name)) for name, shape in model.parts}
    generate(model, details, out, source=source, candidate=candidate)
    for suffix in ("svg", "pdf"):
        add("drawing." + suffix, "cad-drawing")
    return files


# Returns: value with anything that is not JSON made a string (parameters for the manifest).
def _plain(value):
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return {}


# Renders the standard views (VIEWS) and a section through the model's centre into out, the
# section seen from the side its normal points to.
# Inputs: views lists view names or {"name", "azimuth", "elevation"}; section is None, or
#   {"point": [x, y, z], "normal": [x, y, z]} (default: through the centre, normal Y).
# Returns: [{"name", "path", "sha256"}].
def render_views(model: Model, out: str, views=VIEWS, section=True, size=(800, 600)) -> list[dict]:
    from haskap_cad_kernel import render

    os.makedirs(out, exist_ok=True)
    shapes = [s for _, s in model.parts]
    made = []
    for v in views:
        name = v if isinstance(v, str) else _file_name(str(v.get("name") or "view"))
        view = v if isinstance(v, str) else {"azimuth": float(v.get("azimuth", 45)),
                                             "elevation": float(v.get("elevation", 35.264))}
        path = os.path.join(out, f"{name}.png")
        render(*shapes, path=path, view=view, size=tuple(size))
        made.append({"name": name, "path": path, "sha256": _sha(path)})
    if section:
        boxes = [_box(s) for s in shapes]
        lo = [min(b[i] for b in boxes) for i in range(3)]
        hi = [max(b[i + 3] for b in boxes) for i in range(3)]
        sec = section if isinstance(section, dict) else {}
        point = tuple(float(c) for c in sec.get("point") or [(lo[i] + hi[i]) / 2 for i in range(3)])
        normal = tuple(float(c) for c in sec.get("normal") or (0.0, 1.0, 0.0))
        path = os.path.join(out, "section.png")
        render(*shapes, path=path, view=_facing(normal), section=(point, normal),
               size=tuple(size))
        made.append({"name": "section", "path": path, "sha256": _sha(path),
                     "plane": {"point": [_r(c) for c in point], "normal": [_r(c) for c in normal]}})
    return made


# Returns: The camera for a section: on the side the plane's normal points to, from above and
#   a little aside, so the cut faces are in view.
def _facing(normal) -> dict:
    n = [float(c) for c in normal]
    length = math.sqrt(sum(c * c for c in n)) or 1.0
    n = [c / length for c in n]
    if abs(n[2]) > 0.9:                    # a horizontal cut: look down (or up) at it
        return {"direction": (0.3, 0.4, -n[2]), "up": (0.0, 1.0, 0.0)}
    return {"direction": (-n[0] + 0.35 * n[1], -n[1] - 0.35 * n[0], -0.6)}


# Answers the measure op's queries: each {"q": volume|area|bbox|local|solids|valid|mass|radii|
# holes|faces|walls|loops|distance|overlap|raycast, "part": name, "other": name, "origin": [x,y,z],
# "direction": [x,y,z]}.
# Returns: [{"q", ..., "value"} or {"q", "error"}].
def measure(model: Model, queries) -> list[dict]:
    out = []
    for q in list(queries)[:40]:
        kind = str(q.get("q") or "")
        try:
            part = model.part(q["part"]) if q.get("part") else None
            if kind in ("volume", "area", "bbox", "local", "solids", "valid", "radii", "holes",
                        "faces", "walls", "loops"):
                if part is None:
                    raise ValueError(f"{kind} needs a part")
                f = facts(part, model.frames.get(str(q["part"])))
                value = f[kind] if kind != "faces" else [
                    {"index": i, "type": str(x.geom_type), "area": _r(x.area),
                     **({"radius": _r(x.radius)} if str(x.geom_type) == "cylinder" else {})}
                    for i, x in enumerate(part.faces())][:200]
            elif kind == "mass":
                mp = part.mass_properties()
                value = {"volume": _r(mp.volume), "area": _r(mp.area),
                         "center": [_r(c) for c in tuple(mp.center)]}
            elif kind in ("distance", "overlap"):
                other = model.part(q.get("other"))
                value = _r(part.distance_to(other)) if kind == "distance" else overlap(part, other)
            elif kind == "raycast":
                hits = (part or _union(model)).raycast(tuple(q["origin"]), tuple(q["direction"]))
                value = [{"point": [_r(c) for c in tuple(h.point)], "distance": _r(h.distance),
                          "normal": [_r(c) for c in tuple(h.normal)],
                          "face": str(h.face)} for h in hits[:20]]
            else:
                raise ValueError(f"no query {kind!r}")
            out.append({**q, "value": value})
        except Exception as exc:  # noqa: BLE001 - each query's failure is its answer
            out.append({**q, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    return out


# Returns: The parts as one list shape for a raycast across the whole model.
def _union(model: Model):
    from haskap_cad_kernel.shapes import ShapeList

    return ShapeList([s for _, s in model.parts])


# Inspects a model fully (the CAD check's second step, on the exported STEP files only):
# every part's facts, every pair's distance and shared volume (up to 12 parts) and the views.
# Returns: {"parts": {name: facts}, "pairs": [{"a", "b", "distance", "overlap"}], "views":
#   [...]}.
def inspect(model: Model, out: str, *, views: bool) -> dict:
    parts = {name: facts(shape, model.frames.get(name)) for name, shape in model.parts}
    pairs = []
    names = [n for n, _ in model.parts][:12]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            sa, sb = model.part(a), model.part(b)
            pairs.append({"a": a, "b": b, "distance": _r(sa.distance_to(sb)),
                          "overlap": overlap(sa, sb)})
    return {"parts": parts, "pairs": pairs,
            "views": render_views(model, os.path.join(out, "views")) if views else []}


# Runs one request and returns the answer (never raises: failures become ok False).
def handle(req: dict) -> dict:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    printed = ""
    try:
        if req.get("steps"):
            model, printed = from_steps(str(req["steps"]))
        else:
            model, printed = from_source(str(req.get("source") or "cad/model.py"))
        op, out = str(req.get("op") or "model"), str(req.get("out") or "")
        res: dict = {"ok": True, "op": op, "units": model.units, "name": model.name,
                     "parts": {n: facts(s, model.frames.get(n)) for n, s in model.parts}
                     if op in ("model", "export")
                     else list(model.by_name()), "params": _plain(model.params),
                     "parents": dict(model.parents)}
        if op == "export":
            cand = req.get("candidate") if isinstance(req.get("candidate"), dict) else None
            res["files"] = export(model, out, source=str(req.get("source") or ""),
                                  candidate=cand)
        elif op == "measure":
            res["answers"] = measure(model, req.get("queries") or [])
        elif op == "render":
            res["views"] = render_views(model, out, views=req.get("views") or VIEWS,
                                        section=req.get("section", True))
        elif op == "inspect":
            res.update(inspect(model, out, views=bool(req.get("views", True))))
        elif op != "model":
            raise ValueError(f"no operation {op!r}")
        res["printed"] = printed
        return res
    except MemoryError:
        return {"ok": False, "error": "MemoryError: the model used more memory than its limit",
                "printed": printed}
    except BaseException as exc:  # the source's failure (SystemExit too) is the answer
        if isinstance(exc, KeyboardInterrupt):
            raise
        tb = traceback.format_exc().splitlines()
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:600]}",
                "trace": tb[-8:], "printed": printed}


# Reads the request from stdin, answers it, prints RESULT_MARK + JSON last.
def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    _limit(req.get("limits"))
    res = handle(req)
    sys.stdout.write("\n" + RESULT_MARK + json.dumps(res, default=str) + "\n")
    sys.stdout.flush()
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
