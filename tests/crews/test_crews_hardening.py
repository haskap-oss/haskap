# tests/crews/test_crews_hardening.py
# Purpose: Checks Crews where things go wrong between Haskaps: a catch-up larger than one
#   message (sent in batches, a snapshot or a message too large for one cut to fit); a member
#   who cannot be reached (tried again later and later, at once when they reach the host); and
#   the other checks of the Crews errors and validation list (TO-DO-v2.md section 9).
# Covers: harness.crews.crew (fit, batches), harness.crews.node (_deliver_to, deliver,
#   _unreached, _due), harness.crews.runs (send_seconds).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.crews import chat, wire
from harness.crews import crew as crew_mod
from harness.crews import node as node_mod
from harness.crews import runs as runs_mod
from tests.crews.conftest import befriend, settled, until


def _crew_of_two(haskaps):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    befriend(ray, sam)
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    settled(ray, [sam], crew_id)
    return ray, sam, cid, crew_id


def _mirror(h, crew_id):
    return h.conv(h.crew(crew_id)["conversation"])


def _texts(h, crew_id):
    return [m["text"] for m in _mirror(h, crew_id)["messages"] if not m.get("crew_notice")]


# ------------------------------------------------------------------ a catch-up too large

def test_fit_keeps_the_latest_messages_and_sheds_what_is_needed_least():
    msgs = [{"who": "planner", "text": f"{i} " + "x" * 900, "at": float(i)} for i in range(40)]
    snap = {"k": "snapshot", "seq": 9, "crew": {"id": "crew-" + "0" * 16, "name": "C"},
            "skipped": 3, "messages": msgs,
            "fields": {"task": {"title": "T"}, "plan": [{"n": 1}],
                       "plan_history": ["h" * 5000], "cards": ["c" * 5000]},
            "run": {"id": "r"}}
    out = crew_mod.fit(snap, 12_000)
    assert crew_mod.size_of(out) <= 12_000
    assert out["messages"] and out["messages"][-1]["text"].startswith("39 ")
    assert out["skipped"] == 3 + 40 - len(out["messages"])
    assert out["fields"]["task"] == {"title": "T"} and out["fields"]["plan"] == [{"n": 1}]
    assert "plan_history" not in out["fields"] and "messages" in out["trimmed"]
    assert snap["messages"] is msgs and len(msgs) == 40          # the original is not changed
    # One that fits is itself.
    assert crew_mod.fit(snap) is snap


def test_fit_cuts_a_message_and_batches_stay_under_the_limit():
    ev = {"k": "msg", "seq": 1, "i": 0,
          "msg": {"who": "planner", "text": "y" * 50_000, "at": 1.0, "extra": "z" * 9000}}
    out = crew_mod.fit(ev, 20_000)
    assert crew_mod.size_of(out) <= 20_000
    assert "extra" not in out["msg"] and out["msg"]["text"].endswith(" …")
    assert "text" in out["trimmed"]
    events = [{"k": "msg", "seq": n, "i": n, "msg": {"who": "planner", "text": "w" * 4000,
                                                    "at": 1.0}} for n in range(1, 31)]
    groups = crew_mod.batches(events, 20_000)
    assert len(groups) > 1
    assert [e["seq"] for g in groups for e in g] == list(range(1, 31))
    assert all(crew_mod.size_of(g) <= 20_000 for g in groups)


def test_a_conversation_larger_than_one_message_still_reaches_a_new_member(haskaps):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    befriend(ray, sam)
    cid = ray.conversation()
    # Over wire.MAX_FRAME in all: no single message could carry it.
    chat.edit(ray.conversations, cid, lambda c: c["messages"].extend(
        {"who": "planner", "text": f"part {i} " + "p" * 19_000, "at": float(i)}
        for i in range(150)))
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    settled(ray, [sam], crew_id)
    texts = _texts(sam, crew_id)
    assert texts and texts[-1].startswith("part 149 ")
    assert sam.crew(crew_id)["seq"] == ray.crew(crew_id)["seq"]


def test_many_large_events_go_in_batches(haskaps):
    ray, sam, cid, crew_id = _crew_of_two(haskaps)
    sam.node.stop()
    for i in range(150):
        chat.edit(ray.conversations, cid, lambda c, i=i: c["messages"].append(
            {"who": "planner", "text": f"update {i} " + "u" * 19_000, "at": float(i)}))
    sam.node.start()
    ray.node.unreachable.clear()
    ray.node._misses.clear()
    before = len(ray.node.transport.sent)
    ray.node.deliver()
    settled(ray, [sam], crew_id)
    sent = [m for _p, m in ray.node.transport.sent[before:] if m["t"] == "crew.events"]
    assert len(sent) >= 2
    assert all(len(wire.frame(m)) <= wire.MAX_FRAME for m in sent)
    texts = [t for t in _texts(sam, crew_id) if t.startswith("update")]
    assert len(texts) == 150 and texts[-1].startswith("update 149 ")


# ------------------------------------------------------------------ someone who can't be reached

def test_a_member_who_cannot_be_reached_is_tried_later_and_later(haskaps):
    ray, sam, cid, crew_id = _crew_of_two(haskaps)
    now = [1000.0]
    ray.node.clock = lambda: now[0]
    sam.node.stop()
    chat.edit(ray.conversations, cid, lambda c: c["messages"].append(
        {"who": "planner", "text": "while you were out", "at": 1.0}))

    def tries():
        before = len(ray.node.transport.sent)
        ray.node.deliver()
        # (The memory network records only what reached a Haskap: count the misses instead.)
        return ray.node._misses.get(sam.id, 0), len(ray.node.transport.sent) - before
    assert tries()[0] == 1
    assert ray.node._due(sam.id)                     # one miss: tried again at once
    now[0] += node_mod.RETRY
    assert tries()[0] == 2
    assert not ray.node._due(sam.id)                 # two: after RETRY
    now[0] += node_mod.RETRY - 1
    assert tries()[0] == 2                           # not due: not tried
    now[0] += 1
    assert tries()[0] == 3
    now[0] += node_mod.RETRY * 2 - 1
    assert not ray.node._due(sam.id)                 # three: after twice as long
    # The wait never passes RETRY_MOST.
    ray.node._misses[sam.id] = 40
    now[0] += node_mod.RETRY_MOST
    assert ray.node._due(sam.id)
    # Sam's Haskap reaching the host's makes it due at once.
    ray.node._misses[sam.id] = 9
    sam.node.start()
    row = sam.node.say(crew_id, "I'm back")
    until(lambda: any(m.get("mid") == row["mid"] for m in ray.conv(cid)["messages"]))
    assert sam.id not in ray.node.unreachable and ray.node._due(sam.id)
    ray.node.deliver()
    until(lambda: "while you were out" in _texts(sam, crew_id))


def test_one_members_trouble_does_not_stop_the_others(haskaps, monkeypatch):
    ray, sam, cid, crew_id = _crew_of_two(haskaps)
    alex = haskaps("Alex")
    befriend(ray, alex)
    ray.node.bring(crew_id, alex.id)
    until(lambda: alex.crew(crew_id))
    settled(ray, [sam, alex], crew_id)
    real = ray.node._deliver_to

    def broken(c, pid):
        if pid == sam.id:
            raise RuntimeError("boom")
        return real(c, pid)
    monkeypatch.setattr(ray.node, "_deliver_to", broken)
    chat.edit(ray.conversations, cid, lambda c: c["messages"].append(
        {"who": "planner", "text": "for everyone", "at": 1.0}))
    ray.node.deliver()
    until(lambda: "for everyone" in _texts(alex, crew_id))


def test_a_large_copy_gets_longer_to_send(tmp_path):
    small = tmp_path / "small"
    small.write_bytes(b"x")
    assert runs_mod.send_seconds(small) == runs_mod.OFFER_SECONDS
    assert runs_mod.send_seconds(tmp_path / "missing") == runs_mod.OFFER_SECONDS
    big = tmp_path / "big"
    with big.open("wb") as f:
        f.truncate(100 * 1024 * 1024)
    assert runs_mod.send_seconds(big) > 1000
