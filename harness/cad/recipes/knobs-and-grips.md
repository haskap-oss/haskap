# Knobs and grips: flutes, knurl approximations, D-shaft bores, pointer marks

Techniques: knob, grip, flutes, scallops, knurl approximation, D bore, D-shaft, pointer, indicator, polar cut, revolve with fillet, chamfer
Use for: control knobs, thumb wheels, handwheels, caps, grips, dials

- Body: revolve a `Polygon` section with its top vertex rounded by `fillet`, or a cylinder
  with the top edge filleted.
- Flutes (grip scallops): cut a polar pattern of cylinders whose axes run parallel to the knob
  axis, centred just outside the body radius. A true diamond knurl is many tiny facets: model
  an approximation (straight flutes or a coarse pattern) and say so.
- D-shaft bore: a round bore with a flat; cut the round bore, then fuse back a flat-making
  block inside the bore, or cut with `Circle(r) & Rectangle(...)` as a sketch (the D outline)
  extruded.
- A pointer mark: a small V or slot cut on the top face.

```python
from build123d import *

PARAMS = dict(d=30.0, h=16.0, top_r=3.0, flutes=12, flute_d=4.0, shaft_d=6.0, flat=4.5,
              bore_depth=12.0, skirt_d=34.0, skirt_h=2.0, mark_w=1.2, mark_d=0.8)
P = PARAMS
UNITS = "mm"
r = P["d"] / 2

section = Polygon((0, 0), (P["skirt_d"] / 2, 0), (P["skirt_d"] / 2, P["skirt_h"]),
                  (r, P["skirt_h"]), (r, P["h"]), (0, P["h"]))
top_corner = section.vertices().filter_by_position(Axis.Y, P["h"], P["h"]).sort_by(Axis.X)[-1]
section = fillet(top_corner, P["top_r"])
knob = revolve(Plane.XZ * section, Axis.Z)
knob -= PolarLocations(r + P["flute_d"] / 2 - 1.0, P["flutes"]) * Cylinder(
    P["flute_d"] / 2, P["h"], align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((0, 0, P["skirt_h"] + 1.5))
# D bore from below: the D outline is a circle intersected with a band
d_outline = Circle(P["shaft_d"] / 2) & Rectangle(P["shaft_d"], P["flat"] * 2, align=(Align.CENTER, Align.MAX)).translate((0, P["flat"] - P["shaft_d"] / 2))
knob -= extrude(d_outline, P["bore_depth"])
# pointer mark on top, along +X
knob -= Box(r * 0.6, P["mark_w"], P["mark_d"] * 2, align=(Align.MIN, Align.CENTER, Align.CENTER)).translate((2, 0, P["h"]))
knob.label = "knob"

PARTS = [knob]
```

Checks:
- The model has exactly 1 part.
- The knob's height is 16 mm.
