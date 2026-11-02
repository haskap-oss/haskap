# harness/cad/blocks/pipe_fittings.py
# Purpose: Hollow 90-degree elbow and equal-tee pipe fitting factories.
# Used by: haskap_cad_blocks.registry and direct factory imports.

"""Hollow pipe fittings; diameters are outside diameters."""

from build123d import Cylinder, Pos, Rot, Shape, Torus
from haskap_cad_blocks._common import named, require


def elbow_90(
    outside_diameter: float = 20.0,
    wall: float = 2.0,
    centreline_radius: float = 30.0,
) -> Shape:
    """Build a smooth 90-degree elbow from the +X port toward the +Y port."""
    outer = outside_diameter / 2
    inner = outer - wall
    require(inner > 0, "wall must be less than the pipe radius")
    require(centreline_radius > outer, "centreline_radius must exceed pipe radius")
    shape = Torus(centreline_radius, outer, major_angle=90)
    bore = Torus(centreline_radius, inner, major_angle=90)
    return named(shape - bore, "pipe.elbow_90")


def tee(
    outside_diameter: float = 20.0,
    wall: float = 2.0,
    run_length: float = 60.0,
    branch_length: float = 35.0,
) -> Shape:
    """Build an equal tee, with its run on X and branch toward +Z."""
    outer = outside_diameter / 2
    inner = outer - wall
    require(inner > 0, "wall must be less than the pipe radius")
    require(run_length > outside_diameter, "run_length must exceed outside_diameter")
    require(branch_length > outer, "branch_length must exceed the pipe radius")
    run_outer = Rot(0, 90, 0) * Cylinder(outer, run_length)
    branch_outer = Pos(0, 0, branch_length / 2) * Cylinder(outer, branch_length)
    run_bore = Rot(0, 90, 0) * Cylinder(inner, run_length + 2)
    branch_bore = Pos(0, 0, (branch_length - inner + 1) / 2) * Cylinder(
        inner, branch_length + inner + 1
    )
    shape = run_outer + branch_outer - run_bore - branch_bore
    return named(shape, "pipe.tee")
