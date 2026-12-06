# tests/machines/test_machine_words.py
# Purpose: Checks that the machines' words come out in the person's language on the Machines page while
#   what a log, a model or code reads stays the English as written: a refusal (MachineError, kept as
#   its saying), why no machine can take a step (placement.any_ready, problem: a clause the catalog's
#   refusals nest), an ssh failure's reason, a check's line saved in a machine's record, and the
#   Machines page's answer to a refused add.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each language's words are a catalogue written here; no machine is reached.

from __future__ import annotations

import json

import pytest

from harness.machines import incus, placement, registry, tunnel
from harness.runtime import language
from harness.ui import words

BAD_HOST = "Give the machine's name or IPv4 address, without a user or port."
NONE = ("needs a machine (Settings, Machines: Add machine), and none is added, and this PC has "
        "no Incus")
STALE = "that machine did not answer its last check (Settings, Machines: Check now)"
REFUSED = ("The machine refused your SSH key. Check that your SSH agent holds a key it accepts "
           "(ssh-add -l).")
CATALOGUES = {
    "fr": {BAD_HOST: "Indiquez le nom ou l’adresse IPv4 de la machine, sans utilisateur ni port.",
           "no machine named {key}": "aucune machine nommée {key}",
           REFUSED: "La machine a refusé votre clé SSH. Vérifiez que votre agent SSH détient une "
                    "clé qu’elle accepte (ssh-add -l).",
           "This PC's Linux VM cannot start: {why}.":
               "La VM Linux de ce PC ne peut pas démarrer : {why}.",
           "this PC's Linux VM is pinned for x86_64 PCs only":
               "la VM Linux de ce PC n’est épinglée que pour les PC x86_64"},
    "ja": {NONE: "マシンが必要ですが (設定、マシン: マシンを追加)、追加されたマシンはなく、この PC "
                 "には Incus もありません",
           STALE: "そのマシンは前回のチェックに応答しませんでした (設定、マシン: 今すぐ確認)"},
}


@pytest.fixture
def lang(tmp_path, monkeypatch):
    import harness.paths

    conf = tmp_path / "settings"
    conf.mkdir()
    monkeypatch.setattr(harness.paths, "config_dir", lambda: conf)
    monkeypatch.setattr(incus, "local_socket", lambda: None)
    server = tmp_path / "server"
    server.mkdir()
    for code, cat in CATALOGUES.items():
        (server / f"{code}.json").write_text(json.dumps(cat, ensure_ascii=False),
                                             encoding="utf-8")
    monkeypatch.setattr(words, "SERVER", server)
    chosen = {"code": "fr"}
    monkeypatch.setattr(language, "current", lambda: chosen["code"])
    words._SERVER_CACHE.clear()
    yield chosen
    words._SERVER_CACHE.clear()


def _record(**kw) -> dict:
    return {"id": "m-0123456789", "remote": "m-0123456789", "label": "Lab box",
            "ssh": {"user": "ray", "host": "lab.example.org", "port": 22}, **kw}


# A refusal: str() its English (what a log or a model reads), the page's words in French; a
# value kept with its own saying (the VM's reason) is said in French within it.
def test_a_machine_error_is_english_and_said_in_french(lang):
    e = registry.MachineError("no machine named {key}", key=repr("lab"))
    assert isinstance(e, ValueError) and str(e) == "no machine named 'lab'"
    assert words.said_error_text(e) == "aucune machine nommée 'lab'"
    with pytest.raises(registry.MachineError) as got:
        registry.check_address("ray", "-bad host", 22)
    assert str(got.value) == BAD_HOST
    assert words.said_error_text(got.value).startswith("Indiquez le nom")
    from harness.ui.words import saying

    why = language.kept(saying("this PC's Linux VM is pinned for x86_64 PCs only"))
    e = registry.MachineError("This PC's Linux VM cannot start: {why}.", why=why)
    assert str(e) == "This PC's Linux VM cannot start: this PC's Linux VM is pinned for x86_64 PCs only."
    assert words.said_error_text(e) == ("La VM Linux de ce PC ne peut pas démarrer : la VM Linux de "
                                        "ce PC n’est épinglée que pour les PC x86_64.")


# Why no machine can take a step: the English the catalog's refusals and a model read, as before,
# and the same reason shown in Japanese.
def test_why_no_machine_is_ready_is_english_and_shown_in_japanese(lang):
    lang["code"] = "ja"
    why = placement.any_ready()
    assert why == NONE and why.startswith("needs a machine")
    assert language.shown(why).startswith("マシンが必要ですが")
    registry.add(_record(state="unreachable"))
    assert placement.any_ready() == ("needs a machine that answered its last check (Settings, "
                                     "Machines: Check now), and none did")
    stale = placement.problem("m-0123456789")
    assert stale == STALE and language.shown(stale).startswith("そのマシンは前回のチェック")


# An ssh failure's reason and the line a check saves with it: English in the record, French on the
# page.
def test_a_checks_line_is_kept_with_its_saying(lang):
    why = tunnel.reason("ray@lab: Permission denied (publickey).")
    assert why == REFUSED
    rec = registry.add(_record(state="unreachable", **registry.detail(registry.MachineError(why))))
    saved = registry.get(rec["id"])
    assert saved["detail"] == REFUSED
    assert registry.detail_shown(saved).startswith("La machine a refusé votre clé SSH.")
    from harness.ui import machines_routes

    assert machines_routes._public(saved)["detail"].startswith("La machine a refusé")


# The Machines page's answer to an address it refuses: in the person's language.
def test_a_refused_add_is_answered_in_french(lang):
    from harness.ui import machines_routes

    got = machines_routes.action(None, "", "add-existing",
                                 {"user": "ray", "host": "-bad host", "port": 22})
    assert got == {"ok": False, "error": CATALOGUES["fr"][BAD_HOST]}
