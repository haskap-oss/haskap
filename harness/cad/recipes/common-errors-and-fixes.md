# Common errors and their fixes

Techniques: error, exception, traceback, debugging, ValueError, kernel error, failed boolean, fillet too large, shell failed, touching parts, separate solids, wrong placement, PARTS missing, font, file not found
Use for: when cad_run reports that the model did not build, or the CAD check fails a part

Read the message first: build123d raises `ValueError` for invalid inputs and selections;
kernel failures often come from touching or tangent geometry.

| Message or symptom | Cause and fix |
|---|---|
| `the source sets no PARTS` | End the source with `PARTS = [part, ...]`. |
| `PARTS item 1 is a Sketch/Edge, not a shape` | Extrude or revolve the sketch; parts are solids. |
| CAD check: a part is `N solids` | The part has pieces that do not touch (a boss in the air, mirrored halves with a gap) or separate components were put into one part. Overlap the pieces (0.01-0.5 mm) or make each component its own part. |
| A fuse is not a closed, manifold solid | The operands touch only along an edge, at a point or tangentially. Move one so they overlap by a little; combine several tools first and cut once (`part - (t1 + t2)` or `part - [t1, t2]`). |
| A fillet radius is too large | Use a smaller radius, fillet fewer edges at once, or fillet before cutting nearby features. |
| An offset or shell fails | Thinner wall, smaller fillets, or shell before filleting; for lofts, subtract an inner loft instead. |
| A selection has the wrong number of shapes | Narrow it (`filter_by(Axis.Z)`, `sort_by(Axis.Z)`, `.filter_by(...)`) or take one (`[0]`) knowingly. |
| `no font file .../Lato-Regular.ttf` | Haskap's CAD tools hold no font, so `Text` needs a font file the task provides; otherwise leave lettering out and say so. |
| A face cannot be used as a workplane | `Plane(face)` needs a planar face; on a curved face place the feature with `Pos`/`Rot` or an explicit `Plane`. |
| A part is in the wrong place or orientation | `Rot(...) * shape.translate((x, y, z))` moves first and then swings around the origin (method calls bind before `*`). Write `Pos(...) * Rot(...) * shape`. `Rot(90)` turns about X: write `Rot(0, 0, 90)` for Z. |
| A cut removes nothing (volume unchanged) | The tool does not reach the material: `Plane(face)` uses the face centre, which features move; place with a fixed plane `Plane.XY.offset(z)` or explicit coordinates; make through-hole tools longer than the part. |
| A hole is not found by hole checks | The bore is a surface of revolution (from `revolve`) or a spline: cut it with `Cylinder`. |
| `PermissionError` / file errors | The source may not write files: remove `export_*`, `show()` and file writes; Haskap exports. |
| `The limit of ... CAD runs` / time or memory limit | Fewer, larger edits between runs; avoid huge patterns of tiny Booleans (build one sketch and extrude it once). |

```python
from build123d import *

PARAMS = dict(l=40.0, w=30.0, t=8.0, boss_d=12.0, boss_h=10.0, hole_d=4.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

plate = Box(P["l"], P["w"], P["t"], align=MIN)
# the boss overlaps the plate by 0.2 mm, so the fuse joins faces instead of touching
boss = Cylinder(P["boss_d"] / 2, P["boss_h"] + 0.2, align=MIN).translate((0, 0, P["t"] - 0.2))
part = plate + boss
# tools combined and cut once; each is longer than the material is thick
tools = [Cylinder(P["hole_d"] / 2, 3 * (P["t"] + P["boss_h"]))] + \
    [Pos(x, 0, 0) * Cylinder(P["hole_d"] / 2, 3 * P["t"]) for x in (-14.0, 14.0)]
part -= tools
# select only the circular boss joint, not cylindrical seam edges
boss_joint = part.edges().filter_by(GeomType.CIRCLE).filter_by_position(Axis.Z, P["t"], P["t"])
boss_joint = boss_joint.filter_by(lambda e: abs(e.radius - P["boss_d"] / 2) < 1e-6)
part = fillet(boss_joint, 1.0)
part.label = "block"

assert len(part.solids()) == 1 and part.is_valid
PARTS = [part]
```

Checks:
- The block has 3 holes of diameter 4 mm.
- All parts are valid solids.
