# harness/cad/blocks/__init__.py
# Purpose: Importable registry-driven parametric build123d component factories.
# Used by: CAD model sources that need documented, reusable mechanical parts.

"""Parametric mechanical components built with build123d and bd_warehouse.

Use ``entries()`` to inspect the catalogue, ``entry(block_id)`` for one complete
specification, and ``create(block_id, **parameters)`` to build a shape. Every
factory is also importable from its implementation module. Dimensions are in
millimetres and angles are in degrees unless an entry says otherwise.

``create`` applies registry defaults and validates types, choices, and numeric
ranges before dispatching. Returned build123d shapes carry the stable registry
id as their label. The package only constructs in-memory geometry: it performs
no exports, network access, or file writes.
"""

from haskap_cad_blocks.registry import create, entries, entry

__all__ = ["create", "entries", "entry"]
