# harness/cad/drawing.py
# Purpose: Generates dimensioned third-angle engineering drawings and their resolved element maps from a build123d model.
# Used by: copied beside the CAD driver by harness.cad.confined; called after each successful source export.

from __future__ import annotations

import hashlib
import json
import os

from haskap_cad_kernel import projection, unwrap

WIDTH, HEIGHT = 1600, 1500


def _escape(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _number(value):
    return f"{float(value):.6g}"


def _param_for(params, value, *, diameter=False):
    matches = []
    for name, raw in params.items():
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            continue
        candidates = (2 * float(raw),) if diameter else (float(raw), 2 * float(raw))
        if any(abs(candidate - value) <= max(1e-5, abs(value) * 1e-6) for candidate in candidates):
            matches.append(name)
    return min(matches, key=lambda n: (0 if any(w in n.lower() for w in
            ("diameter", "_d", "width", "length", "height", "thick", "radius", "_r")) else 1, n)) \
        if matches else ""


def _scene(model, details, source, candidate):
    marks, elements = [], []
    shapes = [unwrap(shape) for _name, shape in model.parts]
    panels = [("front", (35, 70)), ("top", (35, 480)), ("right", (805, 70)),
              ("iso", (805, 480))]
    internal = any(details.get(name, {}).get("holes") for name, _shape in model.parts)
    if internal or len(model.parts) > 1:
        panels.append(("section", (805, 890)))
    for name, (x, y) in panels:
        spec = {"name": name, "direction": (0.35, -1.0, -0.6)} if name == "section" else {"name": name}
        section = None
        if name == "section":
            boxes = [shape.bounding_box() for shape in shapes]
            corners = [((b.min.x, b.min.y, b.min.z), (b.max.x, b.max.y, b.max.z)) for b in boxes]
            point = [(min(lo[i] for lo, _hi in corners) + max(hi[i] for _lo, hi in corners)) / 2
                     for i in range(3)]
            section = (point, (0, 1, 0))
        projected = projection(shapes, spec, (720, 340), section)
        marks.append(("text", x, y - 22, name.upper() + (" · third angle" if name == "front" else ""), 20, False))
        for kind, dash in (("hidden", "6 5"), ("visible", "")):
            for line in projected[kind]:
                points = [(x + px, y + py) for px, py in line]
                marks.append(("line", points, 1.1 if kind == "visible" else 0.7, dash))
        box = _box(x, y, 720, 340)
        elements.append(_element("view-" + name, "section-line" if name == "section" else "view",
                                 name.upper(), box, {"projection": "third-angle", "follows": source}))
    for index, (name, _shape) in enumerate(model.parts):
        facts = details.get(name) or {}
        bounds = facts.get("bbox") or []
        if len(bounds) == 6:
            extents = [bounds[i + 3] - bounds[i] for i in range(3)]
            for axis, value in zip("XYZ", extents):
                parameter = _param_for(model.params, value)
                if not parameter:
                    continue
                y = 920 + len(elements) % 6 * 28
                label = f"{name} {axis} {parameter} = {_number(value)} {model.units}"
                marks.append(("text", 45, y, label, 16, False))
                elements.append(_element(f"dimension-{name}-{axis}", "dimension", label,
                                         _box(40, y - 18, 500, 24),
                                         {"parameter": parameter, "part": name, "value": value,
                                          "units": model.units, "source": source}))
        for hole_index, hole in enumerate(facts.get("holes") or [], 1):
            diameter = float(hole["diameter"])
            parameter = _param_for(model.params, diameter, diameter=True)
            label = f"Ø{_number(diameter)} THRU · {name}"
            if parameter:
                label += f" · {parameter}"
            y = 70 + (hole_index - 1) * 28 + (index % 3) * 90
            marks.append(("text", 1190, y, label, 16, False))
            elements.append(_element(f"hole-{name}-{hole_index}", "callout", label,
                                     _box(1180, y - 18, 360, 24),
                                     {"parameter": parameter, "part": name, "diameter": diameter,
                                      "axis": hole.get("axis"), "span": hole.get("span")}))
    parts_y = 1270
    marks.append(("text", 45, parts_y, "PARTS LIST", 18, True))
    for index, (name, _shape) in enumerate(model.parts, 1):
        parent = model.parents.get(name, model.name)
        marks.append(("text", 45, parts_y + index * 25, f"{index}  {name}  ·  {parent}", 15, False))
    elements.append(_element("parts-list", "parts-list", f"{len(model.parts)} parts",
                             _box(38, parts_y - 22, 650, 30 + 25 * len(model.parts)),
                             {"parts": [{"name": name, "parent": model.parents.get(name, model.name)}
                                        for name, _shape in model.parts]}))
    build = str((candidate or {}).get("commit") or "working build")
    title = [f"PART: {model.name}", f"UNITS: {model.units} · SCALE: FIT · PROJECTION: THIRD ANGLE",
             "GENERAL TOLERANCE: ±0.1 mm unless stated", f"SOURCE: {source} · BUILD: {build}",
             "Drawn by Haskap · Sheet 1 of 1"]
    for index, text in enumerate(title):
        marks.append(("text", 800, 1320 + index * 27, text, 16, index == 0))
    elements.append(_element("title-block", "title-block", title[0], _box(790, 1295, 770, 155),
                             {"name": model.name, "units": model.units, "scale": "fit",
                              "projection": "third-angle", "tolerance": "±0.1 mm",
                              "source": source, "build": build, "drawn_by": "Haskap", "sheet": 1}))
    return marks, elements


def _box(x, y, width, height):
    return {"x": round(x / WIDTH, 6), "y": round(y / HEIGHT, 6),
            "width": round(width / WIDTH, 6), "height": round(height / HEIGHT, 6)}


def _element(eid, kind, label, box, provenance):
    return {"id": eid, "kind": kind, "label": label, "box": box, "provenance": provenance}


def _svg(marks):
    out = [(f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
            f'viewBox="0 0 {WIDTH} {HEIGHT}">'), '<rect width="100%" height="100%" fill="white"/>',
           '<g fill="none" stroke="#182028" stroke-width="1">',
           f'<rect x="20" y="20" width="{WIDTH - 40}" height="{HEIGHT - 40}"/></g>']
    for mark in marks:
        if mark[0] == "line":
            _kind, points, width, dash = mark
            data = " ".join(f"{x:.2f},{y:.2f}" for x, y in points)
            extra = f' stroke-dasharray="{dash}"' if dash else ""
            out.append(f'<polyline points="{data}" fill="none" stroke="#28323c" stroke-width="{width}"{extra}/>')
        else:
            _kind, x, y, text, size, bold = mark
            out.append(f'<text x="{x}" y="{y}" font-family="sans-serif" font-size="{size}" '
                       f'fill="#182028"{(" font-weight=\"700\"" if bold else "")}>{_escape(text)}</text>')
    out.append("</svg>")
    return ("\n".join(out) + "\n").encode()


def _pdf(marks):
    commands = ["0.08 0.1 0.12 RG 1 w 20 20 m 1580 20 l 1580 1480 l 20 1480 l h S"]
    for mark in marks:
        if mark[0] == "line":
            _kind, points, width, dash = mark
            path = " ".join(f"{x:.2f} {HEIGHT - y:.2f} {'m' if i == 0 else 'l'}"
                            for i, (x, y) in enumerate(points))
            pattern = f"[{dash}] 0 d" if dash else "[] 0 d"
            commands.append(f"0.12 0.16 0.2 RG {width} w {pattern} {path} S")
        else:
            _kind, x, y, text, size, bold = mark
            safe = str(text).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"BT /{'F2' if bold else 'F1'} {size} Tf 0.08 0.1 0.12 rg "
                            f"{x} {HEIGHT - y} Td ({safe}) Tj ET")
    stream = "\n".join(commands).encode("latin-1", "replace")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] "
               "/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> /Contents 4 0 R >>".encode(),
               b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(out)


def generate(model, details, out, *, source, candidate=None):
    os.makedirs(out, exist_ok=True)
    marks, elements = _scene(model, details, source, candidate or {})
    files = []
    for suffix, data in (("svg", _svg(marks)), ("pdf", _pdf(marks))):
        path = os.path.join(out, "drawing." + suffix)
        with open(path, "wb") as fh:
            fh.write(data)
        files.append({"path": path, "kind": "cad-drawing", "sha256": hashlib.sha256(data).hexdigest(),
                      "bytes": len(data)})
    map_path = os.path.join(out, "drawing-elements.json")
    with open(map_path, "w", encoding="utf-8") as fh:
        json.dump({"format": "haskap-cad-drawing-elements/1", "source": source,
                   "candidate": candidate or {}, "elements": elements}, fh, indent=1)
    return files, elements
