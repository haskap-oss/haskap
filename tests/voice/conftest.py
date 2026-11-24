# tests/voice/conftest.py
# Purpose: Clears what a voice test leaves in this process (downloads under way or failed), so
#   no test's result depends on which tests share its worker.
# Used by: pytest, for every test under tests/voice/.

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_downloads_left_behind():
    from harness.voice import choices, denoise

    def clear():
        choices._INSTALLS.clear()
        choices._CANCELS.clear()
        denoise._STATE.clear()

    clear()
    yield
    clear()
