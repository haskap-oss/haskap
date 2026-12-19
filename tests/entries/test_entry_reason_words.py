# tests/entries/test_entry_reason_words.py
# Purpose: Checks that the reasons about catalog entries (harness.entries.support, needs, packs,
#   sizes) and the desktop app's steps (harness.desktop_host.say) keep their English exactly as
#   before for what reads them (a model, a log, code that matches their words:
#   harness.ui.entries_routes._need_blocks) while the page shows them in the person's language
#   (harness.runtime.language.shown, entries_routes' support, Install's reason and a card's size).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each language's words are a catalogue written here; no model is asked.

from __future__ import annotations

import json

import pytest

from harness.runtime import language
from harness.ui import words

NO_BWRAP = "needs a virtual display, and bubblewrap (bwrap) is not installed to run it"
XVFB_HERE = ("needs a virtual display, and Xvfb is not installed here: installing the entry "
             "installs the pinned Xvfb {version}, or install the system's xvfb package")
FR = {"{name} {why}": "{name} {why}",
      "{name} {why}.": "{name} {why}.",
      NO_BWRAP: "a besoin d’un écran virtuel, et bubblewrap (bwrap) n’est pas installé pour le "
                "faire tourner",
      "{connection} is not a connection Haskap has yet":
          "Haskap n’a pas encore de connexion avec {connection}",
      "a Claude plan": "un forfait Claude",
      "{lead}; {clause}.": "{lead} ; {clause}.",
      "It is not ready": "Ce n’est pas prêt",
      "choose Rebuild backend… in the Haskap app’s Runtime menu (Backend menu on Windows and "
      "Linux)": "choisissez « Reconstruire le backend… » dans le menu Runtime de l’app Haskap",
      "about {n} GB": "environ {n} Go",
      "Its size has not been measured yet.": "Sa taille n’a pas encore été mesurée."}
JA = {"{name} {why}": "{name} は{why}",
      NO_BWRAP: "仮想ディスプレイが必要ですが、それを動かす bubblewrap (bwrap) がインストールされていません"}


@pytest.fixture
def lang(tmp_path, monkeypatch):
    from harness.ui import entries_routes

    server = tmp_path / "server"
    server.mkdir()
    (server / "fr.json").write_text(json.dumps(FR, ensure_ascii=False), encoding="utf-8")
    (server / "ja.json").write_text(json.dumps(JA, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", server)
    now = {"code": "fr"}
    monkeypatch.setattr(language, "current", lambda: now["code"])
    words._SERVER_CACHE.clear()
    entries_routes._NEED_SEEN.clear()
    yield now
    words._SERVER_CACHE.clear()
    entries_routes._NEED_SEEN.clear()


def _display_entry():
    from harness.entries import registry

    for eid in registry.listed():
        m = registry.load_one(eid).manifest
        if "display" in m.sandbox.needs and m.kind != "skill-pack":
            return m
    pytest.skip("no listed entry needs a display")


# A sandbox need this computer cannot give: the support rules' reason is the English as before
# (Install's own matching reads its words), and the page says it in French or Japanese.
def test_a_need_reason_is_english_kept_and_shown(lang, monkeypatch):
    import sys

    from harness.entries import install, needs, support
    from harness.runtime import display
    from harness.ui import entries_routes

    m = _display_entry()
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(install, "platform_key", lambda: m.platforms[0])
    monkeypatch.setattr(display, "problem", lambda: NO_BWRAP)
    monkeypatch.setattr(needs, "network_problem", lambda _m: "")
    # Its other needs given (its browser's sandbox needs bubblewrap too): the display alone
    # is missing.
    real = needs.problem
    monkeypatch.setattr(needs, "problem", lambda need: real(need) if need == "display" else "")

    why = support.here_refusal(m, "api_key")
    assert why == f"{m.name} {NO_BWRAP}" and isinstance(why, str)
    assert "bubblewrap" in why                              # word matching reads the English
    assert language.shown(why) == f"{m.name} {FR[NO_BWRAP]}"
    lang["code"] = "ja"
    assert language.shown(why) == f"{m.name} は{JA[NO_BWRAP]}"
    lang["code"] = "fr"
    # Install's reason on its card (entries_routes.install_block), said in French.
    assert entries_routes._need_blocks("display") == NO_BWRAP
    assert entries_routes.install_block(m)["install_block_why"] == f"{m.name} {FR[NO_BWRAP]}."


# A missing Xvfb that installing the entry brings is still recognised by its English words, so
# Install is not turned off for it.
def test_need_blocks_still_matches_the_english(lang, monkeypatch):
    import sys

    from harness.entries import needs
    from harness.runtime import display
    from harness.ui import entries_routes

    monkeypatch.setattr(sys, "platform", "linux")
    xvfb = XVFB_HERE.replace("{version}", "21.1.11")
    monkeypatch.setattr(display, "problem", lambda: xvfb)
    got = needs.problem("display")
    assert got == xvfb and got.say == {"t": XVFB_HERE, "v": {"version": "21.1.11"}}
    assert entries_routes._need_blocks("display") == ""


# A connection Haskap does not have (as if): the reason's English as before, the page's support
# list says it in French.
def test_a_connection_gap_is_shown_in_french(lang, monkeypatch):
    from harness.entries import support
    from harness.ui import entries_routes

    m = _display_entry()
    monkeypatch.setattr(support, "AVAILABLE_CONNECTIONS",
                        support.AVAILABLE_CONNECTIONS - {"claude_sub"})
    why = support.gap(m, "claude_sub")
    assert why == "a Claude plan is not a connection Haskap has yet"
    assert why.startswith("a Claude plan")                  # the English, for code that reads it
    row = next(r for r in entries_routes.support_of(m) if r["id"] == "claude_sub")
    assert row["why"] == "Haskap n’a pas encore de connexion avec un forfait Claude"


# The desktop app's step: the same English as before (setup's CLI prints it), the page's French,
# its lead too when it is kept with its saying.
def test_a_desktop_step_is_english_kept_and_shown(lang):
    from harness import desktop_host

    env = {"HASKAP_DESKTOP_CONTAINER": "1"}
    lead = language.kept(words.saying("It is not ready"))
    said = desktop_host.say("Run ./setup.sh", "rebuild", lead, env=env, platform="linux")
    assert said == ("It is not ready; choose Rebuild backend… in the Haskap app’s Runtime menu "
                    "(Backend menu on Windows and Linux).")
    assert language.shown(said) == ("Ce n’est pas prêt ; choisissez « Reconstruire le "
                                    "backend… » dans le menu Runtime de l’app Haskap.")
    assert desktop_host.say("Run ./setup.sh", "rebuild", env={}, platform="linux") \
        == "Run ./setup.sh"
    # With no lead, the clause as it starts a sentence: one for every clause, the same words.
    alone = desktop_host.say("Run ./setup.sh", "stop", env=env, platform="linux")
    assert alone == ("Choose Stop backend… in the Haskap app’s Runtime menu (Backend menu on "
                     "Windows and Linux).")
    clauses = {c for host in desktop_host.ACTIONS.values() for c in host.values()}
    assert set(desktop_host._SENTENCE) == clauses
    assert all(big == c[:1].upper() + c[1:] for c, big in desktop_host._SENTENCE.items())


# A card's size: "about 2.1 GB" kept for Haskap's model, the card's in French; an unmeasured
# entry's why too.
def test_a_size_is_shown_in_french(lang, monkeypatch):
    from harness.entries import sizes

    monkeypatch.setattr(sizes, "data", lambda path=None: {"entries": {"x": {"bytes": 2_100_000_000}}})
    monkeypatch.setattr(sizes, "_requirements", lambda _i: ())
    est = sizes.estimate("x")
    assert est["words"] == "about 2.1 GB"
    assert sizes.shown(est)["words"] == "environ 2.1 Go"
    unknown = sizes.estimate("y")
    assert unknown["why"] == "Its size has not been measured yet."
    assert sizes.shown(unknown)["why"] == "Sa taille n’a pas encore été mesurée."


# A run's start an entry refuses: its English for the run's record, a model and the log; the run
# page's step line in French. A refusal of another kind it passes on keeps that one's saying.
def test_a_refused_start_is_said_on_the_run_page(lang, tmp_path):
    from harness.entries import refusals, step
    from harness.entries import run as entry_run
    from harness.ui import host_runs

    assert entry_run.EntryRefused is refusals.EntryRefused
    (words.SERVER / "fr.json").write_text(json.dumps({
        **FR, "{name} has no entry point “{point}”": "{name} n’a pas de point d’entrée « {point} »",
        "Step {step} ended {outcome}: {detail}.": "Étape {step} terminée ({outcome}) : {detail}.",
        "failed{#a run or step ended}": "échec"}, ensure_ascii=False), encoding="utf-8")
    words._SERVER_CACHE.clear()
    e = entry_run.EntryRefused("{name} has no entry point “{point}”", name="Aider", point="x")
    rec = step._refused(str(e), "environment", e.say)
    assert rec["detail"] == "Aider has no entry point “x”"
    line = host_runs.event_words({"event": "host_step", "node": "build", "node_type": "entry",
                                  "outcome": "failed", "detail": rec["detail"],
                                  "detail_say": rec["detail_say"]})
    assert "Aider n’a pas de point d’entrée « x »" in line and line.startswith("Étape")
    passed = refusals.refused_as(language.kept(words.saying(NO_BWRAP)))
    assert str(passed) == NO_BWRAP and words.said_error_text(passed).startswith("a besoin")
    assert str(refusals.refused_as(ValueError("plain {x}"))) == "plain {x}"
