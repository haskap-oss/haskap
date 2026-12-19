# tests/ui/test_server_words.py
# Purpose: Checks the server's own words in the person's language (harness.ui.words tr, tr_n): English as written with no catalogue, a translation with its placeholders filled, the Mac app's wording when translated, each language's plural rule, every tr( given a literal, and each server catalogue (harness/ui/words/server/<code>.json) keeping every placeholder and tag, covering every one of the texts, and holding the same texts as every other.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os

import pytest

from harness.runtime import language
from harness.ui import platform_text, words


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


# A translation replaced within the same filesystem clock tick still changes size.
@pytest.mark.parametrize("folder,read", [("SERVER", words.server_catalogue),
                                         ("CATALOG", words.catalog_catalogue)])
def test_catalogue_refreshes_when_only_its_size_changes(tmp_path, monkeypatch, folder, read):
    monkeypatch.setattr(words, folder, tmp_path)
    path = tmp_path / "fr.json"
    path.write_text(json.dumps({"Hello": "Salut"}))
    before = path.stat()
    first = read("fr")
    assert first["Hello"] == "Salut" and read("fr") is first
    path.write_text(json.dumps({"Hello": "Bonjour"}))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert read("fr")["Hello"] == "Bonjour"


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
        (server_words / f"{code}.json").write_text(json.dumps({"{n} file": "o{n}", "{n} files": "s{n}"}), encoding="utf-8")
        language.save(code)
    for n, form in counts.items():
        got = words.tr_n(n, "{n} file", "{n} files")
        assert got == (f"{form}{n}" if code != "en" else (f"{n} file" if form == "o" else f"{n} files"))


# Russian and Polish give a counted text's forms ({one, few, many, other}); the number chooses,
# by CLDR's rules: 1, 21 one; 2-4, 22-24 few; 5-20, 25 many (Polish: 21 is many, 1 alone one).
@pytest.mark.parametrize("code,counts", [
    ("ru", {1: "one", 2: "few", 5: "many", 11: "many", 12: "many", 21: "one", 22: "few", 111: "many"}),
    ("pl", {0: "many", 1: "one", 2: "few", 5: "many", 12: "many", 21: "many", 22: "few"})])
def test_plural_forms_by_each_languages_rule(server_words, code, counts):
    forms = {"one": "o{n}", "few": "f{n}", "many": "m{n}", "other": "x{n}"}
    (server_words / f"{code}.json").write_text(json.dumps({"{n} file": forms, "{n} files": forms,
                                                           "Saved": "z"}), encoding="utf-8")
    language.save(code)
    for n, cat in counts.items():
        assert words.plural_category(code, n) == cat, (code, n)
        assert words.tr_n(n, "{n} file", "{n} files") == f"{cat[0]}{n}", (code, n)
    # Without a number, its "other"; a text that is not forms, as it is.
    assert words.tr("{n} files") == "x{n}" and words.tr("Saved") == "z"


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
        for form in words.forms(tr):
            assert words.placeholders(form) == words.placeholders(en), (code, en, form)
            assert words.tags(form) == words.tags(en), (code, en, form)
        assert isinstance(tr, str) or "{n}" in en, (code, en, "plural forms for a text with no {n}")
    # (Every text: a language offered is translated whole, never mostly.)
    missing = sorted(set(keys) - set(cat))
    assert not missing, f"{code}: {len(missing)} texts not translated: {missing[:10]}"
    assert code in words.translated(), "a server catalogue only for a language the page has"


def test_every_server_catalogue_has_the_same_texts():
    codes = _server_codes()
    if not codes:
        pytest.skip("no server catalogue yet")
    every = {code: set(words.server_catalogue(code)) for code in codes}
    union = set().union(*every.values())
    short = {code: len(union - have) for code, have in every.items() if union - have}
    assert not short, f"catalogues missing texts the others have: {short}; first: {sorted(union - min(every.values(), key=len))[:5]}"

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
# reasons, what they don't support) translates the texts the catalog has now, and every one.
@pytest.mark.parametrize("code", _catalog_codes() or ["none"])
def test_each_catalog_catalogue_matches_the_catalog(code):
    if code == "none":
        pytest.skip("no catalog catalogue yet")
    keys = set(words.catalog_keys())
    cat = words.catalog_catalogue(code)
    stale = sorted(set(cat) - keys)
    assert not stale, f"{code}: texts the catalog no longer has: {stale[:5]}"
    missing = sorted(keys - set(cat))
    assert not missing, f"{code}: {len(missing)} texts not translated: {missing[:10]}"
    assert code in words.translated()
