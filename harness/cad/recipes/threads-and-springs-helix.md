# Threads and springs: helical sweeps and simple approximations

Techniques: thread, screw thread, external thread, internal thread, helix, sweep along helix, spring, coil, pitch, bolt, nut, threaded rod, cosmetic thread
Use for: bolts, threaded rods, screw caps, jar lids, nuts, compression springs, coils, augers

- Most tasks need the thread's SIZE, not its helix: model the major diameter (bolt) or the tap
  drill / minor diameter (nut, tapped hole) and say in the report that the thread is not
  modelled. Model a real helical thread only when the task asks for it (3D printed screw
  caps, visual models).
- For a standard ISO thread, use `IsoThread` from bd_warehouse: give its major diameter,
  pitch and length, and fuse it to a slightly undersized core. This is faster and more robust
  than sweeping a custom profile. Square both ends when the thread must stop at exact planes.
- For a custom thread or coil, sweep a small profile along `Helix(pitch, height, radius)` on
  a plane at the helix start with local X radial and local Z tangent. Sink the profile into
  the core and keep its axial width below the pitch.
- A spring: sweep `Circle(wire_d / 2)` along a helix; wire diameter < pitch. Ground (flat)
  ends: `split` the coil with planes near both ends.
- Internal thread (a nut): cut the core hole at the minor diameter and, if a helical thread is
  required, sweep the tooth with its tip pointing inward (profile mirrored) and fuse it into
  the hole wall.

```python
from bd_warehouse.fastener import IsoThread
from build123d import *

PARAMS = dict(core_d=10.0, pitch=2.0, thread_len=16.0, tooth_depth=1.0, head_d=18.0,
              head_h=6.0, spring_d=20.0, wire_d=2.0, spring_pitch=6.0, spring_h=36.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

core_r = P["core_d"] / 2
head = Cylinder(P["head_d"] / 2, P["head_h"] + 0.2, align=MIN).translate((0, 0, -P["head_h"]))
core = Cylinder(core_r - P["tooth_depth"] + 0.2, P["thread_len"] + 2, align=MIN)
thread = IsoThread(major_diameter=P["core_d"], pitch=P["pitch"], length=P["thread_len"],
                   external=True, end_finishes=("square", "square"))
bolt = head + core + thread
bolt.label = "bolt"
print("bolt major diameter", round(2 * max(abs(bolt.bounding_box().max.X), abs(bolt.bounding_box().max.Y)), 2))

coil_path = Helix(pitch=P["spring_pitch"], height=P["spring_h"], radius=P["spring_d"] / 2)
coil_plane = Plane(origin=coil_path.start_point(), z_dir=coil_path.tangent_at(0))
coil = sweep(coil_plane * Circle(P["wire_d"] / 2), coil_path, is_frenet=True)
r = P["wire_d"] / 2
coil = split(coil, Plane.XY.offset(r), keep=Keep.TOP)
coil = split(coil, Plane.XY.offset(P["spring_h"] - r), keep=Keep.BOTTOM)
spring = coil.translate((40, 0, 0))
spring.label = "spring"

PARTS = [bolt, spring]
```

Checks:
- The model has exactly 2 parts.
- All parts are valid solids.
