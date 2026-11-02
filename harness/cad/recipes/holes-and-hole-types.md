# Holes: through, blind, counterbored, countersunk, on any face

Techniques: hole, through hole, blind hole, counterbore, countersink, clearance hole, tapped hole, drilling on a face
Use for: screw holes, mounting holes, bores, holes on side faces, fastener clearance

- `Hole(radius, depth)` is a drilling tool hanging down from the origin along -Z.
  `CounterBoreHole(r, cb_r, cb_depth, depth)` and `CounterSinkHole(r, cs_r, depth)` add a
  recess for the screw head. All take RADII, not diameters.
- `Plane(face) * tool` puts the tool on a planar face, pointing into the part. The plane's
  origin is the face centre; offsets in the product are in face coordinates:
  `Plane(face) * Pos(10, 0) * Hole(2, 8)`.
- For a through hole make the tool longer than the material (`depth >= thickness`, or a
  `Cylinder` twice as long as the part is thick), so no thin skin remains.
- Cut holes with these tools or with `Cylinder`: the faces are exact cylinders, which
  cad_measure (holes, radii) and Haskap's hole criteria find. A bore made by revolving a
  section is a surface of revolution and is NOT reported as a hole.
- Tapped holes: model the tap drill diameter (for example 4.2 mm for M5, 5.0 mm for M6) and say so
  in your report; threads are not modelled unless the task asks.
- Holes on a side face: select the face by its normal (`part.faces().filter_by(Axis.X)[-1]`)
  or build the tool along the axis you need (`Rot(0, 90, 0) * Cylinder(...)`).

```python
from build123d import *

PARAMS = dict(l=90.0, w=60.0, t=12.0, screw_clear_r=3.3, cb_r=5.5, cb_depth=6.5,
              cs_r=6.0, blind_r=2.5, blind_depth=8.0, side_r=2.1, pitch_x=70.0, pitch_y=40.0)
P = PARAMS
UNITS = "mm"

block = Box(P["l"], P["w"], P["t"], align=(Align.CENTER, Align.CENTER, Align.MIN))
top = block.faces().sort_by(Axis.Z)[-1]
# two counterbored holes for socket head screws (through)
block -= Plane(top) * Pos(0, P["pitch_y"] / 2) * GridLocations(P["pitch_x"], 1, 2, 1) \
    * CounterBoreHole(P["screw_clear_r"], P["cb_r"], P["cb_depth"], P["t"])
# two countersunk holes for flat head screws (through)
block -= Plane(top) * Pos(0, -P["pitch_y"] / 2) * GridLocations(P["pitch_x"], 1, 2, 1) \
    * CounterSinkHole(P["screw_clear_r"], P["cs_r"], P["t"])
# one blind hole in the middle of the top
block -= Plane(top) * Hole(P["blind_r"], P["blind_depth"])
# one hole into the right side face (blind, along -X)
right = block.faces().filter_by(Axis.X)[-1]
block -= Plane(right) * Hole(P["side_r"], 15)
block.label = "block"

print("holes", sorted(round(f.radius * 2, 2) for f in block.faces().filter_by(GeomType.CYLINDER)))
PARTS = [block]
```

Checks:
- The block measures 90 x 60 x 12 mm.
- All parts are valid solids.
