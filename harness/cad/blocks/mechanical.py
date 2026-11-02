# harness/cad/blocks/mechanical.py
# Purpose: Enclosure, hinge, snap-fit, clip, standoff, and knob factories.
# Used by: haskap_cad_blocks.registry and direct factory imports.

"""General mechanical components with documented mounting datums."""

import math

from build123d import (
    Align,
    Box,
    Compound,
    Cylinder,
    Plane,
    Polygon,
    Pos,
    RegularPolygon,
    Rot,
    Shape,
    extrude,
)
from haskap_cad_blocks._common import named, require, z_cylinder, z_ring


def project_box(
    length: float = 80.0,
    width: float = 50.0,
    height: float = 25.0,
    wall: float = 2.5,
    base: float = 2.5,
) -> Shape:
    """Build an open-top five-sided enclosure with a flat internal floor."""
    require(2 * wall < min(length, width), "walls leave no internal cavity")
    require(base < height, "base must be less than height")
    outer = Box(length, width, height, align=(Align.CENTER, Align.CENTER, Align.MIN))
    cavity = Pos(0, 0, base + (height - base + 1) / 2) * Box(
        length - 2 * wall, width - 2 * wall, height - base + 1
    )
    return named(outer - cavity, "enclosure.project_box")


def _y_ring(outer: float, inner: float, length: float, y: float, z: float) -> Shape:
    outside = Pos(0, y, z) * Rot(90, 0, 0) * Cylinder(outer, length)
    bore = Pos(0, y, z) * Rot(90, 0, 0) * Cylinder(inner, length + 2)
    return outside - bore


def butt_hinge(
    leaf_length: float = 40.0,
    leaf_width: float = 15.0,
    thickness: float = 1.5,
    pin_diameter: float = 4.0,
    hole_diameter: float = 3.5,
    gap: float = 1.0,
) -> Shape:
    """Build a three-knuckle butt hinge as a multi-solid assembly shape."""
    require(hole_diameter < leaf_width * 0.6, "mounting holes are too large")
    require(gap < leaf_width, "gap must be less than leaf_width")
    barrel_radius = pin_diameter
    pin_radius = pin_diameter / 2
    bore_radius = pin_radius + 0.15
    axis_z = barrel_radius
    leaves = []
    for side in (-1, 1):
        x = side * (gap / 2 + leaf_width / 2)
        leaf = Pos(x, 0, thickness / 2) * Box(leaf_width, leaf_length, thickness)
        for hole_y in (-leaf_length * 0.3, leaf_length * 0.3):
            leaf -= Pos(x, hole_y, thickness / 2) * Cylinder(
                hole_diameter / 2, thickness + 2
            )
        leaves.append(leaf)
    knuckle_length = leaf_length / 5
    knuckles = [
        _y_ring(barrel_radius, bore_radius, knuckle_length, y, axis_z)
        for y in (-leaf_length * 0.25, 0, leaf_length * 0.25)
    ]
    pin = Pos(0, 0, axis_z) * Rot(90, 0, 0) * Cylinder(pin_radius, leaf_length + 2)
    return named(Compound([*leaves, *knuckles, pin]), "hinge.butt")


def cantilever_snap_fit(
    length: float = 30.0,
    width: float = 8.0,
    thickness: float = 2.0,
    hook_height: float = 4.0,
    hook_depth: float = 3.0,
    base_length: float = 8.0,
) -> Shape:
    """Build an anchored cantilever with a tapered lead-in and catch face."""
    require(hook_depth < length, "hook_depth must be less than length")
    require(hook_height > thickness, "hook_height must exceed thickness")
    base = Pos(-base_length / 2, 0, thickness / 2) * Box(base_length, width, thickness)
    arm = Pos(length / 2, 0, thickness / 2) * Box(length, width, thickness)
    hook_profile = Plane.XZ * Polygon(
        (length - hook_depth, thickness),
        (length, hook_height),
        (length, thickness),
    )
    hook = extrude(hook_profile, amount=width / 2, both=True)
    return named(base + arm + hook, "snap_fit.cantilever")


def c_clip(
    shaft_diameter: float = 10.0,
    radial_width: float = 2.0,
    thickness: float = 1.5,
    gap_angle: float = 45.0,
    lug_hole_diameter: float = 1.2,
) -> Shape:
    """Build an open retaining-ring clip with a lead-in gap and lug holes."""
    inner = shaft_diameter / 2
    outer = inner + radial_width
    require(0 < gap_angle < 120, "gap_angle must be between 0 and 120 degrees")
    require(lug_hole_diameter < radial_width, "lug holes must fit within the ring")
    shape = z_ring(outer, inner, thickness)
    reach = outer * 1.2
    half_angle = math.radians(gap_angle / 2)
    gap = extrude(
        Polygon(
            (0, 0),
            (reach * math.cos(-half_angle), reach * math.sin(-half_angle)),
            (reach * math.cos(half_angle), reach * math.sin(half_angle)),
        ),
        amount=thickness + 2,
    )
    shape -= Pos(0, 0, -1) * gap
    hole_radius = (inner + outer) / 2
    hole_angle = half_angle + math.radians(12)
    for side in (-1, 1):
        shape -= Pos(
            hole_radius * math.cos(side * hole_angle),
            hole_radius * math.sin(side * hole_angle),
            thickness / 2,
        ) * Cylinder(lug_hole_diameter / 2, thickness + 2)
    return named(shape, "clip.c_ring")


def hex_standoff(
    across_flats: float = 8.0,
    length: float = 20.0,
    bore_diameter: float = 3.2,
) -> Shape:
    """Build a hex female-female standoff with a through bore."""
    require(bore_diameter < across_flats, "bore must fit inside the standoff")
    section = RegularPolygon(across_flats / math.sqrt(3), 6)
    shape = extrude(section, amount=length) - z_cylinder(
        bore_diameter / 2, length + 2, -1
    )
    return named(shape, "standoff.hex")


def fluted_knob(
    diameter: float = 30.0,
    height: float = 18.0,
    bore_diameter: float = 6.0,
    flutes: int = 12,
    flute_depth: float = 1.2,
) -> Shape:
    """Build a cylindrical grip with longitudinal finger flutes and a bore."""
    radius = diameter / 2
    require(flutes >= 3, "flutes must be at least 3")
    require(
        bore_diameter / 2 < radius - flute_depth, "flutes and bore leave no knob wall"
    )
    shape = z_cylinder(radius, height)
    for index in range(flutes):
        angle = 2 * math.pi * index / flutes
        cutter = Pos(
            radius * math.cos(angle), radius * math.sin(angle), height / 2
        ) * Cylinder(flute_depth, height + 2)
        shape -= cutter
    shape -= z_cylinder(bore_diameter / 2, height + 2, -1)
    return named(shape, "knob.fluted")
