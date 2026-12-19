# tests/support/product.py
# Purpose: The product's declared version and client identity, read from pyproject.toml.
# Used by: tests/installation/test_version.py, tests/providers/test_provider_adapters.py,
#   tests/delegation/test_delegation_routes.py, tests/research_vision/test_research_fetch.py,
#   tests/research_vision/test_research_search.py, tests/subscriptions/test_kimi_roles.py.
# Read from the declaration, not from the code under test: tests that check the client identity
# sent to providers compare with these values, so a version bump is one edit in pyproject.toml
# (and in the code that must follow it), not one per test.

from __future__ import annotations

import re
import tomllib
from pathlib import Path

_PYPROJECT = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8"))

VERSION = _PYPROJECT["project"]["version"]
# Its display form (PEP 440 "0.1.0a1" is "0.1.0-alpha.1"), worked out here
# rather than taken from harness/__init__.py.
_PRE = {"a": "alpha", "b": "beta", "rc": "rc"}
_m = re.fullmatch(r"(\d+(?:\.\d+)*)(a|b|rc)(\d+)", VERSION)
VERSION_LABEL = f"{_m.group(1)}-{_PRE[_m.group(2)]}.{_m.group(3)}" if _m else VERSION
# Haskap's own client identity, as every provider request carries it.
USER_AGENT = f"Haskap/{VERSION_LABEL}"
