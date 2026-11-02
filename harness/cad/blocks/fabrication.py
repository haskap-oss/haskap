# harness/cad/blocks/fabrication.py
# Purpose: Straight-fin heat-sink and drilled sheet-metal L-bracket factories.
# Used by: haskap_cad_blocks.registry and direct factory imports.

"""Fabricated thermal and mounting components."""

from build123d import Align, Box, Cylinder, Pos, Rot, Shape
from haskap_cad_blocks._common import named, require


def straight_fin_heat_sink(
    width: float = 60.0,
    depth: float = 40.0,
    base_thickness: float = 4.0,
    fin_count: int = 8,
    fin_thickness: float = 1.5,
    fin_height: float = 20.0,
) -> Shape:
    """Build a connected base with evenly spaced, parallel plate fins."""
    require(fin_count >= 1, "fin_count must be positive")
    require(
        width >= fin_count * fin_thickness, "width must fit all fins without overlap"
    )
    shape = Box(
        width,
        depth,
        base_thickness,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    pitch = (width - fin_thickness) / (fin_count - 1) if fin_count > 1 else 0
    start = -(width - fin_thickness) / 2
    for index in range(fin_count):
        fin = Pos(start + index * pitch, 0, base_thickness + fin_height / 2) * Box(
            fin_thickness, depth, fin_height
        )
        shape += fin
    return named(shape, "heat_sink.straight_fins")


def sheet_metal_l_bracket(
    width: float = 40.0,
    leg_length: float = 35.0,
    leg_height: float = 35.0,
    thickness: float = 2.0,
    hole_diameter: float = 5.0,
    hole_count: int = 2,
) -> Shape:
    """Build a constant-thickness angle bracket with matching hole patterns."""
    require(thickness < min(leg_length, leg_height), "legs must exceed thickness")
    require(hole_count >= 1, "hole_count must be positive")
    require(hole_diameter < width / 2, "hole_diameter is too large for the width")
    base = Box(
        leg_length,
        width,
        thickness,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    upright = Pos(-leg_length / 2 + thickness / 2, 0, leg_height / 2) * Box(
        thickness, width, leg_height
    )
    shape = base + upright
    ys = (
        [0]
        if hole_count == 1
        else [
            -width * 0.3 + index * width * 0.6 / (hole_count - 1)
            for index in range(hole_count)
        ]
    )
    for y in ys:
        shape -= Pos(leg_length * 0.15, y, thickness / 2) * Cylinder(
            hole_diameter / 2, thickness + 2
        )
        shape -= (
            Pos(-leg_length / 2 + thickness / 2, y, leg_height * 0.65)
            * Rot(0, 90, 0)
            * Cylinder(hole_diameter / 2, thickness + 2)
        )
    return named(shape, "bracket.sheet_metal_l")
