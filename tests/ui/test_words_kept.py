# tests/ui/test_words_kept.py
# Purpose: Checks words kept to be said later in whatever language is in force then (harness.ui.words): an error kept as its saying (Said: English for a model, the person's language for the page), text recorded as sayings (as_sayings, plurals too) and shown in the language of the moment it is read (notifications), the catalog's own words (catalog_text), month names, and the places that give the page and a model each their own words (run changes, a run's note, a run's start).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each language's words are a catalogue written here; no model is asked.

from __future__ import annotations

import json

import pytest

from harness.runtime import language
from harness.ui import words

DE = {"Catalog · {name}": "Katalog · {name}", "{n} file": "{n} Datei", "{n} files": "{n} Dateien",
      "This run has no step “{step}”.": "Dieser Lauf hat keinen Schritt „{step}“.",
      "a note needs some words": "eine Notiz braucht Wörter",
      "Say what you want it to do.": "Sag, was es tun soll.",
      "Dec{#month}": "Dez.", "%d %b %H:%M{#a day, its month and a time}": "%d. %b %H:%M",
      "{name} has no way of working called “{point}”.": "{name} hat keine Arbeitsweise „{point}“."}


@pytest.fixture
def in_german(tmp_path, monkeypatch):
    server = tmp_path / "server"
    catalog = tmp_path / "catalog"
    server.mkdir()
    catalog.mkdir()
    (server / "de.json").write_text(json.dumps(DE, ensure_ascii=False), encoding="utf-8")
    (catalog / "de.json").write_text(json.dumps(
        {"Fixes your code and opens a pull request.": "Repariert deinen Code und öffnet einen "
                                                      "Pull-Request."},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", server)
    monkeypatch.setattr(words, "CATALOG", catalog)
    lang = {"code": "de"}
    monkeypatch.setattr(language, "current", lambda: lang["code"])
    words._SERVER_CACHE.clear()
    words._CATALOG_CACHE.clear()
    yield lang
    words._SERVER_CACHE.clear()
    words._CATALOG_CACHE.clear()


# An error kept as its saying: str() its English (what a model reads), said_error_text the
# person's language (what the page shows).
def test_an_error_kept_as_its_saying(in_german):
    class Refused(words.Said, ValueError):
        pass

    e = Refused("This run has no step “{step}”.", step="tests")
    assert isinstance(e, ValueError) and str(e) == "This run has no step “tests”."
    assert words.said_error_text(e) == "Dieser Lauf hat keinen Schritt „tests“."
    assert words.said_error_text(ValueError("plain")) == "plain"


# Recorded as sayings: the English with its saying, and said again in whatever language is in
# force when it is shown; a plural picks its form in that language; a part of a sentence too.
def test_text_recorded_as_sayings_is_said_in_the_language_of_the_moment(in_german):
    with words.as_sayings():
        where = words.tr("Catalog · {name}", name="Aider")
        many = words.tr_n(3, "{n} file", "{n} files")
    assert where == "Catalog · Aider" and many == "3 files"
    assert words.saying_text(where.say) == "Katalog · Aider"
    assert words.saying_text(many.say) == "3 Dateien"
    in_german["code"] = "en"
    assert words.saying_text(where.say) == "Catalog · Aider"


# A notification is kept with its sayings and shown in the language in force when the list is
# read, not the one of the moment it happened.
def test_a_notification_is_shown_in_the_language_of_the_moment(in_german, tmp_path, monkeypatch):
    from harness.runtime import notifications, private_json

    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path / "config")
    (tmp_path / "config").mkdir()
    in_german["code"] = "en"
    with words.as_sayings():
        title = words.tr_n(2, "{n} file", "{n} files")
        where = words.tr("Catalog · {name}", name="Aider")
    notifications.record("done", title, "", where, name="Aider")
    in_german["code"] = "de"
    got = notifications.view()["items"][0]
    assert got["title"] == "2 Dateien" and got["where"] == "Katalog · Aider"
    assert got["name"] == "Aider"


# The catalog's own words (an entry's summary): its translation when the catalogue has it, else
# the English with its spaces folded; English in English.
def test_the_catalogs_own_words(in_german):
    assert words.catalog_text("Fixes your code   and opens a pull request.") == \
        "Repariert deinen Code und öffnet einen Pull-Request."
    assert words.catalog_text("Something new.") == "Something new."
    in_german["code"] = "en"
    assert words.catalog_text("Fixes your code and opens a pull request.") == \
        "Fixes your code and opens a pull request."


# A date the server writes: the month's name and the order of the language in force.
def test_a_date_in_the_persons_language(in_german, monkeypatch):
    from datetime import datetime

    from harness.ui import clock

    at = datetime(2020, 12, 5, 14, 30).timestamp()
    assert clock.text(at) == "05. Dez. 14:30"
    in_german["code"] = "en"
    assert clock.text(at) == "05 Dec 14:30"


# A run's note and its start give the page the person's language and Haskap's model the English.
def test_the_page_and_the_model_each_get_their_words(in_german, tmp_path):
    from harness.entries import steering
    from harness.ui import host_runs, run_changes

    with pytest.raises(steering.NoteRefused) as got:
        steering.post(tmp_path, "  ")
    assert str(got.value) == "a note needs some words"
    assert words.said_error_text(got.value) == "eine Notiz braucht Wörter"
    status, body = host_runs._both(400, words.saying("Say what you want it to do."))
    assert status == 400 and body == {"error": "Sag, was es tun soll.",
                                      "error_en": "Say what you want it to do."}
    e = run_changes.ChangeRefused("This run has no step “{step}”.", step="x")
    assert e.status == 400 and run_changes.Refused is run_changes.ChangeRefused
    assert words.said_error_text(e) == "Dieser Lauf hat keinen Schritt „x“."


# The catalog page in the person's language: an entry's summary from the catalog's own words,
# its risk tier's word and its run's steps from the server's.
def test_the_catalog_page_in_the_persons_language(in_german):
    from harness.entries import registry
    from harness.ui import entries_routes

    e = registry.load_one(registry.listed()[0])
    summary = " ".join(e.manifest.summary.split())
    (words.CATALOG / "de.json").write_text(json.dumps({summary: "Auf Deutsch."}), encoding="utf-8")
    (words.SERVER / "de.json").write_text(json.dumps({
        **DE, "Your request": "Deine Anfrage", "Low{#risk}": "Niedrig", "Medium{#risk}": "Mittel",
        "High{#risk}": "Hoch", "Very high{#risk}": "Sehr hoch"}, ensure_ascii=False),
        encoding="utf-8")
    words._SERVER_CACHE.clear()
    words._CATALOG_CACHE.clear()
    card = entries_routes.card(e)
    assert card["summary"] == "Auf Deutsch."
    assert card["risk"]["name"] in ("Niedrig", "Mittel", "Hoch", "Sehr hoch")
    assert entries_routes.graph_of(e.manifest)[0]["title"] == "Deine Anfrage"
    # Every catalog text is one catalog_text translates, and the shelves' words are marked.
    keys = set(words.catalog_keys())
    assert summary in keys
    from harness.entries import shelves

    marked = set(words.server_keys_tr()[0])
    assert all(s.title in marked and s.blurb in marked for s in shelves.SHELVES)
