# tests/providers/test_connection_words_kept.py
# Purpose: Checks that the reasons and summaries of model connections are kept as their English with their saying (harness.runtime.language.kept, harness.ui.words.Said): what models, logs, records and code matching their words read stays the English as written, and the page shows them in the person's language: a provider rule's restriction (route_policy), a plan's run refusal as a run's chain reads it (chain.with_refusals) and as a plan session's error keeps it (broker.PlanSessionError), an agent's status (availability.agent_status, page_form) and a usage read's refusal, failure and limitation (quota.QuotaError, page_view).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each language's words are a catalogue written here; no model is asked.

from __future__ import annotations

import json

import pytest

from harness.runtime import language
from harness.ui import words

NO_KEY = ("no GLM Coding Plan key is saved: add it in Settings, Models, or choose another "
          "model")
NEEDS_CC = ("the GLM Coding Plan runs through Claude Code {version}, which is not installed on "
            "this computer: run ./setup.sh install claude-code")
FR = {
    "Not available in Haskap: {reason}": "Non disponible dans Haskap : {reason}",
    "Kimi does not say its membership key may be used by Haskap's own client, and forbids "
    "posing as a coding tool it lists; sign in with Kimi instead.":
        "Kimi ne dit pas que sa clé peut servir au client de Haskap ; connectez-vous avec Kimi.",
    NO_KEY: "aucune clé GLM Coding Plan n’est enregistrée",
    NEEDS_CC: "le GLM Coding Plan passe par Claude Code {version}, absent ici : lancez "
              "./setup.sh install claude-code",
    "Backup {n} is a paid API route: it needs the run’s API spending limit.":
        "Le secours {n} est une route API payante : il lui faut le plafond de dépenses API.",
    "Available (backup {n} is a paid API route: it needs the run’s API spending limit)":
        "Disponible (le secours {n} est une route API payante)",
    "{who} is turned off, so this uses {model}.": "{who} est désactivé, donc ceci utilise {model}.",
    "Using backup {n}: {label}": "Utilise le secours {n} : {label}",
    "Primary: {label} is unavailable: turned off": "Principal : {label} est indisponible : désactivé",
    "Unavailable: {reason}": "Indisponible : {reason}",
    "Its connection is turned off.": "Sa connexion est désactivée.",
    "Claude Code did not report the plan's usage in time.":
        "Claude Code n’a pas communiqué l’utilisation du forfait à temps.",
    "Claude reports usage windows only for a Claude account sign-in.":
        "Claude ne communique les fenêtres d’utilisation que pour un compte Claude.",
    "{name} is turned off, so nothing is read.": "{name} est désactivé, rien n’est lu.",
}
JA = {
    "Primary: {label} is unavailable. {why}": "メイン: {label} は利用できません。{why}",
    "Not connected.": "未接続です。",
    "{who} isn't connected, so this uses {model}.": "{who} が接続されていないため、{model} を使います。",
}


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    folder = tmp_path / "server"
    folder.mkdir()
    (folder / "fr.json").write_text(json.dumps(FR, ensure_ascii=False), encoding="utf-8")
    (folder / "ja.json").write_text(json.dumps(JA, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", folder)
    lang = {"code": "fr"}
    monkeypatch.setattr(language, "current", lambda: lang["code"])
    words._SERVER_CACHE.clear()
    yield lang
    words._SERVER_CACHE.clear()


# A provider rule's restriction: the English a dispatch, a log and a session's failure read is
# as written; the card's policy view says it in French.
def test_a_restriction_is_english_for_the_code_and_french_on_the_card(catalogue, monkeypatch):
    from harness.providers import route_policy

    monkeypatch.delenv("HASKAP_POLICY_LIFT", raising=False)
    r = route_policy.restriction("kimi-code", route_policy.CLIENT)
    assert route_policy.reason("kimi-code", "client") == route_policy.PREFIX + r.reason
    assert r.text.startswith("Not available in Haskap: Kimi does not say its membership key")
    assert route_policy.failure("kimi-code", "client").detail == r.text
    view = next(v for v in route_policy.views() if v["route"] == "kimi-code")
    assert view["reason"] == ("Non disponible dans Haskap : Kimi ne dit pas que sa clé peut "
                              "servir au client de Haskap ; connectez-vous avec Kimi.")


# A plan's run refusal: the run's chain reads its words ("install" makes it not installed) and
# its English, a plan session's error keeps its saying, and the page shows it in French.
def test_a_run_refusal_keeps_its_english_for_the_chain(catalogue, monkeypatch):
    from harness.providers import chain
    from harness.subscription import broker, classify, claude_code, glm_coding

    monkeypatch.setattr(glm_coding, "key", lambda: (None, ""))
    why = glm_coding.run_refusal()
    assert why == NO_KEY
    monkeypatch.setattr(glm_coding, "key", lambda: ("k", "saved"))
    monkeypatch.setattr(claude_code, "installed", lambda: None)
    monkeypatch.setattr(claude_code, "pinned_version", lambda: "9.9.9")
    install = glm_coding.run_refusal()
    assert install == NEEDS_CC.format(version="9.9.9")
    rows = chain.with_refusals({}, {"glm-coding": install, "zai": why})
    assert rows["glm-coding"]["state"] == "not_installed" and rows["zai"]["state"] == "expired"
    assert rows["glm-coding"]["reason"] == install
    assert language.shown(rows["glm-coding"]["reason"]) == (
        "le GLM Coding Plan passe par Claude Code 9.9.9, absent ici : lancez "
        "./setup.sh install claude-code")
    exc = broker.PlanSessionError(classify.Failure(classify.ROLE, why))
    assert str(exc) == NO_KEY
    assert words.said_error_text(exc) == "aucune clé GLM Coding Plan n’est enregistrée"


# An agent's status: its sentences are the English as written (models, a workflow's resolve and
# the tests read them); page_form says them in French, the primary's note in Japanese too.
def test_an_agent_status_is_english_and_shown_in_the_persons_language(catalogue):
    from harness.providers import availability

    chain = [{"route": "claude-code", "model": "anthropic/claude-sonnet-5"},
             {"route": "kimi", "model": "moonshot/kimi-k3"}]
    rows = [{"available": False, "state": "Unavailable", "kind": "not_permitted",
             "reason": "Turned off."},
            {"available": True, "state": "Available", "kind": "available", "reason": ""}]
    st = availability.agent_status("builder", chain, rows=rows)
    label = st["entries"][0]["label"]
    assert st["index"] == 1
    assert st["primary_note"] == f"Primary: {label} is unavailable: turned off"
    assert st["caveat"] == "Backup 1 is a paid API route: it needs the run’s API spending limit."
    assert st["summary"] == ("Available (backup 1 is a paid API route: it needs the run’s API "
                             "spending limit)")
    assert st["fallback_note"].startswith("Claude is turned off, so this uses ")
    page = availability.page_form({k: v for k, v in st.items() if k != "entries"})
    assert page["primary_note"] == f"Principal : {label} est indisponible : désactivé"
    assert page["caveat"].startswith("Le secours 1 est une route API payante")
    assert page["note"] == f"Utilise le secours 1 : {st['entries'][1]['label']}"
    assert page["fallback_note"].startswith("Claude est désactivé, donc ceci utilise ")
    # A reason the primary's note makes a lower-case clause is said whole in Japanese.
    rows[0] = {**rows[0], "kind": "not_connected",
               "reason": availability.connection_status(_route_not_connected())["reason"]}
    st = availability.agent_status("builder", chain, rows=rows)
    assert st["primary_note"].endswith("is unavailable: not connected")
    catalogue["code"] = "ja"
    assert language.shown(st["primary_note"]) == f"メイン: {label} は利用できません。未接続です。"
    assert language.shown(st["fallback_note"]).startswith("Claude が接続されていないため、")
    # With one entry and none usable: the reason and the summary.
    only = availability.agent_status("builder", chain[:1], rows=[
        {"available": False, "state": "Unavailable", "kind": "not_permitted",
         "reason": "Turned off."}])
    catalogue["code"] = "fr"
    assert only["reason"] == "Its connection is turned off."
    assert only["summary"] == "Unavailable: Its connection is turned off."
    assert availability.page_form(only)["summary"] == "Indisponible : Sa connexion est désactivée."


# A connection that is not connected, as accounts.routes gives one.
def _route_not_connected():
    from harness import providers
    from harness.providers import accounts

    return accounts.Route(providers.adapter("claude-code"), False, True, "not_connected")


# A usage read: its error's English is what a log and the snapshot keep; the card shows the
# failure, why Refresh is not offered and the limitation in French.
def test_a_usage_read_is_english_kept_and_shown_in_french(catalogue):
    from harness.providers import quota, quota_claude
    from harness.runtime.language import kept

    exc = quota.QuotaError("no_answer", words.saying(
        "Claude Code did not report the plan's usage in time."))
    assert str(exc) == "Claude Code did not report the plan's usage in time."
    assert exc.code == "no_answer"
    assert words.said_error_text(exc) == ("Claude Code n’a pas communiqué l’utilisation du "
                                          "forfait à temps.")
    plain = quota.QuotaError("failed", "Some provider's own words.")
    assert str(plain) == words.said_error_text(plain) == "Some provider's own words."
    blocked = kept(words.saying("{name} is turned off, so nothing is read.", name="Claude"))
    assert quota.QuotaError(*("turned_off", blocked)).say == blocked.say
    v = {"refresh_blocked": blocked, "limitation": dict(quota_claude.LIMITATION),
         "error": quota._kept_error("no_answer", str(exc), exc.say)}
    assert v["error"]["message"] == str(exc)
    assert json.loads(json.dumps(v))["limitation"]["text"] == (
        "Claude reports usage windows only for a Claude account sign-in.")
    page = quota.page_view(v)
    assert page["refresh_blocked"] == "Claude est désactivé, rien n’est lu."
    assert page["limitation"]["text"].startswith("Claude ne communique les fenêtres")
    assert page["error"] == {"code": "no_answer", "message": words.said_error_text(exc)}
    # A message cut short is kept without its saying, and shown as it was kept.
    cut = quota._kept_error("failed", str(exc)[:20], exc.say)
    assert "say" not in cut and quota.page_view({"error": cut})["error"]["message"] == \
        str(exc)[:20]
