# Measuring the model and checking it against the task

Techniques: measure, volume, area, bounding box, bbox, mass properties, centre of mass, distance, clearance, overlap, interference, holes, radii, raycast, wall thickness, section area, assert, self check
Use for: proving dimensions, counts, clearances and positions before you finish; finding what is wrong when a check fails

Two ways to measure, both from the kernel's exact geometry (never from a picture):

1. In the source, print or assert facts while you build (they come back with cad_run):
   `part.volume`, `part.area`, `part.bounding_box()` (`.size`, `.min`, `.max`), `part.is_valid`,
   `len(part.solids())`, `part.center()`, `part.faces().filter_by(GeomType.CYLINDER)` (radius
   of each), `section(part, plane).area`, `a.distance_to(b)` (see the API reference).
2. With cad_measure on the finished source: queries `volume`, `area`, `bbox`, `solids`,
   `valid`, `holes`, `radii`, `faces`, `distance` and `overlap` (between two parts), `raycast`
   (wall thickness: cast a ray through the wall and subtract the hit distances).

What Haskap's CAD check reads from task criteria (word forms it understands): part count,
holes of a diameter on a part, a part's overall size (bounding box, any order), height /
length / width / thickness, clearance or distance between two parts, parts that must not
overlap, volume ranges, validity. Name the parts exactly as in the criteria (`part.label = "lid"`).

- Asserts in the source stop the run with your message when the model drifts from the task:
  keep them for the facts the task states.
- Holes are found as concave cylinder faces grouped by axis: coaxial holes of the same size
  count once, and rounded inside corners count too. Check holes by diameter and position.
- A bounding box is axis-aligned: measure a rotated part before placing it.

```python
from build123d import *

PARAMS = dict(l=50.0, w=30.0, h=20.0, wall=2.0, hole_d=5.0)
P = PARAMS
UNITS = "mm"
MIN = (Align.CENTER, Align.CENTER, Align.MIN)

box = Box(P["l"], P["w"], P["h"], align=MIN)
box = offset(box, -P["wall"], openings=box.faces().sort_by(Axis.Z)[-1])
box -= Pos(0, 0, P["wall"] / 2) * Cylinder(P["hole_d"] / 2, 2 * P["wall"])
box.label = "box"
lid = Box(P["l"], P["w"], P["wall"], align=MIN).translate((0, 0, P["h"] + 0.5))
lid.label = "lid"

size = box.bounding_box().size
assert abs(size.X - P["l"]) < 1e-6 and abs(size.Y - P["w"]) < 1e-6, size
assert box.is_valid and len(box.solids()) == 1
holes = [round(2 * f.radius, 3) for f in box.faces().filter_by(GeomType.CYLINDER)]
print("size", size, "volume", round(box.volume, 2), "holes", holes)
print("lid gap", round(box.distance_to(lid), 3))
# wall thickness by a section: the area of a horizontal cut through the walls
cut = section(box, Plane.XY.offset(P["h"] / 2))
print("wall ring area", round(cut.area, 3), "expected", P["l"] * P["w"] - (P["l"] - 2 * P["wall"]) * (P["w"] - 2 * P["wall"]))
PARTS = [box, lid]
```

Checks:
- The box measures 50 x 30 x 20 mm.
- The box has 1 hole of diameter 5 mm.
- The clearance between the box and the lid is 0.5 mm.
