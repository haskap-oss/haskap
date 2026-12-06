# tests/entries/test_entry_accounts_words.py
# Purpose: Checks the accounts' words in the person's language (harness.entries.accounts.shown,
#   person_texts; harness.ui.words.catalog_keys): an account's name when it is words, what it does,
#   its field labels, its setup steps and what an entry uses it for come out of the catalog
#   catalogue, with ids, variable names and URLs as they are and status() itself in English;
#   English as written; a product's name alone and a label made from a variable's name are not
#   catalog texts; an entry's Setup (harness.ui.entry_setup_routes) shows its accounts so, and
#   its refusals (harness.entries.setup.SetupRefused) in the person's language while str() of one
#   stays English.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each language's words are a catalogue written here; no model is asked.

from __future__ import annotations

import json

import pytest

from harness.entries import accounts, homes, registry, setup
from harness.runtime import language
from harness.ui import words

WHAT = "An agent answers you through your own Telegram bot."
STEP = "Paste the token it gives you."
LABEL = "Your Telegram user ID (who may talk to it)"
WHY = "Required for its messaging gateway: connect any one of its messaging platforms."
CATALOG = {"Telegram bot": "Telegram-Bot", WHAT: "Ein Agent antwortet dir über deinen eigenen "
           "Telegram-Bot.", STEP: "Füge das Token ein, das er dir gibt.",
           LABEL: "Deine Telegram-Nutzer-ID (wer mit ihm sprechen darf)", "Bot token": "Bot-Token",
           WHY: "Nötig für sein Messaging-Gateway: Verbinde eine seiner Messaging-Plattformen."}
SERVER = {"Only its memory and skill files can be shown.":
          "Nur seine Gedächtnis- und Skill-Dateien können angezeigt werden."}


@pytest.fixture
def in_german(tmp_path, monkeypatch):
    for name, doc in (("server", SERVER), ("catalog", CATALOG)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "de.json").write_text(json.dumps(doc, ensure_ascii=False),
                                                 encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", tmp_path / "server")
    monkeypatch.setattr(words, "CATALOG", tmp_path / "catalog")
    monkeypatch.setattr(accounts, "config_dir", lambda: tmp_path / "config")
    lang = {"code": "de"}
    monkeypatch.setattr(language, "current", lambda: lang["code"])
    words._SERVER_CACHE.clear()
    words._CATALOG_CACHE.clear()
    yield lang
    words._SERVER_CACHE.clear()
    words._CATALOG_CACHE.clear()


# The accounts' texts a person reads are catalog texts; a product's name alone, a label made
# from its variable's name, variable names and URLs are not.
def test_the_accounts_person_facing_texts_are_catalog_texts():
    texts = accounts.person_texts()
    tg = accounts.ACCOUNTS["telegram"]
    assert {"Telegram bot", WHAT, STEP, LABEL, "Bot token"} <= set(texts)
    assert "Ahrefs" not in texts and "Ahrefs Api Key" not in texts
    assert "TELEGRAM_BOT_TOKEN" not in texts and tg.url not in texts
    assert accounts.ACCOUNTS["ahrefs"].what in texts
    keys = set(words.catalog_keys())
    assert set(texts) <= keys and WHY in keys


# shown() gives an account's words in the person's language, everything else as it is, and
# English as written; status() itself stays English (what matching and models read).
def test_an_accounts_words_come_out_translated_and_english_is_unchanged(in_german):
    (row,) = accounts.status(["telegram"])
    (de,) = accounts.shown([row])
    assert de["name"] == "Telegram-Bot" and de["what"] == CATALOG[WHAT]
    assert de["steps"][1] == CATALOG[STEP] and de["steps"][0] == row["steps"][0]
    labels = {f["env"]: f["label"] for f in de["fields"]}
    assert labels == {"TELEGRAM_BOT_TOKEN": "Bot-Token", "TELEGRAM_ALLOWED_USERS": CATALOG[LABEL]}
    assert (de["id"], de["url"]) == (row["id"], row["url"])
    assert row["name"] == "Telegram bot" and row["what"] == WHAT
    in_german["code"] = "en"
    assert accounts.shown([row]) == [row]


# An entry's Setup shows its accounts (with what it uses each for) in the person's language,
# and its refusals too, while str() of one stays English.
def test_an_entrys_setup_shows_its_accounts_and_refusals_in_the_persons_language(
        in_german, tmp_path, monkeypatch):
    from harness import paths
    from harness.ui import entry_setup_routes as r

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "hermes-agent")
    (homes.home("hermes-agent") / "memories").mkdir(parents=True, exist_ok=True)

    class Handler:
        state = None

        def _json(self, status, doc):
            self.out = (status, doc)

    h = Handler()
    assert r.get(h, "/api/entries/hermes-agent/setup", {})
    tg = next(a for a in h.out[1]["setup"]["accounts"] if a["id"] == "telegram")
    assert (tg["name"], tg["what"], tg["why"]) == ("Telegram-Bot", CATALOG[WHAT], CATALOG[WHY])
    assert r.get(h, "/api/entries/hermes-agent/home-file", {"path": ["cron/jobs.json"]})
    assert h.out == (404, {"error": SERVER["Only its memory and skill files can be shown."]})
    with pytest.raises(setup.SetupRefused) as got:
        setup.home_file(registry.get("hermes-agent"), "cron/jobs.json")
    assert isinstance(got.value, ValueError)
    assert str(got.value) == "Only its memory and skill files can be shown."
    in_german["code"] = "en"
    assert r.get(h, "/api/entries/hermes-agent/setup", {})
    tg = next(a for a in h.out[1]["setup"]["accounts"] if a["id"] == "telegram")
    assert (tg["name"], tg["what"], tg["why"]) == ("Telegram bot", WHAT, WHY)
