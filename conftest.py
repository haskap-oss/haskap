# conftest.py
# Purpose: Stops a pytest session on this checkout's own sources (harness/, scripts/, tests/) that
#   is not isolated from the person's Haskap data, before any test module is collected.
# Used by: pytest, which loads it for every test path in this checkout, also with --rootdir
#   elsewhere or -c naming another configuration file.
# Such a session is put under test mode (HASKAP_TEST_MODE=1, harness.paths.test_mode), and every
# root harness.paths resolves must lie in a test root; tests/conftest.py makes that so. A project
# nested in the checkout (a test's fixture project, a run's worktree) loads this file too: for its
# paths nothing is done, and nothing but the standard library and pytest is imported. Not covered
# here: a test file outside the checkout, --noconftest and a --confcutdir below this directory.
# There harness.paths still finds test mode (pytest is loaded) and refuses the person's own data.

from __future__ import annotations

import os
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
OWN = ("harness", "scripts", "tests")


# Returns: True when a path the session was started on lies in one of this checkout's OWN folders.
def _on_own_sources(config) -> bool:
    start = Path(config.invocation_params.dir)
    for arg in config.args or ():
        try:
            rel = (start / str(arg).split("::", 1)[0]).resolve().relative_to(HERE)
        except (OSError, ValueError):
            continue
        if rel.parts and rel.parts[0] in OWN:
            return True
    return False


# Runs after every other pytest_configure (tests/conftest.py isolates the session in its own):
#   for a session on this checkout's sources, sets HASKAP_TEST_MODE and checks each root.
# Errors: pytest.UsageError naming each root that is the person's own data or outside every
#   test root.
@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    if not _on_own_sources(config):
        return
    os.environ["HASKAP_TEST_MODE"] = "1"
    from harness import paths

    problems = []
    for name, where in (("settings", paths.config_dir), ("state", paths.state_dir),
                        ("data", paths.data_dir), ("cache", paths.cache_dir)):
        try:
            root = where()
        except paths.RealDataRefused as exc:
            problems.append(str(exc))
            continue
        if paths.scratch_root_of(root) is None:
            problems.append(f"the {name} folder {root} is outside every test root")
    if problems:
        raise pytest.UsageError("not running: this session is not isolated from the person's "
                                "Haskap data (run tests through scripts/run_tests.py): "
                                + "; ".join(dict.fromkeys(problems)))
