# tests/ui/test_catalog_needs.py
# Purpose: Checks what the catalog says an entry can't work without and the catalog's order
#   (harness.ui.catalog_needs, harness.ui.entries_routes card and catalog): a "Needs ..." for
#   each kind of hard requirement (a required vendor sign-in: Unity, Steam, Burp Suite; a
#   required account; a licence to accept: the Android SDK; a GPU; a sandbox need this computer
#   can't give), each turning into a quiet "✓ ..." once met; an optional sign-in (Impeccable) and
#   an optional account are no need; one feature's need (Hermes's gateway: any one bot) is a
#   quieter line and never counts; and in every group the entries that need nothing come first
#   by stars, then those with a requirement by stars, even when one has more stars.
#   Hermetic: what is installed, signed in, connected or accepted, the stars and this computer's
#   display, container and GPU are all stand-ins; nothing reads this computer or a key.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.entries import (
    accounts,
    install,
    install_queue,
    licence_accept,
    registry,
    stars,
    vendor_signins,
)
from harness.ui import catalog_needs, entries_routes


# Nothing installed, signed in, accepted or connected, every platform and need given here, and
# no GPU, whatever this computer has: each test turns on only what it checks.
@pytest.fixture
def world(monkeypatch, tmp_path):
    state = {"signed_in": set(), "accepted": set(), "cannot": {}, "gpu": False}
    monkeypatch.setattr(install_queue, "state_of", lambda e: {
        "installed": False, "state": "not_installed", "size": {"words": "about 1 GB"},
        "job": None})
    monkeypatch.setattr(install, "installed", lambda e: None)
    monkeypatch.setattr(install, "removable", lambda e: False)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(vendor_signins, "signed_in",
                        lambda account, where: where.name in state["signed_in"])
    monkeypatch.setattr(vendor_signins, "root", lambda: tmp_path / "entry-accounts")
    monkeypatch.setattr(licence_accept, "accepted", lambda e: e.manifest.id in state["accepted"])
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")

    def blocks(need):
        if need == "gpu":
            return "" if state["gpu"] else "has no GPU"
        return state["cannot"].get(need, "")

    monkeypatch.setattr(entries_routes, "_need_blocks", blocks)
    monkeypatch.setattr(entries_routes, "support_of", lambda m: [])
    monkeypatch.setattr(entries_routes, "images_of", lambda m: None)
    return state


def _needs(entry_id):
    return entries_routes.card(registry.get(entry_id))["needs"]


# A required vendor sign-in is a "Needs ..." in plain words; once the vendor's marker says
# signed in it is a quiet "✓ ...", still a need. An optional one (Impeccable) is none.
def test_a_required_sign_in_says_so_until_signed_in(world):
    assert _needs("unity") == [{"kind": "signin", "text": "Needs a Unity account", "met": False,
                                "done": "✓ Unity account connected"}]
    assert [n["text"] for n in _needs("steamcmd")] == ["Needs a Steam account"]
    (burp,) = _needs("burp-suite")
    assert burp["text"] == "Needs a Burp Suite licence" and burp["done"] == "✓ Signed in to Burp Suite"
    world["signed_in"].add("unity")
    (n,) = _needs("unity")
    assert n["met"] and n["done"] == "✓ Unity account connected"
    assert _needs("impeccable") == []


# A licence to accept before it is installed: said until accepted, then quiet.
def test_a_licence_to_accept(world):
    (n,) = _needs("android-sdk")
    assert n == {"kind": "licence", "text": "Needs you to accept the Android SDK licence",
                 "met": False, "done": "✓ Android SDK licence accepted"}
    world["accepted"].add("android-sdk")
    assert _needs("android-sdk")[0]["met"] is True


# A required account (account_use required) is a need, met once connected; an optional one is
# none. A GPU it is refused without is "Needs a GPU", met where this computer has one; a GPU it
# only uses when there is one is no need.
def test_a_required_account_and_a_gpu():
    m = SimpleNamespace(name="Stand-in", compute=SimpleNamespace(gpu="required"),
                        sandbox=SimpleNamespace(needs=()))
    accts = [{"id": "pexels", "name": "Pexels", "connected": False, "required": True},
             {"id": "telegram", "name": "Telegram bot", "connected": False, "required": True},
             {"id": "fal", "name": "fal.ai", "connected": False, "required": False}]
    got = catalog_needs.needs_of(m, accounts=accts)
    assert [(n["kind"], n["text"]) for n in got] == [
        ("account", "Needs a Pexels account"), ("account", "Needs a Telegram bot"),
        ("gpu", "Needs a GPU")]
    accts[0]["connected"] = True
    got = catalog_needs.needs_of(m, accounts=accts, gpu_here=True)
    assert got[0]["met"] and got[0]["done"] == "✓ Pexels account connected"
    assert got[2]["met"] and got[2]["done"].startswith("✓ GPU")
    by_need = SimpleNamespace(name="X", compute=SimpleNamespace(gpu="none"),
                              sandbox=SimpleNamespace(needs=("gpu",)))
    assert [n["text"] for n in catalog_needs.needs_of(by_need)] == ["Needs a GPU"]
    optional = SimpleNamespace(name="X", compute=SimpleNamespace(gpu="optional"),
                               sandbox=SimpleNamespace(needs=()))
    assert catalog_needs.needs_of(optional) == []
    assert catalog_needs._a("itch.io account") == "an itch.io account"


# A display, container or browser its sandbox needs that this computer can't give is a need,
# beside Install's own reason; on a computer that gives it, it is none.
def test_a_sandbox_need_this_computer_cannot_give(world):
    needy = next(e for e in registry.entries().values()
                 if "display" in e.manifest.sandbox.needs)
    assert all(n["kind"] != "computer" for n in _needs(needy.manifest.id))
    world["cannot"]["display"] = "needs a virtual display (Xvfb is not installed)"
    got = [n for n in _needs(needy.manifest.id) if n["kind"] == "computer"]
    assert got == [{"kind": "computer", "text": "Needs a virtual display", "met": False,
                    "done": ""}]


# Hermes's bots are needed by its gateway only: a quieter line, never a need of the entry; once
# a bot is connected the line says which.
def test_a_feature_need_is_a_quiet_line_not_a_need(world, monkeypatch):
    c = entries_routes.card(registry.get("hermes-agent"))
    assert c["needs"] == []
    assert c["feature_needs"] == [{
        "kind": "feature", "accounts": ["telegram", "discord", "slack"], "met": False, "done": "",
        "text": "Messaging from your phone needs a Telegram bot, Discord bot or Slack app"}]
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": "stand-in-0000",
                               "TELEGRAM_ALLOWED_USERS": "12345"})
    (f,) = entries_routes.card(registry.get("hermes-agent"))["feature_needs"]
    assert f["met"] and f["done"] == "✓ Messaging from your phone: Telegram bot connected"


# The order: no requirement first by stars, then those with one by stars, a met one too; those
# whose stars were not read last in their part.
def test_order_puts_requirements_last(monkeypatch):
    counts = {"a": 50, "b": 9000, "c": 400, "d": None, "e": 70}
    monkeypatch.setattr(stars, "count", counts.get)
    needy = {"b": True, "e": True}
    assert catalog_needs.order(["a", "b", "c", "d", "e"], needy) == ["c", "a", "d", "b", "e"]


# On the real catalog: in the Games group Unity has more stars than Game Dev Skills yet comes
# after every entry that needs nothing, signed in or not; the Android SDK and SteamCMD with it.
def test_the_catalog_orders_each_group(world, monkeypatch):
    counts = {"gamedev-skills": 9_000, "godogen": 7_000, "godot-ai": 3_000, "unity": 90_000,
              "android-sdk": 50_000, "steamcmd": 10}
    monkeypatch.setattr(stars, "count", lambda i: counts.get(i, 100))
    for signed in (False, True):
        if signed:
            world["signed_in"].add("unity")
        cat = entries_routes.catalog()
        games = next(g for s in cat["shelves"] if s["id"] == "games" for g in s["groups"]
                     if g["id"] == "games")
        assert games["entries"] == ["gamedev-skills", "godogen", "godot-ai", "unity",
                                    "android-sdk", "steamcmd"], signed
        code = next(g for s in cat["shelves"] if s["id"] == "secure" for g in s["groups"]
                    if g["id"] == "code")
        assert code["entries"][-1] == "burp-suite"
        cards = {c["id"]: c for c in cat["entries"]}
        for s in cat["shelves"]:
            for g in s["groups"]:
                flags = [bool(cards[i]["needs"]) for i in g["entries"]]
                assert flags == sorted(flags), (g["id"], g["entries"])
