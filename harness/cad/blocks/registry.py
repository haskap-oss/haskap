# harness/cad/blocks/registry.py
# Purpose: Load registry.json, validate parameters, and dispatch component factories.
# Used by: haskap_cad_blocks public create, entry, and entries functions.

"""Registry loading and validated factory dispatch.

The JSON file is the source of truth for stable ids, documentation, defaults,
parameter constraints, and factory targets. Public lookups return deep copies so
callers cannot mutate later builds. No caller-supplied module path is imported.
"""

from __future__ import annotations

import json
from copy import deepcopy
from functools import lru_cache
from importlib import import_module, resources
from numbers import Real
from typing import Any

from build123d import Shape


@lru_cache(maxsize=1)
def _by_id() -> dict[str, dict[str, Any]]:
    document = json.loads(
        resources.files("haskap_cad_blocks")
        .joinpath("registry.json")
        .read_text(encoding="utf-8")
    )
    entries = document.get("blocks")
    if not isinstance(entries, list):
        raise TypeError("registry.json must contain a 'blocks' list")
    result = {}
    for item in entries:
        block_id = item.get("id", "")
        if not block_id or block_id in result:
            raise ValueError(f"missing or duplicate block id: {block_id!r}")
        result[block_id] = item
    return result


def entries(category: str | None = None) -> list[dict[str, Any]]:
    """Return catalogue entries in stable order, optionally filtered by prefix.

    ``category`` may be a complete prefix such as ``"fastener"`` or
    ``"profile"``. Each result includes its complete parameter and interface
    documentation plus a short executable source example.
    """
    selected = [
        item
        for block_id, item in _by_id().items()
        if category is None or block_id.split(".", 1)[0] == category
    ]
    return deepcopy(selected)


def entry(block_id: str) -> dict[str, Any]:
    """Return one complete catalogue entry or raise ``KeyError``."""
    try:
        return deepcopy(_by_id()[block_id])
    except KeyError:
        raise KeyError(f"unknown component block: {block_id!r}") from None


def _validate(name: str, value: Any, declaration: dict[str, Any]) -> None:
    kind = declaration.get("kind", "number")
    if kind == "boolean":
        valid = isinstance(value, bool)
    elif kind == "integer":
        valid = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "string":
        valid = isinstance(value, str)
    else:
        valid = isinstance(value, Real) and not isinstance(value, bool)
    if not valid:
        raise TypeError(f"{name} must be {kind}, got {type(value).__name__}")
    if "choices" in declaration and value not in declaration["choices"]:
        raise ValueError(f"{name} must be one of {declaration['choices']}, got {value!r}")
    if kind in ("number", "integer"):
        if "minimum" in declaration and value < declaration["minimum"]:
            raise ValueError(f"{name} must be >= {declaration['minimum']}")
        if "maximum" in declaration and value > declaration["maximum"]:
            raise ValueError(f"{name} must be <= {declaration['maximum']}")


def create(block_id: str, /, **parameters: Any) -> Shape:
    """Build a labelled in-memory shape using registry defaults and overrides.

    Unknown parameter names, wrong types, unsupported choices, and values beyond
    the declared inclusive range fail before any CAD kernel operation. Factory
    functions additionally validate relationships between parameters.
    """
    spec = entry(block_id)
    declarations = spec["parameters"]
    unknown = sorted(set(parameters) - set(declarations))
    if unknown:
        raise TypeError(f"unknown parameters for {block_id}: {', '.join(unknown)}")
    values = {name: item["default"] for name, item in declarations.items()}
    values.update(parameters)
    for name, value in values.items():
        _validate(name, value, declarations[name])
    module_name, function_name = spec["factory"].split(":", 1)
    factory = getattr(import_module(f"haskap_cad_blocks.{module_name}"), function_name)
    shape = factory(**values)
    shape.label = block_id
    return shape
