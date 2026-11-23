# tests/providers/test_fallback_note.py
# Purpose: When Haskap's first model can't be used and a backup answers, the composer says
#   why in one plain line (availability.fallback_note), on the home's line and in the model
#   picker (model_picker.models "note"); never a silent switch.
# Used by: pytest.

from __future__ import annotations

from unittest.mock import patch

from harness.providers import availability
from harness.ui import model_picker

CLAUDE = {"route": "claude-code", "name": "Claude Opus 5.5"}
SOL = {"route": "chatgpt", "name": "GPT-6.1 Sol"}


def test_each_reason_reads_as_one_plain_sentence():
    said = {kind: availability.fallback_note({**CLAUDE, "kind": kind}, SOL)
            for kind in ("not_connected", "expired", "not_permitted", "limited",
                         "not_installed", "capability")}
    assert said["not_connected"] == "Claude isn't connected, so this uses GPT-6.1 Sol."
    assert said["expired"] == "Claude's sign-in has ended, so this uses GPT-6.1 Sol."
    assert said["not_permitted"] == "Claude is turned off, so this uses GPT-6.1 Sol."
    assert said["limited"] == "Claude is at its usage limit, so this uses GPT-6.1 Sol."
    assert said["not_installed"] == "Claude isn't installed, so this uses GPT-6.1 Sol."
    assert said["capability"] == "Claude Opus 5.5 can't be used now, so this uses GPT-6.1 Sol."
    assert (availability.fallback_note({"route": "chatgpt", "name": "GPT-6.1 Sol",
                                        "kind": "not_connected"},
                                       {"route": "claude-code", "name": "Claude Opus 5.5"})
            == "ChatGPT isn't connected, so this uses Claude Opus 5.5.")


def _status(index, note="Claude isn't connected, so this uses GPT-6.1 Sol."):
    return {"available": True, "index": index, "route": "chatgpt",
            "model": "openai/gpt-6.1-sol", "fallback_note": note if index else ""}


class _Cfg:
    def chain(self):
        return [{"route": "claude-code", "model": "anthropic/claude-opus-5-5"},
                {"route": "chatgpt", "model": "openai/gpt-6.1-sol"}]


def test_the_picker_says_why_on_a_backup_only():
    from harness.runtime import agent_profiles as ap

    with patch.object(ap, "get", return_value=_Cfg()):
        with patch.object(availability, "agent_status", return_value=_status(1)):
            # The home: the next message goes to the backup.
            assert model_picker._fallback({}, {"route": "claude-code",
                                               "model": "anthropic/claude-opus-5-5"}, "") \
                == "Claude isn't connected, so this uses GPT-6.1 Sol."
            # A conversation on that backup says it too; one on another model does not.
            assert model_picker._fallback({}, {"route": "chatgpt", "model": "gpt-6.1-sol"},
                                          "planner-0123456789abcdef").endswith("GPT-6.1 Sol.")
            assert model_picker._fallback({}, {"route": "openrouter", "model": "x/y"},
                                          "planner-0123456789abcdef") == ""
        with patch.object(availability, "agent_status", return_value=_status(0)):
            assert model_picker._fallback({}, {}, "") == ""
        with patch.object(availability, "agent_status", side_effect=RuntimeError):
            assert model_picker._fallback({}, {}, "") == ""
