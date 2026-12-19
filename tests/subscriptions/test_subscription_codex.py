# tests/subscriptions/test_subscription_codex.py
# Purpose: Checks a role on a ChatGPT plan through the real pinned Codex runtime:
#   Haskap's tools, confinement, limits, sign-in renewal, pauses and resumes, settings,
#   and request bounds.
# Used by: pytest (scripts/run_tests.py collects it).
# Everything here is the production path except the two ends: OpenAI's sign-in server
# and the Responses API are local stand-ins on 127.0.0.1
# (tests.support.standin_openai_auth, tests.support.standin_responses). The Codex binary
# is the pinned one, started by the broker's session with the token in its environment;
# the role's tools are Haskap's, served by tool_server through mcp_bridge. These tests
# say nothing about OpenAI's real service: they check what Haskap sends, runs and
# records.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.subscription import (
    classify,
    codex_runtime,
    openai_signin,
)
from tests.support.plan_standin import needs_codex
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, text

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.toolchain,
              needs_codex(),
              pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]
NS = "mcp__haskap"


# Function-scoped fixture: a signed-in stand-in ChatGPT account and a Responses stand-in
# whose reply a test sets with plan["script"]; short backoff.
# Returns: The state dict with script, auth and api (yielded); both stand-ins are closed
# afterwards.
@pytest.fixture
def plan(tmp_path, monkeypatch):
    auth = OpenAIAuth()
    state = {"script": lambda body, n: text('{"answer": "ok", "note": null}')}
    api = Responses(lambda body, n: state["script"](body, n))
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2,))
    a = openai_signin.Attempt()
    import urllib.request
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    state.update(auth=auth, api=api)
    yield state
    api.close()
    auth.close()


# Function-scoped fixture: a git repository with app.py, a worktree on a harness branch,
# and a run folder whose audit record the tools must not change.
# Returns: A dict of the worktree, repository, runs root, record path and tmp.
@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "harness/r/abc1234567",
                    str(wt)], check=True)
    runs = tmp_path / "runs" / "run-1"
    runs.mkdir(parents=True)
    (runs / "audit.jsonl").write_text('{"event": "gate", "passed": false}\n', encoding="utf-8")
    return {"wt": wt, "repo": repo, "runs": tmp_path / "runs", "record": runs / "audit.jsonl",
            "tmp": tmp_path}


# Checks that the pinned Codex reports no unrecognised or ignored setting at start.
def test_every_setting_the_runtime_is_started_with_is_one_it_recognises(plan, tmp_path):
    sock = tmp_path / "tools.sock"
    sock.touch()
    a = codex_runtime.AppServer(token="unused", base_url=plan["api"].base_url,
                                home=tmp_path / "home", workdir=tmp_path / "work",
                                tools_socket=sock)
    a.start()
    a.close()
    noise = [line for line in a.stderr_tail if "unrecognized" in line or "is ignored" in line]
    assert noise == [], noise


# Checks that every feature Haskap turns off exists in the pinned Codex and that every
# other feature on by default is on the allowed list.
def test_the_feature_list_matches_the_pinned_runtime(tmp_path):
    proc = subprocess.run([str(codex_runtime.binary()), "features", "list"], capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin", "CODEX_HOME": str(tmp_path)},
                          check=True)
    rows = {p[0]: (p[1], p[-1]) for p in (line.split() for line in proc.stdout.splitlines()) if p}
    missing = [f for f in codex_runtime.FEATURES_OFF if f not in rows]
    assert missing == [], missing
    on = {f for f, (stage, val) in rows.items() if val == "true" and stage != "removed"}
    allowed_on = {"content_item_kinds", "compaction_image_budget", "enable_request_compression",
                  "fast_mode", "guardian_approval", "guardian_reuse_parent_compaction",
                  "mentions_v2", "skill_mcp_dependency_install",
                  # On by default from 0.171.0, none a tool or a remote surface: how code mode
                  # (off) would run, how context and tool lists are written, the terminal
                  # interface's own, and Ultra Fast mode beside Fast mode.
                  "bedrock_setup_wizard", "code_mode_host_grpc", "code_mode_host_output_truncation",
                  "code_mode_interrupt", "deferred_tool_world_state",
                  "guardian_include_additional_context", "incremental_tools_legacy", "incremental_tools_legacy_gcp", "instant_interrupt",
                  "mcp_oauth_refresh_coordination", "prediction_preserve_parent_tools",
                  "reasoning_effort_override", "retain_client_tool_outputs", "tui_workspace",
                  "ultrafast_mode", "unified_image_budget", "untrusted_as_tool_output"}
    assert on - set(codex_runtime.FEATURES_OFF) - allowed_on == set()


