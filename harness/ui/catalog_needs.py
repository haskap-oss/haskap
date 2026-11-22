# harness/ui/catalog_needs.py
# Purpose: What each catalog entry can't work without, in short plain words for its card's badge
#   and View workflow's Needs row ("Needs a Unity account", "Needs you to accept the Android SDK
#   licence", "Needs a GPU"), each with whether it is met now ("✓ Unity account connected"); the
#   quieter line of what one of its features needs, which is not a need of the whole entry
#   ("Messaging from your phone needs a Telegram bot, Discord bot or Slack app"); and the
#   catalog's order: entries with no hard requirement first, then those with one, each part by
#   GitHub stars, most first.
# Used by: harness.ui.entries_routes (card: "needs" and "feature_needs", drawn by
#   page/catalog.js; catalog: the order of every shelf and group), tests/ui/test_catalog_needs.py,
#   tests/ui/test_catalog_needs_ui.py.
#
# A hard requirement is one the entry's manifest declares it cannot work without: its own
# sign-in with its vendor when required (pack.account.required: Unity, SteamCMD, Burp Suite), an
# account its main work needs (account_use required), a licence the person accepts before it is
# installed (install.accept: the Android SDK), a GPU it is refused without (compute.gpu
# "required" or sandbox.needs "gpu"), and a display, container or browser its sandbox needs that
# this computer can't give (the same needs that turn Install off, entries_routes._BLOCKING_NEEDS).
# A requirement once met still counts for the order: the entry stays among the ones with a
# requirement, its badge only turning quiet. An account one feature needs (a service's
# service_accounts: Hermes's gateway, any one of its bots) is a feature line, never a need,
# and does not count for the order. Pure: every status is handed in by the caller, so nothing
# here reads this computer, a key or the network.

from __future__ import annotations

# The endings an account's or sign-in's name already has; any other is "<name> account".
_THING_ENDINGS = (" account", " bot", " app", " licence", " license")


# Names that start with a vowel letter but not a vowel sound ("a Unity account").
_A_BEFORE = ("uni", "use", "usa", "eu", "one")


# Returns: ``name`` with "a" or "an" before it ("a Unity account", "an itch.io account").
def _a(name: str) -> str:
    low = name.lower()
    return ("an " if low[:1] and low[:1] in "aeiou" and not low.startswith(_A_BEFORE) else "a ") + name


# Returns: An account's name as a thing a person has: "Telegram bot", "Pexels account".
def _thing(name: str) -> str:
    return name if name.lower().endswith(_THING_ENDINGS) else f"{name} account"


# Returns: "A", "A or B", "A, B or C".
def _or(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " or " + xs[-1]


# Returns: Every hard requirement of manifest ``m``, in the order its card shows them: [{"kind"
#   ("signin" | "account" | "licence" | "gpu" | "computer"), "text" (unmet: "Needs a Unity
#   account"), "met" (it is met now), "done" (met: "✓ Unity account connected"; "" for a kind
#   that is never met here)}]; [] for an entry that needs nothing.
#   signin: its card's own vendor sign-in (harness.entries.vendor_signins.card) or None;
#   licence: {"title", "accepted"} of the licence it asks accepted, or None; accounts: its card's
#   accounts ({"id", "name", "connected", "required"}); cannot_give: the words of each need its
#   sandbox has that this computer can't give ("a virtual display"); gpu_here: whether this
#   computer has a GPU, for an entry that needs one.
def needs_of(m, *, signin: dict | None = None, licence: dict | None = None,
             accounts=(), cannot_give=(), gpu_here: bool = False) -> list[dict]:
    from harness.entries import needs

    out = []
    if signin and signin.get("required"):
        name = str(signin.get("name") or "")
        vendor = str(signin.get("vendor") or name)
        met = bool(signin.get("signed_in"))
        out.append({"kind": "signin", "text": f"Needs {_a(_thing(name))}", "met": met,
                    "done": (f"✓ {_thing(name)} connected"
                             if _thing(name).lower().endswith(" account")
                             else f"✓ Signed in to {vendor}")})
    for a in accounts or ():
        if not a.get("required"):
            continue
        thing = _thing(str(a.get("name") or a.get("id") or ""))
        out.append({"kind": "account", "text": f"Needs {_a(thing)}",
                    "met": bool(a.get("connected")), "done": f"✓ {thing} connected"})
    if licence is not None:
        out.append({"kind": "licence", "text": f"Needs you to accept the {m.name} licence",
                    "met": bool(licence.get("accepted")),
                    "done": f"✓ {m.name} licence accepted"})
    if needs.gpu_mode(m) == "required":
        out.append({"kind": "gpu", "text": "Needs a GPU", "met": bool(gpu_here),
                    "done": "✓ GPU found on this computer"})
    for what in cannot_give or ():
        out.append({"kind": "computer", "text": f"Needs {what}", "met": False, "done": ""})
    return out


# Returns: The quiet lines of what one feature of manifest ``m`` needs, never counted as a need of
#   the whole entry: [{"kind": "feature", "text" ("Messaging from your phone needs a Telegram
#   bot, Discord bot or Slack app"), "accounts" (their ids), "met" (any one is connected),
#   "done" ("✓ Messaging from your phone: Telegram bot connected")}], one per service entry
#   point that runs once any one of its accounts is connected (service_accounts). accounts:
#   its card's accounts ({"id", "name", "connected"}).
def feature_needs_of(m, accounts=()) -> list[dict]:
    from harness.entries import accounts as known

    got = {a.get("id"): a for a in accounts or ()}
    out = []
    for ep in m.entry_points:
        ids = [i for i in (getattr(ep, "service_accounts", ()) or ())]
        if not getattr(ep, "service", False) or not ids:
            continue
        names, connected = [], []
        for i in ids:
            a = got.get(i) or {}
            acc = known.ACCOUNTS.get(i)
            name = _thing(str(a.get("name") or (acc.name if acc else i)))
            names.append(name)
            if a.get("connected"):
                connected.append(name)
        does = (getattr(ep, "service_does", "") or "").strip() \
            or f"Its {getattr(ep, 'service_name', '') or ep.id}"
        out.append({"kind": "feature", "text": f"{does} needs {_a(_or(names))}",
                    "accounts": ids, "met": bool(connected),
                    "done": f"✓ {does}: {', '.join(connected)} connected" if connected else ""})
    return out


# Returns: ``ids`` in the catalog's order: those with no hard requirement first, then those with
#   one (``needy``: {id: whether it has one, met or not}), each part by GitHub stars, most first,
#   one whose stars were not read last in its part (harness.entries.stars.order).
def order(ids, needy: dict) -> list[str]:
    from harness.entries import stars

    return sorted(stars.order(ids), key=lambda i: bool(needy.get(i)))
