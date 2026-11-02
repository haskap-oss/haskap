# harness/writing/figures.py
# Purpose: Plots recorded run outputs as SVG/PDF with per-point provenance and a vector element map.
# Used by: harness.loop.engine's declared figure check and Illustrator acceptance tests.

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from harness.documents import charts


class RenderError(ValueError):
    pass


def _rows(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("rows", "results", "measurements", "metrics"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    return []


def _series(figure_spec: dict, rows: list[dict]) -> tuple[list[dict], list[dict]]:
    output, provenance = [], []
    for index, wanted in enumerate(figure_spec.get("series") or [], 1):
        if not isinstance(wanted, dict):
            raise RenderError(f"series {index} must be an object")
        name = str(wanted.get("name") or f"Series {index}")
        x_field = wanted.get("x") or figure_spec.get("x") or "epoch"
        y_field = wanted.get("y") or wanted.get("field")
        if not isinstance(y_field, str) or not y_field:
            raise RenderError(f"series {name} needs a recorded y field")
        xs, ys, evidence = [], [], []
        for row_index, row in enumerate(rows):
            if not isinstance(row, dict) or y_field not in row:
                continue
            y = row[y_field]
            if not isinstance(y, int | float) or isinstance(y, bool):
                raise RenderError(f"series {name}'s {y_field} is not numeric in every selected row")
            xs.append(row.get(x_field, row_index + 1))
            ys.append(float(y))
            evidence.append({"row": row_index + 1,
                             "run_id": row.get("run_id") or row.get("measurement_id") or "",
                             "measurement_id": row.get("measurement_id") or "",
                             "x": xs[-1], "value": float(y), "field": y_field})
        if not ys:
            raise RenderError(f"series {name} selects no recorded values")
        output.append({"name": name, "x": xs, "y": ys})
        provenance.extend({"series": name, **row} for row in evidence)
    if not output:
        raise RenderError("the figure declares no data series")
    return output, provenance


def _rgb(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _pdf(scene: charts.Scene) -> bytes:
    commands = []
    for mark in scene.marks:
        kind = mark[0]
        if kind == "rect":
            _x0, y0, x1, y1, colour, fill, _stroke, width = mark[1:]
            r, g, b = _rgb(fill or colour)
            commands.append(f"{r:.3f} {g:.3f} {b:.3f} rg {x1 - _x0:.2f} {y1 - y0:.2f} re f")
        elif kind == "line":
            points, width, colour = mark[1:]
            r, g, b = _rgb(colour)
            path = " ".join(f"{x:.2f} {scene.height - y:.2f} {'m' if i == 0 else 'l'}"
                            for i, (x, y) in enumerate(points))
            commands.append(f"{r:.3f} {g:.3f} {b:.3f} RG {width:.2f} w {path} S")
        elif kind == "dot":
            x, y, radius, colour, _stroke = mark[1:]
            r, g, b = _rgb(colour)
            commands.append(f"{r:.3f} {g:.3f} {b:.3f} rg {x - radius:.2f} "
                            f"{scene.height - y - radius:.2f} {2 * radius:.2f} {2 * radius:.2f} re f")
        elif kind == "text":
            x, y, text, size, colour, _anchor, bold = mark[1:]
            r, g, b = _rgb(colour)
            safe = str(text).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"BT /{'F2' if bold else 'F1'} {size:.1f} Tf {r:.3f} {g:.3f} {b:.3f} rg "
                            f"{x:.2f} {scene.height - y:.2f} Td ({safe}) Tj ET")
    stream = "\n".join(commands).encode("latin-1", "replace")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {scene.width} {scene.height}] "
               "/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> /Contents 4 0 R >>".encode(),
               b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(out)


def _elements(scene: charts.Scene, provenance: list[dict]) -> list[dict]:
    dots = [m for m in scene.marks if m[0] == "dot"]
    selected = dots[-len(provenance):] if provenance else []
    out = []
    for mark, evidence in zip(selected, provenance, strict=False):
        _kind, x, y, radius, _colour, _stroke = mark
        out.append({"id": f"point-{len(out) + 1}", "kind": "data-point",
                    "label": f"{evidence['series']} · {evidence['x']} · {evidence['value']:g}",
                    "box": {"x": max(0, (x - radius) / scene.width), "y": max(0, (y - radius) / scene.height),
                            "width": min(1, 2 * radius / scene.width),
                            "height": min(1, 2 * radius / scene.height)},
                    "provenance": evidence})
    for i, mark in enumerate(m for m in scene.marks if m[0] == "text"):
        _kind, x, y, text, size, _colour, _anchor, _bold = mark
        out.append({"id": f"label-{i + 1}", "kind": "axis" if "label" in text.lower() else "legend",
                    "label": text, "box": {"x": max(0, x / scene.width), "y": max(0, y / scene.height),
                                          "width": min(1, len(text) * size / scene.width),
                                          "height": min(1, 2 * size / scene.height)}})
    return out


def render(figure_spec: dict, *, data_dir: Path, out_dir: Path) -> dict:
    if not isinstance(figure_spec, dict):
        raise RenderError("figure specification must be an object")
    ref = figure_spec.get("data") or figure_spec.get("source")
    if not isinstance(ref, str) or not ref or Path(ref).is_absolute() or ".." in Path(ref).parts:
        raise RenderError("figure data must name a recorded output inside the run")
    data_path = Path(data_dir) / ref
    if not data_path.is_file():
        raise RenderError(f"recorded figure data does not exist: {ref}")
    try:
        data = json.loads(data_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise RenderError(f"recorded figure data is not JSON: {exc}") from exc
    rows = _rows(data)
    series, provenance = _series(figure_spec, rows)
    if not all(row["run_id"] or row["measurement_id"] for row in provenance):
        raise RenderError("every plotted point needs its recorded run or measurement id")
    chart = {"kind": figure_spec.get("kind") or "line", "format": "svg",
             "title": figure_spec.get("title") or "", "x_label": figure_spec.get("x_label") or "",
             "y_label": figure_spec.get("y_label") or "", "width": int(figure_spec.get("width") or 960),
             "height": int(figure_spec.get("height") or 540), "series": series}
    problems = charts.check(chart)
    if problems:
        raise RenderError(" ".join(problems))
    scene = charts.layout(chart)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = str(figure_spec.get("name") or "figure")
    svg = out_dir / f"{stem}.svg"
    pdf = out_dir / f"{stem}.pdf"
    svg.write_bytes(charts.render(chart)[1])
    pdf.write_bytes(_pdf(scene))
    return {"svg": svg, "pdf": pdf, "elements": _elements(scene, provenance),
            "provenance": {"data": ref, "sha256": hashlib.sha256(data_path.read_bytes()).hexdigest(),
                           "points": provenance}}
