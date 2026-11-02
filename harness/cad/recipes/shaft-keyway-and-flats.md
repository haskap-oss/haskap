# Keyways, flats and cross holes on shafts

Techniques: keyway, key seat, D-flat, flat on shaft, cross hole, set screw hole, slot cut on cylinder, groove, retaining ring groove
Use for: drive shafts, motor shafts, axles, hubs with a key slot, knobs on D-shafts

- A keyway is a box (or a `SlotOverall` extruded) cut from the shaft surface: width `b`, depth
  `t1` measured from the top of the shaft, length along the axis. Position it with the
  box's MIN alignment so the numbers read like the drawing.
- A rounded-end keyway (end milled): `SlotOverall(length, width)` extruded by the depth.
- A D-flat: cut away everything above `radius - flat_depth` with a box.
- A hub keyway: the same box cut from the hub bore, reaching outward (depth `t2` from the bore).
- Cross holes and set screw holes: a cylinder rotated onto the cross axis (`Rot(90, 0, 0)` for Y,
  `Rot(0, 90, 0)` for X) placed at the axial position.
- A groove (retaining ring): subtract a ring, `Cylinder(r_out) - Cylinder(r_groove)` of the groove
  width, at its position.

```python
from build123d import *

PARAMS = dict(d=20.0, length=80.0, key_w=6.0, key_depth=3.5, key_len=28.0, key_from=8.0,
              flat_depth=1.5, flat_len=20.0, cross_d=4.0, cross_at=50.0,
              groove_w=1.3, groove_d=19.0, groove_at=70.0)
P = PARAMS
UNITS = "mm"
r = P["d"] / 2

# shaft along X
shaft = Rot(0, 90, 0) * Cylinder(r, P["length"], align=(Align.CENTER, Align.CENTER, Align.MIN))
# square-ended keyway on top (+Z), starting key_from from the left end
shaft -= Box(P["key_len"], P["key_w"], P["key_depth"] + 1,
             align=(Align.MIN, Align.CENTER, Align.MIN)).translate((P["key_from"], 0, r - P["key_depth"]))
# D-flat at the right end, on the side (+Y)
shaft -= Box(P["flat_len"], P["d"], P["d"],
             align=(Align.MAX, Align.MIN, Align.CENTER)).translate((P["length"], r - P["flat_depth"], 0))
# cross hole through, along Y
shaft -= Pos(P["cross_at"], 0, 0) * Rot(90, 0, 0) * Cylinder(P["cross_d"] / 2, 3 * P["d"])
# retaining ring groove
ring = Cylinder(r + 1, P["groove_w"]) - Cylinder(P["groove_d"] / 2, P["groove_w"] * 2)
shaft -= Pos(P["groove_at"], 0, 0) * Rot(0, 90, 0) * ring
shaft.label = "shaft"

print("bbox", shaft.bounding_box(), "volume", round(shaft.volume, 1))
PARTS = [shaft]
```

Checks:
- The shaft's length is 80 mm.
- The shaft has 1 hole of diameter 4 mm.
