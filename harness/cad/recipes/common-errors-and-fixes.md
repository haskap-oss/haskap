# Common errors and their fixes

Techniques: error, exception, traceback, debugging, ModelingError, KernelError, failed boolean, fillet too large, shell failed, touching parts, separate solids, wrong placement, PARTS missing, font, file not found
Use for: when cad_run reports that the model did not build, or the CAD check fails a part

Read the message first: smlibpy's `ModelingError` says what cannot work and how to change it;
`KernelError` is the kernel failing, usually on touching or tangent geometry.

| Message or symptom | Cause and fix |
|---|---|
| `the source sets no PARTS` | End the source with `PARTS = [part, ...]`. |
| `PARTS item 1 is a Sketch/Edge, not a shape` | Extrude or revolve the sketch; parts are solids. |
| CAD check: a part is `N solids` | The part has pieces that do not touch (a boss in the air, mirrored halves with a gap) or separate components were put into one part. Overlap the pieces (0.01-0.5 mm) or make each component its own part. |
| `fuse: the kernel returned a result that is not a closed, manifold solid` | The operands touch only along an edge, at a point or tangentially. Move one so they overlap by a little; combine several tools first and cut once (`part - (t1 + t2)` or `part - [t1, t2]`). |
| `fillet: the radius is too large ... (largest possible setback here: s)` | Use a radius below s, fillet fewer edges at once, or fillet before cutting nearby features. |
| `shell: two walls of t do not fit` / `shell failed` | Thinner wall, smaller fillets, or shell before filleting; for lofts, subtract an inner loft instead. |
| `expected exactly one shape, got N` | A selection matched several faces or edges: narrow it (`.facing(Z)`, `.max_by(Z)`, `.filter_by(...)`) or take one (`[0]`) knowingly. |
| `no font file .../Lato-Regular.ttf` | Haskap's CAD tools hold no font, so `Text` needs a font file the task provides; otherwise leave lettering out and say so. |
| `a cylinder face has no plane` | `.on(face)` needs a planar face; on a curved face place the feature with `Pos`/`Rot` or a `Plane`. |
| A part is in the wrong place or orientation | `Rot(...) * shape.translate(...)` moves first and then swings around the origin (method calls bind before `*`). Write `Pos(...) * Rot(...) * shape`. `Rot(90)` turns about X: write `Rot(z=90)`. |
| A cut removes nothing (volume unchanged) | The tool does not reach the material: `.on(face)` uses the face centroid, which features move; place with a fixed plane `Plane.XY.offset(z)` or explicit coordinates; make through-hole tools longer than the part. |
| A hole is not found by hole checks | The bore is a surface of revolution (from `revolve`) or a spline: cut it with `Cylinder`. |
| `PermissionError` / file errors | The source may not write files: remove `export_*`, `show()` and file writes; Haskap exports. |
| `The limit of ... CAD runs` / time or memory limit | Fewer, larger edits between runs; avoid huge patterns of tiny Booleans (build one sketch and extrude it once). |

```python
from smlibpy import *

PARAMS = dict(l=40.0, w=30.0, t=8.0, boss_d=12.0, boss_h=10.0, hole_d=4.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

plate = Box(P["l"], P["w"], P["t"], align=MIN)
# the boss overlaps the plate by 0.2 mm, so the fuse joins faces instead of touching
boss = Cylinder(P["boss_d"] / 2, P["boss_h"] + 0.2, align=MIN).translate(0, 0, P["t"] - 0.2)
part = plate + boss
# tools combined and cut once; each is longer than the material is thick
tools = [Cylinder(P["hole_d"] / 2, 3 * (P["t"] + P["boss_h"]))] + \
    [Pos(x, 0, 0) * Cylinder(P["hole_d"] / 2, 3 * P["t"]) for x in (-14.0, 14.0)]
part -= tools
# a fillet radius checked against the space it rounds (the boss joint)
part = part.fillet(part.edges().concave(), 1.0)
part = part.named("block")

assert len(part.solids()) == 1 and part.is_valid()
PARTS = [part]
```

Checks:
- The block has 3 holes of diameter 4 mm.
- All parts are valid solids.
