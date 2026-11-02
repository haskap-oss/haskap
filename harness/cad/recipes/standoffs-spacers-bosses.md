# Standoffs, spacers, washers and bosses

Techniques: standoff, spacer, washer, boss, hex standoff, RegularPolygon, through hole, pilot hole, tapped hole size, PCB mount, fuse boss to plate
Use for: PCB standoffs, spacers, washers, bushings, screw bosses on plates or in housings

- Round spacer or washer: `Cylinder(od / 2, h) - Cylinder(id / 2, 2 * h)`.
- Hex standoff: `RegularPolygon(r, 6)` is sized by its circumradius; for a width across flats
  `s`, use `r = s / sqrt(3)`. Extrude, then cut the bore.
- Tapped standoff: model the tap drill diameter (M3: 2.5 mm) and say the thread is not modelled.
- Bosses on a plate: build at the plate's top (`align` MIN, translate to the top), fuse in one
  Boolean with a list, then drill pilot holes through boss and plate.
- Several identical loose parts (four standoffs) are four parts with distinct names
  (`standoff_1` ...), each one solid.

```python
import math

from build123d import *

PARAMS = dict(hex_af=5.5, h=10.0, tap_d=2.5, washer_od=7.0, washer_id=3.2, washer_t=0.5,
              plate_l=70.0, plate_w=50.0, plate_t=3.0, boss_d=7.0, boss_h=6.0, boss_pitch_x=58.0,
              boss_pitch_y=38.0, pilot_d=2.5)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

plate = Box(P["plate_l"], P["plate_w"], P["plate_t"], align=MIN)
spots = GridLocations(P["boss_pitch_x"], P["boss_pitch_y"], 2, 2)
plate += spots * Cylinder(P["boss_d"] / 2, P["boss_h"], align=MIN).translate((0, 0, P["plate_t"] - 0.01))
plate -= spots * Cylinder(P["pilot_d"] / 2, 4 * (P["plate_t"] + P["boss_h"]))
plate.label = "plate"

r_hex = P["hex_af"] / math.sqrt(3)
standoff = extrude(RegularPolygon(r_hex, 6), P["h"]) - Cylinder(P["tap_d"] / 2, 3 * P["h"])
standoff = standoff.translate((P["plate_l"] / 2 + 15, 0, 0))
standoff.label = "standoff"
washer = Cylinder(P["washer_od"] / 2, P["washer_t"], align=MIN) - Cylinder(P["washer_id"] / 2, 3, align=MIN).translate((0, 0, -1))
washer = washer.translate((P["plate_l"] / 2 + 15, 15, 0))
washer.label = "washer"

print("hex across flats", round(standoff.bounding_box().size.Y, 3))
PARTS = [plate, standoff, washer]
```

Checks:
- The model has exactly 3 parts.
- The plate has 4 holes of diameter 2.5 mm.
- The washer has 1 hole of diameter 3.2 mm.
- The washer is 0.5 mm thick.
