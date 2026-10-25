# tests/ui/test_protected_activity.py
# Purpose: Checks that the run's Activity names attempts to change a protected input
#   plainly.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Both refusers count: the path guard (a `deny` row in hooks.jsonl) and the read-only
# filesystem (a command whose output says "Read-only file system" or "Device or resource
# busy" about a protected path).
# The lines name the role and the repository path, never a span, run or conversation id;
# a failure about another file, or a refusal of a different kind, gives no line.

from __future__ import annotations

import json
from types import SimpleNamespace

from harness.ui.protected_activity import attempts
from harness.ui.reader import ROLE_NAME, _protected_attempts

PROTECTED = ["data/a.zip", "data/sub/b.zip", "fixtures"]


# Builds a terminal tool span for `role` running `cmd` with `output`, carrying a span id
# and a conversation id the lines must not show.
def _span(role, cmd, output, ts="2026-10-11T10:00:00", **extra):
    return {"tool_name": "terminal", "role": role, "ts": ts, "span_id": "sp-9f2c",
            "conversation_id": "conv-77a1", "tool_input": {"command": cmd},
            "tool_output": output, **extra}


# Guard denials and read-only filesystem failures on protected paths become one line per
# role, path and refuser, in plain words without ids.
def test_filesystem_and_guard_refusals_become_plain_lines():
    spans = [
        _span("builder", "python3 gen.py",
              "Traceback ...\nOSError: [Errno 30] Read-only file system: 'data/a.zip'"),
        _span("builder", "sed -i s/a/b/ data/sub/b.zip",
              "sed: cannot rename data/sub/sedX1: Device or resource busy", ts="2026-10-11T10:00:02"),
        _span("test_engineer", "rm -rf fixtures",
              "rm: cannot remove 'fixtures/expected.txt': Read-only file system",
              ts="2026-10-11T10:00:03"),
        # The same attempt again: one line per role and path.
        _span("builder", "python3 gen.py", "OSError: [Errno 30] Read-only file system: 'data/a.zip'",
              ts="2026-10-11T10:00:04"),
        # A read-only failure about something else, and an ordinary failure.
        _span("builder", "touch /usr/x", "touch: cannot touch '/usr/x': Read-only file system"),
        _span("builder", "cat data/a.zip.bak", "cat: data/a.zip.bak: No such file or directory"),
        # Not a command.
        {"model": "m", "role": "builder", "ts": "2026-10-11T10:00:05"},
    ]
    hooks = [
        {"ts": "2026-10-11T09:59:59", "role": "builder", "decision": "deny",
         "reason": "protected input: data/a.zip", "conversation_id": "conv-77a1"},
        {"ts": "2026-10-11T10:00:06", "role": "builder", "decision": "deny",
         "reason": "path escapes the sandbox"},
        {"ts": "2026-10-11T10:00:07", "role": "builder", "decision": "allow",
         "reason": "protected input: data/sub/b.zip"},
    ]
    out = attempts(spans, hooks, PROTECTED, names=ROLE_NAME, folders=["fixtures"])
    assert [(a["role"], a["path"], a["by"]) for a in out] == [
        ("builder", "data/a.zip", "guard"),
        ("builder", "data/a.zip", "filesystem"),
        ("builder", "data/sub/b.zip", "filesystem"),
        ("test_engineer", "fixtures", "filesystem"),
    ]
    assert [a["text"] for a in out] == [
        "Builder tried to change protected file data/a.zip; the change was refused.",
        "Builder tried to change protected file data/a.zip; it is read-only.",
        "Builder tried to change protected file data/sub/b.zip; it is read-only.",
        "Test engineer tried to change protected folder fixtures; it is read-only.",
    ]
    text = json.dumps(out)
    assert "sp-9f2c" not in text and "conv-77a1" not in text


# No protected paths, or a command on a protected path that was not refused, gives no
# lines.
def test_nothing_protected_or_nothing_refused_gives_no_lines():
    spans = [_span("builder", "rm data/a.zip", "rm: cannot remove 'data/a.zip': Device or resource busy")]
    assert attempts(spans, [], []) == []
    assert attempts([_span("builder", "rm data/a.zip", "")], [], PROTECTED) == []


# The run view takes protected paths from the ticket, folders from the working copy and
# denials from hooks.jsonl.
def test_the_run_view_reads_its_ticket_and_guard_records(tmp_path):
    (tmp_path / "copy" / "fixtures").mkdir(parents=True)
    (tmp_path / "hooks.jsonl").write_text(json.dumps(
        {"ts": "2026-10-11T09:00:00", "role": "builder", "decision": "deny",
         "reason": "protected input: fixtures"}) + "\n")
    view = SimpleNamespace(ticket={"protected_files": PROTECTED},
                           working_copy={"path": str(tmp_path / "copy")})
    spans = [_span("builder", "zip -d data/a.zip x",
                   "zip I/O error: Device or resource busy\nzip error: data/a.zip")]
    out = _protected_attempts(tmp_path, view, spans)
    assert [a["text"] for a in out] == [
        "Builder tried to change protected folder fixtures; the change was refused.",
        "Builder tried to change protected file data/a.zip; it is read-only.",
    ]
