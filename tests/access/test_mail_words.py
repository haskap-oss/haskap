# tests/access/test_mail_words.py
# Purpose: Checks the code email in the person's language (Settings, Language): its words for every
#   language offered (harness.access.mail_words); an email in a language Haskap's page is shown in
#   is in it alone (its subject too, Content-Language naming it, the page's own menu names in its
#   warning); a language only the agents speak, and English, get the English email.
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


# In French (a language Haskap's page is shown in): the French message alone, its warning naming
# the page's own French menus; the subject in French alone; Content-Language "fr". In Polish (only
# the agents speak it; the page stays English) and in English, the English email.
def test_the_email_is_in_the_language_haskap_is_shown_in(lang):
    from harness.ui import words

    english = mailer.body("123456", origin="http://127.0.0.1:8765")
    assert english.startswith("Your Haskap OSS sign-in code is 123456.")
    assert "under Settings, Access & devices." in english
    assert mailer.subject() == "Haskap OSS sign-in code" and mailer.content_language() == "en"
    lang.save("fr")
    fr = mailer.body("123456", origin="http://127.0.0.1:8765")
    assert fr.startswith("Votre code de connexion Haskap OSS est 123456.")
    assert "http://127.0.0.1:8765" in fr and "10 min" in fr and "Your Haskap" not in fr
    assert "-" * 24 not in fr and fr.count("123456") == 1
    page = words.catalogue("fr")
    assert f"{page['Settings']}, {page['Access & devices']}" in fr and "Settings, Access" not in fr
    assert mailer.subject("crews") == "Haskap OSS : code pour activer Crews"
    msg = mailer.compose("a@example.com", "123456", sender="h@example.com", purpose="recover")
    assert msg["Content-Language"] == "fr"
    assert "code de récupération" in msg["Subject"] and "recovery code" not in msg["Subject"]
    lang.save("pl")
    pl = mailer.body("123456", origin="http://127.0.0.1:8765")
    assert pl.startswith("Twój kod logowania Haskap OSS to 123456.") and "Your Haskap" not in pl
    assert mailer.content_language() == "pl"
    lang.save("en")
    assert mailer.body("123456", origin="http://127.0.0.1:8765") == english
    assert mailer.subject("crews") == "Haskap OSS code to turn on Crews"


# Each place the code is entered has its own sentence in every language Haskap's page is shown
# in; in any other the email is the English one.
@pytest.mark.parametrize("code", sorted(mail_words.WORDS))
def test_each_language_says_where_to_enter_it(code):
    from harness.ui import words

    w = mail_words.WORDS[code]
    for origin, key in (("http://127.0.0.1:8765", "local"), ("https://haskap.example", "page")):
        got = mailer.body("999999", origin=origin, lang=code)
        assert got.count("999999") == 1 and origin in got
        if code in words.translated():
            assert w[key].format(origin=origin) in got and "Your Haskap" not in got
        else:
            assert got == mailer.body("999999", origin=origin, lang="en")
