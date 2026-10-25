# Pockets, cutouts and windows on faces (also on side walls)

Techniques: pocket, cutout, window, opening, recess, counterbore pocket, connector cutout, port, slot, extrude cut, sketch on face, Plane offset, side wall cut
Use for: connector openings in enclosure walls, recesses for magnets or nuts, display windows, cable slots, weight-saving pockets

- A pocket: a sketch placed on the face and extruded INTO the part (negative amount), then
  subtracted: `part - Rectangle(a, b).on(face).extrude(-depth)`.
- On a side wall of a shelled box, select the wall's outer face by its normal
  (`box.faces().facing(-Y).max_by(...)` or filter by position), or skip faces and place the
  tool with a fixed plane and coordinates: `Pos(x, y_wall, z) * Rot(x=90) * tool`.
- Positions from the face centroid move when features change the face: for exact positions
  use `Plane.XY.offset(z)` or explicit coordinates from PARAMS.
- Hex nut traps: `RegularPolygon(af / sqrt(3), 6)` extruded into the part; magnet recesses:
  a short cylinder; both with a clearance in PARAMS.
- Rounded rectangle cutouts: `RoundedRectangle(a, b, r)` or `Rectangle(a, b, fillet=r)`.

```python
import math

from smlibpy import *

PARAMS = dict(l=80.0, w=50.0, h=30.0, wall=2.0, usb_w=12.0, usb_h=6.0, usb_r=1.5, usb_z=10.0,
              pocket_l=30.0, pocket_w=20.0, pocket_d=3.0, nut_af=5.5, nut_clear=0.2, nut_d=2.5,
              magnet_d=6.2, magnet_h=2.2)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

box = Box(P["l"], P["w"], P["h"], align=MIN)
box = box.shell(P["wall"], box.faces().top())
# a rounded port through the front wall (y = -w/2), centre at height usb_z
port = RoundedRectangle(P["usb_w"], P["usb_h"], P["usb_r"]).extrude(4 * P["wall"], both=True)
box -= Pos(0, -P["w"] / 2, P["usb_z"]) * Rot(x=90) * port
box = box.named("housing")

block = Box(P["l"], P["w"], 10.0, align=MIN).translate(0, 0, -20)
top = Plane.XY.offset(-10.0)
block -= RoundedRectangle(P["pocket_l"], P["pocket_w"], 3).on(top).extrude(-P["pocket_d"])
af = P["nut_af"] + 2 * P["nut_clear"]
block -= (Pos(28, 0) * RegularPolygon(af / math.sqrt(3), 6)).on(top).extrude(-P["nut_d"])
block -= (Pos(-28, 0) * Circle(P["magnet_d"] / 2)).on(top).extrude(-P["magnet_h"])
block = block.named("base_block")

PARTS = [box, block]
```

Checks:
- The model has exactly 2 parts.
- The housing and the base_block do not overlap.
- The base_block has 1 hole of diameter 6.2 mm.
