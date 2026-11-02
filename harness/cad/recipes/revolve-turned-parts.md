# Revolved (turned) parts: shafts, bushings, spacers, pulleys, knobs

Techniques: revolve, half section, Polygon, turned part, lathe part, stepped shaft, axisymmetric, rotational symmetry
Use for: shafts, bushings, spacers, washers, pulleys, wheels, nozzles, knobs, caps, flanges with a hub

Draw the half section on one side of the axis and revolve it. In build123d, draw on XY with x
as the radius and y as the height, multiply by `Plane.XZ` (so sketch y becomes world Z), and
call `revolve(..., Axis.Z)`. Start and end the profile on the axis for a solid part, or keep
it off the axis for a ring.

- `Polygon` makes a closed section from points. Use the free functions `fillet(vertices, r)`
  or `chamfer(vertices, d)` to round or bevel selected sketch corners, or include the chamfer
  points explicitly as below.
- A revolved bore is a surface of revolution, not a cylinder: when the task states a bore or
  hole diameter that must be measured as a hole, cut the bore with a `Cylinder` after the
  revolve (as below).
- Simple steps can also be stacked cylinders: `Cylinder(r1, h1, align=MIN) + Cylinder(r2, h2,
  align=MIN).translate((0, 0, h1))`.

```python
from build123d import *

PARAMS = dict(d1=20.0, l1=30.0, d2=28.0, l2=12.0, d3=16.0, l3=25.0, chamfer=1.0, bore_d=8.0)
P = PARAMS
UNITS = "mm"

z1, z2, z3 = P["l1"], P["l1"] + P["l2"], P["l1"] + P["l2"] + P["l3"]
r1, r2, r3 = P["d1"] / 2, P["d2"] / 2, P["d3"] / 2
c = P["chamfer"]
section = Polygon((0, 0), (r1 - c, 0), (r1, c), (r1, z1),
                  (r2 - c, z1), (r2, z1 + c), (r2, z2 - c), (r2 - c, z2),
                  (r3, z2), (r3, z3 - c), (r3 - c, z3), (0, z3))
shaft = revolve(Plane.XZ * section, Axis.Z)
# a centre bore as an exact cylinder (measurable as a hole)
shaft -= Cylinder(P["bore_d"] / 2, 2 * z3)
shaft.label = "shaft"

print("length", shaft.bounding_box().size.Z, "max diameter", shaft.bounding_box().size.X)
PARTS = [shaft]
```

Checks:
- The shaft has 1 hole of diameter 8 mm.
- The shaft's height is 67 mm.
