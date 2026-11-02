# Extruded profiles: L, T, U (channel), I and box sections

Techniques: extrude, profile, cross section, L profile, angle, T profile, U channel, I beam, rectangular tube, Polygon, fillet, offset
Use for: angle brackets, rails, extrusions, frames, beams, spacers with a section, trims

- Draw the cross section in XY with `Polygon`, round its vertices with `fillet` if needed,
  then extrude it along Z. Multiply by `Plane.XZ` first to extrude along another axis.
- Select an inside sketch corner by its coordinates, then use
  `fillet(section.vertices().filter_by_position(...), r)` to round it.
- A tube: `outline - offset(outline, -wall)` before extruding.
- Keep each profile one part. A frame of several bars is several parts (or one welded part
  when the task says so).

```python
from build123d import *

PARAMS = dict(length=100.0, a=40.0, b=30.0, t=4.0, r_in=3.0, flange=50.0, web_h=40.0,
              ch_w=40.0, ch_h=25.0, tube=30.0, tube_wall=2.0, gap=20.0)
P = PARAMS
UNITS = "mm"

t = P["t"]
ell = Polygon((0, 0), (P["a"], 0), (P["a"], t), (t, t), (t, P["b"]), (0, P["b"]))
inner_corner = ell.vertices().filter_by_position(Axis.X, t, t).filter_by_position(Axis.Y, t, t)
ell = fillet(inner_corner, P["r_in"])
angle = extrude(ell, P["length"])
angle.label = "angle"

tee = Polygon((-P["flange"] / 2, 0), (P["flange"] / 2, 0), (P["flange"] / 2, t),
              (t / 2, t), (t / 2, P["web_h"]), (-t / 2, P["web_h"]), (-t / 2, t), (-P["flange"] / 2, t))
tee = extrude(tee, P["length"]).translate((P["a"] + P["gap"] + P["flange"] / 2, 0, 0))
tee.label = "tee"

chan = Rectangle(P["ch_w"], P["ch_h"], align=(Align.CENTER, Align.MIN)) \
    - Rectangle(P["ch_w"] - 2 * t, P["ch_h"], align=(Align.CENTER, Align.MIN)).translate((0, t))
x_ch = P["a"] + 2 * P["gap"] + P["flange"] + P["ch_w"] / 2
channel = extrude(chan, P["length"]).translate((x_ch, 0, 0))
channel.label = "channel"

sq = Rectangle(P["tube"], P["tube"], align=(Align.CENTER, Align.MIN))
tube = extrude(sq - offset(sq, -P["tube_wall"]), P["length"])
tube = tube.translate((x_ch + P["ch_w"] / 2 + P["gap"] + P["tube"] / 2, 0, 0))
tube.label = "tube"

PARTS = [angle, tee, channel, tube]
```

Checks:
- The model has exactly 4 parts.
- The angle's height is 100 mm.
- All parts are valid solids.
