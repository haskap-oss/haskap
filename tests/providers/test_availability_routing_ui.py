# tests/providers/test_availability_routing_ui.py
# Purpose: Checks that a saved backup whose connection is turned off is marked unavailable in
#   the agent's saved models, with the agent still Available on its primary.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Builder is saved with the GLM Coding Plan first and Kimi Platform as backup 1 (the
# stand-ins' fake keys); turning Kimi Platform off leaves the primary in use. The server runs in
# this process on the stand-ins; nothing reaches a provider.

from __future__ import annotations

import pytest

from harness.providers import accounts
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import (
    CONNECTIONS,
    _api,
    _connect,
    _save_profiles,
    world,  # noqa: F401 - the fixture
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# With the Builder's backup (Kimi Platform) turned off and its primary usable, the server says the
# agent is Available on its primary and marks that backup, and only it, unavailable with the
# reason (turned off). (The agent's editor, which drew these, is gone.)
def test_an_unavailable_backup_is_marked_in_the_agent_s_saved_models(world):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    accounts.set_permitted("kimi", False)
    _, listing = _api(world, "GET", "/api/agent-profiles")
    b = next(p for p in listing["profiles"] if p["id"] == "builder")
    off = [(i, c) for i, c in enumerate(b["chain"]) if c["available"] is False]
    assert b["status"]["available"] and b["status"]["index"] == 0, b["status"]
    assert len(off) == 1 and off[0][0] == 1 and off[0][1]["route"] == "kimi", off
    assert "turned off" in off[0][1]["reason"].lower(), off
