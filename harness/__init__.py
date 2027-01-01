# harness/__init__.py
# Purpose: Marks the harness package and holds its version (``__version__``, ``VERSION_LABEL``).
# Used by: every harness module (as their package); the version: harness.cli, harness.ui.server,
#   harness.providers.wire, harness.subscription.codex_runtime.
#
# Haskap OSS: a curated catalog of open-source AI projects, each run unmodified through its
# adapter (adapters/), put together into workflows (.github/CONTRIBUTING.md).
#
# The version is written once, as [project] version in pyproject.toml (PEP 440,
# for example 0.7.0a1). __version__ is that value and VERSION_LABEL its display
# form (0.7.0-alpha.1), shown by the CLI and the UI and sent in the client
# identity to providers. ./setup.sh computes the same form from pyproject.toml.

import os as _os
import re as _re
from pathlib import Path as _Path

# litellm, in its DEV mode (its default), loads the first .env file above its
# install directory into os.environ when it is imported (for a .venv in the
# checkout, a .env in the checkout). Provider keys come from Settings, Model
# providers or the shell only, so litellm runs in PRODUCTION mode here. Set,
# not defaulted, so an exported LITELLM_MODE=DEV does not change that.
_os.environ["LITELLM_MODE"] = "PRODUCTION"


# Returns: [project] version from the checkout's pyproject.toml, else the
#   installed haskap distribution's version, else "unknown". (Its line is looked
#   for as text: every process of Haskap's starts here, and TOML's reader takes
#   longer to load than all of this file.)
def _read_version() -> str:
    try:
        with open(_Path(__file__).resolve().parent.parent / "pyproject.toml", encoding="utf-8") as fh:
            project = _re.search(r"^\[project\][ \t]*$(.*?)(?=^\[|\Z)", fh.read(), _re.MULTILINE | _re.DOTALL)
        found = project and _re.search(r'^version[ \t]*=[ \t]*"([^"\\\n]+)"', project[1], _re.MULTILINE)
        if found:
            return found[1]
    except (OSError, ValueError):
        pass
    from importlib import metadata

    try:
        return metadata.version("haskap")
    except metadata.PackageNotFoundError:
        return "unknown"


# Converts a PEP 440 pre-release version to its display form.
# Returns: the display form, for example 0.7.0-alpha.1 for 0.7.0a1 (b becomes
#   beta, rc stays rc); any other form unchanged.
def display_version(version: str) -> str:
    m = _re.fullmatch(r"(\d+(?:\.\d+)*)(a|b|rc)(\d+)", version)
    if not m:
        return version
    return f"{m.group(1)}-{_PRE_RELEASE[m.group(2)]}.{m.group(3)}"


_PRE_RELEASE = {"a": "alpha", "b": "beta", "rc": "rc"}


__version__ = _read_version()
VERSION_LABEL = display_version(__version__)
