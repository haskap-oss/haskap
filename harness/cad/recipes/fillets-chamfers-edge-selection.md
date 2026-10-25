# Fillets and chamfers on edges chosen by geometry

Techniques: fillet, chamfer, round edges, edge selection, selectors, parallel_to, concave, convex, top, bottom, filter_by, break sharp edges
Use for: rounded corners, eased edges, inside corner fillets that relieve stress, chamfered holes, lead-in chamfers

- Select edges by geometry, never by index (indices change when the model changes):
  `part.edges().parallel_to(Z)` (vertical edges), `part.faces().top().edges()` (the top
  outline), `part.edges().concave()` (inside corners), `.convex()`, `.circles()` (round
  edges such as hole rims), `.filter_by(lambda e: ...)` for anything else, `.max_by(Z)` /
  `.min_by(X)` for extremes.
- Order: main body, additions, cuts, then fillets and chamfers last. Fillet before a shell
  when the walls should be rounded too.
- A fillet bigger than the space it rounds raises an error naming the edge: use a smaller
  radius or fillet fewer edges at once.
- Rounded corners of a plate outline are cheaper and more robust in the sketch:
  `RoundedRectangle(l, w, r)` or `Rectangle(l, w, fillet=r)` before extruding.
- Chamfer hole rims: select circles on the top face, `part.faces().top().edges().circles()`.

```python
from smlibpy import *

PARAMS = dict(l=70.0, w=40.0, h=20.0, step_h=10.0, step_l=30.0, corner_r=6.0,
              inner_r=3.0, top_chamfer=1.0, hole_d=8.0, hole_chamfer=0.8)
P = PARAMS
UNITS = "mm"

block = Box(P["l"], P["w"], P["h"], align=(Align.MIN, Align.CENTER, Align.MIN))
# a step cut out of the top right: makes one inside (concave) edge
block -= Box(P["step_l"], P["w"] * 2, P["h"], align=(Align.MAX, Align.CENTER, Align.MIN)).translate(P["l"], 0, P["step_h"])
block -= Pos(P["l"] / 4, 0, 0) * Cylinder(P["hole_d"] / 2, 3 * P["h"])

block = block.fillet(block.edges().parallel_to(Z), P["corner_r"])   # vertical outside corners
block = block.fillet(block.edges().concave(), P["inner_r"])          # the inside step corner
top_rim = block.faces().top().edges()
block = block.chamfer(top_rim.filter_by(lambda e: e.geom_type != "circle"), P["top_chamfer"])
block = block.chamfer(block.faces().top().edges().circles(), P["hole_chamfer"])
block = block.named("block")

PARTS = [block]
```

Checks:
- All parts are valid solids.
- The block measures 70 x 40 x 20 mm.
