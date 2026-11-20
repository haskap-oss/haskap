# tests/voice/test_speech_only.py
# Purpose: Checks that what Whisper writes for non-speech ("[Music]", "(applause)", "♪") never
#   reaches the chat or a call as words, and that a call hands the person's language to the
#   speech model so a short or noisy clip is not heard as another language.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.voice import call, transcribe


@pytest.mark.parametrize("raw,kept", [
    ("[Music]", ""),
    (" [BLANK_AUDIO] ", ""),
    ("(applause) ♪ ♪", ""),
    ("[Music] Make me a platformer", "Make me a platformer"),
    ("Invite the Reviewer (laughs)", "Invite the Reviewer"),
    ("Верни", "Верни"),
    ("Pin httpx to 0.28", "Pin httpx to 0.28"),
])
def test_only_speech_is_kept(raw, kept):
    assert transcribe.speech_only(raw) == kept


class _Engine:
    language = ""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _Agents:
    def conv(self, cid):
        return {}


# A call started with the browser's language gives it to its engine; none leaves it to the model.
def test_a_call_hands_the_persons_language_to_its_engine(monkeypatch):
    monkeypatch.setattr(call.Call, "begin", lambda self: None)
    try:
        c = call.start("conv-lang", engine=_Engine(), agents=_Agents(), language="en")
        assert c.engine.language == "en"
    finally:
        call.CALLS.pop("conv-lang", None)
    try:
        c = call.start("conv-nolang", engine=_Engine(), agents=_Agents())
        assert c.engine.language == ""
    finally:
        call.CALLS.pop("conv-nolang", None)
