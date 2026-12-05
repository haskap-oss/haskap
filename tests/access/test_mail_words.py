# tests/access/test_mail_words.py
# Purpose: Checks the code email in the person's language (Settings, Language): its words for every
#   language offered (harness.access.mail_words), each email with the English original after it,
#   its subject in both, and Content-Language naming both; English alone as before.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re

import pytest

from harness.access import mail_words, mailer
from harness.runtime import language


@pytest.fixture
def lang(tmp_path, monkeypatch):
    from harness.runtime import private_json

    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    monkeypatch.setattr(language, "_browser_any", "")
    return language


# Every language Settings offers has every sentence, each with the placeholders it needs and no
# others, and keeps the code's digits, the address and the page's English names as they are.
def test_every_language_has_every_sentence():
    offered = {c for c, _en, _own in language.LANGUAGES} - {"en"}
    assert set(mail_words.WORDS) == offered
    need = {"subject": {"name"}, "code": {"name", "code"}, "local": {"origin"},
            "page": {"origin"}, "expires": {"minutes"}}
    for code, w in mail_words.WORDS.items():
        assert mail_words.words(code) is w, code
        for key in mail_words.KEYS:
            assert set(re.findall(r"\{(\w+)\}", w[key])) == need.get(key, set()), (code, key)
        assert "Settings, Access" in w["warn"] and "Haskap OSS" in w["code"], code
    assert mail_words.words("en") is None and mail_words.words("xx") is None


# In French: the French message first, then the English original, word for word as before; the
# subject in both; Content-Language "fr, en". In English, the email is as it always was.
def test_the_email_is_in_the_persons_language_with_the_english_below(lang):
    english = mailer.body("123456", origin="http://127.0.0.1:8765")
    assert english.startswith("Your Haskap OSS sign-in code is 123456.")
    assert mailer.subject() == "Haskap OSS sign-in code" and mailer.content_language() == "en"
    lang.save("fr")
    fr = mailer.body("123456", origin="http://127.0.0.1:8765")
    first, rest = fr.split("-" * 24)
    assert first.startswith("Votre code de connexion Haskap OSS est 123456.")
    assert "http://127.0.0.1:8765" in first and "10 min" in first
    assert rest.strip() == english.strip()
    assert mailer.subject("crews") == ("Haskap OSS : code pour activer Crews "
                                       "(Haskap OSS code to turn on Crews)")
    msg = mailer.compose("a@example.com", "123456", sender="h@example.com", purpose="recover")
    assert msg["Content-Language"] == "fr, en"
    assert "code de récupération" in msg["Subject"] and "recovery code" in msg["Subject"]
    assert "123456" in msg.get_content()


# Each place the code is entered has its own sentence in every language.
@pytest.mark.parametrize("code", sorted(mail_words.WORDS))
def test_each_language_says_where_to_enter_it(code):
    w = mail_words.WORDS[code]
    for origin, key in (("http://127.0.0.1:8765", "local"), ("https://haskap.example", "page")):
        got = mailer.body("999999", origin=origin, lang=code)
        assert w[key].format(origin=origin) in got and origin in got.split("-" * 24)[0]
        assert got.count("999999") == 2
