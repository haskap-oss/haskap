# Fillets and chamfers on edges chosen by geometry

Techniques: fillet, chamfer, round edges, edge selection, selectors, filter_by Axis, concave, convex, top, bottom, filter_by, break sharp edges
Use for: rounded corners, eased edges, inside corner fillets that relieve stress, chamfered holes, lead-in chamfers

- Select edges by geometry, never by index (indices change when the model changes):
  `part.edges().filter_by(Axis.Z)` (vertical edges), `part.faces().sort_by(Axis.Z)[-1].edges()`
  (the top outline), `GeomType.CIRCLE` (round edges such as hole rims), position filters,
  `.filter_by(lambda e: ...)` for anything else, and `.sort_by(Axis.Z)[-1]` for an extreme.
  Narrow axis and convexity selections by position so cylindrical seam edges are excluded.
- Order: main body, additions, cuts, then fillets and chamfers last. Fillet before a shell
  when the walls should be rounded too.
- A fillet bigger than the space it rounds raises an error naming the edge: use a smaller
  radius or fillet fewer edges at once.
- Rounded corners of a plate outline are cheaper and more robust in the sketch:
  `fillet(Rectangle(l, w).vertices(), r)` before extruding.
- Chamfer hole rims: select `GeomType.CIRCLE` edges on the top face.

```python
from build123d import *

PARAMS = dict(l=70.0, w=40.0, h=20.0, step_h=10.0, step_l=30.0, corner_r=6.0,
              inner_r=3.0, top_chamfer=1.0, hole_d=8.0, hole_chamfer=0.8)
P = PARAMS
UNITS = "mm"

block = Box(P["l"], P["w"], P["h"], align=(Align.MIN, Align.CENTER, Align.MIN))
# a step cut out of the top right: makes two inside (concave) vertical edges
block -= Box(P["step_l"], P["w"] * 2, P["h"], align=(Align.MAX, Align.CENTER, Align.MIN)).translate((P["l"], 0, P["step_h"]))
block -= Pos(P["l"] / 4, 0, 0) * Cylinder(P["hole_d"] / 2, 3 * P["h"])

vertical = block.edges().filter_by(Axis.Z)
outer_vertical = vertical.filter_by(lambda e: abs(e.center().X) < 1e-6 or abs(e.center().X - P["l"]) < 1e-6)
block = fillet(outer_vertical, P["corner_r"])
step_x = P["l"] - P["step_l"]
inner_vertical = block.edges().filter_by(Axis.Z).filter_by_position(Axis.X, step_x, step_x)
block = fillet(inner_vertical, P["inner_r"])
top_rim = block.faces().sort_by(Axis.Z)[-1].edges()
block = chamfer(top_rim.filter_by(GeomType.CIRCLE, reverse=True), P["top_chamfer"])
block = chamfer(block.faces().sort_by(Axis.Z)[-1].edges().filter_by(GeomType.CIRCLE), P["hole_chamfer"])
block.label = "block"

PARTS = [block]
```

Checks:
- All parts are valid solids.
- The block measures 70 x 40 x 20 mm.
