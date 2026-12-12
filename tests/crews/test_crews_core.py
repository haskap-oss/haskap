# tests/crews/test_crews_core.py
# Purpose: Checks Crews' pieces that send nothing: the group rules and your defaults
#   (harness.crews.rules), your key, name and people (harness.crews.store), the one-time link
#   and the six emoji (harness.crews.invite: works once, for 10 minutes, wrong secrets counted,
#   both must press "They match"), and the wire checks every teammate's message goes through
#   (harness.crews.wire, harness.crews.crew).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import stat

import pytest

from harness.crews import crew, invite, rules, store, wire
from harness.ui.words import saying_text

A = "a" * 64
B = "b" * 64
C = "c" * 64


# ------------------------------------------------------------------ rules

def test_factory_rules_are_the_owners_defaults():
    assert rules.factory() == {"plan_change": "affected", "pause_all": "lead",
                               "add_people": "anyone", "move_steps": "on",
                               "max_auto": "auto_checks", "missing_entry": "use",
                               "wait_start": "1h", "after_wait": "here", "end_idle": "30d"}


def test_defaults_saved_and_read_back(tmp_path):
    assert rules.defaults(tmp_path) == {"rules": rules.factory(), "saved": False, "problem": ""}
    got = rules.save_defaults(tmp_path, {"plan_change": "everyone", "max_auto": "full_auto"})
    assert got["rules"]["plan_change"] == "everyone"
    assert got["rules"]["max_auto"] == "full_auto"
    assert got["rules"]["pause_all"] == "lead"
    mode = stat.S_IMODE(os.stat(tmp_path / rules.NAME).st_mode)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert mode == 0o600


@pytest.mark.parametrize("change", [{"nope": "x"}, {"plan_change": "nobody"}, {}, None,
                                    {"max_auto": True}])
def test_a_change_that_is_not_a_rule_saves_nothing(tmp_path, change):
    with pytest.raises(ValueError):
        rules.save_defaults(tmp_path, change)
    assert not (tmp_path / rules.NAME).exists()


def test_damaged_and_unknown_saved_values_fall_back_and_are_said(tmp_path):
    (tmp_path / rules.NAME).write_text("{not json", encoding="utf-8")
    d = rules.defaults(tmp_path)
    assert d["rules"] == rules.factory() and "could not be read" in d["problem"]
    (tmp_path / rules.NAME).write_text(json.dumps(
        {"rules": {"plan_change": "everyone", "max_auto": "turbo", "bogus": 1}}), encoding="utf-8")
    d = rules.defaults(tmp_path)
    assert d["rules"]["plan_change"] == "everyone"
    assert d["rules"]["max_auto"] == "auto_checks"
    assert "turbo" in d["problem"] and "bogus" in d["problem"]


@pytest.mark.parametrize(("mode", "top", "want"), [
    ("full_auto", "auto_checks", "auto_checks"), ("ask", "full_auto", "ask"),
    ("auto_checks", "ask", "ask"), ("full_auto", "full_auto", "full_auto"),
    ("weird", "full_auto", "ask"), ("full_auto", "weird", "ask")])
def test_the_crews_most_automatic_caps_everyones_chip(mode, top, want):
    assert rules.capped(mode, {"max_auto": top}) == want


def test_change_lines_name_only_what_changed():
    old = rules.factory()
    new = {**old, "pause_all": "anyone"}
    lines = rules.change_lines(old, new)
    # (Each a saying, said in each reader's language: harness.ui.words.)
    assert [saying_text(x, english=True) for x in lines] == ["Pausing the whole crew is now Anyone."]


# ------------------------------------------------------------------ you and your people

def test_turning_on_makes_a_private_key_once(tmp_path):
    p = store.Place(tmp_path / "crews")
    assert p.me()["on"] is False and p.me()["id"] == ""
    me = p.turn_on("  Sam\x07  Rivera ")
    assert me["on"] is True and me["name"] == "Sam Rivera"
    assert store.ID.match(me["id"])
    key = tmp_path / "crews" / "key"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    raw = key.read_bytes()
    p.turn_off()
    p.turn_on("Sam")
    assert key.read_bytes() == raw          # never rewritten: people keep reaching you
    assert p.me()["id"] == me["id"]


def test_a_damaged_key_is_said_never_replaced(tmp_path):
    p = store.Place(tmp_path / "crews")
    (tmp_path / "crews").mkdir()
    (tmp_path / "crews" / "key").write_bytes(b"short")
    with pytest.raises(store.CrewsError, match="damaged"):
        p.secret()
    assert (tmp_path / "crews" / "key").read_bytes() == b"short"


def test_a_name_is_needed(tmp_path):
    with pytest.raises(store.CrewsError):
        store.Place(tmp_path).turn_on("   ")


def test_people_are_added_renamed_and_removed(tmp_path):
    p = store.Place(tmp_path)
    p.turn_on("Me")
    p.add_person(A, "Alex")
    p.add_person(B, "Sam")
    p.add_person(A, "Alex Kim")
    assert [(x["id"], x["name"]) for x in p.people()] == [(B, "Sam"), (A, "Alex Kim")]
    assert p.remove_person(A) is True and p.remove_person(A) is False
    assert p.person(A) is None
    with pytest.raises(store.CrewsError):
        p.add_person("not-an-id", "x")
    with pytest.raises(store.CrewsError, match="your own"):
        p.add_person(p.my_id(), "me")


def test_a_hand_edited_people_file_cannot_smuggle_in_bad_ids(tmp_path):
    p = store.Place(tmp_path)
    (tmp_path / "people.json").write_text(json.dumps({"people": [
        {"id": A, "name": "ok"}, {"id": "zz", "name": "bad"}, "junk", {"id": A, "name": "dup"},
        {"id": B, "name": 7}]}), encoding="utf-8")
    assert [x["id"] for x in p.people()] == [A, B]
    assert p.person(B)["name"] == B[:8]


# ------------------------------------------------------------------ the link and the emoji

def test_the_link_reads_back_and_carries_no_more_than_it_says():
    secret = b"s" * 16
    text = invite.link_text(inviter=A, relay="https://relay.example/", addrs=["1.2.3.4:5"],
                            secret=secret, expires=2_000_000_000, name="Raymond")
    assert text.startswith("haskap://add#")
    got = invite.read_link("  " + text + "\n", now=1_000)
    assert (got.id, got.relay, got.addrs, got.secret, got.name) == (
        A, "https://relay.example/", ("1.2.3.4:5",), secret, "Raymond")


@pytest.mark.parametrize("text", ["https://example.com", "haskap://add#!!!", "haskap://add#e30",
                                  "", "haskap://add#" + "A" * 50])
def test_a_link_that_is_not_one_is_refused_in_words(text):
    with pytest.raises(store.CrewsError):
        invite.read_link(text, now=0)


def test_a_link_stops_working_after_its_time():
    text = invite.link_text(inviter=A, relay="", addrs=[], secret=b"s" * 16, expires=100,
                            name="x")
    with pytest.raises(store.CrewsError, match="stopped working"):
        invite.read_link(text, now=100 + invite.CLOCK_SLACK)
    # Within the slack (the two computers' clocks may differ), it goes to the inviter, whose
    # own time decides.
    assert invite.read_link(text, now=100).id == A


# A nonce of each side's, for tests (invite.NONCE_BYTES random bytes in use).
NI, NJ = b"i" * invite.NONCE_BYTES, b"j" * invite.NONCE_BYTES
# A joiner's commitment to NJ.
COMMIT = invite.commitment(NJ)


def test_the_emoji_differ_for_anyone_else_and_agree_for_the_two():
    s = b"k" * 16
    same = invite.sas(A, B, s, NI, NJ)
    assert same == invite.sas(A, B, s, NI, NJ) and len(same) == 6
    assert all(e["emoji"] and e["name"] for e in same)
    assert invite.sas(A, C, s, NI, NJ) != same          # someone else took the link
    assert invite.sas(C, B, s, NI, NJ) != same          # someone changed the link on the way
    assert invite.sas(A, B, b"j" * 16, NI, NJ) != same
    # Either side's nonce changes them: no one in between can keep them while changing one.
    assert invite.sas(A, B, s, b"x" * 32, NJ) != same and invite.sas(A, B, s, NI, b"x" * 32) != same
    # A commitment is to one nonce only, and says nothing of it.
    assert invite.commitment(NJ) == COMMIT != invite.commitment(NI)
    assert NJ.hex() not in COMMIT


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_a_link_works_once_and_both_must_press_they_match():
    clock = Clock()
    inv, joi = invite.Addings(clock), invite.Addings(clock)
    a, secret = inv.make_link()
    link = invite.read_link(invite.link_text(inviter=A, relay="", addrs=[], secret=secret,
                                             expires=clock.t + 600, name="Me"), now=clock.t)
    j = joi.joining(link)
    # The joiner sends its commitment, not its nonce; the inviter answers with its own nonce.
    opened = inv.opened(B, secret, "Sam", me=A, commit=invite.commitment(j.nonce))
    assert opened.state == "opened" and opened.other_name == "Sam"
    assert len(opened.nonce) == invite.NONCE_BYTES and opened.nonce != j.nonce
    with pytest.raises(store.CrewsError, match="already used"):
        inv.opened(C, secret, "Mallory", me=A, commit=COMMIT)
    # No emoji, and nothing to match, before the joiner's nonce is revealed.
    assert inv.get(a.id).emoji == []
    with pytest.raises(store.CrewsError, match="not ready"):
        inv.confirm(a.id, here=True)
    inv.revealed(B, j.nonce, me=A)
    joi.joined(j.id, me=B, inviter_nonce=opened.nonce)
    assert joi.get(j.id).emoji == inv.get(a.id).emoji != []
    assert inv.confirm(a.id, here=True) is False
    assert inv.confirm(a.id, here=False) is True
    assert inv.get(a.id).state == "done" and inv.get(a.id).secret == b""
    assert inv.get(a.id).nonce == b""


# A nonce revealed that is not the one committed to (someone in between who saw the inviter's
# nonce and wants other emoji) ends the adding, on the first try.
def test_a_reveal_that_does_not_hold_to_its_commitment_ends_the_adding():
    clock = Clock()
    inv = invite.Addings(clock)
    a, secret = inv.make_link()
    inv.opened(B, secret, "Sam", me=A, commit=COMMIT)
    with pytest.raises(store.CrewsError, match="did not hold"):
        inv.revealed(B, b"x" * invite.NONCE_BYTES, me=A)
    assert inv.get(a.id).state == "failed" and \
        "check did not hold" in inv.get(a.id).view(clock())["why"]
    with pytest.raises(store.CrewsError):
        inv.revealed(B, NJ, me=A)              # the right one, too late
    # Only the joiner of an adding may reveal, and only once its link was opened.
    _b, s2 = inv.make_link()
    with pytest.raises(store.CrewsError, match="ended"):
        inv.revealed(C, NJ, me=A)
    inv.opened(B, s2, "Sam", me=A, commit=COMMIT)
    with pytest.raises(store.CrewsError, match="ended"):
        inv.revealed(C, NJ, me=A)
    assert inv.revealed(B, NJ, me=A).emoji


# A link of the earlier protocol (version 1, emoji with no commitment) is refused: both people
# need the same Haskap.
def test_a_link_of_the_earlier_version_is_refused():
    import base64
    import json

    doc = {"v": 1, "id": A, "r": "", "a": [], "s": invite._b64(b"k" * 16), "x": 2000, "n": "Me"}
    old = invite.SCHEME + base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip("=")
    with pytest.raises(store.CrewsError, match="another version"):
        invite.read_link(old, now=1000)


def test_wrong_secrets_are_counted_and_then_refused():
    clock = Clock()
    inv = invite.Addings(clock)
    _a, secret = inv.make_link()
    for _ in range(invite.MAX_BAD):
        with pytest.raises(store.CrewsError, match="not one this Haskap made"):
            inv.opened(C, b"x" * 16, "bad", me=A, commit=COMMIT)
    with pytest.raises(store.CrewsError, match="refused"):
        inv.opened(C, secret, "bad", me=A, commit=COMMIT)      # even the right one, from that ID
    assert inv.opened(B, secret, "Sam", me=A, commit=COMMIT).state == "opened"
    clock.t += invite.BAD_WINDOW + 1
    _b, s2 = inv.make_link()
    assert inv.opened(C, s2, "later", me=A, commit=COMMIT).state == "opened"


def test_an_unopened_link_and_an_unchecked_adding_run_out():
    clock = Clock()
    inv = invite.Addings(clock)
    a, secret = inv.make_link()
    clock.t += invite.LINK_SECONDS
    assert inv.get(a.id).state == "failed"
    with pytest.raises(store.CrewsError, match="stopped working"):
        inv.opened(B, secret, "Sam", me=A, commit=COMMIT)
    b, s2 = inv.make_link()
    inv.opened(B, s2, "Sam", me=A, commit=COMMIT)
    clock.t += invite.CHECK_SECONDS
    assert inv.get(b.id).state == "failed"
    with pytest.raises(store.CrewsError):
        inv.confirm(b.id, here=True)


def test_your_own_link_cannot_add_you():
    inv = invite.Addings(Clock())
    _a, secret = inv.make_link()
    with pytest.raises(store.CrewsError, match="own"):
        inv.opened(A, secret, "me", me=A, commit=COMMIT)


def test_too_many_waiting_links():
    inv = invite.Addings(Clock())
    for _ in range(invite.MAX_OPEN):
        inv.make_link()
    with pytest.raises(store.CrewsError, match="Too many"):
        inv.make_link()


# ------------------------------------------------------------------ the wire

def test_frames_round_trip_and_bad_ones_are_refused():
    raw = wire.frame({"t": "hello", "name": "Sam"})
    n = wire.frame_length(raw[:4])
    assert wire.parse(raw[4:4 + n]) == {"t": "hello", "name": "Sam"}
    for bad in (b"[]", b"{}", b'{"t": 5}', b'{"t": "Bad Kind"}', b"\xff", b'{"t":"x","n":NaN}'):
        with pytest.raises(wire.BadMessage):
            wire.parse(bad)
    with pytest.raises(wire.BadMessage):
        wire.frame_length((wire.MAX_FRAME + 1).to_bytes(4, "big"))
    with pytest.raises(wire.BadMessage):
        wire.frame({"t": "x", "pad": "a" * (wire.MAX_FRAME + 1)})


def test_body_announcements_are_checked():
    assert wire.body_of({"t": "x"}) == (0, "")
    assert wire.body_of({"t": "step.offer", "body": 3, "sha256": "0" * 64}) == (3, "0" * 64)
    for bad in ({"body": -1, "sha256": "0" * 64}, {"body": True, "sha256": "0" * 64},
                {"body": wire.MAX_BODY + 1, "sha256": "0" * 64}, {"body": 3},
                {"body": 3, "sha256": "zz"}):
        with pytest.raises(wire.BadMessage):
            wire.body_of({"t": "step.offer", **bad})
    with pytest.raises(wire.BadMessage, match="no file"):
        wire.body_of({"t": "x", "body": 3, "sha256": "0" * 64})


def test_text_fields_lose_control_characters_and_keep_their_bounds():
    assert wire.text({"x": "a\x00b\nc\td\x1b"}, "x", 10) == "ab\nc\td"
    with pytest.raises(wire.BadMessage):
        wire.text({"x": "abc"}, "x", 2)
    with pytest.raises(wire.BadMessage):
        wire.text({"x": 5}, "x", 2)
    with pytest.raises(wire.BadMessage):
        wire.whole({"x": True}, "x", 0, 9)


def _pub(**kw):
    base = {"id": "crew-" + "0" * 16, "name": "Hack-26", "host": A, "lead": A,
            "members": [{"id": A, "name": "Ray"}, {"id": B, "name": "Sam"}], "rules": {}}
    base.update(kw)
    return base


def test_a_crew_from_a_teammate_is_checked_field_by_field():
    got = crew.read_public(_pub(rules={"max_auto": "full_auto", "plan_change": "nope"}))
    assert got["rules"]["max_auto"] == "full_auto"
    assert got["rules"]["plan_change"] == "affected"
    for bad in (_pub(lead=C), _pub(host=C), _pub(id="crew-x"), _pub(members="x"),
                _pub(members=[{"id": "short", "name": "x"}]), "junk"):
        with pytest.raises((wire.BadMessage, store.CrewsError)):
            crew.read_public(bad)


def test_a_mirrored_message_keeps_only_what_the_page_reads():
    got = crew.read_message({"who": "person", "text": "hi", "at": 5, "from": B, "name": "Sam",
                             "spoken": True, "evil": "<script>", "files": ["/etc/passwd"]})
    assert got == {"who": "person", "text": "hi", "at": 5.0, "from": B, "name": "Sam",
                   "spoken": True}
    with pytest.raises(wire.BadMessage):
        crew.read_message({"who": "person", "text": "x", "at": 1, "from": "nobody"})


def test_what_the_host_sends_leaves_out_its_computers_own_details():
    conv = {"messages": [{"who": "person", "text": "hello", "at": 1, "files": ["secret.pdf"]},
                         {"who": "planner", "text": "hi", "at": 2}],
            "connection": "claude-code/x", "project": {"path": "/home/me/proj"},
            "task": {"title": "T", "version": 1}, "plan": [{"n": 1, "entry": "codex"}],
            "spend_limit": 5}
    doc = {"fingerprints": [], "conv_fingerprint": ""}
    events, prints, _cfp = crew.changes(doc, conv, {"id": A, "name": "Ray"})
    assert [e["k"] for e in events] == ["msg", "msg", "conv"]
    assert events[0]["msg"] == {"who": "person", "text": "hello", "at": 1, "from": A,
                                "name": "Ray"}
    assert set(events[2]["fields"]) == {"task", "plan"}
    doc.update(fingerprints=prints, conv_fingerprint=_cfp)
    again, _p, _c = crew.changes(doc, conv, {"id": A, "name": "Ray"})
    assert again == []
    conv["messages"][1]["text"] = "hi there"
    later, _p, _c = crew.changes(doc, conv, {"id": A, "name": "Ray"})
    assert [(e["k"], e["i"]) for e in later] == [("msg", 1)]


def test_who_may_bring_people_in_and_pause_everything():
    doc = crew.new({"id": A, "name": "Ray"}, "Hack-26", rules.factory(), "planner-x")
    crew.add_member(doc, {"id": B, "name": "Sam"})
    assert crew.may(doc, B, "add_people") is True       # anyone, by default
    assert crew.may(doc, B, "pause_all") is False       # only the lead, by default
    assert crew.may(doc, C, "add_people") is False      # not in it
    assert crew.may(doc, A, "pause_all") is True
    with pytest.raises(store.CrewsError):
        crew.remove_member(doc, A)
    assert crew.remove_member(doc, B) is True
