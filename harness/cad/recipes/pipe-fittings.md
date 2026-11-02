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
from build123d import *

PARAMS = dict(od=26.0, wall=3.0, run_l=80.0, branch_l=45.0, socket_d=20.6, socket_depth=15.0,
              elbow_r=30.0, red_od2=18.0, red_l=30.0, gap=40.0)
P = PARAMS
UNITS = "mm"
ro, ri = P["od"] / 2, P["od"] / 2 - P["wall"]

# tee: run along X, branch along +Y
run_o = Rot(0, 90, 0) * Cylinder(ro, P["run_l"])
# Start just past the run's centre plane: a flush branch/run junction re-opens non-manifold.
branch_o = Pos(0, -1, 0) * Rot(-90, 0, 0) * Cylinder(ro, P["branch_l"] + 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
run_i = Rot(0, 90, 0) * Cylinder(ri, P["run_l"] + 2)
branch_i = Pos(0, -2, 0) * Rot(-90, 0, 0) * Cylinder(ri, P["branch_l"] + 2, align=(Align.CENTER, Align.CENTER, Align.MIN))
# sockets at the run ends (a stop shoulder inside); cut all connected tools in one Boolean
socket_tools = [Pos(sx * (P["run_l"] / 2 - P["socket_depth"] / 2 + 0.5), 0, 0)
                * Rot(0, 90, 0) * Cylinder(P["socket_d"] / 2, P["socket_depth"] + 1)
                for sx in (-1, 1)]
tee = (run_o + branch_o).clean() - [run_i, branch_i, *socket_tools]
tee = tee.clean()
tee.label = "tee"

# elbow: 90 degree sweep of the wall, centre line radius elbow_r
path = CenterArc((0, 0), P["elbow_r"], 0, 90)
profile_plane = Plane(origin=path.start_point(), z_dir=path.tangent_at(0))
elbow = sweep(profile_plane * Circle(ro), path, is_frenet=True) - sweep(profile_plane * Circle(ri), path, is_frenet=True)
elbow = elbow.translate((0, -P["run_l"] / 2 - P["gap"], 0))
elbow.label = "elbow"

# reducer: cone outside, cone inside, along Z
r2o = P["red_od2"] / 2
reducer = Cone(ro, r2o, P["red_l"]) - Cone(ri, r2o - P["wall"], P["red_l"] + 0.02)
reducer = reducer.translate((P["run_l"] / 2 + P["gap"], 0, 0))
reducer.label = "reducer"

PARTS = [tee, elbow, reducer]
```

Checks:
- The model has exactly 3 parts.
- All parts are valid solids.
