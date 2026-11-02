# Snap fits: cantilever latch with a hook and its catch window

Techniques: snap fit, snap-fit, cantilever latch, hook, catch, clip, undercut, latch window, interference, flexible arm
Use for: lids that click on, battery doors, clips, toolless closures, housings without screws

A cantilever snap fit is a flexible arm with a hook at its tip that springs into a window or
under a ledge of the mating part.

- Draw the arm and hook as one closed side profile (`Polygon` or connected curve edges) and extrude it to the
  arm width; the hook has a lead-in slope on the insertion side and a flat (or slightly
  negative) retaining face.
- Fuse the arm to the part that carries it (a lid's lip, a wall); cut the catch window in the
  mating part with a clearance around the hook.
- Typical starting numbers (plastic, state them as assumptions): arm length 8-15x its
  thickness, hook depth (undercut) about the arm thickness, 0.2-0.4 mm clearance in the window.
- Model the assembled position. In the closed state the hook sits in the window: check
  `overlap` between the parts is 0 (no interference) and the gaps with `distance`.
- Never claim the latch is strong enough or will not break: Haskap checks geometry only.

```python
from build123d import *

PARAMS = dict(wall_l=60.0, wall_h=30.0, wall_t=2.0, arm_l=16.0, arm_t=1.6, arm_w=8.0,
              hook_depth=1.2, hook_h=3.0, lead_in=2.0, clear=0.3, plate_t=2.0, plate_w=20.0)
P = PARAMS
UNITS = "mm"
c = P["clear"]

# The base wall stands in the XZ plane (thickness along +Y from y = 0), top at wall_h.
wall = Box(P["wall_l"], P["wall_t"], P["wall_h"], align=(Align.CENTER, Align.MIN, Align.MIN))
# The hook's lowest point and the catch window around the hook, clearance c on every side.
hook_z0 = P["wall_h"] - P["arm_l"]
window = Box(P["arm_w"] + 2 * c, 3 * P["wall_t"], P["hook_h"] + 2 * c,
             align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((0, P["wall_t"], hook_z0 - c))
wall = wall - window
wall.label = "base_wall"

# The lid: a plate resting on the wall, the arm hanging down inside the wall (y < 0) with a
# gap c, the hook reaching through the window (+Y).
lid = Box(P["wall_l"], P["plate_w"], P["plate_t"], align=(Align.CENTER, Align.MAX, Align.MIN))
lid = lid.translate((0, P["wall_t"], P["wall_h"]))
out = -c                      # the arm's outer face (towards the wall)
inn = out - P["arm_t"]        # the arm's inner face
# the side profile in the YZ plane, as (y, z): arm, lead-in slope, flat retaining face
profile = Polygon(
    (inn, P["wall_h"]), (out, P["wall_h"]),
    (out, hook_z0 + P["hook_h"]),                               # retaining face
    (out + P["hook_depth"] + c, hook_z0 + P["hook_h"]),
    (out + P["hook_depth"] + c, hook_z0 + P["lead_in"]),
    (out, hook_z0),                                             # lead-in slope to the tip
    (inn, hook_z0))
arm = extrude(Plane.YZ * profile, P["arm_w"] / 2, both=True)
lid = lid + arm
lid.label = "lid"

print("arm/wall gap", c, "hook reaches y =", out + P["hook_depth"] + c)
PARTS = [wall, lid]
ASSEMBLY = {"name": "snap-fit", "parent": {"base_wall": "snap-fit", "lid": "snap-fit"}}
```

Checks:
- The model has exactly 2 parts.
- The base_wall and the lid do not overlap.
