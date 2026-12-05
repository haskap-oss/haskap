# tests/ui/test_language_setting.py
# Purpose: Settings, System, Language (harness.runtime.language, harness.ui.language_routes):
#   Automatic follows the browser's language the page sends; a saved one wins; agents are told
#   to answer in it (nothing for English); speech-to-text gets its code, three-letter codes
#   whole ("fil" is not "fi"; Whisper's Filipino is "tl"); an unknown value is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import language


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    from harness.runtime import private_json

    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    monkeypatch.setattr(language, "_browser_any", "")
    return tmp_path


def test_automatic_follows_the_browser(fresh):
    assert language.choice() == "auto" and language.current() == "en"
    assert language.answer_line() == "" and language.speech_code() == ""
    language.note_browser("fr-CA")
    assert language.current() == "fr" and language.speech_code() == "fr"
    assert "French (Français)" in language.answer_line()
    # A language Haskap doesn't offer: agents stay in English, voice still gets its code.
    language.note_browser("is-IS")
    assert language.current() == "fr" and language.speech_code() == "is"
    language.note_browser("not a tag!")
    assert language.speech_code() == "is"


def test_a_saved_language_wins(fresh):
    language.note_browser("de-DE")
    assert language.save("ja")[0] == 200
    assert language.choice() == "ja" and language.current() == "ja"
    assert "Japanese (日本語)" in language.answer_line() and language.speech_code() == "ja"
    assert language.save("xx")[0] == 400 and language.choice() == "ja"
    assert language.save("auto")[0] == 200 and language.current() == "de"


def test_three_letter_codes_stay_whole(fresh):
    assert language.primary("fil-PH") == "fil" and language.primary("zh-Hant-TW") == "zh"
    language.save("fil")
    assert language.speech_code() == "tl"
    view = language.view()
    assert view["current_name"] == "Filipino" and any(x["code"] == "fil" for x in view["languages"])


def test_every_agent_session_is_told(fresh):
    from harness.haskap_agents import hosting

    seen = {}

    def opener(**kw):
        seen.update(kw)
        return object(), {}

    language.save("es")
    hosting.open_session("chatgpt/gpt-6-luna", "Be brief.\n", None, opener)
    assert seen["instructions"].startswith("Be brief.\n") and "Spanish (Español)" in seen["instructions"]


def test_the_voice_card_says_whether_smart_turn_knows_the_language(fresh):
    from harness.voice import route

    language.save("fr")
    got = route.turn_view()
    assert len(got["languages"]) == 23 and got["covered"] and got["yours"] == "French (Français)"
    language.save("fil")
    assert not route.turn_view()["covered"] and route.turn_view()["max_wait"] > 0
