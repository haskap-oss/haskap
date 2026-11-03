# harness/specialists/cad_kernel_worker.py
# Purpose: The confined CAD kernel worker of a model review: exact geometry queries on one exported model.
# Used by: run as a confined subprocess by harness.specialists.cad_viewer (KERNEL_WORKER, argv
#   [<CAD runtime python>, -I, cad_kernel_worker.py, <config>]).
#
# Runs on the CAD runtime's own Python (build123d on OCCT/OCP), never on Haskap's: it
# imports nothing of Haskap. It reads one STEP export (the candidate's, as the CAD check bound
# it), and answers one JSON request per stdin line with one JSON line on stdout. Every number it
# gives comes from the kernel's exact geometry: never from a rendered picture. It writes only
# the viewer data it is asked for, into its own scratch folder (cad_viewer gives it no other
# writable place, and no network). Faces and edges are numbered in the kernel's own order, the
# order the viewer data uses too, so a face picked in a view is the face measured here.

from __future__ import annotations

import itertools
import json
import math
import os
import resource
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "cad")))

# At most this much memory (bytes): a broken body can make the kernel loop or grow.
MEMORY = 6 * 1024 ** 3
# Tessellation tolerance (mm) and the most points an edge's polyline gets.
TOLERANCE = 0.02
EDGE_POINTS = 64
# Kernel face types the viewer knows (three-cad-viewer face_types); others are 9.
_FACE_TYPES = {"plane": 0, "cylinder": 1, "cone": 2, "sphere": 3, "torus": 4}


# Writes obj to stdout as one JSON line and flushes it.
def _say(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# Returns a vector's coordinates as a list of rounded floats.
def _xyz(v, nd: int = 6) -> list[float]:
    return [round(float(c), nd) + 0.0 for c in (v.x, v.y, v.z)]


# One loaded model: its parts by name, in file order.
class Model:
    # Imports the STEP file and names its parts (a body without a name is part<n>; a repeated
    # name gets #2, #3, ...).
    # Errors: whatever kernel raises for a file it cannot read.
    def __init__(self, path: str):
        from kernel import import_step

        self.parts: dict[str, object] = {}
        got = import_step(path)
        # A file of one body gives that body, not a list.
        for i, p in enumerate(got if isinstance(got, list) else [got], 1):
            name = str(getattr(p, "name", "") or f"part{i}")
            key, n = name, 1
            while key in self.parts:
                n += 1
                key = f"{name}#{n}"
            self.parts[key] = p
        self._faces: dict[str, list] = {}
        self._edges: dict[str, list] = {}
        # The kernel's STEP reader gives an empty shape, not an error, for a file it cannot
        # open (outside this worker's readable places) or that holds nothing: say so here,
        # rather than showing an empty model.
        if not any(self.faces(n) for n in self.parts):
            raise ValueError("the STEP export has no solids or surfaces, or could not be read")

    # Returns the part's faces (kernel order, cached).
    def faces(self, name: str) -> list:
        if name not in self._faces:
            self._faces[name] = list(self.parts[name].faces())
        return self._faces[name]

    # Returns the part's edges (kernel order, cached).
    def edges(self, name: str) -> list:
        if name not in self._edges:
            self._edges[name] = list(self.parts[name].edges())
        return self._edges[name]

    # Resolves a reference: "part", "part/f<i>" (face i) or "part/e<i>" (edge i).
    # Returns: (kind "part"|"face"|"edge", part name, the shape, index or -1).
    # Errors: ValueError naming what does not exist.
    def ref(self, text: str):
        text = str(text or "").strip()
        name, sep, sub = text.rpartition("/")
        if not sep or text in self.parts:
            name, sub = text, ""
        if name not in self.parts:
            raise ValueError(f"there is no part {name!r}; the parts are " + ", ".join(self.parts))
        if not sub:
            return "part", name, self.parts[name], -1
        kind, num = sub[:1], sub[1:]
        items = self.faces(name) if kind == "f" else self.edges(name) if kind == "e" else None
        if items is None or not num.isdigit():
            raise ValueError(f"{text!r}: after the part name, give f<number> for a face or "
                             "e<number> for an edge")
        i = int(num)
        if i >= len(items):
            raise ValueError(f"{name} has {len(items)} {'faces' if kind == 'f' else 'edges'} "
                             f"(numbered from 0), so there is no {sub}")
        return ("face" if kind == "f" else "edge"), name, items[i], i


# Returns the facts of one part: validity, solids, faces, edges, volume, area, bounding box.
def _part_facts(m: Model, name: str) -> dict:
    p = m.parts[name]
    bb = p.bbox()
    return {"name": name, "valid": bool(p.is_valid()), "solids": len(p.solids()),
            "faces": len(m.faces(name)), "edges": len(m.edges(name)),
            "volume": round(float(p.volume), 4), "area": round(float(p.area), 4),
            "bbox": {"min": _xyz(bb.min, 4), "max": _xyz(bb.max, 4)}}


# Returns an edge's polyline: its ends for a line, else points along it by its length.
def _polyline(e) -> list[list[float]]:
    if str(e.geom_type) == "line":
        n = 1
    else:
        n = max(8, min(EDGE_POINTS, math.ceil(float(e.length) / 0.5)))
    return [_xyz(e.point_at(i / n)) for i in range(n + 1)]


# Writes the model as three-cad-viewer Shapes (version 3) to out: per part its faces'
# triangles in kernel face order (triangles_per_face) and its edges' polylines in kernel edge
# order (segments_per_edge), under one root group.
# Returns: {"path", "parts": {name: {"faces", "edges", "path"}}, "bb": {xmin.. zmax}}.
def tessellate(m: Model, out: str, root: str) -> dict:
    import numpy as np
    from kernel import tessellate as tess

    parts, meta = [], {}
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for name, p in m.parts.items():
        verts, norms, tris, tpf, ftypes = [], [], [], [], []
        for f in m.faces(name):
            mesh = tess(f, tolerance=TOLERANCE)
            base = len(verts) // 3
            v = np.asarray(mesh.vertices, dtype=float).reshape(-1, 3)
            t = np.asarray(mesh.triangles, dtype=int).reshape(-1, 3)
            if mesh.normals is not None and len(mesh.normals) == len(v):
                vn = np.asarray(mesh.normals, dtype=float).reshape(-1, 3)
            else:
                # The face's own triangle normals, summed at each vertex.
                tn = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
                vn = np.zeros_like(v)
                for tri, nn in zip(t, tn):
                    vn[tri] += nn
            vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
            verts += np.round(v, 5).ravel().tolist()
            norms += np.round(vn, 5).ravel().tolist()
            tris += (t + base).ravel().tolist()
            tpf.append(len(t))
            ftypes.append(_FACE_TYPES.get(str(f.geom_type), 9))
            if len(v):
                lo = [min(a, b) for a, b in zip(lo, v.min(axis=0))]
                hi = [max(a, b) for a, b in zip(hi, v.max(axis=0))]
        edges, spe = [], []
        for e in m.edges(name):
            pl = _polyline(e)
            for a, b in itertools.pairwise(pl):
                edges += a + b
            spe.append(len(pl) - 1)
        color = getattr(p, "color", None)
        hexcolor = ("#" + "".join(f"{int(max(0, min(1, c)) * 255):02x}" for c in color[:3])
                    if isinstance(color, tuple) and len(color) >= 3 else "#a0a6ad")
        path = f"/{root}/{name}"
        parts.append({"id": path, "type": "shapes", "subtype": "solid", "name": name,
                      "shape": {"vertices": verts, "normals": norms, "triangles": tris,
                                "edges": edges, "obj_vertices": [], "face_types": ftypes,
                                "edge_types": [0] * len(spe), "triangles_per_face": tpf,
                                "segments_per_edge": spe},
                      "state": [1, 1], "color": hexcolor, "alpha": 1.0, "texture": None,
                      "loc": [[0, 0, 0], [0, 0, 0, 1]], "renderback": False,
                      "accuracy": None, "bb": None})
        meta[name] = {"faces": len(tpf), "edges": len(spe), "path": path}
    if not parts:
        raise ValueError("the model has no parts")
    bb = {"xmin": lo[0], "ymin": lo[1], "zmin": lo[2], "xmax": hi[0], "ymax": hi[1], "zmax": hi[2]}
    doc = {"version": 3, "name": root, "id": f"/{root}", "loc": [[0, 0, 0], [0, 0, 0, 1]],
           "normal_len": 0, "parts": parts, "bb": {k: round(float(v), 5) + 0.0 for k, v in bb.items()}}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    return {"path": out, "parts": meta, "bb": doc["bb"]}


# Returns the nearest exact hit of a ray on the parts named (every part when none is named),
# skipping points a section plane removes (n·p > at). A ray whose first kept hit leaves a part
# (it was inside the material where the plane cut it) sees the part's cut: that hit is where
# the ray meets the plane, face -1.
# Returns: {"hit": False} or {"hit": True, part, face, ref, point, normal, distance, face_type,
#   and radius for a cylinder, cone, sphere or torus face}.
def raycast(m: Model, origin, direction, parts=None, clip=None) -> dict:
    best = None
    o, d = [float(c) for c in origin], [float(c) for c in direction]
    norm = math.sqrt(sum(c * c for c in d)) or 1.0
    d = [c / norm for c in d]
    names = [n for n in (parts or list(m.parts)) if n in m.parts]
    planes = [([float(c) for c in x["normal"]], float(x["at"])) for x in (clip or [])]
    for name in names:
        for h in m.parts[name].raycast(tuple(o), tuple(d)):
            p = [h.point.x, h.point.y, h.point.z]
            if any(dot(n, p) > at + 1e-6 for n, at in planes):
                continue
            hit = (float(h.distance), h, None)
            if planes and dot([h.normal.x, h.normal.y, h.normal.z], d) > 0:
                # Leaving the material: the ray entered it at a section plane.
                n, at = max(((n, at) for n, at in planes if abs(dot(n, d)) > 1e-12),
                            key=lambda q: (q[1] - dot(q[0], o)) / dot(q[0], d), default=(None, 0))
                if n is not None:
                    t = (at - dot(n, o)) / dot(n, d)
                    if 0 <= t < hit[0]:
                        hit = (t, None, ([o[i] + t * d[i] for i in range(3)], n))
            if best is None or hit[0] < best[1][0]:
                best = (name, hit)
            break
    if best is None:
        return {"hit": False}
    name, (dist, h, cut) = best
    if cut is not None:
        point, n = cut
        return {"hit": True, "part": name, "face": -1, "ref": name,
                "point": [round(c, 4) + 0.0 for c in point], "normal": [round(c, 4) + 0.0 for c in n],
                "distance": round(dist, 4), "face_type": "section cut"}
    faces = m.faces(name)
    idx = next((i for i, f in enumerate(faces) if f == h.face), -1)
    out = {"hit": True, "part": name, "face": idx, "ref": f"{name}/f{idx}",
           "point": _xyz(h.point, 4), "normal": _xyz(h.normal, 4),
           "distance": round(float(h.distance), 4), "face_type": str(h.face.geom_type)}
    with _quiet():
        out["radius"] = round(float(h.face.radius), 6)
    return out


# Suppresses a face or edge without a radius, including OCP's None value.
class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        return kind is not None and issubclass(kind, (ValueError, TypeError, AttributeError))


# Measures one quantity exactly: distance between two references, a face's or edge's radius,
# a part's or face's bounding box, volume or area.
# Returns: {"what", "value" (mm, mm2 or mm3), "units", "of": [refs], "detail"}.
# Errors: ValueError for an unknown quantity or a reference that has no such quantity.
def measure(m: Model, what: str, a: str, b: str = "") -> dict:
    ka, _, sa, _ = m.ref(a)
    if what == "distance":
        if not b:
            raise ValueError("a distance needs two references, a and b")
        kb, _, sb, _ = m.ref(b)
        # A face or an edge is measured as itself: a face as a shell of one face.
        x = sa.to_shell() if ka == "face" else sa
        y = sb.to_shell() if kb == "face" else sb
        if ka == "edge" or kb == "edge":
            raise ValueError("distances are between parts and faces; measure an edge's radius")
        return {"what": what, "value": round(float(x.distance_to(y)), 6), "units": "mm",
                "of": [a, b], "detail": "the smallest distance between them (0 when they touch "
                                        "or overlap)"}
    if what == "radius":
        if ka == "part":
            raise ValueError("a radius belongs to a face or an edge: give part/f<n> or part/e<n>")
        try:
            r = float(sa.radius)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{a} has no radius: it is a {sa.geom_type} {ka}") from exc
        return {"what": what, "value": round(r, 6), "units": "mm", "of": [a],
                "detail": f"{sa.geom_type} {ka}"}
    if what == "bbox":
        if ka == "edge":
            raise ValueError("a bounding box is measured for a part or a face")
        bb = sa.bbox()
        lo, hi = _xyz(bb.min, 6), _xyz(bb.max, 6)
        return {"what": what, "value": [round(h - l, 6) for l, h in zip(lo, hi)], "units": "mm",
                "of": [a], "detail": {"min": lo, "max": hi}}
    if what in ("volume", "area"):
        if what == "volume" and ka != "part":
            raise ValueError("a volume is measured for a part")
        if ka == "edge":
            raise ValueError("an area is measured for a part or a face")
        v = float(sa.volume if what == "volume" else sa.area)
        return {"what": what, "value": round(v, 6), "units": "mm3" if what == "volume" else "mm2",
                "of": [a], "detail": "exact, from the kernel"}
    raise ValueError(f"no measurement {what!r}: distance, radius, bbox, volume or area")


# The checks a reviewer can run again on the export, with what each checks.
CHECKS = {"valid": "every part is a valid closed solid (the kernel's validity check)",
          "nonempty": "every part has a volume above zero",
          "solid_count": "how many solids each part holds (one is expected)",
          "interference": "whether any two parts overlap, and by how much volume"}


# Runs one check on every part of the model.
# Returns: {"id", "ok": bool, "label", "items": [str]}.
# Errors: ValueError for an unknown check.
def check(m: Model, cid: str) -> dict:
    names = list(m.parts)
    items, ok = [], True
    if cid == "valid":
        for n in names:
            v = bool(m.parts[n].is_valid())
            ok &= v
            items.append(f"{n}: {'valid' if v else 'NOT valid'}")
    elif cid == "nonempty":
        for n in names:
            v = float(m.parts[n].volume)
            ok &= v > 0
            items.append(f"{n}: volume {round(v, 4)} mm3")
    elif cid == "solid_count":
        for n in names:
            c = len(m.parts[n].solids())
            ok &= c == 1
            items.append(f"{n}: {c} solid{'' if c == 1 else 's'}")
    elif cid == "interference":
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                d = float(m.parts[a].distance_to(m.parts[b]))
                if d > 1e-9:
                    items.append(f"{a} and {b}: apart, smallest distance {round(d, 6)} mm")
                    continue
                common = m.parts[a] & m.parts[b]
                v = float(common.volume) if common is not None and common.faces() else 0.0
                ok &= v <= 1e-9
                items.append(f"{a} and {b}: " + (f"OVERLAP of {round(v, 6)} mm3" if v > 1e-9
                                                 else "touching, no overlap"))
    else:
        raise ValueError(f"no check {cid!r}; the checks are " + ", ".join(CHECKS))
    return {"id": cid, "ok": bool(ok), "label": CHECKS[cid], "items": items}


# Returns the dot product of two vectors given as sequences.
def dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


# Answers one request.
def answer(m: Model, req: dict) -> dict:
    op = req.get("op")
    if op == "parts":
        return {"ok": True, "parts": [_part_facts(m, n) for n in m.parts]}
    if op == "tessellate":
        return {"ok": True, **tessellate(m, str(req["out"]), str(req.get("root") or "model"))}
    if op == "raycast":
        return {"ok": True, **raycast(m, req["origin"], req["direction"], req.get("parts"),
                                      req.get("clip"))}
    if op == "check":
        return {"ok": True, "result": check(m, str(req.get("id") or ""))}
    if op == "checks":
        return {"ok": True, "checks": CHECKS}
    if op == "measure":
        return {"ok": True, **measure(m, str(req.get("what") or ""), str(req.get("a") or ""),
                                      str(req.get("b") or ""))}
    return {"ok": False, "error": f"no such request {op!r}"}


# The worker's entry point: sys.argv[1] is {"model": <STEP path>}. Says {"ready": true, "parts":
# [names]} (or {"ready": false, "error"}), then answers each stdin line until it ends.
def main() -> int:
    try:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    except (ValueError, OSError):
        # macOS cannot lower RLIMIT_AS (setrlimit fails with "current limit exceeds maximum
        # limit"), so the address-space cap holds on Linux only; the Mac worker's other
        # confinement (Seatbelt policy, no network, CPU time in the parent) is unchanged.
        if sys.platform != "darwin":
            raise
    cfg = json.loads(sys.argv[1])
    try:
        m = Model(str(cfg["model"]))
    except Exception as exc:  # noqa: BLE001 - a model that cannot be read says why
        _say({"ready": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
        return 3
    _say({"ready": True, "parts": list(m.parts)})
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            _say(answer(m, json.loads(line)))
        except Exception as exc:  # noqa: BLE001 - every request gets an answer
            _say({"ok": False, "error": f"{str(exc)[:400]}" if isinstance(exc, ValueError)
                  else f"{type(exc).__name__}: {str(exc)[:300]}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
