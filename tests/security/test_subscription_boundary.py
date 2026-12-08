# tests/security/test_subscription_boundary.py
# Purpose: Checks what keeps the Codex runtime, which runs outside the run's
#   sandbox, from acting with the user's authority.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Against the real pinned binary: what the runtime can see of the computer from its own sandbox
# (its own home, nothing of the repository, under the home directory only its own binary).

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.subscription import codex_runtime
from tests.support.plan_standin import needs_codex

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.toolchain,
              needs_codex(), pytest.mark.skipif(confine.abi() < 1, reason="no Landlock")]


# Boundary: the runtime's view. From inside its sandbox the runtime sees its
# own home but nothing of the repository, and under the home directory only
# its own binary and the folders leading to it.
def test_the_runtime_sees_no_home_directory_and_no_repository(tmp_path):
    own = tmp_path / "home"
    own.mkdir()
    exe = codex_runtime.binary()
    # The repository's contents: with the toolchains in the checkout's
    # haskap-data (the default layout), the checkout's own path exists in the
    # sandbox as the empty directories that lead to the runtime's binary, and
    # nothing else of it.
    probe = codex_runtime.jail_argv(
        ["/bin/sh", "-c", ('find "$1" -mindepth 1 2>/dev/null;'
                           ' for f in .git setup.sh harness config haskap-data/config; do'
                           ' test -e "$2/$f" && echo REPO; done;'
                           ' test -e "$3" && echo OWN'), "sh", str(Path.home()), str(ROOT), str(own)],
        home=own, workdir=own, binary_dir=exe.parent)
    out = subprocess.run(probe, capture_output=True, text=True, check=True).stdout.split()
    assert "OWN" in out and "REPO" not in out, out
    # Under the home directory, only the runtime's own binary and the
    # directories that lead to it: no credentials, keys, repositories.
    seen = [Path(p) for p in out if p not in ("OWN", "REPO")]
    for p in seen:
        assert p == exe.parent or p in exe.parent.parents or exe.parent in p.parents, p
    if Path.home() in exe.parents:
        # The runtime's own directories under the home were listed: the probe did
        # look at the home, which works however empty the person's real home is.
        assert seen, out


