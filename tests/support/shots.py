# tests/support/shots.py
# Purpose: Where a browser test keeps its screenshots.
# Used by: tests/support/journey_world.py, tests/ui/test_phone_layout.py, tests/ui/test_start_page.py,
#   tests/infra/test_ui_brand.py, tests/journeys/test_approval_ready_path.py and 123 other test
#   modules.
# HASKAP_TEST_SHOTS names one directory for every test that can take screenshots; each test module
# writes into its own subfolder of it, named for the behaviour it shows. With the variable unset no
# test takes a screenshot.

from __future__ import annotations

import os
from pathlib import Path

ENV = "HASKAP_TEST_SHOTS"


# `$HASKAP_TEST_SHOTS/<name>`, created when missing, when the variable is set; `Path("")` otherwise
# (its name and parts are empty, which is how the tests tell that no screenshot is wanted).
def shots_folder(name: str) -> Path:
    root = os.environ.get(ENV) or ""
    if not root:
        return Path("")
    folder = Path(root) / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# The same folder, or None when no screenshot is wanted.
def shots_dir(name: str) -> Path | None:
    folder = shots_folder(name)
    return folder if folder.parts else None
