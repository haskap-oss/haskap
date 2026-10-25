# harness/runtime/legacy_names.py
# Purpose: Holds Haskap's earlier name (Hexera) for the places that still have to name it.
# Used by: harness.runtime.sandbox, harness.runtime.isolation, harness.runtime.credentials,
#   harness.runtime.repo_copy, and 4 other modules.
# Haskap's earlier name, Hexera, kept in one place for what still has to name it.
# Nothing under the earlier name is read as configuration or data. What is left are
# guards: the earlier configuration and state directories may still hold credentials,
# so the sandbox adds legacy_secret_dirs() to the directories it hides;
# harness.runtime.isolation drops every environment variable under LEGACY_ENV_PREFIX,
# and harness.runtime.credentials withholds HEXERA_PLAN_KEY from every subprocess. The
# rest are the names of a working copy's lock and worktree folder an unsupported
# development version left: never read, only kept out of harness.runtime.repo_copy's
# clean, so what is in them is not deleted.

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

LEGACY = "hexera"
NEW = "haskap"
LEGACY_ENV_PREFIX = "HEXERA_"

# Names inside a working copy an unsupported development version left there.
LEGACY_WORKTREE_DIR = ".hexera-worktrees"
LEGACY_COPY_LOCK = ".hexera-lock"


# Returns the XDG directory environ[name] when set and non-empty, else home / default.
def _xdg(environ: Mapping[str, str], home: Path, name: str, default: str) -> Path:
    return Path(environ.get(name) or home / default)


# Returns the earlier configuration and state directories (<XDG config>/hexera and
# <XDG state>/hexera).
# Inputs: environ and home default to os.environ and the user's home directory.
# Returns: The two paths, whether or not they exist; nothing is touched.
# They were left in place and may still hold credentials, so the sandbox hides them
# as it does Haskap's own.
def legacy_secret_dirs(*, environ: Mapping[str, str] | None = None,
                       home: Path | None = None) -> list[Path]:
    environ = os.environ if environ is None else environ
    home = Path(home) if home is not None else Path.home()
    return [_xdg(environ, home, "XDG_CONFIG_HOME", ".config") / LEGACY,
            _xdg(environ, home, "XDG_STATE_HOME", ".local/state") / LEGACY]
