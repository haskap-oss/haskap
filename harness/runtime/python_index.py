# harness/runtime/python_index.py
# Purpose: Builds the Python package index settings for a run's uv and pip installs from HASKAP_PYTHON_* only.
# Used by: harness.runtime.run_python.
# Host pip and uv configuration (/etc/pip.conf, /etc/uv, ~/.config/pip) can hold an
# index's user name and password; a run's sandbox does not show it (the
# harness.runtime.host_view allow-list, empty home). A machine that installs from a
# mirror names it to Haskap in Haskap's own environment instead: HASKAP_PYTHON_INDEX
# (the index used instead of PyPI), HASKAP_PYTHON_EXTRA_INDEX (further indexes) and
# HASKAP_PYTHON_TRUSTED_HOST (hosts reached without certificate checks, or over plain
# HTTP), the last two separated by spaces.
# These become uv's (UV_DEFAULT_INDEX, UV_INDEX, UV_INSECURE_HOST, and uv pip install
# arguments) and pip's (PIP_INDEX_URL, PIP_EXTRA_INDEX_URL, PIP_TRUSTED_HOST)
# settings, with PIP_CONFIG_FILE set to the null device so no pip configuration file
# applies. An index URL that is not http, https or file, or that carries a user name
# or password, is left out and its reason recorded in Settings.refused: a run's
# environment is readable by its agents and can reach its records. In a local-only
# process (demo, tests) only loopback extra indexes are kept, and installs are offline
# unless the main index is on loopback.

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

INDEX = "PYTHON_INDEX"
EXTRA = "PYTHON_EXTRA_INDEX"
TRUSTED = "PYTHON_TRUSTED_HOST"

# Every variable this module sets for the installers. A confined terminal or
# check gets only an allow-list of installer variables: these and a few of
# uv's own settings (harness.runtime.confine).
UV_NAMES = ("UV_DEFAULT_INDEX", "UV_INDEX", "UV_INSECURE_HOST", "UV_OFFLINE")
PIP_NAMES = ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST", "PIP_CONFIG_FILE",
             "PIP_NO_INDEX")
NAMES = (*UV_NAMES, *PIP_NAMES)
# Those carrying index URLs: one with credentials in it never passes.
URL_NAMES = ("UV_DEFAULT_INDEX", "UV_INDEX", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL")

_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$|^\[[0-9A-Fa-f:.]+\](:[0-9]{1,5})?$")


# The checked index settings of this instance. index is "" for PyPI; extra and
# trusted keep the accepted values in order; offline means installs must not reach
# the network; refused holds one reason per value left out (never the value itself).
@dataclass
class Settings:
    index: str = ""
    extra: list[str] = field(default_factory=list)
    trusted: list[str] = field(default_factory=list)
    # Whether installs must not reach the network at all (a local-only
    # process whose index is not on this computer).
    offline: bool = False
    # What was named and is not used, and why (never the value itself).
    refused: list[str] = field(default_factory=list)


# Whether url carries a user name or password (any "@" in its network location).
# Returns: True also for a URL urlsplit cannot parse, so an unparsable URL is never
#   passed on as credential free.
def has_credentials(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    return "@" in parts.netloc or bool(parts.username or parts.password)


# Why an index URL is not used, or "" when it can be.
# Inputs: what names the setting in the message.
# Returns: A reason for an unparsable URL, a scheme other than http, https or file,
#   or a URL with credentials; "" otherwise.
def _url_refusal(url: str, what: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return f"{what} is not a URL"
    if parts.scheme not in ("http", "https", "file"):
        return f"{what} is not an http(s) or file URL"
    if has_credentials(url):
        return (f"{what} carries a user name or password: it is not used (a run's environment is "
                "readable by its agents; reach such an index through a mirror that holds them)")
    return ""


# Reads and checks the HASKAP_PYTHON_* index settings.
# Inputs: environ, when given, is read instead of the process environment
#   (harness.paths.env); local_only() still reads the process environment.
# Returns: Settings with refused values left out and described in refused. Duplicate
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
    if index:
        why = _url_refusal(index, f"HASKAP_{INDEX}")
        if why:
            s.refused.append(why)
        else:
            s.index = index
    for i, url in enumerate(named(EXTRA).split()):
        why = _url_refusal(url, f"HASKAP_{EXTRA} (its URL {i + 1})")
        if why:
            s.refused.append(why)
        elif url not in s.extra:
            s.extra.append(url)
    for host in named(TRUSTED).split():
        if _HOST.match(host):
            s.trusted.append(host)
        else:
            s.refused.append(f"HASKAP_{TRUSTED}: {host[:60]!r} is not a host name")
    if local_only():
        # Only what is on this computer: a demo or the tests never install
        # from the network.
        s.extra = [u for u in s.extra if is_loopback(u)]
        s.offline = not (s.index and is_loopback(s.index))
    return s


# The installers' variables for s (default: settings()).
# Returns: A dict with every name in NAMES; unused ones are "" (apply drops them).
#   PIP_CONFIG_FILE is always the null device.
def environment(s: Settings | None = None) -> dict[str, str]:
    s = settings() if s is None else s
    return {
        "UV_DEFAULT_INDEX": s.index, "UV_INDEX": " ".join(s.extra),
        "UV_INSECURE_HOST": " ".join(s.trusted), "UV_OFFLINE": "1" if s.offline else "",
        "PIP_INDEX_URL": s.index, "PIP_EXTRA_INDEX_URL": " ".join(s.extra),
        "PIP_TRUSTED_HOST": " ".join(s.trusted), "PIP_NO_INDEX": "1" if s.offline else "",
        # No pip configuration file at all: not the host's, the person's or
        # a virtual environment's.
        "PIP_CONFIG_FILE": os.devnull,
    }


# Replaces every installer index variable in env with this instance's settings.
# Returns: A new dict: env without any name in NAMES, plus the non-empty values of
#   environment(s). env itself is not changed.
def apply(env: dict[str, str], s: Settings | None = None) -> dict[str, str]:
    out = {k: v for k, v in env.items() if k not in NAMES}
    out.update({k: v for k, v in environment(s).items() if v})
    return out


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

