# harness/ui/catalog_needs.py
# Purpose: What each catalog entry can't work without, in short plain words for its card's
#   amber "!" badge and View workflow's "Needs from you before it can run" box ("Needs from
#   you: a Steam account", "Needs from you: accept the Android SDK licence", "This computer
#   needs a GPU"), each with whether it is met now ("✓ Steam account connected") and what
#   Haskap holds back until it is ("Haskap won't start a plan that uses SteamCMD until this is
#   done."); the optional line of what one of its features needs, which is not a need of the
#   whole entry ("Messaging from your phone needs a Telegram bot, Discord bot or Slack app"),
#   with where that feature is once one is connected, and of which plans and keys can search the web for
#   an entry or one of Haskap's agents that searches through Haskap (search_need); and the catalog's order: entries with
#   no hard requirement first, then those with one, each part by GitHub stars, most first.
# Used by: harness.ui.entries_routes (card: "needs" and "feature_needs", drawn by
#   page/catalog.js; catalog: the order of every shelf and group), harness.ui.agents_page (a
#   guest's feature_needs, drawn by the same code), tests/ui/test_catalog_needs.py,
#   tests/ui/test_catalog_needs_ui.py.
#
# A hard requirement is one the entry's manifest declares it cannot work without: its own
# sign-in with its vendor when required (pack.account.required: Impeccable), an# account its main work needs (account_use required), a licence the person accepts before it is
# installed (install.accept: the Android SDK), a GPU it is refused without (compute.gpu
# "required" or sandbox.needs "gpu"), and a display, container or browser its sandbox needs that
# this computer can't give (the same needs that turn Install off, entries_routes._BLOCKING_NEEDS).
# The first three are what the person gives ("from you"); a GPU and the rest are what the
# computer needs, said so. What each holds back is what Haskap really does: a plan that uses an
# entry with a required sign-in or account not done does not start (harness.ui.plan_runs
# blockers: vendor_signins.blocker, accounts_missing), an entry whose licence is not accepted is
# not installed (harness.entries.install, licence_accept.require), a run that needs a GPU is
# refused where there is none (harness.entries.broker), and Install is off on a computer that
# can't give a sandbox need (entries_routes.install_block).
# A requirement once met still counts for the order: the entry stays among the ones with a
# requirement, its badge only turning quiet. An account one feature needs (a service's
# service_accounts: Hermes's gateway, any one of its bots) is an optional line, never a need,
# and does not count for the order. Pure: every status is handed in by the caller, so nothing
# here reads this computer, a key or the network.

from __future__ import annotations

from harness.ui.words import tr, tr_n

# The endings an account's or sign-in's name already has; any other is "<name> account".
_THING_ENDINGS = (" account", " bot", " app", " licence", " license", " folder")


# Names that start with a vowel letter but not a vowel sound ("a Unity account").
_A_BEFORE = ("uni", "use", "usa", "eu", "one")


# Returns: Whether ``name`` takes "an" in English rather than "a" ("an itch.io account").
def _an(name: str) -> bool:
    low = name.lower()
    return bool(low[:1] and low[:1] in "aeiou" and not low.startswith(_A_BEFORE))


# Returns: ``name`` with "a" or "an" before it ("a Unity account", "an itch.io account").
def _a(name: str) -> str:
    return tr("an {thing}", thing=name) if _an(name) else tr("a {thing}", thing=name)


# Returns: Whether an account's or sign-in's name is said as "<name> account" (_thing), or
#   already ends in one ("Pexels account").
def _is_account(name: str) -> bool:
    low = name.lower()
    return low.endswith(" account") or not low.endswith(_THING_ENDINGS)


# Returns: An account's name as a thing a person has: "Telegram bot", "Pexels account".
def _thing(name: str) -> str:
    return name if name.lower().endswith(_THING_ENDINGS) else tr("{name} account", name=name)


# Returns: "A", "A or B", "A, B or C".
def _or(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else tr("{list} or {last}", list=", ".join(xs[:-1]),
                                         last=xs[-1])


# Returns: ``s`` with its first letter in capitals ("A Steam account").
def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


# Returns: Every hard requirement of manifest ``m``, in the order its card shows them: [{"kind"
#   ("signin" | "account" | "licence" | "gpu" | "computer"), "from_you" (the person gives it:
#   a sign-in, an account, a licence accepted; a GPU or what the computer can't give is not),
#   "text" (the badge: "Needs from you: a Steam account", "This computer needs a GPU"), "thing"
#   (the row in View workflow's box: "A Steam account", "Accept the Android SDK licence"),
#   "met" (it is met now), "done" (met: "✓ Steam account connected"; "" for a kind that is
#   never met here), "until" (what Haskap holds back until it is met: "Haskap won't start a
#   plan that uses SteamCMD until this is done."), "account" (an account's id; account only)}];
#   [] for an entry that needs nothing.
#   signin: its card's own vendor sign-in (harness.entries.vendor_signins.card) or None;
#   licence: {"title", "accepted", "name" (whose it is)} of the licence it asks accepted, or None; accounts: its card's
#   accounts ({"id", "name", "connected", "required"}); cannot_give: the words of each need its
#   sandbox has that this computer can't give ("a virtual display"); gpu_here: whether this
#   computer has a GPU, for an entry that needs one.
def needs_of(m, *, signin: dict | None = None, licence: dict | None = None,
             accounts=(), cannot_give=(), gpu_here: bool = False) -> list[dict]:
    from harness.entries import needs

    plan = tr("Haskap won't start a plan that uses {name} until this is done.", name=m.name)
    out = []
    if signin and signin.get("required"):
        name = str(signin.get("name") or "")
        vendor = str(signin.get("vendor") or name)
        thing = _a(_thing(name))
        out.append({"kind": "signin", "from_you": True,
                    "text": tr("Needs from you: {thing}", thing=thing),
                    "thing": _cap(thing), "met": bool(signin.get("signed_in")),
                    "done": (tr("✓ {thing} connected", thing=_thing(name))
                             if _is_account(name)
                             else tr("✓ Signed in to {vendor}", vendor=vendor)),
                    "until": plan})
    for a in accounts or ():
        if not a.get("required"):
            continue
        thing = _thing(str(a.get("name") or a.get("id") or ""))
        out.append({"kind": "account", "from_you": True,
                    "text": tr("Needs from you: {thing}", thing=_a(thing)),
                    "thing": _cap(_a(thing)), "met": bool(a.get("connected")),
                    "done": tr("✓ {thing} connected", thing=thing), "until": plan,
                    "account": str(a.get("id") or "")})
    if licence is not None:
        # Its own, or the vendor program's it needs (Android Skills': Google's Android SDK's).
        whose = str(licence.get("name") or m.name)
        out.append({"kind": "licence", "from_you": True,
                    "text": tr("Needs from you: accept the {name} licence", name=whose),
                    "thing": tr("Accept the {name} licence", name=whose),
                    "met": bool(licence.get("accepted")),
                    "done": tr("✓ {name} licence accepted", name=whose),
                    "until": (tr("Haskap won't install {name} until its licence is accepted.",
                                 name=m.name)
                              if whose == m.name else
                              tr("Haskap won't install {name} until the {licence} licence is "
                                 "accepted.", name=m.name, licence=whose))})
    if needs.gpu_mode(m) == "required":
        out.append({"kind": "gpu", "from_you": False, "text": tr("This computer needs a GPU"),
                    "thing": tr("A GPU on this computer"), "met": bool(gpu_here),
                    "done": tr("✓ GPU found on this computer"),
                    "until": tr("Haskap runs {name} only where there is a GPU.", name=m.name)})
    for what in cannot_give or ():
        out.append({"kind": "computer", "from_you": False,
                    "text": tr("This computer needs {what}", what=what),
                    "thing": tr("{what} on this computer", what=_cap(what)), "met": False,
                    "done": "",
                    "until": tr("Install stays off on this computer until it can give this.")})
    return out


# Returns: The optional lines of what one feature of manifest ``m`` needs, never counted as a
#   need of the whole entry: [{"kind": "feature", "text" ("Messaging from your phone needs a
#   Telegram bot, Discord bot or Slack app"), "without" ("Hermes works without it"),
#   "accounts" (their ids), "met" (any one is connected, with who may use it), "done" ("✓
#   Messaging from your phone: Telegram bot connected"; "" when none is), "state" (where the
#   feature is, truthfully: "" when nothing is set up; one set up with nobody allowed yet says
#   so and that it starts once you choose who; once met, that it runs once the entry is
#   installed, that it is turned off in its Setup, or that Haskap starts it on its own, never
#   that it is running), "setup" (what its Setup
#   has to do next: "connect" a bot, "choose" who may use one, "turn_on" its service, or "")}],
#   one per service entry
#   point that runs once any one of its accounts is connected (service_accounts), built from
#   its manifest (service_does, service_accounts), then, for one that searches the web through
#   Haskap (network.search: haskap), its search's (search_need). accounts: its card's accounts
#   ({"id", "name", "connected", "needs_who"}); installed: the entry is installed here (a service
#   runs only for an installed entry, harness.entries.services.services); on: {entry point id:
#   whether the person left its service on (services.choice)}, on when not said; search: the
#   plans that can search (harness.entries.search_service.plans); paid: the API keys that can
#   (search_service.ways; None: not said).
def feature_needs_of(m, accounts=(), *, installed: bool = False, on: dict | None = None,
                     search=(), paid: dict | None = None) -> list[dict]:
    from harness.entries import accounts as known

    got = {a.get("id"): a for a in accounts or ()}
    short = m.name[:-len(" Agent")] if m.name.endswith(" Agent") and len(m.name) > 6 else m.name
    out = []
    for ep in m.entry_points:
        ids = [i for i in (getattr(ep, "service_accounts", ()) or ())]
        if not getattr(ep, "service", False) or not ids:
            continue
        names, connected, waiting = [], [], []
        for i in ids:
            a = got.get(i) or {}
            acc = known.ACCOUNTS.get(i)
            name = _thing(str(a.get("name") or (acc.name if acc else i)))
            names.append(name)
            if a.get("connected"):
                connected.append(name)
            elif a.get("needs_who"):
                waiting.append(name)
        does = (getattr(ep, "service_does", "") or "").strip() \
            or tr("Its {name}", name=getattr(ep, "service_name", "") or ep.id)
        off = installed and (on or {}).get(ep.id) is False
        if connected:
            state = (tr("It runs once {name} is installed.", name=short) if not installed
                     else tr("It is turned off in its Setup, so it isn't running.") if off
                     else tr("Haskap starts it on its own; its Setup says whether it is "
                             "answering."))
        elif waiting:
            state = tr_n(len(waiting),
                         "{names} is set up, but nobody is allowed to use it yet; it starts "
                         "once you choose who may.",
                         "{names} are set up, but nobody is allowed to use it yet; it starts "
                         "once you choose who may.", names=_cap(_or(waiting)))
        else:
            state = ""
        # (Past four, the first three and how many more: "a Telegram bot, Discord bot, Slack
        # app or one of 23 more".)
        listed = (_or(names) if len(names) <= 4
                  else tr("{names} or one of {n} more", names=", ".join(names[:3]),
                          n=len(names) - 3))
        out.append({"kind": "feature",
                    "text": tr("{what} needs {thing}", what=does, thing=_a(listed)),
                    "without": tr("{name} works without it", name=short), "accounts": ids,
                    "met": bool(connected), "state": state,
                    "setup": ("turn_on" if off else "") if connected
                    else "choose" if waiting else "connect",
                    "done": tr("✓ {what}: {names} connected", what=does,
                               names=", ".join(connected)) if connected else ""})
    if search and m.network.search == "haskap":
        out.append(search_need(short, search, required=m.network.search_required, paid=paid))
    return out


# Returns: The line of what web search through Haskap needs, as a feature need's
#   (feature_needs_of): {"kind": "feature", "text", "without" ("Hermes works without it"),
#   "accounts": [], "met" (a plan that can search is connected), "done" ("✓ Web search: Claude plan
#   connected"), "state": "", "setup" ("plan": connected in Settings, Models; "paid": Paid web
#   search there; "" once met), "bills" (a search now is billed to a key)}, with "optional": False
#   (and "the Researcher can't answer without it") for one that does nothing without search (``required``),
#   said without "Optional". The text, from the routes (``paid``, search_service.ways):
#   on a key            "Web search bills your OpenAI API key: $10 per 1,000 searches, plus tokens"
#   a key, off          "Web search needs a ChatGPT, Claude, Kimi Code or GLM Coding plan, or paid
#                       web search turned on (your OpenAI API key: $10 per 1,000 searches, plus
#                       tokens)"
#   neither             "Web search needs a ChatGPT, Claude, Kimi Code or GLM Coding plan, or paid
#                       web search on an Anthropic, GLM, Kimi, OpenAI or OpenRouter key"
#   name: what searches ("Hermes", "Researcher"); plans: search_service.plans.
def search_need(name: str, plans, *, required: bool = False, paid: dict | None = None) -> dict:
    connected = [p["name"] for p in plans if p.get("available")]
    paid = paid or {}
    key = paid.get("using") if not connected else None
    could = paid.get("could") if not connected and not paid.get("on") else None
    which = _or([p["name"] for p in plans])
    plan = tr("an {plans} plan", plans=which) if _an(which) else tr("a {plans} plan", plans=which)
    text = tr("Web search needs {plan}", plan=plan)
    setup = "" if connected else "plan"
    if key:
        text = tr("Web search bills your {name} key: {words}", name=key["name"],
                  words=key["words"])
        setup = "paid"
    elif could:
        text = tr("Web search needs {plan}, or paid web search turned on (your {name} key: "
                  "{words})", plan=plan, name=could["name"], words=could["words"])
        setup = "paid"
    elif paid.get("supported"):
        names = _or([n.removesuffix(" API") for n in paid["supported"]])
        keys = tr("an {names} key", names=names) if _an(names) else \
            tr("a {names} key", names=names)
        text = tr("Web search needs {plan}, or paid web search on {keys}", plan=plan, keys=keys)
    return {"kind": "feature", "text": text,
            "without": tr("{name} can't answer without it", name=name) if required
            else tr("{name} works without it", name=name),
            "accounts": [], "met": bool(connected), "state": "", "setup": setup,
            "bills": bool(key),
            "done": tr("✓ Web search: {plans} plan connected", plans=_or(connected))
            if connected else "",
            **({"optional": False} if required else {})}


# Returns: ``ids`` in the catalog's order: those with no hard requirement first, then those with
#   one (``needy``: {id: whether it has one, met or not}), each part by GitHub stars, most first,
#   one whose stars were not read last in its part (harness.entries.stars.order).
def order(ids, needy: dict) -> list[str]:
    from harness.entries import stars

    return sorted(stars.order(ids), key=lambda i: bool(needy.get(i)))
