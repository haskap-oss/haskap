# Enclosure: base and lid as separate parts with a locating lip, bosses and clearance

Techniques: enclosure, housing, box with lid, lid lip, screw boss, clearance fit, multi-part assembly, shell, separate parts
Use for: electronics boxes, project boxes, battery boxes, housings with covers, cases

- Model the base and the lid as two parts. Never fuse them: each is one solid in `PARTS`.
- Base: a rounded block shelled open at the top; screw bosses fused inside, each with a pilot
  hole; holes as cylinders so they measure as holes.
- Lid: a plate with a lip that drops into the base. The lip is the inner outline minus a
  clearance on every side (`offset(-clearance)` of the inner outline), so the parts never
  overlap; state the clearance in PARAMS.
- Place the lid in its closed position (sitting on the base rim) so distances and overlap
  checks are meaningful; an exploded view is a rendering choice, not the model.
- Check with cad_measure: `overlap` lid/base must be 0; `distance` between lip and inner
  wall equals the clearance.
- Rounded inside corners are concave cylinder faces, so cad_measure's hole list shows them
  as holes too (here the lip's inner corners): read holes by diameter and position.

```python
from build123d import *

PARAMS = dict(l=100.0, w=64.0, h=35.0, wall=2.0, corner_r=8.0, lid_t=2.5, lip_h=3.0,
              clearance=0.3, boss_r=3.5, pilot_d=2.5, screw_clear_d=3.4, boss_inset=8.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

outline = fillet(Rectangle(P["l"], P["w"]).vertices(), P["corner_r"])
inner = offset(outline, -P["wall"])

base = extrude(outline, P["h"])
base = offset(base, -P["wall"], openings=base.faces().sort_by(Axis.Z)[-1])
bx, by = P["l"] / 2 - P["boss_inset"], P["w"] / 2 - P["boss_inset"]
corners = Locations((bx, by), (-bx, by), (bx, -by), (-bx, -by))
boss = Cylinder(P["boss_r"], P["h"] - P["wall"] - P["lip_h"] - 0.5, align=MIN).translate((0, 0, P["wall"] - 0.01))
base += corners * boss
base -= corners * Cylinder(P["pilot_d"] / 2, 2 * P["h"])
base.label = "base"

lid = extrude(outline, P["lid_t"])
lip_outline = offset(inner, -P["clearance"])
lip = extrude(lip_outline - offset(lip_outline, -P["wall"]), -P["lip_h"])
lid = (lid + lip) - corners * Cylinder(P["screw_clear_d"] / 2, 20)
lid = lid.translate((0, 0, P["h"]))
lid.label = "lid"

PARTS = [base, lid]
ASSEMBLY = {"name": "enclosure", "parent": {"base": "enclosure", "lid": "enclosure"}}
```

Checks:
- The enclosure has exactly 2 parts.
- The base and the lid do not overlap.
- The lid has 4 holes of diameter 3.4 mm.
