# harness/cad/blocks/fasteners.py
# Purpose: Standards-based bolt, nut, washer, and heat-set insert factories.
# Used by: haskap_cad_blocks.registry and direct factory imports.

"""ISO/DIN fasteners from bd_warehouse, with stable Haskap labels."""

from bd_warehouse.fastener import (
    HeatSetNut,
    HexHeadScrew,
    HexNut,
    PlainWasher,
    SocketHeadCapScrew,
)
from build123d import Shape
from haskap_cad_blocks._common import named


def hex_bolt(
    size: str = "M6-1",
    length: float = 30.0,
    fastener_type: str = "iso4017",
    hand: str = "right",
    simple: bool = True,
) -> Shape:
    """Build a hex-head bolt; length is the under-head shank length."""
    shape = HexHeadScrew(
        size=size,
        length=length,
        fastener_type=fastener_type,
        hand=hand,
        simple=simple,
    )
    return named(shape, "fastener.hex_bolt")


def socket_head_cap_screw(
    size: str = "M6-1",
    length: float = 30.0,
    fastener_type: str = "iso4762",
    hand: str = "right",
    simple: bool = True,
) -> Shape:
    """Build an ISO 4762 or ASME socket-head cap screw."""
    shape = SocketHeadCapScrew(
        size=size,
        length=length,
        fastener_type=fastener_type,
        hand=hand,
        simple=simple,
    )
    return named(shape, "fastener.socket_head_cap_screw")


def hex_nut(
    size: str = "M6-1",
    fastener_type: str = "iso4032",
    hand: str = "right",
    simple: bool = True,
) -> Shape:
    """Build an ISO hex nut with a modelled internal thread by default."""
    shape = HexNut(
        size=size,
        fastener_type=fastener_type,
        hand=hand,
        simple=simple,
    )
    return named(shape, "fastener.hex_nut")


def plain_washer(size: str = "M6", fastener_type: str = "iso7089") -> Shape:
    """Build an ISO plain washer centred on the Z axis."""
    shape = PlainWasher(size=size, fastener_type=fastener_type)
    return named(shape, "fastener.plain_washer")


def heat_set_insert(
    size: str = "M3-0.5-Standard",
    fastener_type: str = "McMaster-Carr",
    hand: str = "right",
    simple: bool = True,
) -> Shape:
    """Build a tapered, knurled heat-set insert for a thermoplastic boss."""
    shape = HeatSetNut(
        size=size,
        fastener_type=fastener_type,
        hand=hand,
        simple=simple,
    )
    return named(shape, "fastener.heat_set_insert")
