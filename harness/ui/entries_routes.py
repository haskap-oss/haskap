# harness/ui/entries_routes.py
# Purpose: The API of the catalog pages, Settings > Approval and the run page's Results viewers:
#   the catalog home ("What do you want to do?") by its hand-picked shelves, each entry's page
#   with where it works and the compute it can run on, its graph, the approval mode, and a
#   run's results and files.
# Used by: harness.ui.server (Handler.do_GET and _do_post hand these paths here first, after
#   the owner's session was checked).
#
# Read only, except three writes a person asks for, each made by the module that owns it: the
# approval mode (harness.runtime.approval_settings.save), installing an entry (Install on its
# card: harness.entries.install_queue, one at a time, with the one installer, after this
# computer's free space was checked against its size) and uninstalling one (Uninstall:
# install_queue.uninstall, refused while a running run uses it, runs_using; only its own
# installation folder is removed, by harness.entries.install). Everything about an entry comes from its
# checked, pinned manifest (harness.entries.registry) and the support rules
# (harness.entries.support), the same ones a run is refused by, so the page never says an
# entry works where a run would be refused: each card says why Install is off on this computer
# before it is pressed (install_block; where an entry runs is not listed, as adapters are to
# make entries work on every major system), one "Works best with" line (works_best), what it
# can't work without (needs: a required sign-in, account, licence, GPU, or a need this computer
# can't give, harness.ui.catalog_needs), with the catalog's entries that need nothing first,
# and what one of its features needs (feature_needs). Nothing here starts a run or calls a model: Haskap starts every run from its
# conversation (harness.ui.plan_runs); a host run's page is harness.ui.host_runs (its paths
# are handed there first).
#
# GET  /api/catalog                    the shelves and every entry, with its support
# GET  /api/catalog/<entry id>         one entry's page
# GET  /api/catalog/<entry id>/graph[?entry_point=<id>]   its graph (its own steps, drawn)
# GET  /api/catalog/installs           the installs asked for in this process, by entry
# POST /api/catalog/<entry id>/install  queues its installation (202 its job; 409 no room, or
#                                       an entry this computer cannot run: install_block)
# POST /api/catalog/<entry id>/uninstall  removes its installation (200; 409 refused, said why)
# POST /api/catalog/leftovers/<id>/remove  removes what is left installed of an entry the catalog
#                                       no longer has (install_queue.remove_leftover,
#                                       harness.entries.leftovers; 404 it left nothing, 409 refused)
# GET  /api/request-limit              Settings > Models: model requests per run, for every entry
# POST /api/request-limit {entry, value, confirm}  saves it, or one entry's ("" for every entry)
# GET  /api/plan-steps                 Settings > Models: how many steps may work on a plan at once
# POST /api/plan-steps {value}         saves it
# GET  /api/approval-mode              Settings > Approval
# POST /api/approval-mode {mode}       saves it
# GET  /api/run/<id>/results           what the run's entries produced, with each viewer
# GET  /api/run/<id>/result?n=<i>      one result's file (digest checked)
# GET  /api/run/<id>/result-slides?n=<i>         a deck's slides, drawn by Haskap's preview
# GET  /api/run/<id>/result-slide?n=<i>&s=<k>    one slide's picture
# POST /api/run/<id>/result-frame {n}  a short-lived address for a web or game build's frame
# POST /api/run/<id>/preview {step, port}  opens an entry's live preview on that port of this
#   computer for this browser (harness.ui.previews): a short-lived address
# POST /api/run/<id>/preview/close {port}  closes it
#   (<id> a run, or a host run started from the catalog)

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

from harness.entries import tiers
from harness.entries.tiers import risk_tier
from harness.runtime import language, once
from harness.runtime.language import shown
from harness.ui.words import N_, catalog_text, tr, tr_known, tr_n, translator

# Each kind of connection, in the person's words.
CONNECTION_WORDS = {"api_key": N_("API key"), "openrouter": N_("OpenRouter"), "local": N_("Local model"),
                    "claude_sub": N_("Claude plan"), "chatgpt_sub": N_("ChatGPT plan"),
                    "kimi_sub": N_("Kimi Code plan"), "glm_sub": N_("GLM Coding Plan"),
                    "copilot_sub": N_("GitHub Copilot plan"),
                    "antigravity_sub": N_("Antigravity sign-in")}
# How an entry's requests reach a connection, by its route there.
ROUTE_WORDS = {"proxy": N_("Through Haskap's model proxy, counted against your limits"),
               "native": N_("As the plan's own client"),
               "rehost": N_("Re-hosted: answered by the plan's own client, with this entry's tools"),
               "translated": (N_("Translated by Haskap's proxy into Chat Completions, which that "
                              "connection speaks")),
               "unsupported": N_("Does not work on this connection")}
# What each control is, and how each way of delivering it reads.
CONTROL_WORDS = {
    "pause": (N_("Pause and stop"), {
        "proxy-hold-and-stop": N_("Its model requests are held and the whole sandbox is stopped.")}),
    "resume": (N_("Resume"), {"restart": N_("It starts again from a clean copy of the work."),
                          "session": N_("It continues its own session.")}),
    "search": (N_("Web search"), {"blocked": N_("It has no web search."),
                              "recorded": N_("Every search it makes is recorded in the run's "
                                          "Activity with its query and results. There is no "
                                          "search limit.")}),
    "risky_commands": (N_("Haskap's command check"), {
        "hooks": N_("Every command is checked before it runs, through its own hooks."),
        "environment-shim": N_("Every command is checked before it runs, through the command layer "
                            "it is set up to use."),
        "execve-audit": N_("Every program it starts is checked by the system."),
        "no-commands": N_("It runs no commands.")}),
    "result_checks": (N_("Checks on results"), {
        "by-output-kind": N_("What it made is checked by what kind of result it is.")}),
    "approval": (N_("Your approval"), {
        "settings-mode": N_("Your approval mode, chosen by the send button, decides; real-world "
                         "actions always ask.")}),
    "credit": (N_("Credit"), {"graph-node": N_("The project, its pinned version and licence are shown "
                                        "on the run's graph.")}),
}
# Risk tiers in words (harness.entries.tiers: the word first, "Low" ... "Very high").
RISK_WORDS = tiers.RISK_WORDS
# An aside in a risk reason, left out under View workflow's Risk row: "(network.hosts)", "(lhci
# upload is never run)".
_ASIDE = re.compile(r"\s*\([^()]*\)")
# View workflow says under its Risk row at most RISK_SENTENCES sentences and, past the tier's
# sentence and the first reason, no more than RISK_CHARS characters; a sentence longer than
# RISK_LONG is cut at its first semicolon.
RISK_SENTENCES, RISK_CHARS, RISK_LONG = 3, 340, 180


# Returns: What View workflow says under its Risk row's word: tier ``tier``'s sentence without
#   its leading word ("It works only in its sandbox on your files."), then ``reasons`` (the
#   manifest's risk.reasons) as plain sentences, trimmed (RISK_SENTENCES, RISK_CHARS,
#   RISK_LONG) and without their asides (_ASIDE). Low's sentence is left out when the first
#   reason already says the sandbox it works in.
def risk_about(tier: str, reasons) -> str:
    # (In the person's language: the tier's sentence, and each reason from the catalog's own
    # words, harness.ui.words.catalog_text.)
    said = re.split(r"[:：]", tr_known(RISK_WORDS.get(tier, RISK_WORDS["R3"])), maxsplit=1)[-1]
    said = said.strip()
    reasons = list(reasons or ())
    # (Low's sentence is that it works only in its sandbox: a first reason that says so already,
    # more exactly, "Works in its sandbox on a copy of your project: ...", leaves it out.)
    first = re.split(r"[:;]", str(reasons[0]), maxsplit=1)[0].lower() if reasons else ""
    out = [] if tier == "R0" and "sandbox" in first else [said[:1].upper() + said[1:]]
    for r in reasons:
        text, was = catalog_text(r), None
        while text != was:     # an aside inside an aside: "(AIDE exec()s each script ...)"
            text, was = _ASIDE.sub("", text), text
        text = text.strip()
        for part in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text):
            part = part.strip().rstrip(".!?")
            if len(part) > RISK_LONG and ";" in part:
                part = part.split(";", 1)[0].rstrip()
            if not part:
                continue
            part = part[:1].upper() + part[1:] + "."
            if len(out) >= RISK_SENTENCES or (
                    len(out) >= 2 and len(" ".join(out)) + len(part) > RISK_CHARS):
                return " ".join(out)
            out.append(part)
    return " ".join(out)

_ENTRY = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_RUN = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


# What was last made of each manifest, by what it is ("card", "support"): the manifest, what the person
# had then (their language, connections, installations: whatever it is made from beside the manifest), and it.
_MADE: dict[tuple[str, str], tuple] = {}


# Returns: ``make()``, or what it last made for ``m`` while ``m`` and all it is made from, ``had``, are the
#   same. What is made is not changed by who is given it.
def _made(what: str, m, had, make):
    now = (once.of(language.current), had)
    kept = _MADE.get((what, m.id))
    if kept is not None and kept[0] is m and kept[1] == now:
        return kept[2]
    made = make()
    if len(_MADE) > 1024:
        _MADE.clear()
    _MADE[(what, m.id)] = (m, now, made)
    return made


# Returns: Every listed entry that loads, by id, and {id: why} for each that does not: one
#   broken manifest does not hide the rest.
def _entries() -> tuple[dict, dict]:
    from harness.entries import registry

    try:
        return registry.entries(), {}
    except ValueError:
        pass
    good, bad = {}, {}
    try:
        ids = registry.listed()
    except ValueError as exc:
        return {}, {"index": str(exc)}
    for i in ids:
        try:
            good[i] = registry.load_one(i)
        except ValueError as exc:
            bad[i] = str(exc)
    return good, bad


# Returns: Those of ``ids`` that are listed entries which load, by id, and {id: why} for each that does not; of the
#   person's custom entries those that may be used now (harness.custom_entries.registry.add_to). No other entry of the
#   catalog is read: reading all of it takes a slow computer seconds.
def entries_of(ids) -> tuple[dict, dict]:
    from harness.custom_entries import registry as custom_registry
    from harness.entries import registry

    ids = list(dict.fromkeys(str(i) for i in ids if i))
    good, bad = {}, {}
    for i in ids:
        if custom_registry.is_custom(i):
            continue
        try:
            e = registry.get(i)
        except ValueError as exc:
            bad[i] = str(exc)
            continue
        if e is not None and e.id == i:       # (Never the one that replaced it.)
            good[i] = e
    custom_registry.add_to(good, bad, ids)
    return good, bad


# Returns: How m's model requests are made: its manifest's protocol, "none" for an entry that
#   calls no model, or "host" for a skill pack (its host agent's requests).
def _protocol(m) -> str:
    return m.models.protocol if m.models is not None else "host"


# The provider route a run on each kind of connection searches from (an API key's, a
# local model's and OpenRouter's have no search of their own, so Settings' fallback or a
# connected plan serves them: harness.entries.search_service.route_for).
SEARCH_ROUTE = {"api_key": "anthropic", "openrouter": "openrouter", "local": "local",
                "claude_sub": "claude-code", "chatgpt_sub": "chatgpt", "kimi_sub": "kimi-code",
                "glm_sub": "glm-coding", "copilot_sub": "copilot",
                "antigravity_sub": "antigravity"}


# Returns: What a search for a run on provider route ``route`` goes through (search_service.route_for).
def _search_route(rts, route: str):
    from harness.entries import search_service

    return search_service.route_for(route, rts)


# Returns: What web search can go through now (search_service.ways).
def _search_ways() -> dict:
    from harness.entries import search_service
    from harness.providers import accounts

    try:
        rts = once.of(accounts.routes)
    except Exception:  # noqa: BLE001 - ways says so
        rts = None
    return search_service.ways(rts)


# Returns: Whether entry m can search the web on connection kind c now, and how, or None for
#   an entry that does not search: {"works", "how"}. Haskap's search service (network.search:
#   haskap) works where a search connection can be used for that connection's runs; the
#   provider's own search (network.hosted_search) only on an API key. Either way every search
#   is recorded in the run's Activity, with no search limit.
def search_of(m, c: str, rts=None) -> dict | None:
    net = m.network
    if net.search == "none" and not net.hosted_search:
        return None
    ways, why = [], ""
    if net.search == "haskap":
        try:
            r, why = once.about(_search_route, rts, SEARCH_ROUTE.get(c, "anthropic"))
        except Exception:  # noqa: BLE001 - unreadable connections: no search said
            r, why = None, "Haskap could not read your connections"
        if r is not None:
            ways.append(f"through Haskap's search on {r.name}")
    if net.hosted_search and c == "api_key":
        ways.append("with the provider's own web search (OpenAI, Anthropic)")
    if not ways:
        return {"works": False, "how": (why[:1].upper() + why[1:]) if why
                else "No web search on this connection"}
    return {"works": True, "how": "Searches " + " or ".join(ways)
            + ", each search recorded"}


# Returns: Whether entry m's images can be made now and who pays for them, or None for an entry
#   that makes none (network.images): {"works", "how"}, "how" naming the connection that pays
#   (harness.runtime.images), or what to connect when none can.
def images_of(m) -> dict | None:
    from harness.runtime import images

    if not getattr(getattr(m, "network", None), "images", False):
        return None
    try:
        route = once.of(images.connected_payer)
    except Exception:  # noqa: BLE001 - unreadable connections: what to connect is said
        route = ""
    return {"works": bool(route), "how": tr_known(images.payer_words(route))}


# Returns: Entry e's own sign-in with its vendor (harness.entries.vendor_signins.card), or None.
def _signin_of(e) -> dict | None:
    from harness.entries import vendor_signins as accounts

    try:
        return accounts.card(e)
    except Exception:  # noqa: BLE001 - an unreadable folder: nothing said of the account
        return None


# Returns: For each kind of connection, whether m works on it on this computer: [{"id", "name",
#   "works", "why" ("" when it works; the support rules' reason in the person's language),
#   "how", "search" (search_of, or None for an entry that does not search)}]; [] for an entry
#   that calls no model.
def support_of(m) -> list[dict]:
    from harness.entries import support

    if _protocol(m) == "none":
        # It calls no model, so no connection is needed (or used).
        return []
    hosts = ", ".join(m.pack.hosts) if getattr(m, "pack", None) is not None else ""
    searches = getattr(m, "network", None) is not None and (
        m.network.search != "none" or m.network.hosted_search)
    rts = None
    if searches:
        try:
            from harness.providers import accounts

            rts = once.of(accounts.routes)
        except Exception:  # noqa: BLE001 - read again per connection
            rts = None
    had = [(c, why, search_of(m, c, rts) if searches else None)
           for c, why in support.refusals(m).items()]

    def make() -> list[dict]:
        out = []
        connections = m.models.connections if m.models is not None else None
        for c, why, search in had:
            route = connections.get(c, "unsupported") if connections is not None else "host"
            how = "translated" if route == "rehost" and c in support.TRANSLATED else route
            words = (tr("Through its host agent ({hosts})", hosts=hosts) if route == "host"
                     else tr_known(ROUTE_WORDS.get(how, "")) if how in ROUTE_WORDS else "")
            out.append({"id": c, "name": tr_known(CONNECTION_WORDS.get(c, c)), "works": not why,
                        "why": shown(why), "how": words, "search": search})
        return out

    return _made("support", m, had, make)


# Returns: The catalog card of entry e: name, what it does, its outcome, its shelf and group
#   (its manifest's), its area (harness.entries.areas), credit (repository, pinned version,
#   commit, tag, licence, its licence line, the licence in short and what the licence allows,
#   authors, the repository at its pinned version), risk (its tier's code, kept for code; its
#   word, name, and its sentence, words: the page shows only those), whether it is installed
#   as pinned, its size once installed (harness.entries.sizes), its installation under way or
#   failed (install: harness.entries.install_queue's job, or None), whether Uninstall can
#   remove it once installed (removable: its installation is a folder of its own,
#   harness.entries.install.removable), its
#   support per connection (kept for Haskap's own checks: every listed entry works on every
#   connection, tests/entries/test_every_connection.py, so a card says nothing of it),
#   whether its graph is drawn (has_graph), a skill pack's skills by name (skills), why
#   Install is off here (install_block, install_block_why), its "Works best with" line
#   (works_best), its accounts (required or optional, set up with nobody allowed yet, billed
#   outside the limit), what the person confirms before each run of a dual-use entry
#   (confirm), what it can't work without, each met or not (needs:
#   harness.ui.catalog_needs.needs_of), and what one of its features needs, with where that
#   feature is (feature_needs: catalog_needs.feature_needs_of).
#   Everything of the person's and of this computer is asked first, each time; the card itself is made again
#   only when some of that changed (_made), so nothing below ``make`` may ask for any of it.
def card(e) -> dict:
    with once.answer():
        return _card(e)


def _card(e) -> dict:
    from harness.entries import (
        areas,
        install,
        install_queue,
        needs,
        packs,
        services,
        sizes,
    )
    from harness.haskap_agents.catalog_view import pinned_url
    from harness.ui import catalog_needs

    m = e.manifest
    st = install_queue.state_of(e)
    installed = st["installed"]
    sup = support_of(m)
    blocked = install_block(m)
    signin = _signin_of(e)
    licence = _licence_accept_of(e)
    accts = [{"id": a["id"], "name": a["name"], "connected": a["connected"],
              "needs_who": bool(a.get("needs_who")), "required": a["required"],
              "billed": a["billed"]} for a in _accounts_of(m)]
    # Whether the person left each of its services on (its Turn off / Turn on in Setup).
    on = {p.id: services.choice(m.id, p.id)["on"] for p in m.entry_points
          if getattr(p, "service", False) and getattr(p, "service_accounts", ())}
    ways = once.of(_search_ways) if m.network.search == "haskap" else {"plans": ()}
    # For an entry that runs only on a machine (compute.local false): whether a machine it could
    # run on is added and ready, so its "Needs from you: a machine with Docker" badge turns quiet once there
    # is one. Read only for such an entry, so the catalog does not probe the machines per card.
    machine_ready = False
    if not m.compute.local and m.compute.machine:
        try:
            from harness.machines import placement

            machine_ready = not once.of(placement.any_ready)
        except Exception:  # noqa: BLE001 - machines that cannot be read are not ready
            machine_ready = False
    images, limit = images_of(m), request_limit_of(m)
    notices, companions = unchecked_notice(m), companion_needs(m)
    # On a computer of another platform only Install's reason says so, not its sandbox needs.
    here = install.platform_key()
    cannot = cannot_give(m) if here in m.platforms else []
    gpu_here = needs.gpu_mode(m) == "required" and not _need_blocks("gpu")
    removable = install.removable(e)
    # (Whether this computer offers them goes by its Linux VM too, off Linux.)
    skills_here = packs.platform_skills(m)

    def make() -> dict:
        tier = risk_tier(m)
        lic = areas.facts(m)
        billed = billed_words(m)
        # (Its summary and outcome in the person's language: the catalog's own words.)
        return {"id": m.id, "name": m.name, "summary": catalog_text(m.summary),
                "outcome": catalog_text(m.outcome), "shelf": m.shelf, "group": m.group or "",
                "kind": m.kind,
                "area": lic["area"],
                # How many model requests a run of it may make, for its View workflow.
                "request_limit": limit,
                "credit": {"repo": "" if e.custom else m.upstream.repo,
                           "version": m.upstream.tag or m.upstream.commit[:12],
                           "commit": m.upstream.commit, "licence": m.upstream.licence,
                           "licence_line": lic["licence_line"], "allows": lic["allows"],
                           "area": lic["area"], "authors": m.upstream.authors,
                           "tag": m.upstream.tag, "licence_short": areas.licence_short(m),
                           "pinned_url": "" if e.custom else pinned_url(m.upstream)},
                "risk": {"tier": tier, "name": tiers.risk_name_shown(tier),
                         "words": tr_known(RISK_WORDS[tier]) if tier in RISK_WORDS else "",
                         "reasons": [catalog_text(r) for r in m.risk.reasons]
                         + ([billed] if billed else []),
                         "about": risk_about(tier, m.risk.reasons) + (" " + billed if billed
                                                                      else "")},
                # Why Install is off on this computer before it is pressed ("" when it can be
                # installed here), short and in full.
                **blocked,
                # What runs what, and the vendor's program Haskap gives its agent (packs.run_by), with
                # that program's own terms (areas.requirement_facts); "" and [] for an entry that
                # needs none.
                "run_by": packs.run_by(m), "requires": areas.requirement_facts(m),
                # Its parts under licences that are not free (manifest nonfree_parts), each with its
                # own licence beside the entry's (areas.part_facts); [] for none.
                "nonfree_parts": areas.part_facts(m),
                # Its skills offered on some platforms only (manifest pack.skills platforms), each
                # group's platforms in the person's words and whether this computer offers them
                # (packs.platform_skills); [] when every skill runs wherever it does.
                "platform_skills": [{**g, "platforms": [PLATFORM_WORDS.get(p, p)
                                                        for p in g["platforms"]]}
                                    for g in skills_here],
                # One "Works best with" line: a GPU it uses when there is one, a companion entry
                # (linked), the person's own programs it uses where installed.
                "works_best": works_best(m),
                "installed": installed, "install_command": f"harness entries install {m.id}",
                # Installed only on the machine it runs on, at its first run there (ARTEX on
                # Windows: install.on_its_machine): no Install here, and its card says so.
                "on_machine": bool(st.get("on_machine")),
                # Likewise in this computer's Linux VM (jcode on Windows: install.ready_in_linux_vm).
                "in_vm": bool(st.get("in_vm")),
                "removable": removable,
                "size": sizes.shown(st["size"]), "install": st["job"] if not installed else None,
                "support": sup, "needs_model": _protocol(m) != "none",
                # Its images: who pays for them, or what to connect (None: it makes none).
                "images": images,
                # Its own account with its vendor: signed in or not, and the vendor's own sign-in
                # command for the person's terminal (harness.entries.vendor_signins; None: it has none).
                "signin": signin,
                # A licence to accept in its Setup before it is installed (harness.entries
                # .licence_accept): {"title", "accepted"}, or None when it asks none.
                "licence_accept": licence,
                "has_graph": m.graph is not None,
                # What a person should know before using it (its manifest's notices), plain words, and
                # on a Mac or Windows PC that its version has not been checked there yet.
                "notices": [*notices, *(" ".join(n.split()) for n in m.notices)],
                # A skill pack's skills an agent can carry (its manifest's pack.skills), by name.
                "skills": [s.name for s in m.pack.skills] if m.pack is not None else [],
                # Its own third-party accounts (harness.entries.accounts.uses): each with whether
                # the person connected it (never a value), whether it needs it for its main work,
                # and whether its service bills the person outside the spending limit.
                "accounts": accts,
                # What it can't work without, each met or not ("Needs from you: a Steam account",
                # "✓ Steam account connected"), and what one feature of it needs (its gateway's
                # bots), which is not a need of the whole entry (harness.ui.catalog_needs).
                "needs": catalog_needs.needs_of(
                    m, signin=signin, licence=licence, accounts=accts,
                    cannot_give=cannot, gpu_here=gpu_here,
                    machine_ready=machine_ready),
                "feature_needs": [*catalog_needs.feature_needs_of(m, accts, installed=installed,
                                                                  on=on, search=ways["plans"], paid=ways),
                                  *companions],
                # What the person confirms before each run of a dual-use entry ("" for none).
                "confirm": " ".join(m.risk.confirm.split())}

    # (A copy, whose own keys a caller may set.)
    return dict(_made("card", m, (e.custom, st, sup, blocked, signin, licence, accts, on, ways, machine_ready,
                                  images, limit, notices, companions, cannot, gpu_here, removable, here, skills_here),
                      make))


# Each platform in the person's words.
PLATFORM_WORDS = {"linux-x64": "Linux (x86-64)", "linux-arm64": "Linux (ARM64)",
                  "darwin-x64": "Mac (Intel)", "darwin-arm64": "Mac (Apple silicon)",
                  "windows-x64": "Windows (x86-64)", "windows-arm64": "Windows (ARM64)"}


# The sandbox needs an entry's Install is turned off for when this computer cannot give them,
# and how long a probe of one is kept (a container's or memory limit's probe starts a process).
_BLOCKING_NEEDS = ("display", "container", "container-engine", "container-daemon", "browser",
                   "service-stack")
_NEED_SECONDS = 300.0
_NEED_SEEN: dict[str, tuple[float, str]] = {}


# Returns: Why this computer cannot give sandbox need ``need``, when installing an entry would
#   not change that ("" otherwise): a missing Xvfb that the entry's install brings, or a
#   container image its install fetches, is not a reason to turn Install off. Its English
#   (matched here by its words), keeping its saying (harness.entries.needs.problem).
def _need_blocks(need: str) -> str:
    import time

    from harness.entries import needs

    seen = _NEED_SEEN.get(need)
    if seen is None or time.monotonic() - seen[0] > _NEED_SECONDS:
        try:
            why = needs.problem(need)
        except Exception:  # noqa: BLE001 - a probe that fails turns nothing off
            why = ""
        if "installing the entry" in why or (need == "container" and why and not any(
                w in why for w in ("bubblewrap", "overlay root", "memory limit"))):
            why = ""
        seen = _NEED_SEEN[need] = (time.monotonic(), why)
    return seen[1]


# Returns: [(need, why)] for each display, container or browser need of ``m``'s sandbox this
#   computer cannot give (_BLOCKING_NEEDS, _need_blocks), in its manifest's order.
def _blocking(m) -> list[tuple[str, str]]:
    from harness.entries import support

    return [(n, why) for n in support._needs_of(m) if n in _BLOCKING_NEEDS
            for why in (_need_blocks(n),) if why]


# Returns: The words of each need of ``m``'s sandbox this computer cannot give ("a virtual
#   display"), in the person's language, for its card's "Needs ..." badge; [] when it can give
#   them all.
def cannot_give(m) -> list[str]:
    from harness.entries import needs

    return [tr_known(needs._WHAT[n]) if n in needs._WHAT else n for n, _why in _blocking(m)]


# Returns: [what the person is told of ``m`` while its parts for this Mac or Windows PC are
#   older than its pin: vm_session.unchecked], in their language; [] for any other.
def unchecked_notice(m) -> list[str]:
    from harness.machines import vm_session

    if not vm_session.behind(m):
        return []
    return [shown(vm_session.unchecked(m, there=bool(vm_session.prefers(m))))]


# Returns: {"install_block" (why Install is off here, short: "Not available on Mac (Apple
#   silicon) yet", or "" when it can be installed), "install_block_why" (the same in full)}
#   for ``m``: this computer's platform, which its pinned version can't run on yet, or a
#   display, container or browser need this computer cannot give; or that it is installed
#   only on its machine (install.on_its_machine) or in this computer's Linux VM
#   (install.only_in_linux_vm: once that is set up). The platforms it does run
#   on are not listed: adapters are to make entries work on every major system.
def install_block(m) -> dict:
    from harness.entries import install, needs

    if install.on_its_machine(m):
        # Installed on its machine at its first run there, never on this PC (ARTEX on Windows).
        return {"install_block": tr("Installed on its machine at its first run"),
                "install_block_why": tr("{name} is installed on the machine it runs on, at its "
                                        "first run there, never on this PC.", name=m.name)}
    if install.only_in_linux_vm(m):
        from harness.machines import vm_session

        why = vm_session.refusal(m)
        if why:
            return {"install_block": tr("Set up the Linux VM first (Settings, Machines)"),
                    "install_block_why": tr("{why}.", why=shown(why))}
        return {"install_block": tr("Installed in the Linux VM at its first run"),
                "install_block_why": tr("{name} has no build for this computer: it runs in the "
                                        "Linux VM, which installs it at its first run.",
                                        name=m.name)}
    here = install.platform_key()
    if here not in m.platforms:
        words = PLATFORM_WORDS.get(here, here)
        return {"install_block": tr("Not available on {platform} yet", platform=words),
                "install_block_why": tr("Haskap can't run {name} on {platform} yet.",
                                        name=m.name, platform=words)}
    for need, why in _blocking(m)[:1]:
        what = tr_known(needs._WHAT[need]) if need in needs._WHAT else need
        return {"install_block": tr("Needs {what}, which this computer can't give", what=what),
                "install_block_why": tr("{name} {why}.", name=m.name, why=shown(why))}
    return {"install_block": "", "install_block_why": ""}


# Returns: The parts of ``m``'s "Works best with" line: [{"kind" ("gpu" | "companion" |
#   "tools"), "text", "entry" (a companion's id, linked to its card), "how" (how to add the
#   person's own programs)}]; [] for none.
def works_best(m) -> list[dict]:
    out = []
    if m.compute.gpu == "optional":
        out.append({"kind": "gpu", "text": tr("Uses a GPU when there is one; slower without")})
    pack = m.pack
    for c in (pack.companions if pack is not None else ()):
        from harness.entries import licence_accept, registry

        other = registry.get(c)
        # (One used for one feature is that feature's optional line: companion_needs.)
        if other is None or pack.companion_uses.get(c):
            continue
        name = other.manifest.name
        text = (tr("The {name} entry, installed with its licence accepted", name=name)
                if licence_accept.holder(other).manifest.install.accept
                else tr("The {name} entry, installed", name=name))
        out.append({"kind": "companion", "entry": other.id, "name": name, "text": text})
    tools = m.optional_tools
    if tools is not None:
        names = list(tools.names)
        listed = names[0] if len(names) == 1 else tr("{list} or {last}",
                                                     list=", ".join(names[:-1]), last=names[-1])
        out.append({"kind": "tools",
                    "text": tr("Your own {programs}, where installed.", programs=listed) + " "
                    + " ".join(tools.without.split()), "how": " ".join(tools.how.split())})
    return out


# Returns: The optional line of each feature of ``m`` that a companion entry gives
#   (pack.companion_uses: Game Dev Skills' Android export), as catalog_needs.feature_needs_of's:
#   "text" ("Android export needs Android Skills, installed with the Android SDK licence
#   accepted"), "met" (what it brings is here and its licence accepted), "entry" (the companion's
# Returns: The name entry ``held``'s terms go by in words ("the Steam Subscriber Agreement",
#   "the Android SDK License"), from its licence (harness.entries.areas.shown); "its licence"
#   when it has no name of its own.
def _terms_name(held) -> str:
    from harness.entries import areas

    lic = str(getattr(getattr(held.manifest, "upstream", None), "licence", "") or "")
    named = areas.shown(lic) if lic else ""
    return tr("the {terms}", terms=named) if named and named != lic \
        else tr("the {name} licence", name=held.manifest.name)


#   id, linked to its card), "companion" (its name).
def companion_needs(m) -> list[dict]:
    from harness.entries import install, licence_accept, registry

    out = []
    for c, use in (m.pack.companion_uses.items() if m.pack is not None else ()):
        other = registry.get(c)
        if other is None:
            continue
        # What it gives a run: the vendor program it needs, else itself.
        given = install.requirements(other) or (other,)
        held = licence_accept.holder(other)
        asks = held.manifest.install.accept is not None
        met = (all(once.about(install.own_installed, x) is not None for x in given)
               and licence_accept.accepted(other))
        name = other.manifest.name
        # (Its terms by their own name: the Steam Subscriber Agreement, Unity's Terms of
        # Service, the Android SDK License.)
        text = (tr("{use} needs {name}, installed with {terms} accepted", use=use, name=name,
                   terms=_terms_name(held)) if asks
                else tr("{use} needs {name}, installed", use=use, name=name))
        brought = ""
        for x in given:
            brought = tr("{list} and {last}", list=brought, last=x.manifest.name) if brought \
                else x.manifest.name
        out.append({"kind": "companion", "entry": other.id, "companion": name,
                    "text": text,
                    "without": tr("{name} works without it", name=m.name), "accounts": [],
                    "met": met, "state": "", "setup": "",
                    "done": tr("✓ {use}: {names} installed", use=use, names=brought)
                    if met else ""})
    return out


# Returns: What ``m``'s risk says of the accounts it can use that bill the person's own account
#   outside Haskap's spending limit ("ElevenLabs is billed to your account, outside your
#   spending limit, when it uses it."), or "" when none does.
def billed_words(m) -> str:
    from harness.entries import accounts

    names = [accounts.ACCOUNTS[i].name for i in m.accounts
             if i in accounts.ACCOUNTS and accounts.ACCOUNTS[i].billed]
    if not names:
        return ""
    said = names[0] if len(names) == 1 else tr("{list} and {last}", list=", ".join(names[:-1]),
                                               last=names[-1])
    # (accounts.BILLED_WORDS, said in the whole sentence.)
    return tr_n(len(names), "{names} is billed to your account, outside your spending limit, "
                "when it uses it.", "{names} are billed to your account, outside your spending "
                "limit, when it uses them.", names=said)


# Returns: {"title", "accepted", "name" (whose licence it is: the vendor program's the entry needs,
#   Android SDK for Android Skills)} of the licence entry ``e`` asks to be accepted before it is
#   installed, or None when it asks none.
def _licence_accept_of(e) -> dict | None:
    from harness.entries import licence_accept as accepts

    acc = accepts.holder(e).manifest.install.accept
    if acc is None:
        return None
    held = accepts.holder(e)
    return {"title": acc.title, "accepted": accepts.accepted(held), "name": held.manifest.name}


# Returns: How manifest ``m`` uses each account it declares, with its status ([] for none).
def _accounts_of(m) -> list[dict]:
    if not m.accounts:
        return []
    from harness.entries import accounts

    return accounts.uses(m)


# Returns: GET /api/catalog: {"shelves": [{"id", "title", "short", "blurb", "count", "groups": [{"id",
#   "title", "entries": [card ids]}] (one group with id "" on a shelf without groups),
#   "entries": [card ids]}], "entries": [card], "left_behind": [{"id", "name", "installed",
#   "signin", "bytes", "size"}] (entries no longer in the catalog that left something here:
#   harness.entries.leftovers), "unreadable": [{"id", "why"}], "replaced": {old id: the entry
#   that replaced it}}: the shelves in#   their order (harness.entries.shelves), each entry on the shelf and group its manifest names,
#   each group's entries in the catalog's order (harness.ui.catalog_needs.order): those with no
#   hard requirement first, then those with one (a sign-in, account, licence or GPU it can't
#   work without, met or not), each part by GitHub stars, most first (one whose stars were not
#   read last in its part, in the order adapters/index.yaml lists them).
def catalog() -> dict:
    with once.answer():
        return _catalog()


def _catalog() -> dict:
    from harness.entries import needs

    needs.ahead()
    from harness.entries import leftovers, sizes
    from harness.entries import shelves as shelf_defs
    from harness.ui import catalog_needs

    good, bad = _entries()
    cards = [card(e) for e in good.values()]
    needy = {c["id"]: bool(c["needs"]) for c in cards}
    shelves = []
    for s in shelf_defs.SHELVES:
        on = [c for c in cards if c["shelf"] == s.id]
        groups = [{"id": g.id, "title": tr_known(g.title),
                   "entries": catalog_needs.order((c["id"] for c in on if c["group"] == g.id),
                                                  needy)}
                  for g in s.groups] or [{"id": "", "title": "",
                                          "entries": catalog_needs.order(
                                              (c["id"] for c in on), needy)}]
        shelves.append({"id": s.id, "title": tr_known(s.title), "short": tr_known(s.short),
                        "blurb": tr_known(s.blurb),
                        "count": len(on),
                        "groups": groups,
                        "entries": [i for g in groups for i in g["entries"]]})
    left = [{**x, "size": shown(sizes.words(x["bytes"]))} for x in leftovers.found()]
    from harness.entries import registry

    try:
        replaced = registry.replaced()
    except ValueError:
        replaced = {}
    return {"shelves": shelves, "entries": cards, "left_behind": left,
            "unreadable": [{"id": i, "why": w[:300]} for i, w in bad.items()],
            # An entry’s old id and the entry that replaced it, so an address saved with the old
            # one opens the new one.
            "replaced": replaced}

# Returns: (status, GET /api/catalog/<id>/graph): the entry's own steps with Haskap's ring
#   around them, as graph.js draws a graph (harness.entries.entry_graph.graph_object), for
#   entry point ``point`` ("" for its first), with "entry_point" (the one drawn) and
#   "entry_points" ([{"id", "summary", "own"}]: own when its graph is its own, not the
#   shared one). 404 for an entry not in the catalog or whose graph is not drawn yet, 400 for
#   an entry point it does not have, 422 for one that could not be read.
def graph_page(entry_id: str, point: str = "") -> tuple[int, dict]:
    from harness.entries import entry_graph

    good, bad = entries_of([entry_id])
    if entry_id in bad:
        return 422, {"error": tr("This entry could not be read: {why}",
                                 why=bad[entry_id][:300])}
    e = good.get(entry_id)
    if e is None:
        return 404, {"error": tr("There is no such entry in the catalog.")}
    m = e.manifest
    if m.graph is None:
        return 404, {"error": tr("Its graph is not drawn yet.")}
    try:
        g = entry_graph.graph_object(m, point)
    except KeyError:
        return 400, {"error": tr("{name} has no entry point called {point}.", name=m.name,
                                 point=repr(point[:80]))}
    drawn = point or m.entry_points[0].id
    return 200, {**g, "entry_point": drawn,
                 "entry_points": [{"id": p.id, "summary": catalog_text(p.summary),
                                   "own": p.id in m.graph.entry_points}
                                  for p in m.entry_points]}


# Returns: Where m can run: This PC, and each machine (this PC's own Incus, each machine added),
#   each with "available"
#   and, when not, why in words (the support rules' own reason). Never raises.
def compute_of(m) -> list[dict]:
    from harness.entries import support

    if _protocol(m) == "none":
        # No connection to check against: the compute and sandbox rules alone.
        missing = [n for n in m.sandbox.needs if n not in support.AVAILABLE_NEEDS]
        local_why = (tr("Its adapter does not run it on this computer.") if not m.compute.local
                     else tr("It needs {needs}, which is not built yet.",
                             needs=", ".join(missing)) if missing
                     else "")
        machine_why = (tr("Its adapter does not run it on a machine.") if not m.compute.machine
                      else "" if "machine" in support.AVAILABLE_COMPUTE
                      else tr("Running a whole entry on a machine is not built yet."))
    else:
        refusals = {c: support.refusal(m, c, "local") for c in support.CONNECTIONS}
        working = [c for c, why in refusals.items() if not why]
        # When every connection refuses it for the same reason (a piece this computer lacks,
        # such as the virtual display, or that it runs only on a machine), that reason is the one
        # said, not a vaguer one. (Each reason is its English kept with its saying: said in the
        # person's language.)
        reasons = set(refusals.values())
        local_why = ("" if working else shown(next(iter(reasons))).rstrip(".") + "."
                     if len(reasons) == 1 else tr("It does not work on any connection here yet."))
        # The machine row's reason, on a connection its adapter runs on a machine, so an entry
        # that runs only on a machine (its local cells refused) still shows its machine support,
        # not a local gap; the per-machine rows below add each machine's own readiness.
        on_machine = [c for c in support.CONNECTIONS
                      if not support.adapter_refusal(m, c, "machine")]
        machine_why = (shown(support.refusal(m, on_machine[0], "machine")) if on_machine
                      else tr("Its adapter does not run it on a machine."))
    local = {"id": "local", "kind": "this_pc", "name": tr("This PC"), "available": not local_why,
             "why": local_why}
    if m.compute.gpu == "required":
        local["note"] = tr("Needs a GPU: Haskap checks this computer has one when the run starts.")
    elif m.compute.gpu == "optional":
        local["note"] = tr("Uses a GPU when there is one; slower without.")
    machines = []
    try:
        from harness.compute import resources
        from harness.machines import incus, placement

        if incus.local_socket() is not None:
            machines.append({"id": "this-pc", "kind": "machine",
                             "name": tr("This PC, in an Incus instance"),
                             "available": not machine_why, "why": machine_why})
        for r in resources.list_machines():
            why = machine_why or shown(placement.problem(str(r.get("id"))))
            item = {"id": str(r.get("id")), "kind": "machine",
                    "name": str(r.get("label") or r.get("name") or r.get("id")),
                    "available": not why, "why": why}
            if m.compute.gpu == "required" and not r.get("gpu_present"):
                item.update(available=False,
                            why=tr("It needs a GPU, and that machine has none."))
            machines.append(item)
    except Exception:  # noqa: BLE001 - the machines are listed when they can be read
        machines = []
    if not machines:
        machines.append({"id": "machine", "kind": "machine", "name": tr("A machine"),
                         "available": False, "why": machine_why or tr("No machine is added."),
                         "note": tr("Add one in Settings, Machines.")})
    return [local, *machines]


# Returns: How ``m``'s commands are checked, in words: its risky_commands delivery, and for a
#   skill pack that asks for it, the exec check over its host's whole sandbox too.
def command_check(m) -> str:
    text = tr_known(CONTROL_WORDS["risky_commands"][1].get(m.controls.get("risky_commands", ""),
                                                           "") or "")
    if m.pack is not None and m.pack.exec_check:
        text += " " + tr("Every program started in its sandbox, its tools' own commands too, is "
                         "also checked by the system before it runs.")
    return text


# Returns: The steps an entry's run goes through, as its page draws them: [{"id", "title",
#   "text"}], from its manifest's controls.
def graph_of(m) -> list[dict]:
    from harness.entries import areas

    c = m.controls
    outs = sorted({o.kind for ep in m.entry_points for o in ep.outputs})
    ins = sorted({i.kind for ep in m.entry_points for i in ep.inputs})
    version = m.upstream.tag or m.upstream.commit[:12]
    sandbox = {"rw": tr("Runs in its own sandbox with no network of its own, working on a copy "
                        "of your files."),
               "ro": tr("Runs in its own sandbox with no network of its own, reading your files "
                        "only."),
               "none": tr("Runs in its own sandbox with no network of its own, without your "
                          "files.")}[m.sandbox.workspace]
    return [
        {"id": "task", "title": tr("Your request"),
         "text": tr("What you give it: {inputs}.", inputs=", ".join(ins)) if ins else
         tr("What you give it: your task.")},
        {"id": "sandbox", "title": tr("{name} {version}, unmodified", name=m.name,
                                      version=version),
         "text": sandbox},
        {"id": "commands", "title": tr("Haskap's command check"),
         "text": command_check(m)},
        {"id": "models", "title": tr("Your connection, through Haskap"),
         "text": (tr("Its model requests go out only through Haskap, on the connection you "
                     "choose, within your limits.") if _protocol(m) != "none" else
                  tr("It calls no model."))},
        {"id": "checks", "title": tr("Haskap's checks on the result"),
         "text": tr("What it made ({kinds}) is checked by its kind.", kinds=", ".join(outs))},
        {"id": "approval", "title": tr("Your approval"),
         "text": tr_known(CONTROL_WORDS["approval"][1].get(c.get("approval", ""), "") or "")},
        {"id": "credit", "title": tr("Credit"),
         "text": tr("{repo} at {version}, {licence}.", repo=m.upstream.repo, version=version,
                    licence=areas.licence_line(m))},
    ]


# Returns: (status, GET /api/catalog/<id>): the entry's card with its entry points (what each
#   takes and makes), its controls in words, its graph, where it can run (compute_of), what
#   its adapter's tests cover, and its sandbox's needs. 404 for an entry not in the catalog.
def entry_page(entry_id: str) -> tuple[int, dict]:
    from harness.custom_entries import registry as custom_registry

    good, bad = _entries()
    custom_registry.add_to(good, bad, [entry_id])
    if entry_id in bad:
        return 422, {"error": tr("This entry could not be read: {why}",
                                 why=bad[entry_id][:300])}
    from harness.entries import registry

    e = good.get(registry.current(entry_id))
    if e is None:
        return 404, {"error": tr("There is no such entry in the catalog.")}
    from harness.entries import kinds as artifacts
    from harness.entries import support

    m = e.manifest

    def port(p) -> dict:
        k = artifacts.get(p.kind)
        return {"name": p.name, "kind": p.kind, "kind_name": k.name if k else p.kind,
                "required": p.required}

    t = translator()
    controls = [{"id": cid, "name": t(words[0]),
                 "how": (command_check(m) if cid == "risky_commands"
                         else t(words[1].get(m.controls.get(cid, ""), "")))}
                for cid, words in CONTROL_WORDS.items()]
    return 200, {**card(e),
                 "entry_points": [{"id": p.id, "summary": catalog_text(p.summary),
                                   "inputs": [port(i) for i in p.inputs],
                                   "outputs": [port(o) for o in p.outputs],
                                   "timeout_s": p.timeout_s} for p in m.entry_points],
                 "controls": controls, "graph": graph_of(m), "compute": compute_of(m),
                 "needs": list(m.sandbox.needs), "memory_mb": m.compute.memory_mb,
                 "tested_live_on": [t(CONNECTION_WORDS.get(c, c)) for c in m.tests.live],
                 # The cells it does not support on purpose, each with its plain reason (its
                 # manifest's exceptions), and what else it declares it refuses (a second
                 # connection, the platforms it runs on): harness.entries.support.
                 "exceptions": exceptions_of(m), "limits": support.declared(m)}


# Saves how many model requests a run may make (harness.runtime.request_limit): ``body`` is
# {"entry": "" for every entry or one's id, "value", "confirm": true for No limit}.
# Returns: (status, answer).
def _save_request_limit(handler, body) -> tuple[int, dict]:
    from harness.runtime import request_limit

    if handler._caller().sandboxed:
        return 403, {"ok": False, "error": "not for a sandboxed process"}
    if not isinstance(body, dict) or "value" not in body:
        return 400, {"ok": False, "error": tr("Send the limit as an object with its value.")}
    eid = body.get("entry") or ""
    if eid:
        e = entries_of([eid])[0].get(eid) if isinstance(eid, str) else None
        if e is None:
            return 404, {"ok": False, "error": tr("There is no such entry in the catalog.")}
        if request_limit_of(e.manifest) is None:
            return 422, {"ok": False, "error": tr("{name} calls no model.", name=e.manifest.name)}
    out = request_limit.save(body["value"], entry=eid, confirmed=body.get("confirm") is True)
    if out["ok"] and eid:
        out["request_limit"] = request_limit_of(e.manifest)
    return (200 if out["ok"] else 409 if out.get("confirm") else 422), out


# Saves how many steps may work on one plan at once (harness.subscription.account_slots):
# ``body`` is {"value"}. Returns: (status, answer).
def _save_plan_steps(handler, body) -> tuple[int, dict]:
    from harness.subscription import account_slots

    if handler._caller().sandboxed:
        return 403, {"ok": False, "error": "not for a sandboxed process"}
    if not isinstance(body, dict) or "value" not in body:
        return 400, {"ok": False, "error": tr("Send the limit as an object with its value.")}
    out = account_slots.save(body["value"])
    return (200 if out["ok"] else 422), out


# Returns: m's request limit as its View workflow shows it: the person's choice for it ("own",
#   None when it follows the one for every entry, "all"), and what Recommended is for it in words;
#   None for an entry that calls no model.
def request_limit_of(m) -> dict | None:
    from harness.host import modifiers
    from harness.runtime import request_limit

    if not modifiers._calls_model(m):
        return None
    s = once.of(request_limit.current)
    return _made("request_limit", m, s, lambda: _request_limit(m, s))


def _request_limit(m, s) -> dict:
    from harness.entries import registry
    from harness.runtime import request_limit

    def words(x) -> str:
        if x.limits is None:
            return tr("no limit of requests")
        if x.limits.per == "agent":
            return tr("{n} for each of its agents' turns", n=x.limits.requests)
        return str(x.limits.requests)

    if m.kind == "skill-pack":
        hosts = []
        for hid in m.pack.hosts if getattr(m, "pack", None) else ():
            h = registry.get(hid)
            if h is not None:
                hosts.append(f"{h.manifest.name} {words(h.manifest)}")
        said = (tr("its host agent's own ({hosts})", hosts=", ".join(hosts)) if hosts
                else tr("its host agent's own"))
    else:
        said = words(m)
    return {"own": s.entries.get(m.id), "all": s.all, "recommended": said,
            "min": request_limit.MIN, "max": request_limit.MAX}


# Returns: m's exceptions as its page shows them: [{"connection", "compute", "why"}], the
#   connection and compute in words.
def exceptions_of(m) -> list[dict]:
    where = {"local": N_("This PC"), "machine": N_("A machine")}
    t = translator()
    return [{"connection": t(CONNECTION_WORDS.get(x.connection, x.connection)),
             "compute": [t(where[c]) for c in x.compute], "why": catalog_text(x.reason)}
            for x in m.exceptions]


# Returns: The entry ids a run's saved workflow names (each "entry" of its nodes or states, at
#   any depth).
def _entries_named(data) -> set[str]:
    found, stack = set(), [data]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            v = x.get("entry")
            if isinstance(v, str) and _ENTRY.match(v):
                found.add(v)
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return found


# Returns: The runs going now that use entry ``entry_id``: [{"run_id", "title"}]: each host run
#   (every catalog and plan run, harness.ui.host_runs) a live process drives whose workflow has
#   a step of it. Uninstall is refused while there is one. Never raises.
def runs_using(state, entry_id: str) -> list[dict]:
    from harness.host import run_files
    from harness.host import runs as host_list
    from harness.ui import host_runs

    out: list[dict] = []
    try:
        for r in host_list.list_runs(host_runs.root_of(state)):
            if r.get("state") != "running":
                continue
            d = host_runs._describe(Path(r["folder"])) or {}
            if d.get("state") != "running":
                continue
            wf = run_files.read_json(Path(r["folder"]) / run_files.HOST_DIR / run_files.WORKFLOW)
            if entry_id in _entries_named(wf):
                out.append({"run_id": r["run_id"],
                            "title": r.get("goal") or r.get("workflow") or r["run_id"]})
    except Exception:  # noqa: BLE001, S110 - the host runs are checked when they can be read
        pass
    return out


# Returns: The directory of run run_id (a run, or a host run started from the catalog:
#   harness.ui.host_runs.run_dir), or None for an id that is not one or no such run.
def _run_dir(state, run_id: str):
    from harness.record import run_dirs
    from harness.ui import host_runs

    if not _RUN.match(run_id or ""):
        return None
    found = run_dirs.find_run(state.roots, run_id)
    return found[1] if found else host_runs.run_dir(state, run_id)


# Answers the GETs this module owns. Returns: True when it answered (the reply is sent through
#   handler), False for any other path.
def get(handler, path: str, query: dict) -> bool:
    from harness.ui import (
        before_merge,
        host_runs,
        run_finish,
        run_help,
        workflow_schedules,
    )

    if host_runs.get(handler, path, query) or run_help.get(handler, path, query) \
            or run_finish.get(handler, path, query) or before_merge.get(handler, path, query) \
            or workflow_schedules.get(handler, path, query):
        return True
    if path == "/api/catalog":
        handler._json(200, catalog())
        return True
    if path == "/api/catalog/installs":
        from harness.entries import install_queue

        handler._json(200, {"installs": install_queue.views()})
        return True
    m = re.match(r"^/api/catalog/([^/]+)/graph$", path)
    if m:
        eid = unquote(m.group(1))
        if not _ENTRY.match(eid):
            handler._json(404, {"error": tr("There is no such entry in the catalog.")})
            return True
        handler._json(*graph_page(eid, (query.get("entry_point") or [""])[0]))
        return True
    if path.startswith("/api/catalog/"):
        eid = unquote(path[len("/api/catalog/"):])
        if not _ENTRY.match(eid):
            handler._json(404, {"error": tr("There is no such entry in the catalog.")})
            return True
        handler._json(*entry_page(eid))
        return True
    if path == "/api/request-limit":
        from harness.runtime import request_limit

        handler._json(200, {"settings": request_limit.current().view()})
        return True
    if path == "/api/plan-steps":
        from harness.subscription import account_slots

        handler._json(200, {"settings": account_slots.view()})
        return True
    if path == "/api/approval-mode":
        from harness.runtime import approval_settings

        handler._json(200, approval_settings.view())
        return True
    m = re.match(r"^/api/run/([^/]+)/(result-slides|result-slide)$", path)
    if m:
        from harness.ui import result_view

        run_dir = _run_dir(handler.state, m.group(1))
        if run_dir is None:
            handler._json(404, {"error": f"no such run: {m.group(1)[:80]}"})
            return True
        try:
            n = int((query.get("n") or [""])[0])
            k = int((query.get("s") or ["0"])[0])
        except ValueError:
            handler._json(400, {"error": tr("Say which result (n) and slide (s).")})
            return True
        if m.group(2) == "result-slides":
            handler._json(*result_view.slides_of(run_dir, n))
            return True
        status, data = result_view.slide_picture(run_dir, n, k)
        if status != 200:
            handler._json(status, data)
            return True
        handler._send(200, data, "image/png", policy=result_view.FILE_POLICY)
        return True
    m = re.match(r"^/api/run/([^/]+)/(results|result)$", path)
    if m:
        from harness.ui import result_view

        run_dir = _run_dir(handler.state, m.group(1))
        if run_dir is None:
            handler._json(404, {"error": f"no such run: {m.group(1)[:80]}"})
            return True
        if m.group(2) == "results":
            handler._json(200, {"results": result_view.results(run_dir)})
            return True
        try:
            n = int((query.get("n") or [""])[0])
        except ValueError:
            handler._json(400, {"error": tr("Say which result (n).")})
            return True
        status, data, ctype, _name = result_view.file_of(run_dir, n)
        if status != 200:
            handler._json(status, data)
            return True
        # Fetched by the page and shown from a blob; nothing in it runs (FILE_POLICY).
        handler._send(200, data, ctype, policy=result_view.FILE_POLICY)
        return True
    return False


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    from harness.ui import (
        before_merge,
        host_runs,
        run_finish,
        run_help,
        theme_maker,
        workflow_schedules,
    )

    if host_runs.post(handler, path, body) or run_help.post(handler, path, body) \
            or theme_maker.post(handler, path, body) or run_finish.post(handler, path, body) \
            or before_merge.post(handler, path, body) or workflow_schedules.post(handler, path, body):
        return True
    m = re.match(r"^/api/catalog/([^/]+)/install$", path)
    if m:
        from harness.entries import install_queue

        eid = unquote(m.group(1))
        if not _ENTRY.match(eid):
            handler._json(404, {"error": tr("There is no such entry in the catalog.")})
            return True
        # One this computer cannot run (its platform, a display, container or browser it
        # cannot give) is refused before anything downloads, as its card says.
        from harness.entries import registry

        try:
            e = registry.get(eid)
        except ValueError:
            e = None
        blocked = install_block(e.manifest) if e is not None else {}
        if blocked.get("install_block"):
            handler._json(409, {"error": blocked["install_block_why"]})
            return True
        handler._json(*install_queue.request(eid))
        return True
    m = re.match(r"^/api/catalog/leftovers/([^/]+)/remove$", path)
    if m:
        from harness.entries import install_queue

        handler._json(*install_queue.remove_leftover(unquote(m.group(1))))
        return True
    m = re.match(r"^/api/catalog/([^/]+)/uninstall$", path)
    if m:
        from harness.entries import install_queue

        eid = unquote(m.group(1))
        if not _ENTRY.match(eid):
            handler._json(404, {"error": tr("There is no such entry in the catalog.")})
            return True
        status, out = install_queue.uninstall(eid, runs_using(handler.state, eid))
        from harness.entries import sizes

        handler._json(status, {**out, "size": sizes.shown(out["size"])} if "size" in out
                      else out)
        return True
    m = re.match(r"^/api/catalog/([^/]+)/remove-leftover$", path)
    if m:
        from harness.entries import leftovers

        handler._json(*leftovers.remove_leftover(unquote(m.group(1))))
        return True
    if path == "/api/request-limit":
        handler._json(*_save_request_limit(handler, body))
        return True
    if path == "/api/plan-steps":
        handler._json(*_save_plan_steps(handler, body))
        return True
    if path == "/api/approval-mode":
        from harness.runtime import approval_settings

        out = approval_settings.save(body.get("mode") if isinstance(body, dict) else None)
        handler._json(200 if out.get("ok") else 400, out)
        return True
    m = re.match(r"^/api/run/([^/]+)/result-frame$", path)
    if m:
        from harness.ui import result_view

        run_dir = _run_dir(handler.state, m.group(1))
        if run_dir is None:
            handler._json(404, {"error": f"no such run: {m.group(1)[:80]}"})
            return True
        n = body.get("n") if isinstance(body, dict) else None
        if not isinstance(n, int) or isinstance(n, bool):
            handler._json(400, {"error": tr("Say which result (n).")})
            return True
        handler._json(*result_view.frame_for(run_dir, n))
        return True
    m = re.match(r"^/api/run/([^/]+)/preview(/close)?$", path)
    if m:
        # An entry's live preview (harness.ui.previews): opened on the same port of this
        # computer for this signed-in browser, or closed.
        from harness.ui import previews

        if handler._caller().sandboxed:
            handler._json(403, {"error": "not for a sandboxed process"})
            return True
        run_dir = _run_dir(handler.state, m.group(1))
        if run_dir is None:
            handler._json(404, {"error": f"no such run: {m.group(1)[:80]}"})
            return True
        port = body.get("port") if isinstance(body, dict) else None
        if not isinstance(port, int) or isinstance(port, bool):
            handler._json(400, {"error": tr("Say which port.")})
            return True
        if m.group(2):
            handler._json(200, {"closed": previews.close_preview(port)})
            return True
        handler._json(*previews.open_preview(run_dir, str(body.get("step") or ""), port))
        return True
    return False
