# Revolved (turned) parts: shafts, bushings, spacers, pulleys, knobs

Techniques: revolve, half section, Profile, turned part, lathe part, stepped shaft, axisymmetric, rotational symmetry
Use for: shafts, bushings, spacers, washers, pulleys, wheels, nozzles, knobs, caps, flanges with a hub

Draw the half section on one side of the axis and revolve it. In smlibpy, draw on XY with x
as the radius and y as the height, place it with `.on(Plane.XZ)` (so sketch y becomes world Z)
and revolve about `Z`. Start and end the profile on the axis for a solid part, or keep it off
the axis for a ring.

- `Profile(start).line_to(x, y)`, `.line_to(x=...)` / `.line_to(y=...)` for horizontal and
  vertical moves, `.fillet(r)` / `.chamfer(d)` right after the move that ends at a corner,
  `.close()` returns the sketch.
- A revolved bore is a surface of revolution, not a cylinder: when the task states a bore or
  hole diameter that must be measured as a hole, cut the bore with a `Cylinder` after the
  revolve (as below).
- Simple steps can also be stacked cylinders: `Cylinder(r1, h1, align=MIN) + Cylinder(r2, h2,
  align=MIN).translate(0, 0, h1)`.

```python
from smlibpy import *

PARAMS = dict(d1=20.0, l1=30.0, d2=28.0, l2=12.0, d3=16.0, l3=25.0, chamfer=1.0, bore_d=8.0)
P = PARAMS
UNITS = "mm"

z1, z2, z3 = P["l1"], P["l1"] + P["l2"], P["l1"] + P["l2"] + P["l3"]
section = (Profile((0, 0))
           .line_to(P["d1"] / 2, 0).chamfer(P["chamfer"])
           .line_to(y=z1)
           .line_to(x=P["d2"] / 2).chamfer(P["chamfer"])
           .line_to(y=z2).chamfer(P["chamfer"])
           .line_to(x=P["d3"] / 2)
           .line_to(y=z3).chamfer(P["chamfer"])
           .line_to(x=0)
           .close())
shaft = section.on(Plane.XZ).revolve(Z)
# a centre bore as an exact cylinder (measurable as a hole)
shaft -= Cylinder(P["bore_d"] / 2, 2 * z3)
shaft = shaft.named("shaft")

print("length", shaft.bbox().size.z, "max diameter", shaft.bbox().size.x)
PARTS = [shaft]
```

Checks:
- The shaft has 1 hole of diameter 8 mm.
- The shaft's height is 67 mm.
