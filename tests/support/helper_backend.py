# tests/support/helper_backend.py
# Purpose: The tests' switch between the two forms of Haskap's per-tool-call helpers in a jail
#   (adapters/_shared/injail/helper_bin.py), set by HASKAP_HELPERS for the whole session:
#   * HASKAP_HELPERS=python: every runner builds the Python commands (the scripts, the
#     reference);
#   * HASKAP_HELPERS=native: every runner builds haskap-helper's (an error where none is built),
#     and a test that starts one of those scripts itself, as an argv (`python -I <script> ...`
#     or the script by its #! line), starts the binary in its place: so each existing test of a
#     helper runs, unchanged, against the native form too;
#   * unset: as Haskap runs (the binary where it is built and current, else the scripts).
#   Command lines given to a shell are left as they are (a test may compare them).
# Used by: tests/conftest.py (pytest_configure), so every worker of a session has it.

from __future__ import annotations

import os
import subprocess

_ORIGINAL = subprocess.Popen.__init__


# Returns: ``args`` with a start of one of the native helpers' scripts replaced by the binary's.
def _rewritten(args):
    from adapters._shared.injail import helper_bin

    if not isinstance(args, (list, tuple)) or not args:
        return args
    words = [os.fspath(a) if isinstance(a, os.PathLike) else a for a in args]
    if not all(isinstance(w, str) for w in words):
        return args
    if len(words) >= 3 and os.path.basename(words[0]).startswith("python") \
            and words[1] == "-I" and helper_bin.binary(words[2]):
        return [helper_bin.binary(words[2]), *words[2:]]
    if helper_bin.binary(words[0]):
        return [helper_bin.binary(words[0]), *words]
    return args


# Installs the switch for this process (see the header). Errors: RuntimeError under
#   HASKAP_HELPERS=native when no current binary is built.
def install() -> None:
    choice = os.environ.get("HASKAP_HELPERS", "")
    if choice != "native":
        return
    from adapters._shared.injail import helper_bin

    if helper_bin.binary() is None:
        raise RuntimeError("HASKAP_HELPERS=native, and no current haskap-helper is built "
                           "(cargo build --release in native/helpers)")

    def init(self, args, *a, **kw):
        _ORIGINAL(self, _rewritten(args), *a, **kw)

    subprocess.Popen.__init__ = init
