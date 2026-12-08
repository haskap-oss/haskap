# tests/ui/test_page_words.py
# Purpose: Checks the page's translation layer: every T( in the page's script is given a plain English literal (a closing {#hint} for its translators never shown); each catalogue (harness/ui/words/<code>.json) translates only texts the page has, keeps each one's placeholders and tags, and covers nearly all of them; the server puts the catalogue of the language in force into the page with its lang and dir, and English is the page as written.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import language
from harness.ui import server, words

# The least share of the page's texts a shipped catalogue translates.
COVERAGE = 0.95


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
        assert words.placeholders(tr) == words.placeholders(en), (code, en, tr)
        assert words.tags(tr) == words.tags(en), (code, en, tr)
    assert len(cat) >= COVERAGE * len(keys), f"{code}: {len(cat)} of {len(keys)} texts"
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
                                                   "End </script> here": "Fin </script> ici"}))
    (catalogue / "ar.json").write_text(json.dumps({"Catalog": "الفهرس"}))
    (catalogue / "de.json").write_text("not json")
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


# Settings' view says whether the page is translated into the language in force, and into which.
def test_the_language_view_names_the_translated_pages(catalogue, tmp_path, monkeypatch):
    from harness.runtime import private_json

    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    (catalogue / "fr.json").write_text(json.dumps({"Catalog": "Catalogue"}))
    # (English is the page's own language: never "agents only".)
    assert language.view()["page"] is True and language.view()["covers"] == language.COVERS_PAGE
    language.save("it")
    assert language.view()["page"] is False and language.view()["covers"] == language.COVERS
    language.save("fr")
    v = language.view()
    assert v["page"] is True and v["covers"] == language.COVERS_PAGE
    assert [x["code"] for x in v["languages"] if x["page"]] == ["en", "fr"]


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
