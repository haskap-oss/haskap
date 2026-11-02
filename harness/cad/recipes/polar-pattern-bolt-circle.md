# Polar patterns: bolt circles, spokes, evenly spaced features around an axis

Techniques: polar pattern, circular pattern, bolt circle, pitch circle diameter, PCD, PolarLocations, rotate copies
Use for: flanges, hubs, wheels, covers, lids with screws, fan blades, radial ribs, knurls

`PolarLocations(radius, count, start_angle=0, angular_range=360, rotate=True)` gives `count`
placements on a circle in the XY plane. Multiply it with a shape to get the copies and cut or
fuse the list in one call. The radius is half the pitch circle diameter (PCD).

- `rotate=True` turns each copy so its local X points outward: use it for radial ribs,
  slots and teeth. For round holes it does not matter.
- `start_angle` sets where the first copy sits (degrees from +X). For a partial arc with both
  ends included, use `angular_range=90, endpoint=True`.
- For a pattern about another axis, build it about Z at the origin, then place the result
  with `Rot`/`Pos` (or multiply by `Plane(face)` for a planar face).

```python
from build123d import *

PARAMS = dict(od=110.0, t=10.0, bore_d=30.0, pcd=85.0, bolt_n=6, bolt_d=9.0,
              rib_n=3, rib_l=18.0, rib_w=4.0, rib_h=6.0, hub_d=45.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

disc = Cylinder(P["od"] / 2, P["t"], align=MIN)
hub = Cylinder(P["hub_d"] / 2, P["t"] + P["rib_h"], align=MIN)
part = disc + hub
# radial ribs between hub and bolt circle, sunk 0.2 mm into the disc for a robust fuse
rib = Box(P["rib_l"], P["rib_w"], P["rib_h"] + 0.2,
          align=(Align.MIN, Align.CENTER, Align.MIN)).translate((0, 0, P["t"] - 0.2))
part += PolarLocations(P["hub_d"] / 2 - 1, P["rib_n"], start_angle=30) * rib
# bolt circle and the bore
part -= PolarLocations(P["pcd"] / 2, P["bolt_n"]) * Cylinder(P["bolt_d"] / 2, 4 * P["t"])
part -= Cylinder(P["bore_d"] / 2, 4 * P["t"])
part.label = "hub"

print("bolt holes", len([f for f in part.faces().filter_by(GeomType.CYLINDER)
                         if f.radius is not None and abs(f.radius - P["bolt_d"] / 2) < 1e-6]))
PARTS = [part]
```

Checks:
- The hub has 6 holes of diameter 9 mm.
- The hub has 1 hole of diameter 30 mm.
