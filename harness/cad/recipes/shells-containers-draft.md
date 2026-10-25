# Hollow parts: shell, containers, cups, tapered walls and draft

Techniques: shell, hollow, wall thickness, open top, container, cup, box with walls, taper extrude, draft angle, rounded box
Use for: cups, containers, trays, bins, housings, enclosures, covers, caps

- `part.shell(thickness, openings)` hollows a solid inward with a constant wall; the faces in
  `openings` are removed (the open top). Positive thickness keeps the outer size.
- Fillet the outside BEFORE shelling so the inside gets matching rounds; very thin walls
  next to large fillets fail: use a smaller radius or a thicker wall.
- Tapered walls (draft for moulding, stackable cups): extrude a sketch with `taper=angle`
  (degrees). The sketch is the outline at the start of the extrusion; a positive angle
  narrows the part as it grows, a negative one widens it (a tray that is wider at the top).
  Or revolve a slanted section.
- A cup by revolving: draw the wall section directly (outer line, rim, inner line, bottom)
  and revolve; this gives exact wall and bottom thicknesses.
- Check: wall thickness with cad_measure (distance between inner and outer faces is not a
  query; compare bbox sizes or volumes instead, or raycast through a wall).

```python
from smlibpy import *

PARAMS = dict(l=90.0, w=60.0, h=40.0, corner_r=8.0, bottom_r=4.0, wall=2.0, draft_deg=3.0,
              cup_d=70.0, cup_h=80.0, cup_wall=2.5, cup_bottom=3.0, cup_draft=2.0)
P = PARAMS
UNITS = "mm"

# a tray: the bottom outline extruded with draft (wider at the top), bottom edges rounded,
# shelled open at the top
tray = RoundedRectangle(P["l"], P["w"], P["corner_r"]).extrude(P["h"], taper=-P["draft_deg"])
tray = tray.fillet(tray.faces().bottom().edges(), P["bottom_r"])
tray = tray.shell(P["wall"], tray.faces().top()).named("tray")

# a cup: the wall section revolved (outer wall leans out by the draft angle)
import math
top_r = P["cup_d"] / 2
bottom_r = top_r - P["cup_h"] * math.tan(math.radians(P["cup_draft"]))
t = P["cup_wall"]
section = Polygon((0, 0), (bottom_r, 0), (top_r, P["cup_h"]), (top_r - t, P["cup_h"]),
                  (bottom_r - t, P["cup_bottom"]), (0, P["cup_bottom"]))
cup = section.on(Plane.XZ).revolve(Z).translate(P["l"], 0, 0).named("cup")

print("tray", tray.bbox().size, round(tray.volume, 1), "cup", cup.bbox().size, round(cup.volume, 1))
PARTS = [tray, cup]
```

Checks:
- The model has exactly 2 parts.
- The tray and the cup do not overlap.
