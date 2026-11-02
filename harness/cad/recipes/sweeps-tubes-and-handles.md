# Sweeps: tubes, bent pipes, rails, handles and wire forms

Techniques: sweep, path, tube, bent pipe, bend radius, FilletPolyline, Polyline, Spline, CenterArc, handle, rail, wire form, hollow profile
Use for: pipes and hoses, handrails, handles, bent rods, frames, gaskets along a path, cable guides

`sweep(profile, path)` moves a closed sketch along an edge or a connected wire. Draw the
profile at the origin, then multiply it by a plane whose origin is the path start and whose
Z direction is the path tangent.

- Hollow tube: sweep `Circle(r_out) - Circle(r_in)` (a sketch with a hole).
- Bends: `FilletPolyline(p1, p2, p3, ..., radius=R)` gives straight legs joined by tangent
  arcs. Keep the profile radius smaller than the bend radius, or the result intersects itself
  (no error, wrong volume).
- Smooth free paths: `Spline(p1, p2, ...)`; closed rings: a full `CenterArc`.
- Check: volume = profile area x path length for a sweep that does not intersect itself
  (`path.length`).
- A handle: sweep a round profile along a `FilletPolyline` (two legs and a bar with rounded
  corners) and run the legs into the mounting feet so the fuse joins solid material. A sweep
  along an arc that only touches the feet can leave gaps between faces (the kernel warns
  that the volume is uncertain, and the reopened STEP measures differently).

```python
from build123d import *

PARAMS = dict(od=12.0, wall=1.5, leg=60.0, rise=40.0, bend_r=20.0,
              handle_span=100.0, handle_h=35.0, grip_d=12.0, foot_d=18.0, foot_h=6.0)
P = PARAMS
UNITS = "mm"

# a bent tube: two legs joined by a tangent bend
path = FilletPolyline((0, 0, 0), (P["leg"], 0, 0), (P["leg"], 0, P["rise"]), radius=P["bend_r"])
profile = Circle(P["od"] / 2) - Circle(P["od"] / 2 - P["wall"])
profile_plane = Plane(origin=path.start_point(), z_dir=path.tangent_at(0))
tube = sweep(profile_plane * profile, path, is_frenet=True)
tube.label = "tube"
print("tube volume", round(tube.volume, 2), "formula", round(profile.area * path.length, 2))

# a handle: a round grip swept along legs and a bar with rounded corners, legs into the feet
r = P["handle_span"] / 2
bar = FilletPolyline((-r, 0, -2), (-r, 0, P["handle_h"]), (r, 0, P["handle_h"]), (r, 0, -2),
                     radius=P["grip_d"])
bar_plane = Plane(origin=bar.start_point(), z_dir=bar.tangent_at(0))
grip = sweep(bar_plane * Circle(P["grip_d"] / 2), bar, is_frenet=True)
feet = [Cylinder(P["foot_d"] / 2, P["foot_h"], align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((x, 0, -P["foot_h"]))
        for x in (-r, r)]
handle = (grip + feet).translate((0, 60, 0))
handle.label = "handle"

PARTS = [tube, handle]
```

Checks:
- The model has exactly 2 parts.
- All parts are valid solids.
