# Fins and arrays of thin walls: heat sinks, grilles, combs

Techniques: fins, heat sink, array of plates, thin walls, linear pattern, fuse many, pin fins, base plate, mounting holes
Use for: heat sinks, cooling fins, grilles, combs, card guides, dividers, louvres

- Make one fin as a box standing on the base (sunk 0.01-0.5 mm into it so it fuses), copy it
  with `GridLocations` (one row: `y_count=1`) and fuse the whole list at once.
- Compute the pitch from the base width, the fin count and the fin thickness, so changing a
  count keeps the fins inside the base: `pitch = (base_w - fin_t) / (n - 1)`.
- Pin fins: a 2D grid of cylinders (`GridLocations(px, py, nx, ny)`).
- Mounting holes go through the base between fins (or in a margin without fins).
- A sketch alternative for straight fins: one comb-shaped outline extruded once (fast).

```python
from smlibpy import *

PARAMS = dict(base_l=60.0, base_w=50.0, base_t=4.0, fin_n=9, fin_t=1.6, fin_h=22.0,
              hole_d=3.2, hole_margin=5.0)
P = PARAMS
UNITS = "mm"

base = Box(P["base_l"], P["base_w"], P["base_t"], align=(Align.CENTER, Align.CENTER, Align.MIN))
pitch = (P["base_w"] - P["fin_t"]) / (P["fin_n"] - 1)
fin = Box(P["base_l"] - 2 * P["hole_margin"] - 2 * P["hole_d"], P["fin_t"], P["fin_h"] + 0.2,
          align=(Align.CENTER, Align.CENTER, Align.MIN)).translate(0, 0, P["base_t"] - 0.2)
sink = base + GridLocations(1, pitch, 1, P["fin_n"]) * fin
hx = P["base_l"] / 2 - P["hole_margin"]
sink -= GridLocations(2 * hx, P["base_w"] - 2 * P["hole_margin"], 2, 2) * Cylinder(P["hole_d"] / 2, 4 * P["base_t"])
sink = sink.named("heatsink")

print("fin pitch", round(pitch, 3), "gap", round(pitch - P["fin_t"], 3))
PARTS = [sink]
```

Checks:
- The heatsink has 4 holes of diameter 3.2 mm.
- The heatsink's height is 26 mm.
- The model has exactly 1 part.
