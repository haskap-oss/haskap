# Assemblies: placing parts with transforms, hierarchy, the assembly manifest

Techniques: assembly, multi-part, placement, transform, Location, Pos, Rot, moved, rotate about axis, hierarchy, parent, sub-assembly, mate by numbers, interference check, clearance check
Use for: any product of several parts: housings with lids, mechanisms, brackets with fasteners, kits

Haskap's source contract places every part in world coordinates; the export writes each part
as its own STEP file, all parts as named bodies in `assembly.step`, and `assembly.json` with
names, parents, units and transforms (identity, since the geometry is already placed). STEP
keeps no construction history and no mates: the source is the parametric model.

- Model each part in its own convenient frame (at the origin), then place it with a
  transform: `Pos(x, y, z) * Rot(0, 0, angle) * part` (read right to left: turn, then move).
  `part.rotate(Axis(point, direction), angle)` turns about any axis, `part.moved(Location(...))`
  applies a stored placement.
- Derive placements from PARAMS (a mate by numbers): the lid's z is the base height, the
  screw's position is the hole's position. Changing one number then keeps the parts together.
- Hierarchy: `ASSEMBLY = {"name": "product", "parent": {"screw_1": "lid", "lid": "product"}}`.
  A parent may be another part or a group name.
- Identical parts are separate entries with distinct names (`screw_1`, `screw_2`, ...), each
  placed; the same shape can be moved several times.
- Check every pair that must not collide with cad_measure `overlap` (0) and the gaps with
  `distance`; parts that must touch have distance 0 and overlap 0.

```python
from build123d import *

PARAMS = dict(base_l=80.0, base_w=50.0, base_t=8.0, post_d=10.0, post_h=40.0, arm_l=60.0,
              arm_w=12.0, arm_t=6.0, arm_angle=30.0, pin_d=5.0, pin_clear=0.2, screw_d=4.0,
              screw_l=12.0, screw_pitch_x=60.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

base = Box(P["base_l"], P["base_w"], P["base_t"], align=MIN)
base -= GridLocations(P["screw_pitch_x"], 1, 2, 1) * Cylinder(P["screw_d"] / 2 + 0.2, 3 * P["base_t"])
base.label = "base"

post = Cylinder(P["post_d"] / 2, P["post_h"], align=MIN)
post -= Pos(0, 0, P["post_h"] - 6) * Rot(90, 0, 0) * Cylinder(P["pin_d"] / 2 + P["pin_clear"], 2 * P["post_d"])
post = post.translate((0, 0, P["base_t"]))
post.label = "post"

# the arm is made along +X at the origin, then turned about Y and moved to the pin axis
arm = Box(P["arm_l"], P["arm_w"], P["arm_t"], align=(Align.MIN, Align.CENTER, Align.CENTER))
arm -= Rot(90, 0, 0) * Cylinder(P["pin_d"] / 2 + P["pin_clear"], 2 * P["arm_w"])
pin_axis_z = P["base_t"] + P["post_h"] - 6
arm_place = Pos(0, P["post_d"] / 2 + P["arm_w"] / 2 + 0.5, pin_axis_z) * Rot(0, -P["arm_angle"], 0)
arm = arm_place * arm
arm.label = "arm"

pin = Pos(0, 0, pin_axis_z) * Rot(90, 0, 0) * Cylinder(P["pin_d"] / 2, 2 * P["post_d"] + 2 * P["arm_t"])
pin.label = "pin"

screws = []
for i, x in enumerate((-P["screw_pitch_x"] / 2, P["screw_pitch_x"] / 2), 1):
    shaft = Cylinder(P["screw_d"] / 2, P["screw_l"], align=MIN)
    head = Cylinder(P["screw_d"], 3.2, align=MIN).translate((0, 0, P["screw_l"] - 0.2))
    screw = Pos(x, 0, -4) * (shaft + head)
    screw.label = f"screw_{i}"
    screws.append(screw)

PARTS = [base, post, arm, pin, *screws]
ASSEMBLY = {"name": "pivot-stand",
            "parent": {"base": "pivot-stand", "post": "base", "arm": "post", "pin": "post",
                       "screw_1": "base", "screw_2": "base"}}
```

Checks:
- The assembly has exactly 6 parts.
- The arm and the pin do not overlap.
- The post and the pin do not overlap.
- The radial clearance between the arm and the pin is 0.2 mm.
