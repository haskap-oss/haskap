# Clips, hooks and C-shaped holders (cable clips, pipe clips, wall hooks)

Techniques: clip, cable clip, pipe clip, C-shape, opening, snap-in, hook, Polyline, CenterArc, offset, extrude, screw tab, mounting tab
Use for: cable clips, tube holders, pipe clamps, wall hooks, spring clips, tool holders

- A C-clip is a ring with an opening: `Circle(r_in + wall) - Circle(r_in)` minus a wedge or a
  box for the opening; the opening is narrower than the held diameter (it snaps over). Then
  extrude to the clip width.
- A flat tab with a screw hole joins the ring: fuse a box overlapping the ring, cut the hole.
- Hooks: draw the centre line with `Polyline` and `CenterArc`, offset it to give it width and
  make a face, or draw the closed outline directly; extrude.
- Round the free ends (fillet the sketch corners) so the clip slides on; check the opening
  width with cad_measure (distance between the two jaw faces is the opening).

```python
from build123d import *

PARAMS = dict(cable_d=8.0, wall=2.0, width=10.0, opening=6.5, tab_l=14.0, tab_t=2.5,
              hole_d=3.5)
P = PARAMS
UNITS = "mm"

ri = P["cable_d"] / 2
ro = ri + P["wall"]
ring = Circle(ro) - Circle(ri)
# opening at the top (+Y): a band as wide as the opening
ring -= Rectangle(P["opening"], 2 * ro, align=(Align.CENTER, Align.MIN))
# tab below the ring along +X and -X, bottom flush with the ring's bottom
tab = Rectangle(2 * P["tab_l"] + 2 * ro, P["tab_t"], align=(Align.CENTER, Align.MIN)).translate((0, -ro))
outline = ring + tab
clip = extrude(outline, P["width"])
clip -= Pos(0, -ro) * GridLocations(2 * (ro + P["tab_l"] / 2), 1, 2, 1) * (Rot(90, 0, 0) * Cylinder(P["hole_d"] / 2, 4 * P["tab_t"]))
clip = clip.translate((0, 0, -P["width"] / 2))
# turned so the tab lies on the XY plane (the clip stands up)
clip = Rot(90, 0, 0) * clip
clip.label = "clip"

PARTS = [clip]
```

Checks:
- The clip has 2 holes of diameter 3.5 mm.
- All parts are valid solids.
