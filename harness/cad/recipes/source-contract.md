# The model source Haskap runs (cad/model.py)

Techniques: source contract, PARTS, PARAMS, UNITS, ASSEMBLY, named parts, parametric model
Use for: every model; start here when you write or change cad/model.py

Haskap runs `cad/model.py` with build123d in a confined process and reads four names from it:

- `PARTS`: a list of labelled shapes, one per real component (`shape.label = "lid"`). Each part
  must be ONE valid solid. Never fuse separate components into one part, and never make one
  part per feature (a hole is not a part).
- `PARAMS`: a dict of every dimension you use. Derive all geometry from it, so a change of a
  number changes the model.
- `UNITS`: `"mm"` (build123d works in millimetres and degrees, Z is up).
- `ASSEMBLY` (optional): `{"name": "...", "parent": {"part": "parent part or group"}}`.

Rules of the runner:

- The source must not write files, open the network or call `show()` / `export_*()`: Haskap
  exports STEP files and the assembly manifest itself (cad_export, the CAD check).
- Place every part in world coordinates where it sits in the product. The manifest records
  the identity transform for each part.
- `print()` output comes back with cad_run: print the numbers you want to check.

```python
from build123d import *

PARAMS = dict(length=80.0, width=50.0, thickness=6.0, corner_r=5.0, hole_d=5.5,
              hole_dx=64.0, hole_dy=34.0)
P = PARAMS
UNITS = "mm"

plate = Box(P["length"], P["width"], P["thickness"],
            align=(Align.CENTER, Align.CENTER, Align.MIN))
plate = fillet(plate.edges().filter_by(Axis.Z), P["corner_r"])
plate -= GridLocations(P["hole_dx"], P["hole_dy"], 2, 2) * Cylinder(P["hole_d"] / 2, 3 * P["thickness"])
plate.label = "plate"

print("volume", round(plate.volume, 2), "bbox", plate.bounding_box())
PARTS = [plate]
ASSEMBLY = {"name": "mounting-plate"}
```

Checks:
- The model has exactly 1 part.
- The plate measures 80 x 50 x 6 mm.
- The plate has 4 holes of diameter 5.5 mm.
