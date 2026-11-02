# tests/planning/test_board_tools.py
# Purpose: Checks only effective Shared-board agents receive and can use the shared_board tool.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.models import Role
from harness.record import board
from tests.planning.test_builtin_step_agents import _agent


def test_board_tool_exists_only_in_the_explicit_scope(tmp_path):
    scope = {"run_dir": str(tmp_path), "slot": "step-build"}
    with_board = _agent(Role.BUILDER, tmp_path, board_scope=scope)
    assert "HaskapBoardTool" in {t.name for t in with_board.tools}
    without = _agent(Role.BUILDER, tmp_path)
    assert "HaskapBoardTool" not in {t.name for t in without.tools}


def test_board_tool_posts_and_reads_typed_artifacts(tmp_path):
    from harness.agents.board_tool import BoardExecutor, HaskapBoardAction

    tool = BoardExecutor(str(tmp_path), "step-build")
    posted = tool(HaskapBoardAction(command="post", artifact_kind="decision",
                                    text="Keep the existing interface", request_id="post-1"))
    assert "Posted on the shared board" in posted.text
    read = tool(HaskapBoardAction(command="read"))
    assert "Keep the existing interface" in read.text
    assert board.listing(tmp_path)[0]["author"] == "step-build"
