# tests/haskap_agents/test_cut_session.py
# Purpose: Checks that a conversation whose session was ended while idle (its connection turned
#   off, then on again; or a Stop the runtime missed) opens a new session for its next turn
#   instead of using the ended one, which would fail it with "turned off in Model providers"
#   though the connection is on.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import time

from harness.haskap_agents import planner
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener


def test_a_session_ended_while_idle_is_replaced_by_a_new_one(tmp_path):
    op, made = opener([[("text", "Hello.")]], [[("text", "Still here.")]])
    v = planner.start("Plan something", CLAUDE, root=tmp_path, opener=op)
    # The Claude subscription is turned off and on again: its sessions are ended (cut).
    made[0].cut_at = time.monotonic()
    v = planner.say(v["id"], "And now?", root=tmp_path, opener=op)
    assert len(made) == 2 and made[0].closed
    assert v["messages"][-1]["text"] == "Still here." and not v.get("stop")


def test_a_session_still_open_is_kept(tmp_path):
    op, made = opener([[("text", "Hello.")], [("text", "Again.")]])
    v = planner.start("Plan something", CLAUDE, root=tmp_path, opener=op)
    v = planner.say(v["id"], "And now?", root=tmp_path, opener=op)
    assert len(made) == 1 and v["messages"][-1]["text"] == "Again."
