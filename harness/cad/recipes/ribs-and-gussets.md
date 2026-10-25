# Ribs and gussets: stiffening thin walls and corners

Techniques: rib, gusset, web, stiffener, triangular support, fuse, Polygon on a plane, mirror
Use for: L brackets, shelves, supports, housings, standoffs on walls, angle plates

- A gusset is a triangle drawn in the plane of the corner and extruded to its thickness
  (`Polygon(...).on(Plane.XZ).extrude(t / 2, both=True)` centres it on the plane).
- Overlap the rib with the walls slightly (0.01-0.5 mm into them) so the fuse joins faces
  instead of touching edges; touching only along an edge gives an invalid or separate solid.
- Fuse all ribs in one Boolean (`part += [rib1, rib2]`), then fillet the joints if wanted.
- Typical rib thickness is 50-70 % of the wall it supports (moulded parts); state it.

```python
from smlibpy import *

PARAMS = dict(base_l=60.0, base_w=40.0, t=5.0, up_h=50.0, gusset_l=30.0, gusset_h=30.0,
              gusset_t=4.0, gusset_n=2, hole_d=6.5)
P = PARAMS
UNITS = "mm"

base = Box(P["base_l"], P["base_w"], P["t"], align=(Align.MIN, Align.CENTER, Align.MIN))
upright = Box(P["t"], P["base_w"], P["up_h"], align=(Align.MIN, Align.CENTER, Align.MIN))
bracket = base + upright
# a triangle in the XZ plane, its corner in the inside corner, sunk 0.2 mm into both walls
tri = Polygon((P["t"] - 0.2, P["t"] - 0.2), (P["t"] + P["gusset_l"], P["t"] - 0.2),
              (P["t"] - 0.2, P["t"] + P["gusset_h"]))
gusset = tri.on(Plane.XZ).extrude(P["gusset_t"] / 2, both=True)
ys = [-(P["base_w"] / 2 - P["gusset_t"] / 2 - 3), P["base_w"] / 2 - P["gusset_t"] / 2 - 3]
bracket += [gusset.translate(0, y, 0) for y in ys]
bracket -= Pos(P["base_l"] - 12, 0, 0) * Cylinder(P["hole_d"] / 2, 4 * P["t"])
bracket -= Pos(0, 0, P["up_h"] - 12) * Rot(y=90) * Cylinder(P["hole_d"] / 2, 4 * P["t"])
bracket = bracket.named("bracket")

PARTS = [bracket]
```

Checks:
- The bracket has 2 holes of diameter 6.5 mm.
- The bracket measures 60 x 40 x 50 mm.
- All parts are valid solids.
