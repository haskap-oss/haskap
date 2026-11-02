# Pulleys, wheels and rollers: grooves, hubs, spokes, set screws

Techniques: pulley, V-groove, belt groove, round belt, wheel, roller, hub, spokes, web, lightening holes, set screw, revolve, polar pattern
Use for: V-belt pulleys, round-belt pulleys, idlers, wheels, rollers, sheaves, handwheels

- Draw the rim and groove as a half section and revolve it (groove angle, groove depth and
  the belt's pitch diameter from the task), or cut a revolved groove ring from a cylinder.
- A web or spokes connect the rim to the hub: a thinner disc, or a polar pattern of bars;
  lightening holes are a polar pattern of cylinders through the web.
- The bore and the set screw hole: cut them as cylinders after the revolve so they measure
  as holes; the set screw runs radially through the hub (`Rot(90, 0, 0)` for a hole along Y).
- Keep the pulley one part; the shaft and belt (if asked) are separate parts.

```python
import math

from build123d import *

PARAMS = dict(od=60.0, width=16.0, groove_angle=40.0, groove_depth=6.0, groove_top_w=10.0,
              web_t=5.0, hub_d=22.0, hub_w=22.0, bore_d=8.0, set_screw_d=3.0,
              holes_n=5, holes_d=9.0, holes_pcd=36.0)
P = PARAMS
UNITS = "mm"

ro = P["od"] / 2
w = P["width"]
half_top = P["groove_top_w"] / 2
half_bottom = max(half_top - P["groove_depth"] * math.tan(math.radians(P["groove_angle"] / 2)), 0.5)
rim_in = ro - P["groove_depth"] - 4
# half section of the rim with a V-groove, x = radius, y = axial position (centred)
rim = Polygon((rim_in, -w / 2), (ro, -w / 2), (ro, -half_top), (ro - P["groove_depth"], -half_bottom),
              (ro - P["groove_depth"], half_bottom), (ro, half_top), (ro, w / 2), (rim_in, w / 2))
pulley = revolve(Plane.XZ * rim, Axis.Z)
web = Cylinder(rim_in + 0.5, P["web_t"])
hub = Cylinder(P["hub_d"] / 2, P["hub_w"])
pulley = pulley + web + hub
pulley -= PolarLocations(P["holes_pcd"] / 2, P["holes_n"]) * Cylinder(P["holes_d"] / 2, 2 * w)
pulley -= Cylinder(P["bore_d"] / 2, 2 * P["hub_w"])
pulley -= Pos(0, 0, P["hub_w"] / 2 - 4) * Rot(90, 0, 0) * Cylinder(P["set_screw_d"] / 2, P["hub_d"],
                                                               align=(Align.CENTER, Align.CENTER, Align.MIN))
pulley.label = "pulley"

PARTS = [pulley]
```

Checks:
- The pulley has 5 holes of diameter 9 mm.
- The pulley has 1 hole of diameter 8 mm.
- The pulley has 1 hole of diameter 3 mm.
