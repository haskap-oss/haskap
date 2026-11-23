# harness/__init__.py
# Purpose: Marks the harness package and holds its version (``__version__``, ``VERSION_LABEL``).
# Used by: every harness module (as their package); the version: harness.cli, harness.ui.server,
#   harness.providers.wire, harness.subscription.codex_runtime.
#
# Haskap: a multi-agent code maintenance pipeline built on the OpenHands SDK,
# unmodified at its pinned commit in system_upstream/openhands-sdk.
#
# The version is written once, as [project] version in pyproject.toml (PEP 440,
# for example 0.6.0a1). __version__ is that value and VERSION_LABEL its display
# form (0.6.0-alpha.1), shown by the CLI and the UI and sent in the client
# identity to providers. ./setup.sh computes the same form from pyproject.toml.

import os as _os
import re as _re
import tomllib as _tomllib
from pathlib import Path as _Path

# The OpenHands SDK prints a banner on stderr when it is first imported: not
# in any Haskap process (``harness --version`` prints the version alone), and
# not in the processes they start. A value already set is kept.
_os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
# litellm, in its DEV mode (its default), loads the first .env file above its
# install directory into os.environ when it is imported (for a .venv in the
# checkout, a .env in the checkout). Provider keys come from Settings, Model
# providers or the shell only, so litellm runs in PRODUCTION mode here. Set,
# not defaulted, so an exported LITELLM_MODE=DEV does not change that.
_os.environ["LITELLM_MODE"] = "PRODUCTION"


# Returns: [project] version from the checkout's pyproject.toml, else the
#   installed haskap distribution's version, else "unknown".
def _read_version() -> str:
    try:
        with open(_Path(__file__).resolve().parent.parent / "pyproject.toml", "rb") as fh:
            return str(_tomllib.load(fh)["project"]["version"])
    except (OSError, KeyError, _tomllib.TOMLDecodeError):
        pass
    from importlib import metadata

    try:
        return metadata.version("haskap")
    except metadata.PackageNotFoundError:
        return "unknown"


# Converts a PEP 440 pre-release version to its display form.
# Returns: the display form, for example 0.6.0-alpha.1 for 0.6.0a1 (b becomes
#   beta, rc stays rc); any other form unchanged.
def display_version(version: str) -> str:
    m = _re.fullmatch(r"(\d+(?:\.\d+)*)(a|b|rc)(\d+)", version)
    if not m:
        return version
    return f"{m.group(1)}-{_PRE_RELEASE[m.group(2)]}.{m.group(3)}"


_PRE_RELEASE = {"a": "alpha", "b": "beta", "rc": "rc"}


__version__ = _read_version()
VERSION_LABEL = display_version(__version__)
