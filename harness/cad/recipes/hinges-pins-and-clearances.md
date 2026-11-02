# Hinges and pinned joints: knuckles, pins and running clearances

Techniques: hinge, knuckle, pin, axle, pivot, clearance fit, running clearance, alternating pattern, multi-part assembly, rotation axis
Use for: butt hinges, print-in-place hinges, lids on pins, clevis joints, levers on pivots, folding parts

- Model each leaf and the pin as separate parts. Each leaf is one solid: its plate fused with
  its knuckles.
- Knuckles alternate along the hinge axis: leaf A takes the even ones, leaf B the odd ones,
  with an axial gap between neighbours (for printing in place, typically 0.3-0.5 mm; state it).
- Knuckle bore = pin diameter + 2 x radial clearance. Check `distance` pin to leaf equals
  the radial clearance and `overlap` is 0 for every pair.
- Cut a gap in each leaf's plate around the other leaf's knuckles so the leaf can turn (or
  keep the plates apart by the knuckle radius plus a clearance).
- Build along X at the origin, then place the assembly where the product needs it.
- Order of placement: `Pos(x, 0, 0) * Rot(0, 90, 0) * shape` turns the shape, then moves it.
  `Rot(0, 90, 0) * shape.translate((x, 0, 0))` moves first (a method call binds before `*`) and
  then swings the moved shape around the origin: a common cause of parts in the wrong place.

```python
from build123d import *

PARAMS = dict(length=60.0, n_knuckles=5, knuckle_od=8.0, pin_d=3.0, radial_clear=0.25,
              axial_gap=0.4, leaf_w=25.0, leaf_t=2.0, plate_gap=0.6, hole_d=3.4)
P = PARAMS
UNITS = "mm"

ko = P["knuckle_od"] / 2
seg = (P["length"] - (P["n_knuckles"] - 1) * P["axial_gap"]) / P["n_knuckles"]
bore = Rot(0, 90, 0) * Cylinder(P["pin_d"] / 2 + P["radial_clear"], 2 * P["length"])


# Returns the knuckles with index parity `which` along X (axis through the origin).
def knuckles(which):
    out = []
    for i in range(P["n_knuckles"]):
        if i % 2 != which:
            continue
        x0 = -P["length"] / 2 + i * (seg + P["axial_gap"])
        # Pos(...) * Rot(...) * shape: turned onto X first, then moved along X
        out.append(Pos(x0, 0, 0) * Rot(0, 90, 0) * Cylinder(ko, seg, align=(Align.CENTER, Align.CENTER, Align.MIN)))
    return out


plate_a = Box(P["length"], P["leaf_w"], P["leaf_t"], align=(Align.CENTER, Align.MIN, Align.CENTER)).translate((0, ko + P["plate_gap"] - 2, 0))
leaf_a = (plate_a + knuckles(0)) - bore
plate_b = Box(P["length"], P["leaf_w"], P["leaf_t"], align=(Align.CENTER, Align.MAX, Align.CENTER)).translate((0, -(ko + P["plate_gap"]) + 2, 0))
leaf_b = (plate_b + knuckles(1)) - bore
# clear each plate around the other leaf's knuckles (radius + gap, length + both axial gaps)
clear = Rot(0, 90, 0) * Cylinder(ko + P["plate_gap"], seg + 2 * P["axial_gap"], align=(Align.CENTER, Align.CENTER, Align.MIN))
leaf_a -= [Pos(k.bounding_box().min.X - P["axial_gap"], 0, 0) * clear for k in knuckles(1)]
leaf_b -= [Pos(k.bounding_box().min.X - P["axial_gap"], 0, 0) * clear for k in knuckles(0)]
# two screw holes in each leaf
leaf_a -= Pos(0, ko + P["leaf_w"] / 2) * GridLocations(P["length"] - 20, 1, 2, 1) * Cylinder(P["hole_d"] / 2, 10)
leaf_b -= Pos(0, -(ko + P["leaf_w"] / 2)) * GridLocations(P["length"] - 20, 1, 2, 1) * Cylinder(P["hole_d"] / 2, 10)
leaf_a.label = "leaf_a"
leaf_b.label = "leaf_b"
pin = Rot(0, 90, 0) * Cylinder(P["pin_d"] / 2, P["length"])
pin.label = "pin"

PARTS = [leaf_a, leaf_b, pin]
ASSEMBLY = {"name": "hinge", "parent": {"leaf_a": "hinge", "leaf_b": "hinge", "pin": "leaf_a"}}
```

Checks:
- The assembly has exactly 3 parts.
- The leaf_a and the pin do not overlap.
- The leaf_b and the pin do not overlap.
- The leaf_a and the leaf_b do not overlap.
- The radial clearance between the leaf_a and the pin is 0.25 mm.
