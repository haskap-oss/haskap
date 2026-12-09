# tests/ui/test_language_setting.py
# Purpose: Settings, System, Language (harness.runtime.language, harness.ui.language_routes):
#   Automatic follows the browser's language the page sends; a saved one wins; agents are told
#   to answer in it (nothing for English); speech-to-text gets its code, three-letter codes
#   whole ("fil" is not "fi"; Whisper's Filipino is "tl"); an unknown value, or a language whose
#   page isn't translated, is refused.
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
    # Filipino isn't offered (its page isn't translated): agents stay in English, and voice
    # input still gets Whisper's code for it.
    language.note_browser("fil-PH")
    assert language.current() == "en" and language.speech_code() == "tl"
    assert language.save("fil")[0] == 400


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
    language.save("he")
    assert not route.turn_view()["covered"] and route.turn_view()["max_wait"] > 0


# Each JSON answer names the language in force, which the desktop app's spellchecker follows
# (desktop/electron/main.cjs); other answers (a page, a file) do not.
def test_a_json_answer_names_the_language_in_force(fresh):
    import io

    from harness.ui import server

    class Fake:
        def __init__(self):
            self.headers, self.wfile = {}, io.BytesIO()

        def send_response(self, status):
            self.status = status

        def send_header(self, k, v):
            self.headers[k] = v

        def end_headers(self):
            pass

    language.save("pt")
    sent = Fake()
    server.Handler._send(sent, 200, b"{}", "application/json")
    assert sent.headers[language.IN_FORCE] == "pt"
    page = Fake()
    server.Handler._send(page, 200, b"<html>", "text/html; charset=utf-8")
    assert language.IN_FORCE not in page.headers
