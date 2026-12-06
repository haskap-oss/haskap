# tests/ui/test_server_words.py
# Purpose: Checks the server's own words in the person's language (harness.ui.words tr, tr_n): English as written with no catalogue, a translation with its placeholders filled, the Mac app's wording when translated, each language's plural rule, every tr( given a literal, and each server catalogue (harness/ui/words/server/<code>.json) keeping every placeholder and tag and covering nearly all of the texts.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import language
from harness.ui import platform_text, words

# The least share of the server's texts a shipped catalogue translates.
COVERAGE = 0.95


@pytest.fixture
def server_words(tmp_path, monkeypatch):
    from harness.runtime import private_json

    folder = tmp_path / "server"
    folder.mkdir()
    monkeypatch.setattr(words, "SERVER", folder)
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    words._SERVER_CACHE.clear()
    yield folder
    words._SERVER_CACHE.clear()


def test_english_is_as_written_and_a_translation_fills_its_placeholders(server_words, monkeypatch):
    assert words.tr("{name} is not installed.", name="Aider") == "Aider is not installed."
    assert words.tr("Medium{#confidence}") == "Medium"
    (server_words / "fr.json").write_text(json.dumps({
        "{name} is not installed.": "{name} n’est pas installé.",
        "Run it on this Mac.": "Lancez-le sur ce Mac."}, ensure_ascii=False), encoding="utf-8")
    language.save("fr")
    assert words.tr("{name} is not installed.", name="Aider") == "Aider n’est pas installé."
    assert words.tr("No translation here.") == "No translation here."
    # In the Mac app, a text's Mac wording, when translated.
    monkeypatch.setattr(platform_text, "native_mac", lambda: True)
    assert platform_text.mac_text("Run it on this computer.") == "Run it on this Mac."
    assert words.tr("Run it on this computer.") == "Lancez-le sur ce Mac."


@pytest.mark.parametrize("code,counts", [("en", {0: "s", 1: "o", 2: "s"}),
                                         ("fr", {0: "o", 1: "o", 2: "s"}),
                                         ("ja", {0: "s", 1: "s", 2: "s"})])
def test_plurals_follow_each_languages_rule(server_words, code, counts):
    if code != "en":
        (server_words / f"{code}.json").write_text(json.dumps({"{n} file": "o{n}", "{n} files": "s{n}"}))
        language.save(code)
    for n, form in counts.items():
        got = words.tr_n(n, "{n} file", "{n} files")
        assert got == (f"{form}{n}" if code != "en" else (f"{n} file" if form == "o" else f"{n} files"))


def test_every_text_given_to_tr_is_a_plain_literal():
    _keys, problems = words.server_keys_tr()
    assert problems == [], f"tr( given no plain string literal at {problems}"


def _server_codes():
    return sorted(p.stem for p in words.SERVER.glob("*.json")) if words.SERVER.is_dir() else []


@pytest.mark.parametrize("code", _server_codes() or ["none"])
def test_each_server_catalogue_matches_the_server(code):
    if code == "none":
        pytest.skip("no server catalogue yet")
    keys = words.server_keys_tr()[0]
    known = set(keys) | {platform_text.mac_text(k) for k in keys}
    cat = words.server_catalogue(code)
    stale = sorted(set(cat) - known)
    assert not stale, f"{code}: texts the server no longer has: {stale[:10]}"
    for en, tr in cat.items():
        assert words.placeholders(tr) == words.placeholders(en), (code, en, tr)
        assert words.tags(tr) == words.tags(en), (code, en, tr)
    assert len(set(cat) & set(keys)) >= COVERAGE * len(keys), f"{code}: {len(cat)} of {len(keys)}"
    assert code in words.translated(), "a server catalogue only for a language the page has"


# With Japanese chosen, a real answer of the server (a setup refusal) is in the shipped Japanese
# catalogue's words; with English, as written.
def test_a_servers_answer_comes_in_the_language_chosen(tmp_path, monkeypatch):
    from harness.runtime import private_json
    from harness.ui import setup_routes

    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    english = setup_routes.REFUSED["remote"]
    assert setup_routes.refused("remote")[1]["error"] == english
    language.save("ja")
    status, body = setup_routes.refused("remote")
    assert status == 403 and body["error"] == words.server_catalogue("ja")[english] != english


# Inside in_english() (words another Haskap reads), tr() and tr_n() give the English whatever
# language this person chose; outside it, the translation again.
def test_in_english_keeps_words_for_another_haskap_english(server_words):
    (server_words / "ja.json").write_text(json.dumps({
        "Haskap can't run {name} on {platform} yet.": "{platform} ではまだ {name} を実行できません。",
        "{n} file": "{n} 個", "{n} files": "{n} 個"}, ensure_ascii=False), encoding="utf-8")
    language.save("ja")
    text = "Haskap can't run {name} on {platform} yet."
    assert words.tr(text, name="X", platform="Mac") == "Mac ではまだ X を実行できません。"
    with words.in_english():
        assert words.tr(text, name="X", platform="Mac") == "Haskap can't run X on Mac yet."
        assert words.tr_n(2, "{n} file", "{n} files") == "2 files"
    assert words.tr_n(2, "{n} file", "{n} files") == "2 個"


def _catalog_codes():
    return sorted(p.stem for p in words.CATALOG.glob("*.json")) if words.CATALOG.is_dir() else []


# Each catalog catalogue (the entries' own words: summaries, outcomes, ways of working, risk
# reasons, what they don't support) translates the texts the catalog has now, and nearly all.
@pytest.mark.parametrize("code", _catalog_codes() or ["none"])
def test_each_catalog_catalogue_matches_the_catalog(code):
    if code == "none":
        pytest.skip("no catalog catalogue yet")
    keys = set(words.catalog_keys())
    cat = words.catalog_catalogue(code)
    stale = sorted(set(cat) - keys)
    assert not stale, f"{code}: texts the catalog no longer has: {stale[:5]}"
    assert len(set(cat) & keys) >= COVERAGE * len(keys), f"{code}: {len(cat)} of {len(keys)}"
    assert code in words.translated()
