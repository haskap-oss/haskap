# tests/providers/test_claude_usage_stray_lines.py
# Purpose: Checks that Claude Code's usage read skips output lines that are JSON but not
#   objects and still finds the usage answer after them.
# Used by: pytest (scripts/run_tests.py collects it).
# The Claude Code process is a stand-in Python script; nothing is sent anywhere.

from __future__ import annotations

import json
import sys

from harness.providers import quota_claude
from harness.subscription import claude_code


# Stray JSON lines (an array, a number, a string) come before the answer: get_usage returns
# the answer's response object, no AttributeError.
def test_stray_json_lines_are_skipped(tmp_path, monkeypatch):
    answer = {"type": "control_response",
              "response": {"request_id": quota_claude.REQUEST_ID, "subtype": "success",
                           "response": {"five_hour": {"utilization": 12}}}}
    script = ("import sys\nsys.stdin.readline()\n"
              "print('[1, 2]')\nprint('7')\nprint('\"text\"')\n"
              f"print({json.dumps(json.dumps(answer))})\nsys.stdout.flush()\n")
    monkeypatch.setattr(claude_code, "prepare", lambda: None)
    monkeypatch.setattr(claude_code, "jail_argv", lambda args: [sys.executable, "-c", script])
    monkeypatch.setattr(claude_code, "work_dir", lambda: tmp_path)
    assert quota_claude.get_usage(timeout=20) == {"five_hour": {"utilization": 12}}
