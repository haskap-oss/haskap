# tests/context/test_replay_reads_own_tools.py
# Purpose: Checks that a process reading a recorded conversation (roles._readable, as
#   resume and replay detection read it) can read events of Haskap's own archive and
#   run-records tools without having imported those tool modules first, and knows the kind
#   of every Haskap tool an agent may be given.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The conversation is written here with the SDK's own event log; it is read in a new
# Python process (which inherits this test's isolated Haskap folders), so no earlier
# import in the test process can make it pass. No model is asked.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Reads the conversation at argv[1] as roles._interrupted_in does and prints the tools of
# its calls without a result, after checking that the Haskap folders are not the checkout's.
READER = """
import json, sys
from pathlib import Path
from harness import paths
assert not str(paths.config_dir()).startswith(sys.argv[2]), paths.config_dir()
from harness.agents import roles
assert "harness.agents.archive_tool" not in sys.modules
assert "harness.context.records_tool" not in sys.modules
print(json.dumps([a["tool"] for a in roles._interrupted_in(Path(sys.argv[1]))]))
"""


# Writes a conversation whose last events are an archive call and a run-records call, each
# without a result, into folder.
def _conversation(folder: Path) -> None:
    from openhands.sdk.conversation import EventLog
    from openhands.sdk.event import ActionEvent
    from openhands.sdk.io import LocalFileStore
    from openhands.sdk.llm import MessageToolCall, TextContent

    from harness.agents.archive_tool import HaskapArchiveAction
    from harness.context.records_tool import HaskapRunRecordsAction

    log = EventLog(LocalFileStore(str(folder)))
    for i, (tool, action) in enumerate((
            ("inspect_archive", HaskapArchiveAction(command="list", path="dist/app.zip")),
            ("run_records", HaskapRunRecordsAction(command="list")))):
        log.append(ActionEvent(
            source="agent", thought=[TextContent(text="look")], action=action, tool_name=tool,
            tool_call_id=f"call-{i}", llm_response_id=f"resp-{i}",
            tool_call=MessageToolCall(id=f"call-{i}", name=tool, arguments=json.dumps(
                action.model_dump(exclude={"kind"})), origin="completion")))


# Checks that both interrupted calls are read back, by tool, in a fresh process.
def test_a_fresh_reader_reads_archive_and_records_tool_events(tmp_path):
    conv = tmp_path / "conversation"
    _conversation(conv)
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"}
    got = subprocess.run([sys.executable, "-c", READER, str(conv), str(ROOT / "haskap-data")],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=False)
    if got.returncode != 0:
        pytest.fail(got.stderr[-3000:])
    assert json.loads(got.stdout.strip().splitlines()[-1]) == ["inspect_archive", "run_records"]


# Lists, in a fresh process, the tools of roles.ALLOWED_TOOLS the SDK cannot read back from
# a recorded conversation once roles._readable is entered: every tool's kind must be known,
# because a conversation's first event names each tool it offered by kind (the confined
# terminal, task tracker and file editor record the SDK's own kinds).
KINDS = """
import json, sys
from pathlib import Path
from harness import paths
assert not str(paths.config_dir()).startswith(sys.argv[1]), paths.config_dir()
from openhands.sdk.tool import ToolDefinition
from harness.agents import roles

def kinds(c):
    return {k for s in c.__subclasses__() for k in (s.__name__, *kinds(s))}

with roles._readable(Path(".")):
    known = kinds(ToolDefinition)
sdk_kinds = {"terminal", "task_tracker", "HaskapFileEditorTool"}
print(json.dumps(sorted(n for n in roles.ALLOWED_TOOLS - sdk_kinds if n not in known)))
"""


# Checks that every Haskap tool an agent may be given is readable in a recorded
# conversation, so a resume can take up or continue a call that offered it.
def test_a_fresh_reader_knows_every_haskap_tool_kind(tmp_path):
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"}
    got = subprocess.run([sys.executable, "-c", KINDS, str(ROOT / "haskap-data")],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=False)
    if got.returncode != 0:
        pytest.fail(got.stderr[-3000:])
    assert json.loads(got.stdout.strip().splitlines()[-1]) == ["HaskapDownloadTool"]
