# Gears: spur gear geometry, approximate teeth and a gear pair

Techniques: gear, spur gear, module, pitch diameter, teeth, tooth profile, involute approximation, gear pair, centre distance, polar pattern of a sketch, hub, bore
Use for: spur gears, gear pairs, sprockets (approximate), ratchets, toothed wheels, timing pulleys (approximate)

Spur gear numbers (module m, tooth count z): pitch diameter `m * z`, tip diameter
`m * (z + 2)`, root diameter `m * (z - 2.5)`, centre distance of a pair `m * (z1 + z2) / 2`.

- An approximate tooth is enough for most models (say so): a trapezoid from the root to the
  tip circle, about half the circular pitch (`pi * m / 2`) wide at the pitch circle. For true
  involute flanks, see the upstream gear example (Spline flanks through involute points).
- Build the outline as a 2D sketch: root circle + polar pattern of the tooth sketch, then
  subtract the bore and keyway, then extrude once. One extrusion of one sketch is far faster
  than fusing many tooth solids.
- A gear pair: place the second gear at the centre distance and turn it by half a tooth
  (`180 / z2` degrees) when z2 is even, so teeth sit in gaps. Check `overlap` between the
  gears is 0; if it is not, adjust the turn or the tooth width.

```python
import math

from build123d import *

PARAMS = dict(m=2.0, z1=20, z2=30, width=10.0, bore1=8.0, bore2=10.0, hub_d=20.0, hub_h=6.0)
P = PARAMS
UNITS = "mm"


# Returns the outline sketch of an approximate spur gear (trapezoid teeth).
def gear_outline(m, z):
    rp, ra, rf = m * z / 2, m * (z + 2) / 2, m * (z - 2.5) / 2
    half_pitch_w = math.pi * m / 4            # half the tooth width at the pitch circle
    w_root = half_pitch_w * 1.25
    w_tip = half_pitch_w * 0.55
    tooth = Polygon((rf - 0.3, -w_root), (ra, -w_tip), (ra, w_tip), (rf - 0.3, w_root))
    return Circle(rf) + PolarLocations(0, z) * tooth


g1 = gear_outline(P["m"], P["z1"]) - Circle(P["bore1"] / 2)
gear1 = extrude(g1, P["width"])
hub = Cylinder(P["hub_d"] / 2, P["hub_h"] + 0.2,
               align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((0, 0, P["width"] - 0.2))
gear1 += hub
gear1 -= Cylinder(P["bore1"] / 2, 4 * P["width"])
gear1.label = "pinion"

centre = P["m"] * (P["z1"] + P["z2"]) / 2
g2 = extrude(gear_outline(P["m"], P["z2"]) - Circle(P["bore2"] / 2), P["width"])
gear2 = Pos(centre, 0, 0) * Rot(0, 0, 180 / P["z2"]) * g2
gear2.label = "wheel"

print("centre distance", centre)
PARTS = [gear1, gear2]
ASSEMBLY = {"name": "gear-pair"}
```

Checks:
- The model has exactly 2 parts.
- The pinion and the wheel do not overlap.
- The pinion has 1 hole of diameter 8 mm.
