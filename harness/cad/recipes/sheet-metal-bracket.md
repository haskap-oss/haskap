# Sheet metal: bent brackets and flanged trays from one sheet

Techniques: sheet metal, bend, fold, flange, bend radius, K-factor, flat pattern, developed length, bend allowance, bent bracket, Z bracket, U bracket
Use for: bent brackets, mounting angles, U channels, covers and trays made from sheet

- Build like a shop: a flat blank (box of the sheet thickness), holes cut in the flat, then
  `fold(part, axis, angle, radius=r, fixed=point)` along bend lines; or start from a plate
  and add `part.flange(edge, length, radius=r)` to its edges.
- `developed_length(leg1, leg2, radius=r, thickness=t)` turns outside leg lengths into the
  blank length; `bend_allowance(angle, radius=r, thickness=t)` gives the bend zone length.
- `part.flat_pattern()` gives the blank back (for a laser outline); the upstream sheet-metal
  recipe covers K-factor and reliefs.
- A sheet-metal part is one part (one solid); constant thickness everywhere.

```python
from smlibpy import *

PARAMS = dict(t=2.0, r=2.0, leg_a=50.0, leg_b=35.0, width=30.0, hole_d=5.5)
P = PARAMS
UNITS = "mm"
t, r = P["t"], P["r"]

length = developed_length(P["leg_a"], P["leg_b"], radius=r, thickness=t)
blank = Box(length, P["width"], t, align=Align.MIN)
blank -= [Cylinder(P["hole_d"] / 2, 10).translate(x, P["width"] / 2, 0) for x in (15.0, 35.0)]
blank -= Cylinder(P["hole_d"] / 2, 10).translate(length - 15.0, P["width"] / 2, 0)
bend_x = P["leg_a"] - (r + t) + bend_allowance(90, radius=r, thickness=t) / 2
bracket = fold(blank, Axis((bend_x, 0, t), (0, 1, 0)), 90, radius=r, fixed=(0, 0, 0))
bracket = bracket.named("bracket")

print("outside legs", round(bracket.bbox().size.x, 3), round(bracket.bbox().size.z, 3))
PARTS = [bracket]
```

Checks:
- The bracket has 3 holes of diameter 5.5 mm.
- The bracket's length is 50 mm.
- The bracket's height is 35 mm.
