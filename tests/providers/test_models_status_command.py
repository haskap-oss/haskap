# tests/providers/test_models_status_command.py
# Purpose: Checks `harness models status`: which models are Available, read from
#   local records without sending a request.
# Used by: pytest (scripts/run_tests.py collects it).
#
# There is no command that tests a model by calling it; `models status` reads
# the same records the page does and sends nothing.

from __future__ import annotations

import json

import pytest

from harness import cli
from harness.runtime import provider_keys as pk
from tests.support import provider_standin


# Provides a provider stand-in for one test, with the working directory in
# tmp_path and the provider endpoints pointed at the stand-in.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    srv = provider_standin.start()
    monkeypatch.setenv(pk.ENDPOINTS_ENV, provider_standin.endpoints(srv))
    yield srv
    srv.shutdown()


# Runs `harness models status` with extra arguments, asserts exit 0 and returns
# its stdout.
def run(capsys, *args) -> str:
    code = cli.main(["models", "status", *args])
    assert code == 0
    return capsys.readouterr().out


# Status lists connected and unconnected routes with each model Available or
# Unavailable, uses no old "checked"/"Ready" wording, and the stand-in sees no
# request.
def test_status_lists_each_model_as_available_or_unavailable_and_sends_nothing(here, capsys):
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    out = json.loads(run(capsys, "--json"))
    assert set(out) >= {"anthropic", "openai", "glm", "glm-coding", "claude-code", "chatgpt"}
    a = out["anthropic"]
    assert a["connected"] and a["state"] == "ready" and a["reason"] == ""
    assert a["models"] and {m["state"] for m in a["models"]} == {"Available"}
    assert out["openai"]["connected"] is False and out["openai"]["models"] == []
    assert here.seen == [] and here.posts == [], "reading status sent no request"
    text = run(capsys, "--route", "anthropic")
    assert "claude-sonnet-5: Available" in text
    for gone in ("checked", "Not checked", "Ready", "ready for"):
        assert gone not in text, gone


# `harness models check` is not a command: argparse exits with status 2.
def test_there_is_no_command_that_tests_a_model_by_calling_it(here):
    with pytest.raises(SystemExit) as err:
        cli.main(["models", "check", "--route", "anthropic", "--model", "claude-sonnet-5",
                  "--role", "builder"])
    assert err.value.code == 2
