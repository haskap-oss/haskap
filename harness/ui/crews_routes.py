# harness/ui/crews_routes.py
# Purpose: Crews' paths for the page (harness.crews): Settings, Crews (the switch, which needs
#   your password and an emailed code to turn on; the name your teammates see; your people;
#   adding a person by a one-time link and six emoji; the rules new crews start with), and
#   each crew (starting one on a conversation, bringing people in, its rules, the lead,
#   pausing, leaving, the steps offered to you, your Crew work mode, the yes a plan waits
#   for), and the one change to a conversation's chat box a crew needs: on a
#   member's Haskap a message goes to the crew's host (say_in_mirror).
# Used by: harness.ui.server (GET and POST, after the owner's session and the same-site rule
#   were checked), harness.ui.agents_routes (a mirror's chat box), harness/ui/page/crews.js.
#
# GET  /api/crews                       {available, why, me, people, addings, defaults,
#                                        crews, running}
# GET  /api/crews/c/<crew id>           one crew
# GET  /api/crews/of/<conversation id>  the crew of a conversation here ({crew: null} when none)
# POST /api/crews/turn-on {current_password, name}   emails a code (the step-up check)
# POST /api/crews/turn-on/verify {pending, code}     turns Crews on once the code is right
# POST /api/crews/turn-on/resend {pending}
# POST /api/crews/turn-off
# POST /api/crews/name {name}
# POST /api/crews/link                  a new one-time link {link, adding}
# POST /api/crews/open {link}           open someone's link: their emoji
# POST /api/crews/match {adding}        "They match"
# POST /api/crews/different {adding}    "They're different" (or Cancel)
# POST /api/crews/remove {person}       remove one of your people
# POST /api/crews/ask-first {on}        "Ask before joining a crew"
# POST /api/crews/translate {on}        "Translate teammates' messages" (harness.crews.translate)
# POST /api/crews/defaults {changes}    the rules new crews start with
# POST /api/crews/start {conversation, name}   make a conversation of yours a crew
# POST /api/crews/c/<crew id>/bring {person}
# POST /api/crews/c/<crew id>/rules {changes}
# POST /api/crews/c/<crew id>/lead {to}
# POST /api/crews/c/<crew id>/pause {scope: mine | all, on}
# POST /api/crews/c/<crew id>/vote {version, yes}       yes to a plan version (harness.crews.runs)
# POST /api/crews/c/<crew id>/go-ahead {version}        the host or lead: don't wait for the
#                                       yes still missing
# POST /api/crews/c/<crew id>/mode {mode}               your Crew work mode in the crew
# POST /api/crews/c/<crew id>/offers/<step>/accept {confirmed}   run a step offered to you
# POST /api/crews/c/<crew id>/offers/<step>/decline {why}
# POST /api/crews/c/<crew id>/offers/<step>/install     Install and run (its entry, here)
# POST /api/crews/c/<crew id>/auto-install {on}         this crew's plans install what they need
# POST /api/crews/c/<crew id>/steps/<step>/here         the host: run a waiting step here now
# POST /api/crews/c/<crew id>/steps/<step>/give {to}    the host: give a waiting step to someone
# POST /api/crews/c/<crew id>/plan/reown {version, n, to}   the host: give plan step n to
#                                       person ``to`` ("" runs it here), as a new plan version
# POST /api/crews/c/<crew id>/save-agent {guest}       Save a copy of a teammate's agent
# POST /api/crews/c/<crew id>/leave
# POST /api/crews/c/<crew id>/remove {person}   the lead: take someone out of the crew
# POST /api/crews/c/<crew id>/end               the host: end the crew
# Every answer is JSON; a refusal is {"error"} in the person's words with 400 (or 409 when
# Crews is off, 404 for a crew this Haskap is not in).

from __future__ import annotations

import logging
import re

_log = logging.getLogger(__name__)
_CREW = re.compile(r"^crew-[0-9a-f]{16}$")
# What harness.crews.node says of a crew this Haskap is not in (answered 404).
NOT_IN = "This Haskap is not in that crew."
_CONV = re.compile(r"^planner-[0-9a-f]{16}$")


def _node(handler=None):
    from harness.crews import node as node_mod

    node = node_mod.current() or node_mod.start_current()
    if node.state is None and handler is not None:
        # (The server's state, for the steps this Haskap runs for its crews.)
        node.state = getattr(handler, "state", None)
    return node


# Returns: Settings, Crews as the page shows it.
def state_view(node) -> dict:
    from harness.crews import rules, store

    ok, why = store.available()
    me = node.place.me()
    d = rules.defaults(node.place.root)
    return {"available": ok, "why": why, "running": node.running(),
            "me": {"on": me["on"], "name": me["name"], "id": me["id"],
                   "ask_first": me["ask_first"], "translate": me["translate"]},
            # The crews you were asked to join, waiting for Join or Decline.
            "invites": [{"crew": r["crew"], "name": r["name"], "host_name": r["host_name"],
                         "at": r["at"], "joining": r["joining"]} for r in node.place.invites()],
            "people": [{"id": p["id"], "name": p["name"], "added": p["added"],
                        "how": p["how"]} for p in node.place.people()],
            "addings": node.addings.views(),
            "defaults": {"rules": rules.view(d["rules"]), "problem": d["problem"]},
            "crews": node.crews()}


def _text(body: dict, key: str, most: int = 4000) -> str:
    v = body.get(key) if isinstance(body, dict) else None
    return v.strip()[:most] if isinstance(v, str) else ""


def get(handler, path: str, query: dict) -> bool:
    if path != "/api/crews" and not path.startswith("/api/crews/"):
        return False
    from harness.crews import store
    from harness.ui.words import tr

    node = _node(handler)
    if path == "/api/crews":
        handler._json(200, state_view(node))
        return True
    m = re.match(r"^/api/crews/c/([^/]+)$", path)
    if m and _CREW.match(m.group(1)):
        try:
            handler._json(200, node.crew_view(m.group(1)))
        except store.CrewsError as exc:
            handler._json(404, {"error": store.shown(exc)})
        return True
    m = re.match(r"^/api/crews/of/([^/]+)$", path)
    if m and _CONV.match(m.group(1)):
        doc = node.crew_of_conversation(m.group(1))
        handler._json(200, {"crew": node.crew_view(doc["id"]) if doc else None,
                            "on": node.place.me()["on"]})
        return True
    handler._json(404, {"error": tr("no such crews path")})
    return True


def post(handler, path: str, body: dict) -> bool:
    if not path.startswith("/api/crews/"):
        return False
    from harness.crews import store
    from harness.ui.words import tr

    node = _node(handler)
    action = path[len("/api/crews/"):]
    try:
        out = _post(handler, node, action, body if isinstance(body, dict) else {})
    except store.CrewsError as exc:
        # (Its status by its English, str(); its words in the person's language.)
        status = 409 if "Turn Crews on" in str(exc) or "Crews is off" in str(exc) else (
            404 if str(exc) == NOT_IN else 400)
        handler._json(status, {"error": store.shown(exc)})
        return True
    except (PermissionError, ValueError) as exc:
        # (A host's action asked of a member's copy, say.)
        text = store.shown(exc).rstrip(".")
        handler._json(400, {"error": text[:1].upper() + text[1:] + "."})
        return True
    except Exception:  # noqa: BLE001 - every request is answered
        _log.exception("crews: %s failed", action[:80])
        handler._json(500, {"error": tr("That could not be done: something went wrong on this "
                                        "Haskap. Its log says what.")})
        return True
    if out is not None:
        handler._json(*out)
    return True


def _post(handler, node, action: str, body: dict):
    from harness.crews import rules, store, transport
    from harness.ui.words import tr

    if action in ("turn-on", "turn-on/verify", "turn-on/resend"):
        ok, why = store.available()
        if not ok:
            return 409, {"error": why}
        from harness.access import web as access_web

        access = access_web.default()
        current = handler._session_header() or ""
        only = access_web.CREWS
        if action == "turn-on":
            res = access.change_start(current, {**body, "what": "crews"}, client=handler._client(),
                                      origin=handler._origin(), purposes=only)
        elif action == "turn-on/resend":
            res = access.change_resend(current, body, client=handler._client(), purposes=only)
        else:
            res = access.change_verify(current, body, client=handler._client(), purposes=only)
            if res.status == 200:
                node.place.turn_on(res.body["name"])
                try:
                    node.start()
                except transport.Unreachable as exc:
                    return 200, {"ok": True, "warning": str(exc), **state_view(node)}
                return 200, {"ok": True, **state_view(node)}
        return res.status, {"ok": res.status == 200, **res.body}
    if action == "turn-off":
        node.stop()
        node.place.turn_off()
        return 200, {"ok": True, **state_view(node)}
    if action == "name":
        node.place.set_name(_text(body, "name", 200))
        return 200, {"ok": True, **state_view(node)}
    if action == "defaults":
        try:
            rules.save_defaults(node.place.root, body.get("changes"))
        except ValueError as exc:
            return 400, {"error": str(exc)}
        return 200, {"ok": True, **state_view(node)}
    if action == "remove":
        node.place.remove_person(_text(body, "person", 64))
        return 200, {"ok": True, **state_view(node)}
    if action == "ask-first":
        node.place.set_ask_first(body.get("on") is True)
        return 200, {"ok": True, **state_view(node)}
    if action == "translate":
        node.place.set_translate(body.get("on") is True)
        return 200, {"ok": True, **state_view(node)}
    if not node.running():
        # (409, as post answers a refusal that Crews is off.)
        return 409, {"error": tr("Turn Crews on first (Settings, Crews).")}
    if action == "link":
        return 200, {"ok": True, **node.make_link()}
    if action in ("invites/join", "invites/decline"):
        cid = _text(body, "crew", 40)
        if not _CREW.match(cid):
            return 400, {"error": tr("Choose one of the invites listed.")}
        (node.join_invite if action == "invites/join" else node.decline_invite)(cid)
        return 200, {"ok": True, **state_view(node)}
    if action == "open":
        return 200, {"ok": True, "adding": node.open_link(_text(body, "link", 4000))}
    if action == "match":
        return 200, {"ok": True, "adding": node.match(_text(body, "adding", 40))}
    if action == "different":
        return 200, {"ok": True, "adding": node.different(_text(body, "adding", 40))}
    if action == "start":
        conv = _text(body, "conversation", 40)
        if not _CONV.match(conv):
            return 400, {"error": tr("Choose a conversation with Haskap.")}
        return 200, {"ok": True, "crew": node.start_crew(conv, _text(body, "name", 200))}
    m = re.match(r"^c/(crew-[0-9a-f]{16})/offers/([0-9a-f]{16})/install$", action)
    if m:
        cid, step = m.groups()
        node._crew(cid)
        off = node.runs._read_offer(step)
        if off is None or off.get("crew") != cid:
            return 404, {"error": tr("There is no such step offered to you.")}
        node.runs.install(step)
        return 200, {"ok": True, "crew": node.crew_view(cid)}
    m = re.match(r"^c/(crew-[0-9a-f]{16})/steps/([0-9a-f]{16})/(here|give)$", action)
    if m:
        cid, step, what = m.groups()
        if what == "here":
            return 200, {"ok": True, "crew": node.runs.run_here(cid, step)}
        return 200, {"ok": True, "crew": node.runs.give(cid, step, _text(body, "to", 64))}
    m = re.match(r"^c/(crew-[0-9a-f]{16})/plan/reown$", action)
    if m:
        from harness.crews import planning

        version, n = body.get("version"), body.get("n")
        if not all(isinstance(x, int) and not isinstance(x, bool) and x >= 1
                   for x in (version, n)):
            return 400, {"error": tr("Say which version of the plan, and which step.")}
        return 200, {"ok": True, "crew": planning.reown(node, m.group(1), version, n,
                                                       _text(body, "to", 64))}
    m = re.match(r"^c/(crew-[0-9a-f]{16})/offers/([0-9a-f]{16})/(accept|decline)$", action)
    if m:
        cid, step, what = m.groups()
        node._crew(cid)
        off = node.runs._read_offer(step)
        if off is None or off.get("crew") != cid:
            return 404, {"error": tr("There is no such step offered to you.")}
        if what == "accept":
            entry_confirm = node.runs.offers_view(cid)
            need = next((o["confirm"] for o in entry_confirm if o["step"] == step), "")
            if need and body.get("confirmed") is not True:
                return 409, {"error": tr("It starts only once you confirm: {confirm}",
                                         confirm=need)}
            from harness.crews import runs as runs_mod

            try:
                node.runs.accept(step)
            except (runs_mod.NeedsInstall, runs_mod.Blocked) as exc:
                # (It waits for an install, or for something to do here first: its row says.)
                return 200, {"ok": True, "said": str(exc), "crew": node.crew_view(cid)}
        else:
            node.runs.decline(step, _text(body, "why", 500))
        return 200, {"ok": True, "crew": node.crew_view(cid)}
    m = re.match(r"^c/(crew-[0-9a-f]{16})/save-agent$", action)
    if m:
        return save_agent(node, m.group(1), _text(body, "guest", 40))
    m = re.match(r"^c/(crew-[0-9a-f]{16})/(bring|rules|lead|pause|leave|vote|mode|auto-install"
                 r"|remove|end|go-ahead)$", action)
    if not m:
        return 404, {"error": tr("no such crews path")}
    cid, what = m.groups()
    if what == "go-ahead":
        version = body.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            return 400, {"error": tr("Say which version of the plan.")}
        return 200, {"ok": True, "crew": node.runs.go_ahead(cid, version)}
    if what == "vote":
        version = body.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            return 400, {"error": tr("Say which version of the plan.")}
        if not isinstance(body.get("yes"), bool):
            return 400, {"error": tr("Say yes, or take your yes back.")}
        return 200, {"ok": True, "crew": node.runs.vote(cid, version, body["yes"])}
    if what == "mode":
        return 200, {"ok": True, "crew": node.runs.set_mode(cid, _text(body, "mode", 20))}
    if what == "auto-install":
        return 200, {"ok": True, "crew": node.runs.set_auto_install(cid, body.get("on") is True)}
    if what == "remove":
        return 200, {"ok": True, "crew": node.remove_from_crew(cid, _text(body, "person", 64))}
    if what == "end":
        return 200, {"ok": True, "crew": node.end_crew(cid)}
    if what == "bring":
        crew = node.bring(cid, _text(body, "person", 64))
    elif what == "rules":
        changes = body.get("changes")
        if not isinstance(changes, dict):
            return 400, {"error": tr("Choose a rule to change.")}
        crew = node.set_rules(cid, changes)
    elif what == "lead":
        crew = node.hand_over(cid, _text(body, "to", 64))
    elif what == "pause":
        if not isinstance(body.get("on"), bool):
            return 400, {"error": tr("Say whether to pause or to go on.")}
        crew = node.pause(cid, _text(body, "scope", 10), body["on"])
    else:
        crew = node.leave(cid)
    return 200, {"ok": True, "crew": crew}


# Returns: (status, answer) for Save a copy of a teammate's agent ``guest`` in crew ``cid``'s
#   conversation on this Haskap (a member's copy): imported as a new agent of yours, checked as
#   any agent file is (harness.catalog.custom.import_agent: no project context or Web access,
#   no model chain, no authorization).
def save_agent(node, cid: str, guest: str) -> tuple[int, dict]:
    from harness.crews import chat
    from harness.ui.words import tr

    doc = node._crew(cid)
    if doc.get("role") != "member":
        return 400, {"error": tr("Your own agents are already yours.")}
    try:
        conv = chat._read(node.conversations, doc["conversation"])
    except (OSError, ValueError):
        return 404, {"error": tr("This crew's conversation is not on this Haskap.")}
    row = next((g for g in conv.get("guests") or [] if isinstance(g, dict)
                and g.get("id") == guest), None)
    if row is None or not isinstance(row.get("agent_def"), dict):
        return 404, {"error": tr("That agent cannot be copied.")}
    from harness.catalog import custom
    from harness.runtime.data_copy import deepcopy

    # Named after whose it was ("Reviewer from Sam Rivera"), or the next free name.
    given = deepcopy(row["agent_def"])
    fields = given.get("agent") if isinstance(given.get("agent"), dict) else {}
    host = next((m["name"] for m in doc.get("members") or [] if m["id"] == doc.get("host")), "")
    if fields.get("name") and host:
        try:
            fields["name"] = custom._free_name(f"{fields['name']} from {host}", custom._library())
        except custom.AgentRefused:
            pass
    try:
        agent = custom.import_agent(given)
    except custom.AgentRefused as exc:
        return 400, {"error": tr("It could not be saved: {problems}", problems="; ".join(
            str(p.get("message") or "") for p in exc.problems)[:500])}
    return 200, {"ok": True, "agent": {"id": agent.id, "name": agent.name}}


# ------------------------------------------------------------------ a crew's conversation

# Returns: The crew record of conversation ``cid`` on this Haskap when it is a member's
#   mirror, else None.
def mirror_of(cid: str) -> dict | None:
    from harness.crews import node as node_mod

    node = node_mod.current()
    if node is None:
        return None
    doc = node.crew_of_conversation(cid)
    return doc if doc and doc.get("role") == "member" else None


# Returns: The conversation whose invited agents can be mentioned alongside people.
def _conversation(node, cid: str) -> dict:
    from harness.crews import chat

    try:
        return chat._read(node.conversations, cid)
    except (OSError, ValueError):
        return {}


# Returns: (status, answer) for a chat box message in a member's mirror: it goes to the
#   crew's host (it waits in the outbox, shown as sending, until the host takes it).
def say_in_mirror(crew_doc: dict, text: str) -> tuple[int, dict]:
    from harness.crews import chat, store
    from harness.crews import crew as crew_mod
    from harness.crews import node as node_mod

    node = node_mod.current()
    # People of yours it @mentions who are not in the crew yet: brought in (introduced to the
    # host by you), when the crew lets you.
    brought, problems = [], []
    agents = chat.agent_names(_conversation(node, crew_doc["conversation"])) if "@" in text else []
    for p in chat.mentioned(text, node.place.people(), agents):
        if crew_mod.member(crew_doc, p["id"]) is not None:
            continue
        try:
            node.bring(crew_doc["id"], p["id"])
            brought.append(p["name"])
        except store.CrewsError as exc:
            problems.append(f"{p['name']}: {store.shown(exc)}")
    try:
        row = node.say(crew_doc["id"], text)
    except store.CrewsError as exc:
        return 400, {"error": store.shown(exc), "kind": "crew"}
    return 202, {"accepted": True, "crew": True, "mid": row["mid"], "brought": brought,
                 "problems": problems}


# What a member's mirror refuses (only the host's Haskap plans, asks and runs), in English
# (mirror_refusal says it in the language in force).
MIRROR_REFUSAL = ("{name} is hosted on {host}'s Haskap: Haskap plans and runs there. Say it in "
                  "the chat and it goes to the crew.")


# Returns: MIRROR_REFUSAL for crew ``name`` hosted by ``host``, in the language in force.
def mirror_refusal(name: str, host: str) -> str:
    from harness.ui.words import tr

    return tr("{name} is hosted on {host}'s Haskap: Haskap plans and runs there. Say it in the "
              "chat and it goes to the crew.", name=name, host=host)


# What a message of yours in your own conversation ``cid`` does for Crews, before it is said:
#   people of yours it @mentions are brought in (the conversation becomes a crew first, named
#   as the conversation is, when it is not one yet). Nothing when Crews is off or nobody is mentioned in a
#   conversation that is no crew's.
# Returns: None, or {"crew" (its id), "brought" (names), "problems" (lines), "only_people"
#   (it @mentions people and no agent and not Haskap: Haskap takes no turn)}.
def host_say(cid: str, text: str) -> dict | None:
    from harness.crews import chat, store
    from harness.crews import crew as crew_mod
    from harness.crews import node as node_mod

    node = node_mod.current()
    if node is None or not node.running():
        return None
    doc = node.crew_of_conversation(cid)
    if doc is not None and doc.get("role") != "host":
        return None
    if doc is None and "@" not in text:
        return None
    conv = _conversation(node, cid) if "@" in text else {}
    agents = chat.agent_names(conv)
    hits = chat.mentioned(text, node.place.people(), agents)
    if doc is None and not hits:
        return None
    brought, problems = [], []
    if doc is None:
        title = ((conv.get("task") or {}).get("title") or (conv.get("workflow") or {}).get("name")
                 or " ".join(str(conv.get("request") or "").split()[:6]))
        try:
            name = store.clean_name(title)
        except store.CrewsError:
            name = "Crew"
        doc = node.place.crew_doc(node.start_crew(cid, name)["id"])
    for p in hits:
        if crew_mod.member(doc, p["id"]) is not None:
            continue
        try:
            node.bring(doc["id"], p["id"])
            brought.append(p["name"])
        except store.CrewsError as exc:
            problems.append(f"{p['name']}: {store.shown(exc)}")
    doc = node.place.crew_doc(doc["id"]) or doc
    me = node.place.my_id()
    names = [m["name"] for m in doc.get("members") or [] if m["id"] != me]
    return {"crew": doc["id"], "brought": brought, "problems": problems,
            "only_people": chat.only_for_people(text, names, agents)}


# Says ``text`` (yours) in your crew conversation ``cid`` with no turn of Haskap's: a message
#   only for people.
def say_to_people(cid: str, text: str, spoken: bool = False) -> None:
    import time

    from harness.crews import chat
    from harness.crews import node as node_mod

    node = node_mod.current()
    chat.edit(node.conversations, cid, lambda c: c.setdefault("messages", []).append(
        {"who": "person", "text": text, "at": time.time(), **({"spoken": True} if spoken else {})}))
