# Lofts: transitions between sections (round to square, reducers, tapered arms)

Techniques: loft, transition, round to square, reducer, cross section blend, ruled loft, hollow loft, duct, funnel, nozzle
Use for: duct adapters, funnels, nozzles, tapered arms, hoppers, bottle shoulders, reducers

`loft([section1, section2, ...], ruled=False)` makes a solid through closed sections placed
where they are (`.translate((0, 0, z))` or `plane * section`).

- Sections must be matched: a twisted, pinched loft still reports valid. Turn a circle so its
  seam suits a rectangle's first corner (`Circle(r).rotate(Axis.Z, 45)` for a centred rectangle)
  and check the middle section's area against the ends' average.
- Hollow parts: loft the outside, loft the inside (the outlines offset by the wall), extend
  the inside a little past both ends and subtract it. This is more robust than shelling a
  loft (which can fail) or lofting sections with holes (whose holes are matched separately
  and can twist).
- `ruled=True` gives straight walls between sections (no overshoot); smooth lofts through
  three or more sections may bulge past the widest section.

```python
from build123d import *

PARAMS = dict(sq=60.0, d=40.0, h=50.0, wall=2.0, flange_t=4.0, flange_extra=12.0)
P = PARAMS
UNITS = "mm"
w = P["wall"]

# seam of each circle turned 45 degrees to suit the rectangle's first corner
outer = loft([Rectangle(P["sq"], P["sq"]),
              Circle(P["d"] / 2).rotate(Axis.Z, 45).translate((0, 0, P["h"]))], ruled=True)
sq_in = Rectangle(P["sq"] - 2 * w, P["sq"] - 2 * w)
c_in = Circle(P["d"] / 2 - w).rotate(Axis.Z, 45)
inner = loft([sq_in, c_in.translate((0, 0, P["h"]))], ruled=True)
inner = inner + extrude(sq_in, -1) + extrude(c_in, 1).translate((0, 0, P["h"]))  # past both ends
body = outer - inner
# a mounting flange at the square end, open in the middle
fl = Rectangle(P["sq"] + P["flange_extra"], P["sq"] + P["flange_extra"]) - sq_in
adapter = body + extrude(fl, -P["flange_t"])
adapter.label = "adapter"

mid = section(adapter, Plane.XY.offset(P["h"] / 2))
ends = ((P["sq"] ** 2 - (P["sq"] - 2 * w) ** 2) + 3.14159 * ((P["d"] / 2) ** 2 - (P["d"] / 2 - w) ** 2)) / 2
print("middle section area", round(mid.area, 1), "average of the ends", round(ends, 1))
PARTS = [adapter]
```

Checks:
- The model has exactly 1 part.
- The adapter's height is 54 mm.
