# tests/record/test_download_tool.py
# Purpose: Checks the typed download tool's scope, hooks and metadata-only observation.

from __future__ import annotations

import json

from harness.agents.download_tool import (
    DownloadExecutor,
    HaskapDownloadAction,
    HaskapDownloadTool,
)
from harness.runtime import terminal_net
from tests.record.test_downloads import _url, isolated_home, standin  # noqa: F401


def test_tool_calls_hooks_and_returns_only_metadata(isolated_home, standin):  # noqa: F811
    body = b"private page text must not enter the observation"
    standin.answers["/page.txt"] = (200, {"Content-Type": "text/plain"}, body)
    events = []

    def approval(url):
        events.append(("approval", url, list(standin.seen)))

    def checker(metadata):
        events.append(("checker", metadata))
        assert "text" not in metadata and "head" not in metadata and "body" not in metadata

    executor = DownloadExecutor(str(isolated_home / "run"), "builder", terminal_net.OPEN,
                                approval=approval, checker=checker)
    action = HaskapDownloadAction(url=_url(standin, "/page.txt"))
    observation = executor(action)
    assert observation.is_error is False
    record = json.loads(observation.text)
    assert record["id"].startswith("dl-") and record["path"]
    assert record["requested_url"] == action.url
    assert body.decode() not in observation.text
    assert events[0] == ("approval", action.url, [])
    assert events[1][0] == "checker" and events[1][1]["sha256"] == record["sha256"]
    assert action.model_dump() == {"kind": "HaskapDownloadAction", "url": action.url}


def test_tool_create_binds_scope_and_mode_without_serializing_callbacks(isolated_home):  # noqa: F811
    approval = lambda _url: None
    checker = lambda _metadata: None
    tools = HaskapDownloadTool.create(None, run_dir=str(isolated_home), slot="builder",
                                      mode=terminal_net.OPEN, approval=approval, checker=checker)
    assert len(tools) == 1
    tool = tools[0]
    assert tool.name == "download" and tool.executor.run_dir == isolated_home
    assert tool.executor.slot == "builder" and tool.executor.mode == terminal_net.OPEN
    assert tool.executor.approval is approval and tool.executor.checker is checker
    assert "url" in HaskapDownloadAction.model_fields
    assert set(HaskapDownloadAction.model_fields) == {"url"}
