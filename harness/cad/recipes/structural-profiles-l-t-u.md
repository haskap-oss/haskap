# Extruded profiles: L, T, U (channel), I and box sections

Techniques: extrude, profile, cross section, L profile, angle, T profile, U channel, I beam, rectangular tube, Polygon, Profile, offset
Use for: angle brackets, rails, extrusions, frames, beams, spacers with a section, trims

- Draw the cross section in XY (corner points with `Polygon`, or `Profile` when the corners
  are rounded), then extrude it along Z, or place it on another plane first
  (`.on(Plane.XZ)`) to extrude along another axis.
- Inside corner radii: `section.fillet(r, section.vertices().concave())`; outside:
  `.convex()`.
- A tube: `outline - outline.offset(-wall)` before extruding.
- Keep each profile one part. A frame of several bars is several parts (or one welded part
  when the task says so).

```python
from smlibpy import *

PARAMS = dict(length=100.0, a=40.0, b=30.0, t=4.0, r_in=3.0, flange=50.0, web_h=40.0,
              ch_w=40.0, ch_h=25.0, tube=30.0, tube_wall=2.0, gap=20.0)
P = PARAMS
UNITS = "mm"

t = P["t"]
ell = Polygon((0, 0), (P["a"], 0), (P["a"], t), (t, t), (t, P["b"]), (0, P["b"]))
ell = ell.fillet(P["r_in"], ell.vertices().concave())
angle = ell.extrude(P["length"]).named("angle")

tee = Polygon((-P["flange"] / 2, 0), (P["flange"] / 2, 0), (P["flange"] / 2, t),
              (t / 2, t), (t / 2, P["web_h"]), (-t / 2, P["web_h"]), (-t / 2, t), (-P["flange"] / 2, t))
tee = tee.extrude(P["length"]).translate(P["a"] + P["gap"] + P["flange"] / 2, 0, 0).named("tee")

chan = Rectangle(P["ch_w"], P["ch_h"], align=(Align.CENTER, Align.MIN)) \
    - Rectangle(P["ch_w"] - 2 * t, P["ch_h"], align=(Align.CENTER, Align.MIN)).translate(0, t)
x_ch = P["a"] + 2 * P["gap"] + P["flange"] + P["ch_w"] / 2
channel = chan.extrude(P["length"]).translate(x_ch, 0, 0).named("channel")

sq = Rectangle(P["tube"], P["tube"], align=(Align.CENTER, Align.MIN))
tube = (sq - sq.offset(-P["tube_wall"])).extrude(P["length"])
tube = tube.translate(x_ch + P["ch_w"] / 2 + P["gap"] + P["tube"] / 2, 0, 0).named("tube")

PARTS = [angle, tee, channel, tube]
```

Checks:
- The model has exactly 4 parts.
- The angle's height is 100 mm.
- All parts are valid solids.
