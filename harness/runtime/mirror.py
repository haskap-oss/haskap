# harness/runtime/mirror.py
# Purpose: Where Haskap's mirror of the catalog's pinned upstream code and release files is,
#   if one is set (none by default), and the address of one pinned file or of the pinned
#   code in it. The mirror is a fallback only: an installer tries the original first and
#   asks the mirror only when the original cannot serve the pinned item (gone, 404, the
#   commit not found), and checks what the mirror serves against the same pinned sha256
#   or tree hash, so the mirror can never substitute anything.
# Used by: harness.entries.upstream (fetch), harness.entries.install (_fetch),
#   harness.runtime.toolchain_install (the pinned toolchain downloads),
#   scripts/build_mirror.py (which builds a mirror in this layout), tests/entries/test_mirror.py.
#
# Settings, each from the environment first, then config/mirror.yaml:
#   HASKAP_MIRROR (mirror.yaml ``base``): one base URL for a mirror served as
#     scripts/build_mirror.py lays it out: <base>/files/<sha256> and the git repository
#     <base>/upstream-mirror.git.
#   HASKAP_MIRROR_FILES (``files``) and HASKAP_MIRROR_GIT (``git``): each part on its own,
#     for a host that serves them apart (a GitHub repository and its release's assets).
# The mirror's files are named by their sha256 alone, so a file is asked for by what it must
# be, never by a name a mirror could reuse for something else.

from __future__ import annotations

import os
import re

CONFIG = "config/mirror.yaml"
# The parts of a mirror under one base URL (scripts/build_mirror.py writes this layout).
FILES = "files"
GIT = "upstream-mirror.git"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


# Returns: config/mirror.yaml as a dict ({} when it is missing or unreadable).
def _configured() -> dict:
    import yaml

    from harness.paths import harness_root

    try:
        data = yaml.safe_load((harness_root() / CONFIG).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


# Returns: The setting ``key`` ("base", "files" or "git"): HASKAP_MIRROR[_FILES|_GIT], else
#   config/mirror.yaml's value, else "" (no mirror).
def _setting(key: str) -> str:
    name = "HASKAP_MIRROR" + ("" if key == "base" else f"_{key.upper()}")
    value = os.environ.get(name)
    if value is None:
        value = _configured().get(key) or ""
    return str(value).strip().rstrip("/")


# Returns: The base URL of the mirror's files ("" when no mirror is set).
def files_base() -> str:
    own = _setting("files")
    if own:
        return own
    base = _setting("base")
    return f"{base}/{FILES}" if base else ""


# Returns: The mirror's git repository URL ("" when no mirror is set).
def git_url() -> str:
    own = _setting("git")
    if own:
        return own
    base = _setting("base")
    return f"{base}/{GIT}" if base else ""


# Returns: The mirror's address of the pinned file whose sha256 is ``sha256`` ("" when no
#   mirror is set or ``sha256`` is not one).
def file_url(sha256: str) -> str:
    base = files_base()
    if not base or not _SHA256.match(sha256 or ""):
        return ""
    return f"{base}/{sha256}"
