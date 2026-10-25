# Pipe fittings: elbows, tees, reducers, sockets

Techniques: pipe fitting, elbow, tee, reducer, socket, coupling, bore, wall thickness, torus segment, sweep along arc, cylinder union, hollow
Use for: pipe elbows, tee pieces, reducers, hose barbs, manifolds, adapters

Build the outside solid first, then cut the bore(s) in one step, so the inside is clean where
branches meet:

- Tee: fuse the outer cylinders of the run and the branch, then subtract the inner cylinders
  of both. Cutting each branch before fusing leaves walls across the bore.
- Elbow: sweep the outer circle along an arc (`CenterArc` or `FilletPolyline`), then sweep the
  inner circle along the same path and subtract it; add straight sockets at the ends.
- Reducer: a loft or a cone (`Cone(r1, r2, h)`) between two pipe sizes, with a matching
  inner cone cut out.
- Sockets: a short wider bore at each end (pipe outer diameter + clearance) to a stop depth.
- Make bores exact cylinders so they measure as holes; the inside of a sweep is not a
  cylinder, which matters only for hole checks.

```python
from smlibpy import *

PARAMS = dict(od=26.0, wall=3.0, run_l=80.0, branch_l=45.0, socket_d=20.6, socket_depth=15.0,
              elbow_r=30.0, red_od2=18.0, red_l=30.0, gap=40.0)
P = PARAMS
UNITS = "mm"
ro, ri = P["od"] / 2, P["od"] / 2 - P["wall"]

# tee: run along X, branch along +Y
run_o = Rot(y=90) * Cylinder(ro, P["run_l"])
branch_o = Rot(x=-90) * Cylinder(ro, P["branch_l"], align=(Align.CENTER, Align.CENTER, Align.MIN))
run_i = Rot(y=90) * Cylinder(ri, P["run_l"] + 2)
branch_i = Rot(x=-90) * Cylinder(ri, P["branch_l"] + 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
tee = (run_o + branch_o) - [run_i, branch_i]
# sockets at the run ends (a stop shoulder inside)
for sx in (-1, 1):
    tee -= Pos(sx * (P["run_l"] / 2 - P["socket_depth"] / 2 + 0.5), 0, 0) * Rot(y=90) * Cylinder(P["socket_d"] / 2, P["socket_depth"] + 1)
tee = tee.named("tee")

# elbow: 90 degree sweep of the wall, centre line radius elbow_r
path = CenterArc((0, 0), P["elbow_r"], 0, 90)
elbow = sweep(Circle(ro), path) - sweep(Circle(ri), path)
elbow = elbow.translate(0, -P["run_l"] / 2 - P["gap"], 0).named("elbow")

# reducer: cone outside, cone inside, along Z
r2o = P["red_od2"] / 2
reducer = Cone(ro, r2o, P["red_l"]) - Cone(ri, r2o - P["wall"], P["red_l"] + 0.02)
reducer = reducer.translate(P["run_l"] / 2 + P["gap"], 0, 0).named("reducer")

PARTS = [tee, elbow, reducer]
```

Checks:
- The model has exactly 3 parts.
- All parts are valid solids.
