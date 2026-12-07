# harness/runtime/python_index.py
# Purpose: Builds the Python package index arguments for Haskap's uv installs from HASKAP_PYTHON_* only.
# Used by: adapters._shared.project_deps.
# Host pip and uv configuration (/etc/pip.conf, /etc/uv, ~/.config/pip) can hold an
# index's user name and password. A machine that installs from a mirror names it to Haskap
# in Haskap's own environment instead: HASKAP_PYTHON_INDEX (the index used instead of PyPI),
# HASKAP_PYTHON_EXTRA_INDEX (further indexes) and HASKAP_PYTHON_TRUSTED_HOST (hosts reached
# without certificate checks, or over plain HTTP), the last two separated by spaces.
# These become `uv pip install` arguments (uv_args). An index URL that is not http, https or
# file, or that carries a user name or password, is left out (the install runs the project's
# code, which could read it), as is a trusted host that is not a host name. In a
# local-only process (demo, tests) only loopback extra indexes are kept, and installs are
# offline unless the main index is on loopback.

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

INDEX = "PYTHON_INDEX"
EXTRA = "PYTHON_EXTRA_INDEX"
TRUSTED = "PYTHON_TRUSTED_HOST"

_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$|^\[[0-9A-Fa-f:.]+\](:[0-9]{1,5})?$")


# The checked index settings of this instance. index is "" for PyPI; extra and
# trusted keep the accepted values in order; offline means installs must not reach
# the network.
@dataclass
class Settings:
    index: str = ""
    extra: list[str] = field(default_factory=list)
    trusted: list[str] = field(default_factory=list)
    # Whether installs must not reach the network at all (a local-only
    # process whose index is not on this computer).
    offline: bool = False


# Whether url carries a user name or password (any "@" in its network location).
# Returns: True also for a URL urlsplit cannot parse, so an unparsable URL is never
#   passed on as credential free.
def has_credentials(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    return "@" in parts.netloc or bool(parts.username or parts.password)


# Whether an index URL can be used: an http, https or file URL without credentials (the
# install runs the project's code; such an index is reached through a mirror that holds them).
def _usable(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https", "file") and not has_credentials(url)


# Reads and checks the HASKAP_PYTHON_* index settings.
# Inputs: environ, when given, is read instead of the process environment
#   (harness.paths.env); local_only() still reads the process environment.
# Returns: Settings without the values that cannot be used (_usable, the host pattern). Duplicate
#   extra indexes are dropped; trusted hosts must match a host[:port] or [IPv6][:port]
#   pattern. In a local-only process non-loopback extra indexes are dropped and
#   offline is set unless the main index is on loopback (a non-loopback main index
#   stays in index).
def settings(environ=None) -> Settings:
    from harness.paths import env as haskap_env
    from harness.paths import is_loopback, local_only

    # The stripped value of HASKAP_<name>, or "".
    def named(name: str) -> str:
        if environ is not None:
            return str(environ.get(f"HASKAP_{name}") or "").strip()
        return (haskap_env(name) or "").strip()

    s = Settings()
    index = named(INDEX)
    if index and _usable(index):
        s.index = index
    for url in named(EXTRA).split():
        if _usable(url) and url not in s.extra:
            s.extra.append(url)
    s.trusted = [host for host in named(TRUSTED).split() if _HOST.match(host)]
    if local_only():
        # Only what is on this computer: a demo or the tests never install
        # from the network.
        s.extra = [u for u in s.extra if is_loopback(u)]
        s.offline = not (s.index and is_loopback(s.index))
    return s


# The same settings (default: settings()) as arguments to `uv pip install`:
# --default-index, --index per extra, --allow-insecure-host per trusted host, --offline.
def uv_args(s: Settings | None = None) -> list[str]:
    s = settings() if s is None else s
    out = ["--default-index", s.index] if s.index else []
    for url in s.extra:
        out += ["--index", url]
    for host in s.trusted:
        out += ["--allow-insecure-host", host]
    return [*out, *(["--offline"] if s.offline else [])]

