# tests/ui/test_catalog_needs.py
# Purpose: Checks what the catalog says an entry can't work without and the catalog's order
#   (harness.ui.catalog_needs, harness.ui.entries_routes card and catalog): a "Needs from you:
#   ..." for each kind of hard requirement the person gives (a required vendor sign-in: a stand-in,
#   Steam, Burp Suite; a required account; a licence to accept: the Android SDK) and "This
#   computer needs ..." for what the computer needs (a GPU; a sandbox need this computer can't
#   give), each turning into a quiet "✓ ..." once met, with what Haskap truly holds back until it
#   is (a plan that uses it does not start; it is not installed; it runs only where there is a
#   GPU; Install stays off); an optional sign-in (Impeccable) and an optional account are no
#   need; one feature's need (Hermes's gateway: any one bot) is an optional line that never
#   counts, saying where the feature is (nobody allowed yet, turned off, or started on its own,
#   never that it is running); Install off on another platform names no platform list and no
#   card says where an entry runs; and in every group the entries that need nothing come first
#   by stars, then those with a requirement by stars, even when one has more stars.
#   Hermetic: what is installed, signed in, connected or accepted, the stars and this computer's
#   platform, display, container and GPU are all stand-ins; nothing reads this computer or a key.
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
    search_service,
    services,
    stars,
    vendor_signins,
)
from harness.ui import catalog_needs, entries_routes


# Nothing installed, signed in, accepted or connected, every platform and need given here, and
# no GPU, whatever this computer has: each test turns on only what it checks.
@pytest.fixture
def world(monkeypatch, tmp_path):
    state = {"signed_in": set(), "accepted": set(), "cannot": {}, "gpu": False,
             "installed": False, "searching": set()}
    monkeypatch.setattr(install_queue, "state_of", lambda e: {
        "installed": state["installed"], "state": "not_installed",
        "size": {"words": "about 1 GB"}, "job": None})
    monkeypatch.setattr(install, "installed", lambda e: None)
    monkeypatch.setattr(install, "removable", lambda e: False)
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(vendor_signins, "signed_in",
                        lambda account, where: where.name in state["signed_in"])
    monkeypatch.setattr(vendor_signins, "root", lambda: tmp_path / "entry-accounts")
    monkeypatch.setattr(licence_accept, "accepted", lambda e: e.manifest.id in state["accepted"])
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    monkeypatch.setattr(services, "_settings_doc", lambda: state.get("services_doc", {}))

    def blocks(need):
        if need == "gpu":
            return "" if state["gpu"] else "has no GPU"
        return state["cannot"].get(need, "")

    monkeypatch.setattr(entries_routes, "_need_blocks", blocks)
    monkeypatch.setattr(search_service, "plans", lambda rts=None: [
        {"name": n, "available": n in state["searching"]}
        for n in ("ChatGPT", "Claude", "Kimi Code", "GLM Coding", "GitHub Copilot")])
    monkeypatch.setattr(entries_routes, "support_of", lambda m: [])
    monkeypatch.setattr(entries_routes, "images_of", lambda m: None)
    return state


def _needs(entry_id):
    return entries_routes.card(registry.get(entry_id))["needs"]


# A required vendor sign-in is a "Needs from you: ..." in plain words, holding back a plan that
# uses it; once the vendor's marker says signed in it is a quiet "✓ ...", still a need. An
# optional one (Impeccable) is none.
def test_a_required_sign_in_says_so_until_signed_in(world, monkeypatch):
    from tests.support import vendor_standin as vs

    vs.listed(monkeypatch)
    assert _needs(vs.ID) == [{
        "kind": "signin", "from_you": True, "text": "Needs from you: an Example account",
        "thing": "An Example account", "met": False, "done": "✓ Example account connected",
        "until": "Haskap won't start a plan that uses Example Vendor until this is done."}]
    world["signed_in"].add(vs.ID)
    (n,) = _needs(vs.ID)
    assert n["met"] and n["done"] == "✓ Example account connected"
    assert _needs("impeccable") == []


# What the box says is held back is what Haskap really does: a plan with a step whose required
# sign-in is not done does not start (harness.ui.plan_runs: vendor_signins.blocker).
def test_the_sign_in_line_matches_the_plan_blocker(world):
    from tests.support import vendor_standin as vs

    e = vs.entry()
    assert vendor_signins.blocker(e) == "Sign in to Example first."
    world["signed_in"].add(vs.ID)
    assert vendor_signins.blocker(e) == ""


# A licence to accept before it is installed: said until accepted, then quiet. Android Skills'
# is the Android SDK's (the vendor program it needs), said as that program's.
def test_a_licence_to_accept(world):
    (n,) = _needs("android-skills")
    assert n == {"kind": "licence", "from_you": True,
                 "text": "Needs from you: accept the Android SDK licence",
                 "thing": "Accept the Android SDK licence", "met": False,
                 "done": "✓ Android SDK licence accepted",
                 "until": ("Haskap won't install Android Skills until the Android SDK licence "
                           "is accepted.")}
    world["accepted"].add("android-sdk")
    assert _needs("android-skills")[0]["met"] is True
    # Under the id it replaced, the same card.
    assert _needs("android-sdk")[0]["met"] is True


# A required account (account_use required) is a need, met once connected; an optional one is
# none. A GPU it is refused without is what the computer needs ("This computer needs a GPU",
# not "from you"), met where this computer has one; a GPU it only uses when there is one is no
# need.
def test_a_required_account_and_a_gpu():
    m = SimpleNamespace(name="Stand-in", compute=SimpleNamespace(gpu="required"),
                        sandbox=SimpleNamespace(needs=()))
    accts = [{"id": "pexels", "name": "Pexels", "connected": False, "required": True},
             {"id": "telegram", "name": "Telegram bot", "connected": False, "required": True},
             {"id": "fal", "name": "fal.ai", "connected": False, "required": False}]
    got = catalog_needs.needs_of(m, accounts=accts)
    assert [(n["kind"], n["text"], n["from_you"]) for n in got] == [
        ("account", "Needs from you: a Pexels account", True),
        ("account", "Needs from you: a Telegram bot", True),
        ("gpu", "This computer needs a GPU", False)]
    assert got[0]["account"] == "pexels" and got[0]["thing"] == "A Pexels account"
    assert got[0]["until"] == "Haskap won't start a plan that uses Stand-in until this is done."
    assert got[2]["until"] == "Haskap runs Stand-in only where there is a GPU."
    accts[0]["connected"] = True
    got = catalog_needs.needs_of(m, accounts=accts, gpu_here=True)
    assert got[0]["met"] and got[0]["done"] == "✓ Pexels account connected"
    assert got[2]["met"] and got[2]["done"].startswith("✓ GPU")
    by_need = SimpleNamespace(name="X", compute=SimpleNamespace(gpu="none"),
                              sandbox=SimpleNamespace(needs=("gpu",)))
    assert [n["text"] for n in catalog_needs.needs_of(by_need)] == ["This computer needs a GPU"]
    optional = SimpleNamespace(name="X", compute=SimpleNamespace(gpu="optional"),
                               sandbox=SimpleNamespace(needs=()))
    assert catalog_needs.needs_of(optional) == []
    assert catalog_needs._a("itch.io account") == "an itch.io account"


# An entry that runs only on a machine (compute.local false: ARTEX, whose appliance needs a
# machine's own real Docker) says "Needs from you: a machine with Docker", as every other need
# is said, met once a machine it can run on is added. An
# entry that also runs on this computer shows no such badge.
def test_a_machine_only_entry_says_it_runs_on_a_machine():
    m = SimpleNamespace(name="Stand-in",
                        compute=SimpleNamespace(local=False, machine=True, gpu="none"),
                        sandbox=SimpleNamespace(needs=("machine-appliance",)))
    (n,) = catalog_needs.needs_of(m)
    assert n == {"kind": "machine", "from_you": True,
                 "text": "Needs from you: a machine with Docker",
                 "thing": "A machine you add, with Docker", "met": False,
                 "done": "✓ Machine ready",
                 "until": ("Haskap runs Stand-in on a disposable machine you add in Settings, "
                           "Machines.")}
    met = catalog_needs.needs_of(m, machine_ready=True)[0]
    assert met["met"] is True and met["done"] == "✓ Machine ready"
    both = SimpleNamespace(name="X",
                           compute=SimpleNamespace(local=True, machine=True, gpu="none"),
                           sandbox=SimpleNamespace(needs=()))
    assert catalog_needs.needs_of(both) == []


# The catalog card marks the real ARTEX entry as running on a machine, met once one is ready: the
# card wires machine_ready from the machines (placement.any_ready) only for such an entry.
def test_the_catalog_card_marks_artex_runs_on_a_machine(world, monkeypatch):
    from harness.machines import placement

    monkeypatch.setattr(placement, "any_ready", lambda: "no machine is added")
    (n,) = [x for x in _needs("artex") if x["kind"] == "machine"]
    assert n["text"] == "Needs from you: a machine with Docker" and n["from_you"] is True and not n["met"]
    monkeypatch.setattr(placement, "any_ready", lambda: "")
    (n,) = [x for x in _needs("artex") if x["kind"] == "machine"]
    assert n["met"] is True


# A display, container or browser its sandbox needs that this computer can't give is what the
# computer needs, beside Install's own reason; on a computer that gives it, it is none. On a
# computer of another platform only Install's reason says so, naming no platform list, and no
# card says where an entry runs.
def test_a_sandbox_need_this_computer_cannot_give(world, monkeypatch):
    needy = registry.get("godogen")
    assert "display" in needy.manifest.sandbox.needs
    assert all(n["kind"] != "computer" for n in _needs("godogen"))
    world["cannot"]["display"] = "needs a virtual display (Xvfb is not installed)"
    got = [n for n in _needs("godogen") if n["kind"] == "computer"]
    assert got == [{"kind": "computer", "from_you": False,
                    "text": "This computer needs a virtual display",
                    "thing": "A virtual display on this computer", "met": False, "done": "",
                    "until": "Install stays off on this computer until it can give this."}]
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    assert entries_routes.install_block(needy.manifest) == {
        "install_block": "Not available on Mac (Apple silicon) yet",
        "install_block_why": "Haskap can't run Godogen on Mac (Apple silicon) yet."}
    card = entries_routes.card(needy)
    assert all(n["kind"] != "computer" for n in card["needs"]), card["needs"]
    assert "runs_on" not in card and "Runs on" not in card["install_block"]


# Hermes's bots are needed by its gateway only: an optional line built from its manifest
# (service_does, service_accounts), never a need of the entry. A bot set up with nobody allowed
# yet is said so (its gateway doesn't run without who may use it); once one is connected the
# line says which, and where the gateway is: it runs once Hermes is installed, it is turned off
# in Setup, or Haskap starts it on its own; never that it is running.
def test_a_feature_need_is_an_optional_line_not_a_need(world):
    hermes = registry.get("hermes-agent")
    c = entries_routes.card(hermes)
    assert c["needs"] == []
    assert c["feature_needs"] == [{
        "kind": "feature", "accounts": list(next(
                p for p in hermes.manifest.entry_points if p.service_accounts).service_accounts),
        "met": False, "done": "",
        "text": "Messaging from your phone needs a Telegram bot, Discord bot, Slack app or one "
                "of 23 more",
        "without": "Hermes works without it", "state": "", "setup": "connect"}, {
        "kind": "feature", "accounts": [], "met": False, "done": "", "state": "", "setup": "plan",
        "bills": False,
        "text": ("Web search needs a ChatGPT, Claude, Kimi Code, GLM Coding or GitHub Copilot plan, or paid web "
                 "search on an Anthropic, GLM, Kimi, OpenAI or OpenRouter key"),
        "without": "Hermes works without it"}]
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": "stand-in-0000"})
    f = entries_routes.card(hermes)["feature_needs"][0]
    assert not f["met"] and f["setup"] == "choose" and f["state"] == (
        "Telegram bot is set up, but nobody is allowed to use it yet; it starts once you choose "
        "who may.")
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": "stand-in-0000",
                               "TELEGRAM_ALLOWED_USERS": "12345"})
    f = entries_routes.card(hermes)["feature_needs"][0]
    assert f["met"] and f["done"] == "✓ Messaging from your phone: Telegram bot connected"
    assert f["state"] == "It runs once Hermes is installed." and f["setup"] == ""
    world["installed"] = True
    f = entries_routes.card(hermes)["feature_needs"][0]
    assert f["state"] == "Haskap starts it on its own; its Setup says whether it is answering."
    assert "running" not in f["state"] and f["setup"] == ""
    point = next(p for p in hermes.manifest.entry_points if getattr(p, "service", False))
    world["services_doc"] = {"services": {services._key("hermes-agent", point.id): {"on": False}}}
    f = entries_routes.card(hermes)["feature_needs"][0]
    assert f["state"] == "It is turned off in its Setup, so it isn't running."
    assert f["setup"] == "turn_on"


# What searches the web through Haskap (network.search: haskap), and nothing else, says which plans
# and keys can search, from the search routes themselves; met once one is connected, saying which. Vane,
# which does nothing without search, says so and is not called optional; it is no hard need.
def test_what_searches_says_which_plans_can(world):
    line = ("Web search needs a ChatGPT, Claude, Kimi Code, GLM Coding or GitHub Copilot plan, or paid web search "
            "on an Anthropic, GLM, Kimi, OpenAI or OpenRouter key")
    for i, e in registry.entries().items():
        found = [f for f in entries_routes.card(e)["feature_needs"] if "Web search" in f["text"]]
        assert bool(found) == (e.manifest.network.search == "haskap"), i
        if found:
            assert found[0]["text"] == line and found[0]["setup"] == "plan", i
            assert found[0].get("optional") is not False, i
    gptr = entries_routes.card(registry.get("gpt-researcher"))
    assert gptr["feature_needs"][0]["without"] == "GPT Researcher works without it"
    assert gptr["needs"] == []
    world["searching"] |= {"Claude", "GLM Coding"}
    [f] = entries_routes.card(registry.get("gpt-researcher"))["feature_needs"]
    assert f["met"] and f["setup"] == "search" and f["state"] == ""
    assert f["done"] == "✓ Web search: uses your Claude or GLM Coding plan"


# The plans that can search are the search routes' own (harness.providers.search.routes), each by
# its plan's name; one counts only while it is connected and can search, and connections that
# cannot be read count as none.
def test_the_plans_that_can_search_are_the_search_routes(monkeypatch):
    from harness.providers import accounts as connections
    from harness.providers import plan_names
    from harness.providers.search import routes

    none = search_service.plans({})
    assert [p["name"] for p in none] == [plan_names.PROVIDER[c] for c in routes.SUBSCRIPTION_ROUTES]
    assert not any(p["available"] for p in none)
    monkeypatch.setattr(routes, "SUBSCRIPTION_ROUTES", (routes.CLAUDE,))
    monkeypatch.setattr(routes, "route_for", lambda c, rts=None: SimpleNamespace(
        available=c == routes.CLAUDE))
    assert search_service.plans({}) == [{"name": "Claude", "available": True}]

    def unreadable():
        raise OSError("unreadable")

    monkeypatch.setattr(connections, "routes", unreadable)
    assert search_service.plans() == [{"name": "Claude", "available": False}]


# The order: no requirement first by stars, then those with one by stars, a met one too; those
# whose stars were not read last in their part.
def test_order_puts_requirements_last(monkeypatch):
    counts = {"a": 50, "b": 9000, "c": 400, "d": None, "e": 70}
    monkeypatch.setattr(stars, "count", counts.get)
    needy = {"b": True, "e": True}
    assert catalog_needs.order(["a", "b", "c", "d", "e"], needy) == ["c", "a", "d", "b", "e"]


# On the real catalog (with the stand-in of a required sign-in): in the Games group Android Skills
# has more stars than Game Dev Skills yet comes after every entry that needs nothing, with the
# stand-in and SteamCMD, signed in or not.
def test_the_catalog_orders_each_group(world, monkeypatch):
    from tests.support import vendor_standin as vs

    vs.listed(monkeypatch)
    counts = {"gamedev-skills": 9_000, "godogen": 7_000, "godot-ai": 3_000, vs.ID: 90_000,
              "android-skills": 50_000}
    monkeypatch.setattr(stars, "count", lambda i: counts.get(i, 100))
    for signed in (False, True):
        if signed:
            world["signed_in"].add(vs.ID)
        cat = entries_routes.catalog()
        games = next(g for s in cat["shelves"] if s["id"] == "games" for g in s["groups"]
                     if g["id"] == "games")
        # (SteamCMD, the Unity CLI and Unreal Engine, each needing its vendor's terms or the
        # person's own install, after every entry that needs nothing.)
        assert games["entries"] == ["gamedev-skills", "godogen", "godot-ai",
                                    "claude-code-game-studios", vs.ID, "android-skills",
                                    "steamcmd", "unity-cli", "unreal-engine"], signed
        cards = {c["id"]: c for c in cat["entries"]}
        for s in cat["shelves"]:
            for g in s["groups"]:
                flags = [bool(cards[i]["needs"]) for i in g["entries"]]
                assert flags == sorted(flags), (g["id"], g["entries"])
