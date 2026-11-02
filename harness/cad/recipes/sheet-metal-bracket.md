# Sheet metal: bent brackets and flanged trays from one sheet

Techniques: sheet metal, bend, fold, flange, bend radius, K-factor, flat pattern, developed length, bend allowance, bent bracket, Z bracket, U bracket
Use for: bent brackets, mounting angles, U channels, covers and trays made from sheet

- Draw the bent cross-section directly: straight legs joined by concentric inner and outer
  arcs whose radii differ by the sheet thickness, then extrude the section to the sheet width.
- For a 90 degree bend, the bend allowance is `pi * (r + K * t) / 2`; use the task's K-factor
  (0.5 is a common starting assumption). Derive the flat blank length from the outside leg
  lengths and this allowance when a flat pattern is required.
- Place holes on the finished legs, or construct and drill the flat blank before calculating
  where each feature lands on the bent part. Haskap exports only the finished solid.
- A sheet-metal part is one part (one solid); constant thickness everywhere.

```python
import math

from build123d import *

PARAMS = dict(t=2.0, r=2.0, leg_a=50.0, leg_b=35.0, width=30.0, hole_d=5.5, k_factor=0.5)
P = PARAMS
UNITS = "mm"
t, r = P["t"], P["r"]
c = r + t

# L cross-section: the inner and outer quarter arcs share a centre at (c, c).
# Outside extents are leg_a by leg_b; arc radii r and r + t preserve the wall thickness.
edges = [
    Polyline((c, 0), (P["leg_a"], 0), (P["leg_a"], t), (c, t)),
    CenterArc((c, c), r, 270, -90),
    Polyline((t, c), (t, P["leg_b"]), (0, P["leg_b"]), (0, c)),
    CenterArc((c, c), r + t, 180, 90),
]
bracket = extrude(Plane.XZ * make_face(edges), P["width"] / 2, both=True)
# two holes in the horizontal leg and one 15 mm from the vertical leg's free end
bracket -= [Pos(x, 0, t / 2) * Cylinder(P["hole_d"] / 2, 4 * t) for x in (15.0, 35.0)]
bracket -= Pos(t / 2, 0, P["leg_b"] - 15) * Rot(0, 90, 0) * Cylinder(P["hole_d"] / 2, 4 * t)
bracket.label = "bracket"

bend_allowance = math.pi * (r + P["k_factor"] * t) / 2
blank_length = P["leg_a"] + P["leg_b"] - 2 * c + bend_allowance
print("outside legs", round(bracket.bounding_box().size.X, 3), round(bracket.bounding_box().size.Z, 3),
      "blank length", round(blank_length, 3))
PARTS = [bracket]
```

Checks:
- The bracket has 3 holes of diameter 5.5 mm.
- The bracket's length is 50 mm.
- The bracket's height is 35 mm.
