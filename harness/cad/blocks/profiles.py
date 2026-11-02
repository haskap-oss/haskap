# harness/cad/blocks/profiles.py
# Purpose: Constant-section L, T, U, and rectangular hollow profile factories.
# Used by: haskap_cad_blocks.registry and direct factory imports.

"""Extruded structural profiles, with length along positive Z."""

from build123d import Align, Box, Polygon, Pos, Shape, extrude
from haskap_cad_blocks._common import named, require


def l_profile(
    length: float = 100.0,
    leg_a: float = 30.0,
    leg_b: float = 30.0,
    thickness: float = 3.0,
) -> Shape:
    """Build an unequal- or equal-leg L angle from its outside corner."""
    require(thickness < min(leg_a, leg_b), "thickness must be less than both legs")
    section = Polygon(
        (0, 0),
        (leg_a, 0),
        (leg_a, thickness),
        (thickness, thickness),
        (thickness, leg_b),
        (0, leg_b),
    )
    return named(extrude(section, amount=length), "profile.l")


def t_profile(
    length: float = 100.0,
    flange_width: float = 40.0,
    flange_thickness: float = 4.0,
    web_height: float = 40.0,
    web_thickness: float = 4.0,
) -> Shape:
    """Build a T section with its flange centred over the web."""
    require(web_thickness <= flange_width, "web_thickness cannot exceed flange_width")
    half_web = web_thickness / 2
    half_flange = flange_width / 2
    section = Polygon(
        (-half_web, 0),
        (half_web, 0),
        (half_web, web_height),
        (half_flange, web_height),
        (half_flange, web_height + flange_thickness),
        (-half_flange, web_height + flange_thickness),
        (-half_flange, web_height),
        (-half_web, web_height),
    )
    return named(extrude(section, amount=length), "profile.t")


def u_profile(
    length: float = 100.0,
    width: float = 40.0,
    height: float = 25.0,
    thickness: float = 3.0,
) -> Shape:
    """Build a U channel with its web at Y=0 and open side toward +Y."""
    require(2 * thickness < width, "width must exceed twice the thickness")
    require(thickness < height, "thickness must be less than height")
    section = Polygon(
        (0, 0),
        (width, 0),
        (width, height),
        (width - thickness, height),
        (width - thickness, thickness),
        (thickness, thickness),
        (thickness, height),
        (0, height),
    )
    return named(extrude(section, amount=length), "profile.u")


def box_profile(
    length: float = 100.0,
    width: float = 40.0,
    height: float = 25.0,
    wall: float = 2.0,
) -> Shape:
    """Build an open-ended rectangular hollow section centred in X and Y."""
    require(2 * wall < min(width, height), "wall leaves no hollow section")
    outer = Box(
        width,
        height,
        length,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    inner = Box(
        width - 2 * wall,
        height - 2 * wall,
        length + 2,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    shape = outer - Pos(0, 0, -1) * inner
    return named(shape, "profile.box")
