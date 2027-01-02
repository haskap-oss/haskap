# harness/custom_entries/steps.py
# Purpose: The steps of a custom entry's installation that run somebody else's code (a build of its
#   own source, the Python it installs), each in a sandbox.
# Used by: harness.entries.install and harness.entries.py_source_build, for a custom entry alone.
#
# A built-in entry's source is one Haskap's own people read and pinned, so some of its build steps
# run beside Haskap (npm run, a Python package's build). A custom entry's never do: each is given
# only the folders the step names, no network (but for a package fetch by a program Haskap knows),
# and nothing of the person's. A build Haskap runs in a sandbox for every entry
# (harness.entries.source_build, py_source_build) stays as it is.

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from harness.runtime.toolchain_install import InstallError


# Returns: ``argv`` as a sandbox starts it in folder ``cwd``: it may write ``writable`` and read
#   ``readable``, and has a network only when ``online``. ``tmp`` holds its private files.
# Errors: InstallError where this computer has no such sandbox: the step is never run without one.
def confined(argv, *, cwd: Path, writable, tmp: Path, readable=(), online: bool = False
             ) -> list[str]:
    from harness.runtime import jail_scope, sandbox

    bwrap = shutil.which("bwrap") if sys.platform.startswith("linux") else None
    if not bwrap:
        raise InstallError("refused: a custom entry's own code is built only in a sandbox, and "
                           "this computer has none for builds (it needs Linux with bubblewrap)")
    binds = sandbox.Binds()
    binds.add_ro(*readable)
    binds.writable.extend(Path(w) for w in writable)
    private = Path(tempfile.mkdtemp(prefix="step-tmp-", dir=tmp))
    try:
        out = sandbox.bwrap_argv([str(a) for a in argv], binds, private_tmp=private, cwd=cwd,
                                 network=online)
    except ValueError as exc:
        raise InstallError(str(exc)) from None
    # (Nothing says whose computer it is: neither who commits here nor its loopback.)
    at = out.index("--")
    who = [x for n in ("AUTHOR", "COMMITTER") for x in (
        "--setenv", f"GIT_{n}_NAME", "haskap", "--setenv", f"GIT_{n}_EMAIL", "haskap@localhost")]
    return jail_scope.apart([bwrap, *([] if online else ["--unshare-net"]), *out[1:at], *who, *out[at:]])


# Returns: Whether the program downloads as ``sha256`` in one of the catalog's own entries: a Bun
#   Haskap already trusts to fetch packages by a lock.
def known_download(sha256: str) -> bool:
    from harness.entries import registry

    for e in registry.entries().values():
        i = e.manifest.install
        for d in (*i.release.values(), *(x for xs in i.extra.values() for x in xs), *i.data):
            if d.sha256 == sha256:
                return True
    return False
