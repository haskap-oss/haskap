# tests/crews/test_crews_routes.py
# Purpose: Checks Crews' paths on the real UI server (harness.ui.crews_routes, and the crew parts
#   of harness.ui.agents_routes): turning Crews on needs the password and the code emailed to the
#   owner (an SMTP stand-in), and a code started for a password change never turns it on (nor
#   the other way round); your name, turning off, the rules new crews start with; adding a person
#   over HTTP with a second Haskap on real Iroh (bound to 127.0.0.1, no relay, no discovery);
#   @mentioning that person in a conversation makes it a crew and brings them in, with no turn of
#   Haskap's for a message only for people; a teammate's message reaching the host and Haskap's
#   answer reaching them; on a member's Haskap the conversation's chat box sending to the host
#   and every other action refused; a member's Crew settings (rules for the lead only, pause,
#   leave); Crews from the owner's phone through the gateway, with nothing of the gateway's
#   reaching a teammate and the crew going on once the phone is shut out. Nothing leaves this
#   computer.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import secrets
import time

import pytest

from harness.access import owner, passwords
from harness.crews import node as node_mod
from harness.ui import agents_routes
from tests.crews.conftest import Haskap, until
from tests.support import owner_auth_world
from tests.support.owner_auth_world import EMAIL, PASSWORD, call

pytest.importorskip("iroh")

auth = owner_auth_world.auth


def _post(w, sid, path, body=None):
    st, out, _ = call(w.base, path, method="POST", session=sid, body=body or {})
    return st, out


def _get(w, sid, path):
    st, out, _ = call(w.base, path, session=sid)
    return st, out


# Turns Crews on through the routes as ``name`` (the server's node on 127.0.0.1, no relay).
# Returns: the verify answer.
def _turn_on(w, sid, name="Ray"):
    node_mod.current().local = True
    w.smtp.messages.clear()
    st, sent = _post(w, sid, "/api/crews/turn-on", {"current_password": PASSWORD, "name": name})
    assert st == 200, sent
    st, done = _post(w, sid, "/api/crews/turn-on/verify",
                     {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200, done
    return done


# Adds the server's Haskap and ``other`` (a test Haskap on Iroh) to each other through the
# link, the server's side over HTTP.
def _add(w, sid, other):
    st, made = _post(w, sid, "/api/crews/link")
    assert st == 200 and made["link"].startswith("haskap://add#"), made
    joined = other.node.open_link(made["link"])
    st, state = _get(w, sid, "/api/crews")
    mine = next(a for a in state["addings"] if a["id"] == made["adding"]["id"])
    assert mine["state"] == "opened" and mine["emoji"] == joined["emoji"]
    assert mine["other"]["name"] == other.name
    st, matched = _post(w, sid, "/api/crews/match", {"adding": mine["id"]})
    assert st == 200 and matched["adding"]["confirmed_here"], matched
    assert other.node.match(joined["id"])["state"] == "done"
    until(lambda: _get(w, sid, "/api/crews")[1]["people"])
    server = node_mod.current()
    until(lambda: server.place.person(other.id) and server.place.person(other.id)["addrs"])


# Writes a conversation with Haskap in the server's store (no model: a record).
# Returns: its id.
def _conversation(request="Build Pantry Pal"):
    from harness.haskap_agents import conversation

    cid = f"planner-{secrets.token_hex(8)}"
    doc = {"version": 1, "id": cid, "kind": "planner", "created": time.time(),
           "updated": time.time(), "connection": "claude-code/x", "host": "claude-code",
           "state": "open", "messages": [], "guests": [], "cards": [], "suggestions": [],
           "request": request, "usage": {"turns": 0, "input_tokens": 0, "output_tokens": 0}}
    root = conversation.store()
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


def _conv(cid):
    from harness.haskap_agents import conversation

    return json.loads((conversation.store() / f"{cid}.json").read_text(encoding="utf-8"))


@pytest.fixture
def sam(tmp_path):
    h = Haskap(tmp_path / "others", "Sam Rivera", local_iroh=True)
    yield h
    h.node.stop()


def test_turning_crews_on_needs_the_password_and_the_emailed_code(auth):
    w = auth
    sid = w.enroll()
    st, state = _get(w, sid, "/api/crews")
    assert st == 200 and state["available"] is True and state["me"]["on"] is False
    assert state["running"] is False and state["people"] == [] and state["crews"] == []
    # Nothing that reaches anyone works while it is off.
    st, out = _post(w, sid, "/api/crews/link")
    assert st == 409 and "Turn Crews on" in out["error"]
    # Not without a session, and not with a wrong password (no mail is sent).
    st, _out, _ = call(w.base, "/api/crews/turn-on", method="POST",
                       body={"current_password": PASSWORD, "name": "Ray"})
    assert st == 401
    w.smtp.messages.clear()
    st, out = _post(w, sid, "/api/crews/turn-on", {"current_password": "wrong one", "name": "Ray"})
    assert st == 401 and w.smtp.messages == []
    st, out = _post(w, sid, "/api/crews/turn-on", {"current_password": PASSWORD, "name": "  "})
    assert st == 400 and "name" in out["error"] and w.smtp.messages == []
    # The right password: a code to the owner's address; Crews is still off.
    node_mod.current().local = True
    st, sent = _post(w, sid, "/api/crews/turn-on", {"current_password": PASSWORD,
                                                     "name": "Ray Lee"})
    assert st == 200 and [m["to"] for m in w.smtp.messages] == [[EMAIL]]
    assert "Crews" in w.smtp.messages[-1]["subject"] + w.smtp.messages[-1]["body"]
    assert _get(w, sid, "/api/crews")[1]["me"]["on"] is False
    code = w.smtp.code_for(EMAIL)
    wrong = "000000" if code != "000000" else "111111"
    st, out = _post(w, sid, "/api/crews/turn-on/verify", {"pending": sent["pending"], "code": wrong})
    assert st == 401 and _get(w, sid, "/api/crews")[1]["me"]["on"] is False
    # The account route does not take this code: nothing of the owner changes, Crews stays off.
    st, out = _post(w, sid, "/api/access/account/verify", {"pending": sent["pending"],
                                                            "code": code})
    assert st != 200 and _get(w, sid, "/api/crews")[1]["me"]["on"] is False
    st, done = _post(w, sid, "/api/crews/turn-on/verify", {"pending": sent["pending"],
                                                            "code": code})
    assert st == 200 and done["me"] == {"on": True, "name": "Ray Lee",
                                        "id": node_mod.current().place.my_id(), "ask_first": False,
                                        "translate": True}
    assert done["running"] is True and len(done["me"]["id"]) == 64
    # The key stays on this computer, readable by its owner only.
    key = node_mod.current().place.root / "key"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert key.exists() and key.stat().st_mode & 0o077 == 0
    # Ask before joining a crew: off until turned on; no invites wait.
    assert done["invites"] == []
    st, out = _post(w, sid, "/api/crews/ask-first", {"on": True})
    assert st == 200 and out["me"]["ask_first"] is True
    st, out = _post(w, sid, "/api/crews/invites/join", {"crew": "crew-" + "0" * 16})
    assert st == 400 and "isn't here" in out["error"]
    assert _post(w, sid, "/api/crews/invites/join", {"crew": "../x"})[0] == 400
    assert _post(w, sid, "/api/crews/ask-first", {"on": False})[1]["me"]["ask_first"] is False
    # A code used once does not work again.
    st, _out = _post(w, sid, "/api/crews/turn-on/verify", {"pending": sent["pending"],
                                                            "code": code})
    assert st != 200


def test_a_password_change_code_never_turns_crews_on_or_changes_the_password_there(auth):
    w = auth
    sid = w.enroll()
    w.smtp.messages.clear()
    new = "a different long passphrase 77"
    st, sent = _post(w, sid, "/api/access/account", {"what": "password", "current_password": PASSWORD,
                                                      "new_password": new, "confirm_password": new})
    assert st == 200
    st, _out = _post(w, sid, "/api/crews/turn-on/verify",
                     {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st != 200 and passwords.verify(PASSWORD, owner.load().password_hash)
    assert _get(w, sid, "/api/crews")[1]["me"]["on"] is False
    # The account route cannot start a Crews check either.
    st, _out = _post(w, sid, "/api/access/account", {"what": "crews",
                                                      "current_password": PASSWORD,
                                                     "name": "Ray"})
    assert st == 400
    # The password change itself still goes through its own route.
    st, _done = _post(w, sid, "/api/access/account/verify",
                      {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200 and passwords.verify(new, owner.load().password_hash)


def test_your_name_the_defaults_and_turning_off(auth):
    w = auth
    sid = w.enroll()
    _turn_on(w, sid)
    st, out = _post(w, sid, "/api/crews/name", {"name": "  Ray\tLee  "})
    assert st == 200 and out["me"]["name"] == "Ray Lee"
    st, out = _post(w, sid, "/api/crews/name", {"name": ""})
    assert st == 400
    # The rules new crews start with: each change kept, an unknown rule or choice refused.
    rules = {r["key"]: r for r in _get(w, sid, "/api/crews")[1]["defaults"]["rules"]}
    assert rules["plan_change"]["value"] == "affected" and rules["max_auto"]["value"] == "auto_checks"
    assert [c["words"] for c in rules["max_auto"]["choices"]] == ["Ask", "Checks pass", "Full auto"]
    st, out = _post(w, sid, "/api/crews/defaults", {"changes": {"max_auto": "full_auto",
                                                                "add_people": "lead"}})
    assert st == 200
    got = {r["key"]: r["value"] for r in out["defaults"]["rules"]}
    assert got["max_auto"] == "full_auto" and got["add_people"] == "lead"
    assert _post(w, sid, "/api/crews/defaults", {"changes": {"max_auto": "turbo"}})[0] == 400
    assert _post(w, sid, "/api/crews/defaults", {"changes": {"nope": "on"}})[0] == 400
    assert _post(w, sid, "/api/crews/defaults", {"changes": "max_auto"})[0] == 400
    # A crew started now begins with them.
    cid = _conversation()
    st, out = _post(w, sid, "/api/crews/start", {"conversation": cid, "name": "Hack-26"})
    assert st == 200 and out["crew"]["rules"]["max_auto"] == "full_auto"
    assert out["crew"]["lead_is_you"] and out["crew"]["host_is_you"]
    assert _post(w, sid, "/api/crews/start", {"conversation": cid, "name": "Again"})[0] == 400
    assert _post(w, sid, "/api/crews/start", {"conversation": "../etc", "name": "x"})[0] == 400
    # Off: nothing reaches this Haskap; your people and crews stay.
    st, out = _post(w, sid, "/api/crews/turn-off")
    assert st == 200 and out["me"]["on"] is False and out["running"] is False
    assert len(out["crews"]) == 1
    assert _post(w, sid, "/api/crews/link")[0] == 409
    # The conversation still names its crew, and says Crews is off.
    assert _get(w, sid, f"/api/crews/of/{cid}")[1]["on"] is False


def test_adding_a_person_and_mentioning_them_makes_a_crew(auth, sam, monkeypatch):
    from harness.haskap_agents.planner import Planner

    turns = []
    monkeypatch.setattr(Planner, "run", lambda self, text, *a, **k: turns.append(text) or {})
    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    state = _get(w, sid, "/api/crews")[1]
    assert [p["name"] for p in state["people"]] == ["Sam Rivera"]
    cid = _conversation()
    st, v = _get(w, sid, f"/api/agents/c/{cid}")
    assert st == 200 and v["crew_info"] is None
    # "@Sam": the conversation becomes a crew named after it, Sam is brought in, and Haskap
    # takes no turn (the message is only for people).
    st, out = _post(w, sid, f"/api/agents/c/{cid}/say", {"text": "@Sam can you take the API?"})
    assert st == 202 and out["crew"]["brought"] == ["Sam Rivera"] and out["crew"]["only_people"]
    crew_id = out["crew"]["crew"]
    st, v = _get(w, sid, f"/api/agents/c/{cid}")
    info = v["crew_info"]
    assert info["name"] == "Build Pantry Pal" and info["host_is_you"] and info["lead_is_you"]
    assert [m["name"] for m in info["members"]] == ["Ray Lee", "Sam Rivera"]
    assert next(m for m in info["members"] if m["you"])["host"] is True
    assert v["messages"][-1]["text"] == "@Sam can you take the API?" and turns == []
    # Sam's Haskap has the crew and a copy of the conversation with Ray's message, as Ray's.
    until(lambda: sam.crew(crew_id))
    mirror = sam.crew(crew_id)["conversation"]
    until(lambda: any(m.get("text") == "@Sam can you take the API?"
                      for m in sam.conv(mirror)["messages"]))
    said = next(m for m in sam.conv(mirror)["messages"] if m.get("text", "").startswith("@Sam"))
    assert said["from"] == node_mod.current().place.my_id() and said["name"] == "Ray Lee"
    # Sam asks Haskap: it answers on Ray's Haskap, given as Sam's words, and Sam sees the answer.
    def answer(self, text, *a, **k):
        turns.append(text)
        with self.mu:
            self.add("planner", "Sam takes the API.")
        self.save()
        return {}

    monkeypatch.setattr(Planner, "run", answer)
    row = sam.node.say(crew_id, "Sure. @Haskap what goes first?")
    until(lambda: any(m.get("mid") == row["mid"] for m in _conv(cid)["messages"]))
    until(lambda: turns)
    assert turns == ["Sure. @Haskap what goes first?"]
    until(lambda: any(m.get("text") == "Sam takes the API." for m in sam.conv(mirror)["messages"]))
    theirs = next(m for m in _conv(cid)["messages"] if m.get("mid") == row["mid"])
    assert theirs["from"] == sam.id and theirs["name"] == "Sam Rivera" and theirs["who"] == "person"
    until(lambda: not sam.crew(crew_id)["outbox"])
    # A message of Ray's that names Haskap too gets a turn (as before, through the group chat).
    st, out = _post(w, sid, f"/api/agents/c/{cid}/say", {"text": "@Sam and @Haskap: ship it"})
    assert st == 202 and "crew" not in out
    # Taking Sam out of the crew (its lead's), then ending it (its host's).
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/remove", {"person": "nobody"})
    assert st == 400
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/remove", {"person": sam.id})
    assert st == 200 and [m["name"] for m in out["crew"]["members"]] == ["Ray Lee"]
    until(lambda: sam.crew(crew_id)["state"] == "left")
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/end")
    assert st == 200 and out["crew"]["state"] == "ended"
    # Removing Sam from your people.
    st, out = _post(w, sid, "/api/crews/remove", {"person": sam.id})
    assert st == 200 and out["people"] == []


def test_a_crew_someone_else_hosts_on_this_haskap(auth, sam):
    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    me = node_mod.current().place.my_id()
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    server = node_mod.current()
    until(lambda: server.place.crew_doc(crew_id))
    mirror = server.place.crew_doc(crew_id)["conversation"]
    st, v = _get(w, sid, f"/api/agents/c/{mirror}")
    info = v["crew_info"]
    assert st == 200 and info["role"] == "member" and not info["host_is_you"]
    assert not info["lead_is_you"] and info["may_add"] is True and info["may_pause_all"] is False
    assert [m["name"] for m in info["members"] if m["host"]] == ["Sam Rivera"]
    # The chat box sends to the host's Haskap: it waits as sending until the host takes it.
    st, out = _post(w, sid, f"/api/agents/c/{mirror}/say", {"text": "Hi Sam"})
    assert st == 202 and out["crew"] and out["mid"]
    until(lambda: any(m.get("mid") == out["mid"] for m in sam.conv(host_cid)["messages"]))
    until(lambda: not server.place.crew_doc(crew_id)["outbox"])
    # One with a key in it leaves this computer without it, and says so here: while it waits, and as it came back.
    token = "ghp_" + "aB3d" * 9
    st, out = _post(w, sid, f"/api/agents/c/{mirror}/say", {"text": f"Use {token}"})
    until(lambda: any(m.get("mid") == out["mid"] for m in sam.conv(host_cid)["messages"]))
    until(lambda: not server.place.crew_doc(crew_id)["outbox"])
    rows = {m.get("text"): m.get("left_out") for m in _get(w, sid, f"/api/agents/c/{mirror}")[1]["messages"]}
    assert rows["Hi Sam"] is None and rows["Use [redacted github_token]"] is True, rows
    assert token not in json.dumps(sam.conv(host_cid))
    waits = [{"who": "person", "text": f"Use {token}", "from": me, "sending": True}, {"who": "person", "text": f"Use {token}", "from": sam.id},
             {"who": "person", "text": f"Use {token}"}, {"who": "planner", "text": f"Use {token}"}]
    agents_routes.say_what_was_left_out(waits, me)
    assert [m.get("left_out") for m in waits] == [True, None, True, None]
    assert _post(w, sid, f"/api/agents/c/{mirror}/say", {"text": "   "})[0] == 400
    st, out = _post(w, sid, f"/api/agents/c/{mirror}/say",
                    {"text": "a file", "attachments": [{"id": "x"}]})
    assert st == 409 and out["kind"] == "crew"
    # Everything else Haskap does happens on the host's Haskap: refused here, saying so.
    for action in ("answer", "retry", "stop", "invite", "start", "plan", "memory"):
        st, out = _post(w, sid, f"/api/agents/c/{mirror}/{action}", {"choice": 0})
        assert st == 409 and "Sam Rivera" in out["error"] and out["kind"] == "crew", action
    # Crew settings as a member: the rules are the lead's; pausing your steps and leaving are not.
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/rules", {"changes": {"max_auto": "ask"}})
    assert st == 400 and sam.crew(crew_id)["rules"]["max_auto"] != "ask"
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/pause", {"scope": "all", "on": True})
    assert st == 400 and not sam.crew(crew_id)["pause"]["all"]
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/pause", {"scope": "mine", "on": True})
    assert st == 200
    until(lambda: me in sam.crew(crew_id)["pause"]["people"])
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/leave")
    assert st == 200
    until(lambda: all(m["id"] != me for m in sam.crew(crew_id)["members"]))
    assert _get(w, sid, f"/api/crews/c/{crew_id}")[1]["state"] == "left"
    # Unknown crews and paths.
    assert _get(w, sid, "/api/crews/c/crew-0000000000000000")[0] == 404
    assert _post(w, sid, "/api/crews/c/crew-0000000000000000/bring", {"person": "x"})[0] == 404
    # A yes, or a pause, that doesn't say which is not taken as one.
    assert _post(w, sid, f"/api/crews/c/{crew_id}/vote", {"version": 1})[0] == 400
    assert _post(w, sid, f"/api/crews/c/{crew_id}/pause", {"scope": "mine"})[0] == 400
    assert _post(w, sid, "/api/crews/nope")[0] == 404


# Checks Crews from the owner's phone through this Haskap's own gateway (browser access on, with
# a Tailscale address for From anywhere): turning Crews on (the code's email names the address the
# phone is on, the owner's own), adding Sam and talking in Sam's crew; that nothing Sam's Haskap
# is given (the link, the hello) names an address of the gateway's; and that revoking the phone's
# certificate, then turning browser access off, shuts the phone out but leaves the crew working.
def test_crews_from_a_phone_through_the_gateway_and_after_access_goes(auth, sam):
    from harness.access import device_certs
    from harness.crews import chat, invite
    from harness.runtime import remote_access
    from tests.support import signin

    w = auth
    w.enroll()
    lan, vpn = "https://192.168.1.10:8443", "https://100.101.102.103:8443"
    remote_access.enable(lan, extra=[vpn], anywhere=True)
    phone = signin.mint(label="Safari on iPhone", client="100.64.0.7")
    cert = signin.device_cert_header("My iPhone")
    via = {"Host": vpn.split("//")[1], "Origin": vpn, "X-Forwarded-For": "100.64.0.7",
           "X-Forwarded-Proto": "https", **cert}

    def on_phone(path, body=None):
        st, out, _ = call(w.base, path, method="POST" if body is not None else "GET",
                          session=phone, body=body, headers=via)
        return st, out

    node_mod.current().local = True
    w.smtp.messages.clear()
    st, sent = on_phone("/api/crews/turn-on", {"current_password": PASSWORD, "name": "Ray Lee"})
    assert st == 200, sent
    assert vpn in w.smtp.to(EMAIL)[-1]["body"]
    st, done = on_phone("/api/crews/turn-on/verify",
                        {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200 and done["me"]["on"], done
    st, made = on_phone("/api/crews/link", {})
    assert st == 200, made
    link = invite.read_link(made["link"], time.time())
    joined = sam.node.open_link(made["link"])
    st, out = on_phone("/api/crews/match", {"adding": made["adding"]["id"]})
    assert st == 200, out
    assert sam.node.match(joined["id"])["state"] == "done"
    me = node_mod.current().place.my_id()
    until(lambda: sam.node.peers.get(me))
    told = json.dumps([link.relay, link.addrs, sam.node.peers[me], sam.place.person(me)])
    for gone in ("192.168.1.10", "100.101.102.103", ":8443"):
        assert gone not in told, gone
    # Sam's crew, from the phone.
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    server = node_mod.current()
    until(lambda: server.place.crew_doc(crew_id))
    mirror = server.place.crew_doc(crew_id)["conversation"]
    st, out = on_phone(f"/api/agents/c/{mirror}/say", {"text": "From my phone"})
    assert st == 202 and out["crew"], out
    until(lambda: any(m.get("mid") == out["mid"] for m in sam.conv(host_cid)["messages"]))
    # The phone's certificate revoked, then browser access off: the phone is shut out, the crew
    # goes on.
    device_certs.revoke(cert[remote_access.CERT_HEADER])
    assert on_phone("/api/crews")[0] in (401, 403)
    remote_access.disable()
    assert on_phone("/api/crews")[0] in (401, 403)
    assert server.running()
    chat.edit(sam.conversations, host_cid, lambda c: c["messages"].append(
        {"who": "planner", "text": "Still here", "at": 1.0}))
    until(lambda: any(m.get("text") == "Still here" for m in _conv(mirror)["messages"]))


# Sends a step offer from ``host`` (a test Haskap hosting crew ``crew_id``) to ``to`` over Iroh,
# with a copy holding one file. Returns: the step id.
def _offer(tmp_path, host, to, crew_id, entry="codex", label="Write the API"):
    from harness.crews import copies

    src = tmp_path / f"copy-{secrets.token_hex(3)}"
    src.mkdir()
    (src / "api.py").write_text("def api():\n    pass\n", encoding="utf-8")
    copies.pack(src, src.with_suffix(".tar"))
    step = secrets.token_hex(8)
    out = host.node.send(to, {"t": "step.offer", "crew": crew_id, "step": step, "node": "api",
                              "label": label, "entry": entry, "entry_point": "change",
                              "type": "entry", "task": "Write the API.", "goal": "Pantry Pal",
                              "shared": True}, src.with_suffix(".tar"), seconds=60)
    assert out["ok"] is True, out
    return step


def test_a_step_offered_to_this_haskap(auth, sam, tmp_path, monkeypatch):
    from harness.crews import runs as runs_mod

    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    me = node_mod.current().place.my_id()
    crew_id = sam.node.start_crew(sam.conversation(), "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    server = node_mod.current()
    # What this Haskap can run is fixed, not this checkout's installed entries.
    monkeypatch.setattr(server, "capabilities", lambda: {"can": ["codex"], "connections": ["codex"]})
    until(lambda: server.place.crew_doc(crew_id))
    told = []
    sam.node.handlers["step.status"] = lambda peer, how, msg, body: told.append(msg) or {"t": "ok", "ok": True}
    sam.node.handlers["step.result"] = lambda peer, how, msg, body: told.append(msg) or {"t": "ok", "ok": True}
    # Your Crew work mode, held to the crew's most automatic (Checks pass by default).
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/mode", {"mode": "full_auto"})
    assert st == 400 and "at most" in out["error"]
    assert _post(w, sid, f"/api/crews/c/{crew_id}/mode", {"mode": "turbo"})[0] == 400
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/mode", {"mode": "ask"})
    assert st == 200 and out["crew"]["work_mode"] == "ask"
    assert [m["allowed"] for m in out["crew"]["work_modes"]] == [True, True, False]
    # An offer over Iroh, with its copy: it waits for you (Ask).
    step = _offer(tmp_path, sam, me, crew_id)
    v = _get(w, sid, f"/api/crews/c/{crew_id}")[1]
    assert [(o["step"], o["state"], o["label"], o["open"]) for o in v["offers"]] == [
        (step, "asked", "Write the API", True)]
    assert (server.runs._offer_dir(step) / "base.tar").is_file()
    # Accepting a step whose entry cannot run here says why, here and to the host.
    monkeypatch.setattr(server.runs, "_start", lambda off, doc: (_ for _ in ()).throw(
        runs_mod.store.CrewsError("Codex isn't installed on this computer.")))
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step}/accept")
    assert st == 400 and "isn't installed" in out["error"]
    until(lambda: told)
    assert told[-1]["t"] == "step.result" and told[-1]["status"] == "failed"
    assert "isn't installed" in told[-1]["detail"]
    assert _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step}/accept")[0] == 400
    # A second one, declined: the host hears it.
    step2 = _offer(tmp_path, sam, me, crew_id, label="Write the docs")
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step2}/decline", {"why": "busy"})
    assert st == 200
    until(lambda: any(m.get("state") == "declined" for m in told))
    assert next(m for m in told if m.get("state") == "declined")["words"] == "busy"
    # A dual-use entry starts only on your own confirmation.
    monkeypatch.setattr(runs_mod, "_confirm_of", lambda eid: "It can act in the real world.")
    started = []
    monkeypatch.setattr(server.runs, "_start", lambda off, doc: started.append(off) or "host-x")
    step3 = _offer(tmp_path, sam, me, crew_id, label="Deploy")
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step3}/accept")
    assert st == 409 and "confirm" in out["error"] and not started
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step3}/accept", {"confirmed": True})
    assert st == 200 and started and started[0]["label"] == "Deploy"
    assert next(o for o in out["crew"]["offers"] if o["step"] == step3)["state"] == "running"
    assert _post(w, sid, f"/api/crews/c/{crew_id}/offers/{'0' * 16}/accept")[0] == 404
    assert _post(w, sid, f"/api/crews/c/{crew_id}/offers/xyz/accept")[0] == 404


def test_a_plan_with_a_teammates_step_waits_for_their_yes(auth, sam):
    from harness.crews import chat
    from harness.haskap_agents import conversation

    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    cid = _conversation()
    crew_id = _post(w, sid, "/api/crews/start", {"conversation": cid, "name": "Pantry"})[1]["crew"]["id"]
    assert _post(w, sid, f"/api/crews/c/{crew_id}/bring", {"person": sam.id})[0] == 200
    until(lambda: sam.crew(crew_id))
    owner = {"id": sam.id, "name": "Sam Rivera", "crew": crew_id}
    plan = [{"n": 1, "entry": "codex", "entry_point": "change", "does": "Write the API",
             "uses": [], "credit": {}, "owner": owner}]
    chat.edit(conversation.store(), cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app", "kill_criteria": ["x"]},
        plan=plan, state="proposed"))
    st, form = _get(w, sid, f"/api/agents/c/{cid}/plan")
    assert st == 200, form
    assert form["steps"][0]["owner"] == {"id": sam.id, "name": "Sam Rivera"}
    # Sam's Haskap installs and connects Codex: nothing of that waits here; Sam's yes does.
    assert not any("isn't installed" in b or "connections" in b for b in form["blockers"]), form["blockers"]
    assert any(b.startswith("Waiting for a yes from Sam Rivera") for b in form["blockers"])
    st, out = _post(w, sid, f"/api/agents/c/{cid}/start", {"task_version": 1, "workflow": "plan"})
    assert st == 409 and "Waiting for a yes" in out["error"], out
    until(lambda: sam.crew(crew_id)["votes"]["version"] == 1)
    sam.node.runs.vote(crew_id, 1, True)
    st, form = _get(w, sid, f"/api/agents/c/{cid}/plan")
    assert not any(b.startswith("Waiting for a yes") for b in form["blockers"]), form["blockers"]
    info = _get(w, sid, f"/api/agents/c/{cid}")[1]["crew_info"]
    assert info["vote"]["yes"] == ["Sam Rivera"] and info["vote"]["waiting"] == []


def test_a_teammates_agent_shows_as_theirs_and_can_be_saved(auth, sam):
    from harness.catalog import custom
    from harness.crews import chat

    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    me = node_mod.current().place.my_id()
    host_cid = sam.conversation()
    crew_id = sam.node.start_crew(host_cid, "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    server = node_mod.current()
    until(lambda: server.place.crew_doc(crew_id))
    # One of Sam's saved agents speaks in Sam's conversation.
    theirs = custom.create({"name": "Secret Spotter", "description": "Finds secrets.",
                            "purpose": "Reports every hard-coded secret in a change.",
                            "instructions": "Never print a secret's value.",
                            "capabilities": ["read_files"],
                            "limits": {"requests_per_call": 12, "timeout_minutes": 5}})

    def speak(c):
        c["guests"].append({"id": theirs.id, "name": theirs.name, "kind": "agent"})
        c["messages"].append({"who": "guest", "guest": theirs.id, "name": theirs.name,
                              "text": "No secrets in this change.", "at": time.time()})
    chat.edit(sam.conversations, host_cid, speak)
    mirror = server.place.crew_doc(crew_id)["conversation"]
    until(lambda: any(m.get("who") == "guest" for m in _conv(mirror)["messages"]))
    said = next(m for m in _conv(mirror)["messages"] if m.get("who") == "guest")
    assert said["agent_name"] == "Sam Rivera's Secret Spotter"
    row = next(g for g in _conv(mirror)["guests"] if g["id"] == theirs.id)
    assert row["agent_def"]["agent"]["name"] == "Secret Spotter"
    # Save a copy: a new agent of Ray's, from the file, checked as any import.
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/save-agent", {"guest": theirs.id})
    assert st == 200, out
    copy = custom.get(out["agent"]["id"])
    assert copy is not None and copy.id != theirs.id and copy.purpose == theirs.purpose
    assert copy.name == "Secret Spotter from Sam Rivera"
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/save-agent", {"guest": theirs.id})
    assert st == 200 and out["agent"]["name"] == "Secret Spotter from Sam Rivera 2"
    assert _post(w, sid, f"/api/crews/c/{crew_id}/save-agent", {"guest": "ca-0000000000"})[0] == 404


def test_the_plan_card_says_what_ran_instead_and_whom_a_step_was_asked_for(auth, sam,
                                                                           monkeypatch):
    from harness.crews import chat
    from harness.haskap_agents import conversation

    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    cid = _conversation()
    crew_id = _post(w, sid, "/api/crews/start", {"conversation": cid, "name": "Pantry"})[1]["crew"]["id"]
    assert _post(w, sid, f"/api/crews/c/{crew_id}/bring", {"person": sam.id})[0] == 200
    until(lambda: sam.crew(crew_id))
    server = node_mod.current()
    me = server.place.my_id()
    plan = [{"n": 1, "entry": "claude-code", "entry_point": "change", "does": "Write the API",
             "uses": [], "credit": {},
             "owner": {"id": sam.id, "name": "Sam Rivera", "crew": crew_id,
                       "instead_of": {"entry": "codex", "name": "Codex CLI"}}},
            {"n": 2, "entry": "codex", "entry_point": "change", "does": "Test it", "uses": [1],
             "credit": {},
             "asked_for": {"id": sam.id, "name": "Sam Rivera", "entry_name": "Codex CLI",
                           "on": {"id": me, "name": "Ray Lee"}}}]
    chat.edit(conversation.store(), cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app", "kill_criteria": ["x"]},
        plan=plan, state="proposed"))
    st, form = _get(w, sid, f"/api/agents/c/{cid}/plan")
    assert st == 200, form
    first, second = form["steps"]
    assert first["owner"] == {"id": sam.id, "name": "Sam Rivera", "instead_of": "Codex CLI"}
    assert second["asked_for"] == {"name": "Sam Rivera", "entry_name": "Codex CLI",
                                   "on": "Ray Lee", "on_you": True}
    assert "owner" not in second


def test_a_teammate_without_a_steps_entry_and_who_runs_it_instead(auth, sam, monkeypatch):
    from harness.crews import chat
    from harness.haskap_agents import conversation

    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    cid = _conversation()
    crew_id = _post(w, sid, "/api/crews/start", {"conversation": cid, "name": "Pantry"})[1]["crew"]["id"]
    assert _post(w, sid, f"/api/crews/c/{crew_id}/bring", {"person": sam.id})[0] == 200
    until(lambda: sam.crew(crew_id))
    server = node_mod.current()
    # Sam's Haskap said it has nothing installed; nor has this one.
    server.peers[sam.id] = {"name": "Sam Rivera", "can": [], "connections": [], "at": time.time()}
    monkeypatch.setattr(server, "capabilities", lambda: {"can": [], "connections": []})
    owner = {"id": sam.id, "name": "Sam Rivera", "crew": crew_id, "needs_install": True}
    plan = [{"n": 1, "entry": "codex", "entry_point": "change", "does": "Write the API",
             "uses": [], "credit": {}, "owner": owner}]
    chat.edit(conversation.store(), cid, lambda c: c.update(
        task={"version": 1, "title": "Pantry Pal", "goal": "An app", "kill_criteria": ["x"]},
        plan=plan, state="proposed"))
    st, form = _get(w, sid, f"/api/agents/c/{cid}/plan")
    assert st == 200, form
    # The card says Sam's Haskap needs Codex, how long the step would wait, and that no one
    # else could run it; Start does not wait for it (only for Sam's yes).
    assert form["crew_waits"] == [{"n": 1, "entry": "codex", "entry_name": "Codex CLI",
                                   "owner": {"id": sam.id, "name": "Sam Rivera"}, "others": [],
                                   "here": False, "stuck": True, "wait": "1 hour",
                                   "after": "It runs on the host's Haskap instead, or a teammate's if the host can't."}]
    assert "you" not in form["steps"][0]["owner"]
    assert [b for b in form["blockers"] if "Codex" in b] == []
    # Run it here instead: a new version, the step this Haskap's.
    for bad in ({}, {"version": 1}, {"version": True, "n": 1}, {"version": 1, "n": 0}):
        assert _post(w, sid, f"/api/crews/c/{crew_id}/plan/reown", bad)[0] == 400
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/plan/reown", {"version": 1, "n": 1, "to": ""})
    assert st == 200, out
    st, form = _get(w, sid, f"/api/agents/c/{cid}/plan")
    v = _get(w, sid, f"/api/agents/c/{cid}")[1]
    assert v["task"]["version"] == 2 and "owner" not in v["plan"][0]
    assert form["crew_waits"] == []
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/plan/reown", {"version": 1, "n": 1, "to": sam.id})
    assert st == 400 and "no longer the current one" in out["error"]
    # Steps not waiting cannot be run here or given.
    assert _post(w, sid, f"/api/crews/c/{crew_id}/steps/{'1' * 16}/here")[0] == 400
    assert _post(w, sid, f"/api/crews/c/{crew_id}/steps/{'1' * 16}/give", {"to": sam.id})[0] == 400
    # On Sam's copy (a member's), the host's actions are refused.
    assert sam.node.crew_view(crew_id)["waiting"] == []


def test_a_step_offered_here_whose_entry_is_not_installed(auth, sam, tmp_path, monkeypatch):
    w = auth
    sid = w.enroll()
    _turn_on(w, sid, "Ray Lee")
    _add(w, sid, sam)
    me = node_mod.current().place.my_id()
    crew_id = sam.node.start_crew(sam.conversation(), "Sam's crew")["id"]
    sam.node.bring(crew_id, me)
    server = node_mod.current()
    until(lambda: server.place.crew_doc(crew_id))
    told = []
    sam.node.handlers["step.status"] = lambda peer, how, msg, body: told.append(msg) or {"t": "ok", "ok": True}
    monkeypatch.setattr(server, "capabilities", lambda: {"can": [], "connections": []})
    asked = []
    monkeypatch.setattr(server.runs, "_install_request",
                        lambda eid: asked.append(eid) or (202, {"state": "queued"}))
    monkeypatch.setattr(server.runs, "_install_state", lambda eid: ("installing", ""))
    step = _offer(tmp_path, sam, me, crew_id)
    until(lambda: _get(w, sid, f"/api/crews/c/{crew_id}")[1]["offers"][0]["state"] == "needs_install")
    o = _get(w, sid, f"/api/crews/c/{crew_id}")[1]["offers"][0]
    assert o["open"] and o["entry"] == "codex" and o["entry_name"] == "Codex CLI"
    until(lambda: any(m.get("state") == "needs_install" for m in told))
    # Accept says it waits for the install (no failure, nothing told as failed).
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step}/accept")
    assert st == 400 and "Install what it needs first" in out["error"]
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step}/install")
    assert st == 200 and asked == ["codex"]
    assert out["crew"]["offers"][0]["state"] == "installing"
    assert _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step}/install")[1]["crew"]["offers"][0]["state"] == "installing"
    assert _post(w, sid, f"/api/crews/c/{crew_id}/offers/{'0' * 16}/install")[0] == 404
    # Let this crew's plans install what they need.
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/auto-install", {"on": True})
    assert st == 200 and out["crew"]["auto_install"] is True
    assert _get(w, sid, f"/api/crews/c/{crew_id}")[1]["auto_install"] is True
    # A host's action on a member's copy is refused, plainly.
    st, out = _post(w, sid, f"/api/crews/c/{crew_id}/steps/{step}/here")
    assert st == 400 and "does not host" in out["error"]
    # Declined while installing: the host hears.
    assert _post(w, sid, f"/api/crews/c/{crew_id}/offers/{step}/decline", {"why": "later"})[0] == 200
    until(lambda: any(m.get("state") == "declined" for m in told))
