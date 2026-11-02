# Exports, units and files in Haskap

Techniques: export, STEP, units, millimetres, inches, assembly.json, manifest, file output
Use for: delivering files, units other than millimetres, what to commit

- Never export from the source (`export_step`, `part.export`, `show`): the source
  runs confined and may not write in your working copy. Haskap exports:
  * cad_export writes `parts/<name>.step`, `assembly.step` (all parts as named bodies) and
    `assembly.json` (names, parents, units, transforms, the source's sha256) into a folder of
    your working copy. Haskap exports STEP and the manifest only.
  * Haskap's CAD check exports the submitted candidate again itself and keeps those files
    with the candidate, so commit exports only when the task asks for files in the repository.
- STEP is the exact CAD geometry and the only model format Haskap delivers.
- Units: build123d works in millimetres. For a task in inches, convert in PARAMS
  (`IN = 25.4`; `l = 2.5 * IN`) and keep `UNITS = "mm"`; say so in the report.
- The source's PARAMS go into assembly.json, so name them clearly (`wall_thickness`, not `t2`).

```python
from build123d import *

IN = 25.4  # the task gives inches; the model is built in millimetres
PARAMS = dict(l_in=3.0, w_in=2.0, t_in=0.25, hole_in=0.25)
P = PARAMS
UNITS = "mm"

l, w, t = P["l_in"] * IN, P["w_in"] * IN, P["t_in"] * IN
plate = Box(l, w, t, align=(Align.CENTER, Align.CENTER, Align.MIN))
plate -= GridLocations(l - 0.75 * IN, w - 0.75 * IN, 2, 2) * Cylinder(P["hole_in"] * IN / 2, 3 * t)
plate.label = "plate"

print("plate in mm", plate.bounding_box().size)
PARTS = [plate]
```

Checks:
- The plate measures 76.2 x 50.8 x 6.35 mm.
- The plate has 4 holes of diameter 6.35 mm.
