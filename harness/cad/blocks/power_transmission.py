# harness/cad/blocks/power_transmission.py
# Purpose: Bearing, involute spur-gear, and V-belt pulley factories.
# Used by: haskap_cad_blocks.registry and direct factory imports.

"""Rotating power-transmission components with coaxial Z datums."""

from bd_warehouse.bearing import SingleRowDeepGrooveBallBearing
from bd_warehouse.gear import SpurGear
from build123d import Align, Axis, Plane, Polygon, Shape, revolve
from haskap_cad_blocks._common import named, require, z_cylinder


def deep_groove_bearing(size: str = "M8-22-7", bearing_type: str = "SKT") -> Shape:
    """Build a single-row deep-groove bearing, including races and balls."""
    shape = SingleRowDeepGrooveBallBearing(size=size, bearing_type=bearing_type)
    return named(shape, "bearing.deep_groove")


def spur_gear(
    module: float = 2.0,
    tooth_count: int = 24,
    pressure_angle: float = 20.0,
    thickness: float = 10.0,
    bore_diameter: float = 8.0,
    root_fillet: float = 0.2,
) -> Shape:
    """Build a standard involute spur gear with a through bore."""
    require(tooth_count >= 6, "tooth_count must be at least 6")
    require(
        bore_diameter < module * tooth_count - 2 * module,
        "bore_diameter must fit inside the gear root",
    )
    gear = SpurGear(
        module=module,
        tooth_count=tooth_count,
        pressure_angle=pressure_angle,
        thickness=thickness,
        root_fillet=root_fillet or None,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    shape = gear - z_cylinder(bore_diameter / 2, thickness + 2, -1)
    return named(shape, "gear.spur")


def v_belt_pulley(
    outside_diameter: float = 60.0,
    width: float = 16.0,
    groove_width: float = 10.0,
    groove_depth: float = 5.0,
    bore_diameter: float = 10.0,
) -> Shape:
    """Revolve a V-groove pulley section with a through shaft bore."""
    outer = outside_diameter / 2
    root = outer - groove_depth
    bore = bore_diameter / 2
    require(groove_width < width, "groove_width must be less than width")
    require(root > bore, "bore must fit inside the groove root")
    profile = Plane.XZ * Polygon(
        (bore, -width / 2),
        (outer, -width / 2),
        (outer, -groove_width / 2),
        (root, 0),
        (outer, groove_width / 2),
        (outer, width / 2),
        (bore, width / 2),
    )
    shape = revolve(profile, axis=Axis.Z)
    return named(shape, "pulley.v_belt")
