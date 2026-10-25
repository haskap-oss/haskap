# Symmetry: build half, mirror, fuse

Techniques: mirror, symmetry, symmetric part, half model, mirror plane, Plane.YZ, Plane.XZ, mirrored copy
Use for: symmetric brackets, levers, clamps, housings, left and right hand parts

- `part.mirror(plane)` returns a mirrored copy; it does not fuse. Pass the plane explicitly:
  `Plane.YZ` flips X, `Plane.XZ` flips Y (the default), `Plane.XY` flips Z.
- Build the half with all its features (holes, fillets), then `half + half.mirror(Plane.YZ)`.
  Halves must touch or overlap at the mirror plane; with a gap they stay separate solids
  (check `len(part.solids())`).
- A left and a right hand part (mirror images) are two parts: `right = left.mirror(Plane.YZ)`
  named separately.
- For sketches, `Profile(...).mirror(axis)` mirrors while drawing and closes the outline.

```python
from smlibpy import *

PARAMS = dict(half_l=40.0, w=20.0, t=6.0, ear_r=10.0, hole_d=6.0, slot_l=12.0, slot_w=5.0)
P = PARAMS
UNITS = "mm"

# half of a clamp bar: from x = 0 to the round ear at x = half_l
half = Box(P["half_l"], P["w"], P["t"], align=(Align.MIN, Align.CENTER, Align.MIN))
half += Pos(P["half_l"], 0, 0) * Cylinder(P["ear_r"], P["t"], align=(Align.CENTER, Align.CENTER, Align.MIN))
half -= Pos(P["half_l"], 0, 0) * Cylinder(P["hole_d"] / 2, 3 * P["t"])
half -= Pos(P["half_l"] / 2, 0, 0) * Slot(P["slot_l"], P["slot_w"]).extrude(3 * P["t"], both=True)
bar = (half + half.mirror(Plane.YZ)).named("clamp_bar")

# a left and a right hand bracket: mirror images, two parts
left = Box(30, 15, 4, align=Align.MIN) + Box(4, 15, 25, align=Align.MIN)
left = left.translate(-40, 30, 0)
right = left.mirror(Plane.YZ)
left, right = left.named("bracket_left"), right.named("bracket_right")

print("bar solids", len(bar.solids()))
PARTS = [bar, left, right]
```

Checks:
- The model has exactly 3 parts.
- The clamp_bar has 2 holes of diameter 6 mm.
- The bracket_left and the bracket_right do not overlap.
