# tests/providers/test_shown_words.py
# Purpose: Checks that sentences Haskap's own code (outside harness.ui) gives the page come out in the person's language with a catalogue, while what a model, a log or a record reads stays the English as written: a usage limit's sentence and a turned-off connection's reason (kept with their sayings, harness.runtime.language.kept / shown), an install's refusal (its "error" and "error_en"), and a Settings card's refusal.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import time

import pytest

from harness import providers
from harness.runtime import language
from harness.ui import words

LIMIT = "{who} is at its usage limit; resets at {when}."


@pytest.fixture
def french(tmp_path, monkeypatch):
    from harness.runtime import private_json

    folder = tmp_path / "server"
    folder.mkdir()
    (folder / "fr.json").write_text(json.dumps({
        "The {name}{#a connection's name, as a sentence's subject}": "{name}",
        LIMIT: "{who} a atteint sa limite d’utilisation ; réinitialisation à {when}.",
        "Turned off.": "Désactivé.",
        "There is no such entry in the catalog.": "Ce catalogue n’a pas cette entrée.",
        "Nothing to save.": "Rien à enregistrer.",
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", folder)
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(language, "_browser", "")
    words._SERVER_CACHE.clear()
    language.save("fr")
    yield
    words._SERVER_CACHE.clear()


# A plan's usage limit: its English for every reader but the page, which shows it in French.
def test_a_usage_limit_is_english_kept_and_shown_in_the_persons_language(french):
    from harness.providers import accounts

    st = accounts.limit_state({"at": time.time(), "reset_at": time.time() + 3600})
    said = accounts.limit_reason(providers.adapter("claude-code"), st)
    assert said.startswith("The Claude subscription is at its usage limit; resets at ")
    shown = language.shown(said)
    assert shown.startswith("Claude subscription a atteint sa limite d’utilisation ; ")
    assert shown.endswith(said.rsplit(" ", 1)[1])          # the same time, said once


# A turned-off connection's short reason: English as before (models compare it), French shown.
def test_a_turned_off_connection_says_so_in_the_persons_language(french):
    from harness.providers import accounts, availability

    route = accounts._off(providers.adapter("anthropic"))
    why = availability.connection_status(route)["reason"]
    assert why == "Turned off." and language.shown(why) == "Désactivé."
    assert route.reason == accounts.OFF_REASON


# An install's refusal: the page's words in French, the English beside them for Haskap's model.
def test_an_install_refusal_answers_both(french):
    from harness.entries import install_queue

    status, body = install_queue.request("no-such-entry-anywhere")
    assert status == 404
    assert body["error"] == "Ce catalogue n’a pas cette entrée."
    assert body["error_en"] == "There is no such entry in the catalog."


def test_a_settings_refusal_is_in_the_persons_language(french):
    from harness.runtime import run_help_settings

    assert run_help_settings.save(None) == {"ok": False, "error": "Rien à enregistrer."}
