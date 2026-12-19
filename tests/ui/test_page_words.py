# tests/ui/test_page_words.py
# Purpose: Checks the page's translation layer: every T( in the page's script is given a plain English literal (a closing {#hint} for its translators never shown); each catalogue (harness/ui/words/<code>.json) translates only texts the page has, keeps each one's placeholders and tags, and covers every one of them; the server puts the catalogue of the language in force into the page with its lang and dir, and English is the page as written.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import language
from harness.ui import server, words

ROOT = Path(__file__).resolve().parents[2]


def test_every_text_given_to_T_is_a_plain_literal():
    keys, problems = words.page_keys()
    assert problems == [], f"T( given no plain string literal at {problems}"
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("code", words.translated() or ["none"])
def test_each_catalogue_matches_the_page(code):
    if code == "none":
        pytest.skip("no catalogue yet")
    # (The page's texts, their Mac wordings and the server's fixed phrases: words.all_keys.)
    keys = set(words.all_keys())
    cat = words.catalogue(code)
    stale = sorted(set(cat) - keys)
    assert not stale, f"{code}: texts the page no longer has: {stale[:10]}"
    for en, tr in cat.items():
        for form in words.forms(tr):
            assert words.placeholders(form) == words.placeholders(en), (code, en, form)
            assert words.tags(form) == words.tags(en), (code, en, form)
        assert isinstance(tr, str) or "{n}" in en, (code, en, "plural forms for a text with no {n}")
    # (Every text: a language offered is translated whole, never mostly.)
    missing = sorted(keys - set(cat))
    assert not missing, f"{code}: {len(missing)} texts not translated: {missing[:10]}"
    assert code in {c for c, _en, _own in language.LANGUAGES}


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    folder = tmp_path / "words"
    folder.mkdir()
    monkeypatch.setattr(words, "WORDS", folder)
    words._CACHE.clear()
    yield folder
    words._CACHE.clear()


# A translated language's page names its language (right to left for Arabic) and carries its
# catalogue before the first script, safely inside it; English and an untranslated language are
# the page as written.
def test_the_page_carries_its_languages_words(catalogue):
    (catalogue / "fr.json").write_text(json.dumps({"Catalog": "Catalogue",
                                                   "End </script> here": "Fin </script> ici"}), encoding="utf-8")
    (catalogue / "ar.json").write_text(json.dumps({"Catalog": "الفهرس"}), encoding="utf-8")
    (catalogue / "de.json").write_text("not json", encoding="utf-8")
    injected = b"<script>window.HASKAP_WORDS = "
    english = server.page_bytes()
    assert server.page_bytes(lang="en") == english and injected not in english
    assert server.page_bytes(lang="de") == english and server.page_bytes(lang="ko") == english
    fr = server.page_bytes(lang="fr")
    assert b'<html lang="fr">' in fr and b"dir=" not in fr.split(b">", 3)[2]
    head, _sep, _rest = fr.partition(injected)
    assert b"<script>" not in head, "the words come before the page's first script"
    assert b"Catalogue" in fr and b"Fin <\\/script> ici" in fr
    ar = server.page_bytes(lang="ar")
    assert b'<html lang="ar" dir="rtl">' in ar
    assert words.translated() == ["ar", "fr"]


# Settings offers only languages Haskap is translated into: each has the page's, the server's,
# the catalog's and the desktop app's words, and its code email; none is for agents alone.
def test_every_language_offered_is_translated_throughout():
    from harness.access import mail_words

    offered = [c for c, _en, _own in language.LANGUAGES if c != "en"]
    desktop = ROOT / "desktop" / "electron" / "words"
    assert sorted(offered) == words.translated(), (offered, words.translated())
    for code in offered:
        assert words.server_catalogue(code) and words.catalog_catalogue(code), code
        assert (desktop / f"{code}.json").is_file() and mail_words.words(code), code
    assert sorted(mail_words.WORDS) == sorted(offered)
    v = language.view()
    assert [x["code"] for x in v["languages"]] == ["en", *offered] and v["covers"] == language.COVERS
    assert set(v["languages"][0]) == {"code", "name", "own"}


# The page's markup is read for its marked texts and attributes, not its scripts.
def test_marked_markup_is_found():
    html = ('<nav><a data-t href="#c">Catalog</a> <p data-t>Has <b>child</b></p>'
            '<input data-t-attr="placeholder aria-label" placeholder="Ask" aria-label="Ask box">'
            '</nav><script>el("p", null, "x")</script>')
    assert words.markup_keys(html) == ["Catalog", "Ask", "Ask box"]


# In Chrome, the page served in French shows the catalogue's words: its marked markup, the main
# navigation, and T() with its placeholders filled and plurals chosen by French rules (one for 0).
def test_a_translated_page_shows_its_words_in_chrome(catalogue, tmp_path):
    from tests.support import browser

    if not browser.CHROME:
        pytest.skip("Chrome is not installed")
    (catalogue / "fr.json").write_text(json.dumps({
        "Skip to the conversation": "Aller à la conversation", "Catalog": "Catalogue",
        "{n} run": "{n} exécution", "{n} runs": "{n} exécutions",
        "Uninstalling {name}…": "Désinstallation de {name}…"}, ensure_ascii=False),
        encoding="utf-8")
    page_file = tmp_path / "fr.html"
    page_file.write_bytes(server.page_bytes(lang="fr"))
    page = browser.Page(tmp_path / "profile", width=1100, height=700)
    try:
        page.goto(page_file.as_uri())
        got = page.js("""await until(() => typeof T === 'function');
          const nav = [...document.querySelectorAll('nav a')].map(a => a.textContent.trim());
          return {lang: document.documentElement.lang,
                  skip: (document.querySelector('a.skip, [data-t]') || {}).textContent,
                  nav, filled: T('Uninstalling {name}…', {name: 'Aider'}),
                  zero: plural(0, T('{n} run', {n: 0}), T('{n} runs', {n: 0})),
                  two: plural(2, T('{n} run', {n: 2}), T('{n} runs', {n: 2})),
                  missing: T('Some text with no translation')};""")
    finally:
        page.close()
        page.quit()
    assert got["lang"] == "fr" and got["skip"] == "Aller à la conversation", got
    assert "Catalogue" in got["nav"], got
    assert got["filled"] == "Désinstallation de Aider…", got
    assert (got["zero"], got["two"]) == ("0 exécution", "2 exécutions"), got
    assert got["missing"] == "Some text with no translation", got


# In Chrome, a Russian page chooses a counted text's form by Russian rules: 1 and 21 one, 2-4 and
# 22 few, 5, 11 and 25 many; a text with forms and no number is its "other".
def test_a_russian_page_chooses_each_plural_form_in_chrome(catalogue, tmp_path):
    from tests.support import browser

    if not browser.CHROME:
        pytest.skip("Chrome is not installed")
    forms = {"one": "{n} файл", "few": "{n} файла", "many": "{n} файлов", "other": "{n} файла"}
    (catalogue / "ru.json").write_text(json.dumps({"{n} file": forms, "{n} files": forms,
                                                   "Catalog": "Каталог"}, ensure_ascii=False),
                                       encoding="utf-8")
    page_file = tmp_path / "ru.html"
    page_file.write_bytes(server.page_bytes(lang="ru"))
    page = browser.Page(tmp_path / "profile", width=1100, height=700)
    try:
        page.goto(page_file.as_uri())
        got = page.js("""await until(() => typeof T === 'function');
          const said = n => plural(n, T('{n} file', {n}), T('{n} files', {n}));
          return {lang: document.documentElement.lang, counts: [1, 2, 5, 11, 21, 22, 25].map(said),
                  bare: T('{n} files'), plain: T('Catalog')};""")
    finally:
        page.close()
        page.quit()
    assert got["lang"] == "ru", got
    assert got["counts"] == ["1 файл", "2 файла", "5 файлов", "11 файлов", "21 файл", "22 файла",
                             "25 файлов"], got
    assert got["bare"] == "{n} файла" and got["plain"] == "Каталог", got


# A key's closing hint for its translators is never shown, and keeps a two-meaning word's
# translations apart; it is no placeholder.
def test_a_hint_is_never_shown_and_is_no_placeholder():
    assert words.shown("Medium{#confidence}") == "Medium" and words.shown("Saved {name}") == "Saved {name}"
    assert words.placeholders("Medium{#confidence}") == []
    keys = words.page_keys()[0]
    assert "Medium{#confidence}" in keys and "Medium" in keys


# The Mac app's wording of a text, and the desktop app's fixed menu phrases, are catalogue texts
# too: the page's T looks up the Mac wording first in the Mac app, and TS the server's phrases.
def test_mac_wordings_and_server_phrases_are_translated_texts():
    from harness import desktop_host
    from harness.ui import platform_text

    mac = words.mac_keys()
    # (Not the Help topic "Using a terminal": a desktop app shows its own paragraphs there.)
    terminal = set(words.terminal_help_keys())
    assert terminal and mac and all(platform_text.mac_text(k) in mac for k in words.page_keys()[0]
                                    if platform_text.mac_text(k) != k and k not in terminal)
    server = words.server_keys()
    assert desktop_host.NAMES[desktop_host.NATIVE_LINUX]["install"] in server
    assert set(words.all_keys()) == set(words.page_keys()[0]) | set(mac) | set(server)
