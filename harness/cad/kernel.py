# harness/cad/kernel.py
# Purpose: The small build123d/OCP surface used by Haskap's CAD driver, measurements and offline renders.
# Used by: copied beside harness.cad.driver by harness.cad.confined; never imported by Haskap's Python.

from __future__ import annotations

import itertools
import math
import struct
import zlib
from types import SimpleNamespace

import build123d as bd
import numpy as np
from OCP.BRepGProp import BRepGProp
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Trsf
from OCP.GProp import GProp_GProps
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

# build123d 0.13 exposes Vector components as X/Y/Z. The measurement record code uses
# lower-case vector components, as earlier build123d releases and OCP's Python examples do.
for _lower, _upper in (("x", "X"), ("y", "Y"), ("z", "Z")):
    for _kind in (bd.Vector, bd.Vertex):
        if not hasattr(_kind, _lower):
            setattr(_kind, _lower, property(lambda self, name=_upper: getattr(self, name)))


def _vector(value):
    if all(hasattr(value, name) for name in ("x", "y", "z")):
        return value
    return bd.Vector(value.X(), value.Y(), value.Z())


def _vec(value):
    value = _vector(value)
    return tuple(float(x) for x in (value.x, value.y, value.z))


def _geom(value):
    raw = getattr(value, "geom_type", "")
    return str(getattr(raw, "name", raw)).lower()


def adapt(value):
    return ShapeAdapter(value) if isinstance(value, bd.Shape) and not isinstance(value, ShapeAdapter) else value


class ShapeList(list):
    def circles(self):
        return ShapeList(x for x in self if _geom(x) == "circle")

    def planar(self):
        return ShapeList(x for x in self if _geom(x) == "plane")

    def cylinders(self):
        return ShapeList(x for x in self if _geom(x) == "cylinder")


class AxisAdapter:
    def __init__(self, axis):
        self.origin = _vector(axis.position)
        self.direction = _vector(axis.direction)


class MassProperties:
    def __init__(self, shape):
        volume, area = GProp_GProps(), GProp_GProps()
        BRepGProp.VolumeProperties_s(shape.wrapped, volume)
        BRepGProp.SurfaceProperties_s(shape.wrapped, area)
        self.volume, self.area = volume.Mass(), area.Mass()
        self.center = _vector(volume.CentreOfMass())
        axes = volume.PrincipalProperties()
        self.principal_axes = tuple(_vector(x) for x in (
            axes.FirstAxisOfInertia(), axes.SecondAxisOfInertia(), axes.ThirdAxisOfInertia()))


class ShapeAdapter:
    def __init__(self, shape):
        object.__setattr__(self, "raw", shape)

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def __and__(self, other):
        return adapt(self.raw & unwrap(other))

    def __rand__(self, other):
        return adapt(unwrap(other) & self.raw)

    def __repr__(self):
        return repr(self.raw)

    def __eq__(self, other):
        return isinstance(other, ShapeAdapter) and self.raw.wrapped.IsSame(other.raw.wrapped)

    @property
    def name(self):
        return self.raw.label

    @property
    def geom_type(self):
        return _geom(self.raw)

    @property
    def axis(self):
        return AxisAdapter(self.raw.axis_of_rotation)

    @property
    def start(self):
        return self.raw.start_point()

    def named(self, name):
        self.raw.label = str(name)
        return self

    def distance_to(self, other):
        return self.raw.distance_to(unwrap(other))

    def point_at(self, parameter):
        return self.raw.position_at(parameter)

    def to_shell(self):
        return adapt(self.raw.to_shell() if hasattr(self.raw, "to_shell") else bd.Shell([self.raw]))

    def bbox(self):
        return self.raw.bounding_box()

    def is_valid(self):
        return bool(self.raw.is_valid)

    def mass_properties(self):
        return MassProperties(self.raw)

    def solids(self):
        return ShapeList(adapt(x) for x in self.raw.solids())

    def faces(self):
        return ShapeList(adapt(x) for x in self.raw.faces())

    def edges(self):
        return ShapeList(adapt(x) for x in self.raw.edges())

    def vertices(self):
        return ShapeList(adapt(x) for x in self.raw.vertices())

    def outer_wire(self):
        return adapt(self.raw.outer_wire())

    def inner_wires(self):
        return ShapeList(adapt(x) for x in self.raw.inner_wires())

    def interior_point(self):
        try:
            return self.raw.position_at(0.5, 0.5)
        except (TypeError, ValueError, AttributeError):
            return self.raw.center()

    def moved(self, location):
        return adapt(self.raw.moved(unwrap(location)))

    def raycast(self, origin, direction):
        intersector = IntCurvesFace_ShapeIntersector()
        intersector.Load(self.raw.wrapped, 1e-7)
        intersector.Perform(gp_Lin(gp_Pnt(*origin), gp_Dir(*direction)), 0.0, float("inf"))
        hits = []
        for i in range(1, intersector.NbPnt() + 1):
            face = adapt(bd.Face(intersector.Face(i)))
            point = _vector(intersector.Pnt(i))
            normal = _vector(face.normal_at(point))
            hits.append(SimpleNamespace(point=point, normal=normal, face=face,
                                        distance=intersector.WParameter(i)))
        return sorted(hits, key=lambda h: h.distance)


def unwrap(value):
    return value.raw if isinstance(value, (ShapeAdapter, Location, Plane)) else value


class Location:
    def __init__(self, value=None):
        if isinstance(value, Location):
            self.raw = value.raw
        elif isinstance(value, Plane):
            self.raw = value.raw.location
        elif isinstance(value, bd.Location):
            self.raw = value
        elif isinstance(value, bd.Plane):
            self.raw = value.location
        elif value is None:
            self.raw = bd.Location()
        else:
            rows = np.asarray(value, dtype=float)
            transform = gp_Trsf()
            transform.SetValues(*rows[:3, :].reshape(-1).tolist())
            self.raw = bd.Location(transform)

    @property
    def matrix(self):
        return matrix_of(self.raw)

    def inverse(self):
        return Location(self.raw.inverse())


class Plane:
    def __init__(self, origin=(0, 0, 0), x_dir=(1, 0, 0), z_dir=(0, 0, 1)):
        self.raw = bd.Plane(origin=origin, x_dir=x_dir, z_dir=z_dir)


def matrix_of(value):
    if isinstance(value, (Location, Plane)):
        value = value.raw
    if isinstance(value, bd.Plane):
        value = value.location
    if isinstance(value, bd.Location):
        transform = value.wrapped.Transformation()
        return [[float(transform.Value(i, j)) for j in range(1, 5)] for i in range(1, 4)] + [
            [0.0, 0.0, 0.0, 1.0]]
    return value


def import_step(path):
    compound = bd.import_step(path)
    children = [adapt(x) for x in compound.children]
    return children or [adapt(compound)]


def tessellate(shape, tolerance=0.02):
    vertices, triangles = unwrap(shape).tessellate(tolerance)
    return SimpleNamespace(vertices=[_vec(v) for v in vertices], triangles=triangles, normals=None)


def export_step(shapes, path, unit="mm", name="assembly"):
    raws = [unwrap(x) for x in (shapes if isinstance(shapes, (list, tuple, ShapeList)) else [shapes])]
    if len(raws) == 1:
        shape = raws[0]
        shape.label = shape.label or str(name)
    else:
        shape = bd.Compound(children=raws)
        shape.label = str(name)
    units = getattr(bd.Unit, str(unit).upper(), bd.Unit.MM)
    if not bd.export_step(shape, path, unit=units):
        raise ValueError(f"could not export {path}")


def _edges(shape, origin, up, look_at):
    return shape.project_to_viewport(origin, viewport_up=up, look_at=look_at)


def _polylines(edges):
    return [[_vec(e.position_at(i / 20)) for i in range(21)] for e in edges if e.length > 1e-9]


def _projected(model_shapes, view, section=None):
    shapes = [unwrap(s) for s in model_shapes]
    compound = shapes[0] if len(shapes) == 1 else bd.Compound(children=shapes)
    center = _vec(compound.center())
    if section:
        point, normal = section
        plane = bd.Plane(origin=point, z_dir=normal)
        cut = []
        for shape in shapes:
            try:
                result = shape.split(plane, keep=bd.Keep.TOP)
                if isinstance(result, (list, tuple, bd.ShapeList)):
                    cut.extend(x for x in result if x is not None)
                elif result is not None:
                    cut.append(result)
            except (ValueError, TypeError, RuntimeError):
                cut.append(shape)
        compound = cut[0] if len(cut) == 1 else bd.Compound(children=cut)
    if "direction" in view:
        direction = _unit_vector(view["direction"])
        origin = tuple(center[i] + 1000 * direction[i] for i in range(3))
        up = view.get("up", (0, 0, 1))
    else:
        name = str(view.get("name", ""))
        fixed = {"front": (0, -1, 0), "top": (0, 0, 1), "right": (1, 0, 0), "iso": (1, -1, 1)}
        direction = fixed.get(name)
        if direction is None:
            az, el = math.radians(view.get("azimuth", 45)), math.radians(view.get("elevation", 35.264))
            direction = (math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el))
        direction = _unit_vector(direction)
        origin = tuple(center[i] + 1000 * direction[i] for i in range(3))
        up = (0, 1, 0) if name == "top" or abs(direction[2]) > 0.99 else (0, 0, 1)
    visible, hidden = _edges(compound, origin, up, center)
    return _polylines(visible), _polylines(hidden)


def _unit_vector(value):
    length = math.sqrt(sum(float(x) ** 2 for x in value)) or 1.0
    return tuple(float(x) / length for x in value)


def _layout(lines, size, padding=24):
    points = [p for line in lines for p in line]
    if not points:
        return [], 1.0, 0.0, 0.0
    xmin, xmax = min(p[0] for p in points), max(p[0] for p in points)
    ymin, ymax = min(p[1] for p in points), max(p[1] for p in points)
    scale = min((size[0] - 2 * padding) / max(xmax - xmin, 1e-9),
                (size[1] - 2 * padding) / max(ymax - ymin, 1e-9))
    ox, oy = (xmin + xmax) / 2, (ymin + ymax) / 2
    placed = [[(size[0] / 2 + (p[0] - ox) * scale, size[1] / 2 - (p[1] - oy) * scale)
               for p in line] for line in lines]
    return placed, scale, ox, oy


def _png(path, visible, hidden, size):
    width, height = size
    pixels = bytearray([255]) * (width * height * 3)

    def pixel(x, y, color):
        x, y = round(x), round(y)
        if 0 <= x < width and 0 <= y < height:
            at = (y * width + x) * 3
            pixels[at:at + 3] = bytes(color)

    def line(a, b, color, dashed=False):
        steps = max(1, int(max(abs(b[0] - a[0]), abs(b[1] - a[1]))))
        for i in range(steps + 1):
            if dashed and (i // 5) % 2:
                continue
            t = i / steps
            pixel(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, color)

    for lines, color, dashed in ((hidden, (140, 145, 150), True), (visible, (20, 25, 30), False)):
        for poly in lines:
            for a, b in itertools.pairwise(poly):
                line(a, b, color, dashed)
    rows = b"".join(b"\0" + bytes(pixels[y * width * 3:(y + 1) * width * 3]) for y in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as fh:
        fh.write(data)


def render(*shapes, path, view, size=(800, 600), section=None):
    name = str(view.get("name", "view")) if isinstance(view, dict) else str(view)
    spec = dict(view) if isinstance(view, dict) else {"name": name}
    spec.setdefault("name", name)
    visible, hidden = _projected(shapes, spec, section)
    all_lines = visible + hidden
    placed, _scale, _ox, _oy = _layout(all_lines, size)
    _png(path, placed[:len(visible)], placed[len(visible):], size)


def projection(shapes, view, size, section=None):
    visible, hidden = _projected(shapes, view, section)
    placed, scale, ox, oy = _layout(visible + hidden, size)
    return {"visible": placed[:len(visible)], "hidden": placed[len(visible):], "scale": scale,
            "origin": [ox, oy], "size": list(size)}


__all__ = ["Location", "Plane", "ShapeAdapter", "ShapeList", "adapt", "export_step", "import_step",
           "matrix_of", "projection", "render", "tessellate", "unwrap"]
