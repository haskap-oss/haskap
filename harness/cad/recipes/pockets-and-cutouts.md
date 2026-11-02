# Pockets, cutouts and windows on faces (also on side walls)

Techniques: pocket, cutout, window, opening, recess, counterbore pocket, connector cutout, port, slot, extrude cut, sketch on face, Plane offset, side wall cut
Use for: connector openings in enclosure walls, recesses for magnets or nuts, display windows, cable slots, weight-saving pockets

- A pocket: multiply a sketch by a face plane and extrude INTO the part (negative amount), then
  subtract: `part - extrude(Plane(face) * Rectangle(a, b), -depth)`.
- On a side wall of a shelled box, select the wall's outer face with
  `box.faces().filter_by(Axis.Y)` and position filters, or skip faces and place the
  tool with a fixed plane and coordinates: `Pos(x, y_wall, z) * Rot(90, 0, 0) * tool`.
- Positions from the face centre move when features change the face: for exact positions
  use `Plane.XY.offset(z)` or explicit coordinates from PARAMS.
- Hex nut traps: `RegularPolygon(af / sqrt(3), 6)` extruded into the part; magnet recesses:
  a short cylinder; both with a clearance in PARAMS.
- Rounded rectangle cutouts: `fillet(Rectangle(a, b).vertices(), r)`.

```python
import math

from build123d import *

PARAMS = dict(l=80.0, w=50.0, h=30.0, wall=2.0, usb_w=12.0, usb_h=6.0, usb_r=1.5, usb_z=10.0,
              pocket_l=30.0, pocket_w=20.0, pocket_d=3.0, nut_af=5.5, nut_clear=0.2, nut_d=2.5,
              magnet_d=6.2, magnet_h=2.2)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

box = Box(P["l"], P["w"], P["h"], align=MIN)
box = offset(box, -P["wall"], openings=box.faces().sort_by(Axis.Z)[-1])
# a rounded port through the front wall (y = -w/2), centre at height usb_z
port_outline = fillet(Rectangle(P["usb_w"], P["usb_h"]).vertices(), P["usb_r"])
port = extrude(port_outline, 4 * P["wall"], both=True)
box -= Pos(0, -P["w"] / 2, P["usb_z"]) * Rot(90, 0, 0) * port
box.label = "housing"

block = Box(P["l"], P["w"], 10.0, align=MIN).translate((0, 0, -20))
top = Plane.XY.offset(-10.0)
pocket = fillet(Rectangle(P["pocket_l"], P["pocket_w"]).vertices(), 3)
block -= extrude(top * pocket, -P["pocket_d"])
af = P["nut_af"] + 2 * P["nut_clear"]
block -= extrude(top * (Pos(28, 0) * RegularPolygon(af / math.sqrt(3), 6)), -P["nut_d"])
block -= extrude(top * (Pos(-28, 0) * Circle(P["magnet_d"] / 2)), -P["magnet_h"])
block.label = "base_block"

PARTS = [box, block]
```

Checks:
- The model has exactly 2 parts.
- The housing and the base_block do not overlap.
- The base_block has 1 hole of diameter 6.2 mm.
