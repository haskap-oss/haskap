# harness/cad/blocks/_common.py
# Purpose: Shared geometry construction and validation helpers for block factories.
# Used by: The public factory modules in haskap_cad_blocks.

"""Internal helpers; use :mod:`haskap_cad_blocks` for the public API."""

from build123d import Cylinder, Pos, Shape


def require(condition: bool, message: str) -> None:
    """Raise a useful parameter error instead of a kernel modelling error."""
    if not condition:
        raise ValueError(message)


def z_cylinder(radius: float, height: float, z: float = 0.0) -> Shape:
    """Return a Z-aligned cylinder whose base is at ``z``."""
    return Pos(0, 0, z + height / 2) * Cylinder(radius, height)


def z_ring(outer: float, inner: float, height: float, z: float = 0.0) -> Shape:
    """Return a Z-aligned annulus whose base is at ``z``."""
    return (
        z_cylinder(outer, height + 2, z - 1)
        if inner <= 0
        else (z_cylinder(outer, height, z) - z_cylinder(inner, height + 2, z - 1))
    )


def named(shape: Shape, block_id: str) -> Shape:
    """Attach the stable catalogue id to a generated shape."""
    shape.label = block_id
    return shape
