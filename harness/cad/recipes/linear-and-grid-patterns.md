# Linear, grid and free patterns

Techniques: linear pattern, rectangular pattern, grid pattern, array, GridLocations, Locations, HexLocations, repeated features
Use for: hole grids, vent slots, fins, pins, studs, perforated plates, rows of pockets

- `GridLocations(x_spacing, y_spacing, x_count, y_count)` is centred on the origin. A single
  row: `y_count=1`.
- `Locations((x1, y1), (x2, y2), ...)` places copies at points you compute (any pattern).
- `HexLocations(radius, x_count, y_count)` gives a staggered (honeycomb) grid.
- Multiply the pattern with the tool and cut or fuse once: `part -= grid * tool`. One Boolean
  with a list is faster and more robust than a loop of single cuts.
- Patterns are placements, so `Plane(face) * grid * Circle(2)` puts a sketch pattern on a face.
- Keep the pattern inside the part: compute spacing from the length, count and margin.
- The round ends of slots are cylinder faces too: cad_measure's hole list shows them (here
  as 4 mm), so count holes by diameter.

```python
from build123d import *

PARAMS = dict(l=120.0, w=70.0, t=3.0, margin=12.0, slot_n=6, slot_l=30.0, slot_w=4.0,
              hole_cols=5, hole_rows=2, hole_d=3.0)
P = PARAMS
UNITS = "mm"

panel = Box(P["l"], P["w"], P["t"], align=(Align.CENTER, Align.CENTER, Align.MIN))
# a row of vent slots, evenly spread over the free length
span = P["l"] - 2 * P["margin"] - P["slot_w"]
slots = Pos(0, 10) * GridLocations(span / (P["slot_n"] - 1), 1, P["slot_n"], 1) * SlotOverall(P["slot_l"], P["slot_w"], rotation=90)
panel -= [extrude(slot, P["t"] * 3, both=True) for slot in slots]
# a grid of holes along the lower edge, computed positions
xs = [-(P["l"] / 2 - P["margin"]) + i * (P["l"] - 2 * P["margin"]) / (P["hole_cols"] - 1)
      for i in range(P["hole_cols"])]
pts = [(x, y) for x in xs for y in (-P["w"] / 2 + 8, -P["w"] / 2 + 16)]
panel -= Locations(*pts) * Cylinder(P["hole_d"] / 2, 3 * P["t"])
panel.label = "panel"

PARTS = [panel]
```

Checks:
- The panel has 10 holes of diameter 3 mm.
- The panel measures 120 x 70 x 3 mm.
