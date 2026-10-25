# Threads and springs: helical sweeps and simple approximations

Techniques: thread, screw thread, external thread, internal thread, helix, sweep along helix, spring, coil, pitch, bolt, nut, threaded rod, cosmetic thread
Use for: bolts, threaded rods, screw caps, jar lids, nuts, compression springs, coils, augers

- Most tasks need the thread's SIZE, not its helix: model the major diameter (bolt) or the tap
  drill / minor diameter (nut, tapped hole) and say in the report that the thread is not
  modelled. Model a real helical thread only when the task asks for it (3D printed screw
  caps, visual models).
- A helical thread: sweep a small tooth profile along `Helix(pitch, height, radius)` and fuse
  it to the core cylinder. The profile is drawn in XY at the origin: sketch X points radially
  outward at the helix start, sketch Y along the axis. Put the helix radius at the core
  radius plus half the tooth's radial width, and sink the tooth slightly into the core so the
  fuse joins solid material.
- Keep the tooth's axial width below the pitch (or the turns intersect).
- A spring: sweep `Circle(wire_d / 2)` along a helix; wire diameter < pitch. Ground (flat)
  ends: `split` the coil with planes near both ends.
- Internal thread (a nut): cut the core hole at the minor diameter and, if a helical thread is
  required, sweep the tooth with its tip pointing inward (profile mirrored) and fuse it into
  the hole wall.

```python
import math

from smlibpy import *

PARAMS = dict(core_d=10.0, pitch=2.0, thread_len=16.0, tooth_depth=1.0, head_d=18.0,
              head_h=6.0, spring_d=20.0, wire_d=2.0, spring_pitch=6.0, spring_h=36.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

core_r = P["core_d"] / 2
head = Cylinder(P["head_d"] / 2, P["head_h"], align=MIN).translate(0, 0, -P["head_h"])
core = Cylinder(core_r, P["thread_len"] + 2, align=MIN)
# a triangular tooth, tip towards +X (radially out), base 0.2 mm inside the core
d = P["tooth_depth"]
half = 0.8 * P["pitch"] / 2
tooth = Polygon((-0.2, -half), (-0.2, half), (d, 0))
start_r = core_r + (d - 0.2) / 2      # bounding-box centre of the tooth sits on the helix
thread = sweep(tooth, Helix(pitch=P["pitch"], height=P["thread_len"] - P["pitch"],
                            radius=start_r, center=(0, 0, 1)))
bolt = (head + core + thread).named("bolt")
print("bolt major diameter", round(2 * max(abs(bolt.bbox().max.x), abs(bolt.bbox().max.y)), 2))

coil = sweep(Circle(P["wire_d"] / 2), Helix(pitch=P["spring_pitch"], height=P["spring_h"],
                                             radius=P["spring_d"] / 2))
r = P["wire_d"] / 2
coil = coil.split(Plane.XY.offset(r)).split(Plane.XY.offset(P["spring_h"] - r), keep="below")
spring = coil.translate(40, 0, 0).named("spring")

PARTS = [bolt, spring]
```

Checks:
- The model has exactly 2 parts.
- All parts are valid solids.
