# tests/support/pinned.py
# Purpose: Keeps the suite's runtimes to the pinned installation only.
# Used by: tests/support/claude_fixture.py, tests/support/kimi_fixture.py, tests/support/plan_standin.py,
#   tests/infra/test_pinned_toolchains.py.
# Tests that start a real runtime (Claude Code, Codex, Kimi Code, Node, uv) take it from where
# ./setup.sh installed the pinned toolchains: the checkout's haskap-data/toolchains, or an earlier
# version's default folder under the home directory. Or from a folder named explicitly for the
# purpose (ISOLATED_ENV): an isolated test dependency installed there by ./setup.sh with
# HASKAP_TOOLCHAINS pointing at it; or a stand-in a test made in this run's own folder. Never from
# another program's install (a VS Code or Cursor extension's bundled Claude Code, a global npm
# prefix, ~/.local/bin), even where the file is byte-identical: the suite would depend on what some
# other program happened to install, and read a folder of the person's to find it.
# `refusal` is checked where the suite resolves its toolchains (tests.support.claude_fixture's
# toolchains_root, and each runtime it finds), on paths resolved through their links: a link from
# the pinned folder to another install is refused too.

from __future__ import annotations

import os
from pathlib import Path

# A folder of pinned toolchains installed for the tests alone.
ISOLATED_ENV = "HASKAP_TEST_ISOLATED_TOOLCHAINS"


# `p` made absolute with ~ expanded and links resolved.
def _real(p) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(p))))


# Whether `path` is `root` or lies under it.
def _within(path: str, root: str) -> bool:
    # normcase: on Windows either separator and any case name one place; elsewhere a no-op.
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip("/" + os.sep) + os.sep)


# Where pinned toolchains may be found, resolved: the checkout's haskap-data/toolchains, the home's
# earlier default folders, the ISOLATED_ENV folder and this test run's own root.
def roots(checkout: str | Path | None = None, home: str | Path | None = None) -> list[str]:
    from harness.paths import ROOT_DIR_NAME, harness_root
    from harness.runtime.legacy_names import LEGACY

    if home is None:
        try:
            import pwd  # the account's home, whatever HOME says

            home = pwd.getpwuid(os.getuid()).pw_dir
        except ImportError:                 # Windows has no user database: its profile folder
            home = str(Path.home())
    checkout = checkout or harness_root()
    out = [Path(checkout) / ROOT_DIR_NAME / "toolchains",
           *(Path(home) / ".local" / "share" / name / "toolchains" for name in ("haskap", LEGACY))]
    isolated = (os.environ.get(ISOLATED_ENV) or "").strip()
    if isolated:
        out.append(Path(isolated))
    # What this test run made itself (a test's stand-in toolchains folder).
    from tests.support import testroot

    run = testroot.current_root()
    if run is not None:
        out.append(run)
    return list(dict.fromkeys(_real(p) for p in out))


# Why the suite may not take `path` (a toolchain folder, or a runtime in one).
# Returns: "" when it lies in a pinned folder (`allowed`, default roots()), links resolved; else the
#   reason.
def refusal(path: str | Path, *, allowed: list[str] | None = None, what: str = "the toolchain") -> str:
    allowed = roots() if allowed is None else allowed
    real = _real(path)
    if any(_within(real, r) for r in allowed):
        return ""
    return (f"{what} {path} (resolved: {real}) is not in the pinned installation "
            f"({', '.join(allowed)}): the tests use the toolchains ./setup.sh pinned, or a folder "
            f"named in {ISOLATED_ENV}, never another program's install")


# Refuses a runtime `found` ({"binary", "home"}) whose files are not in `root` once links are
# resolved; does nothing for None.
# Errors: RuntimeError naming the file outside the pinned folder.
def check_found(found: dict | None, root: str | Path, what: str) -> None:
    if not found:
        return
    for key in ("binary", "home"):
        if found.get(key):
            why = refusal(found[key], allowed=[_real(root)], what=f"{what}'s {key}")
            if why:
                raise RuntimeError(why)
