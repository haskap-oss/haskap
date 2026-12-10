# tests/crews/test_crews_iroh.py
# Purpose: Checks Crews over real Iroh (harness.crews.transport.IrohTransport) between Haskaps
#   in this process, bound to 127.0.0.1 with no relay and no discovery: adding a person through
#   the link and the six emoji, a crew's conversation reaching a member, a member's message
#   reaching the host, a large body arriving whole, and a Crew ID no one added being refused
#   before anything is read; and the direct addresses a link gives, public ones first. Nothing
#   leaves this computer.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import secrets

import pytest

from harness.crews import chat, store, transport
from tests.crews.conftest import settled, until

pytest.importorskip("iroh")


def test_adding_and_a_crew_over_iroh(iroh_haskaps):
    ray, sam = iroh_haskaps("Ray"), iroh_haskaps("Sam")
    made = ray.node.make_link()
    joined = sam.node.open_link(made["link"])
    inviter = ray.node.addings.views()[0]
    assert inviter["emoji"] == joined["emoji"] and len(joined["emoji"]) == 6
    ray.node.match(inviter["id"])
    assert sam.node.match(joined["id"])["state"] == "done"
    until(lambda: ray.place.person(sam.id) and ray.place.person(sam.id)["addrs"])
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    settled(ray, [sam], crew_id)
    chat.edit(ray.conversations, cid, lambda c: c["messages"].append(
        {"who": "planner", "text": "Here's the plan.", "at": 1.0}))
    until(lambda: any(m["text"] == "Here's the plan."
                      for m in sam.conv(sam.crew(crew_id)["conversation"])["messages"]))
    row = sam.node.say(crew_id, "@Ray looks good")
    until(lambda: any(m.get("mid") == row["mid"] for m in ray.conv(cid)["messages"]))
    until(lambda: not sam.crew(crew_id)["outbox"])


def test_a_body_arrives_whole_and_strangers_are_refused(iroh_haskaps, tmp_path):
    ray, sam, eve = iroh_haskaps("Ray"), iroh_haskaps("Sam"), iroh_haskaps("Eve")
    ray.place.add_person(sam.id, "Sam")
    sam.place.add_person(ray.id, "Ray")
    got = {}

    def blob(peer, how, msg, body):
        got["size"] = body.stat().st_size
        got["how"] = how
        return {"t": "ok", "ok": True}

    # (A message that may come with a file: wire.BODY_KINDS.)
    ray.node.handlers["step.offer"] = blob
    here = ray.node.addr()
    sam.node.transport.hint(ray.id, "", here["addrs"])
    eve.node.transport.hint(ray.id, "", here["addrs"])
    f = tmp_path / "blob"
    f.write_bytes(secrets.token_bytes(3_000_000))
    assert sam.node.send(ray.id, {"t": "step.offer"}, body=f)["ok"] is True
    assert got == {"size": 3_000_000, "how": "trusted"}
    assert list((ray.place.root / "incoming").iterdir()) == []
    with pytest.raises(transport.Unreachable):
        eve.node.send(ray.id, {"t": "step.offer"}, body=f, seconds=8)
    with pytest.raises(store.CrewsError):
        eve.node.ask(ray.id, {"t": "hello", "name": "Eve"}, seconds=8)
    # Any other message that comes with a file is refused before the file is kept.
    ray.node.handlers["test.blob"] = blob
    out = sam.node.send(ray.id, {"t": "test.blob"}, body=f)
    assert out["ok"] is False and "no file" in out["error"]
    assert list((ray.place.root / "incoming").iterdir()) == []


# Checks the direct addresses a link or a hello gives on a computer on Tailscale with a few Docker
# bridges: the public ones first (Iroh lists them by number, so one past 192.x came last and was
# cut off), then the private networks', then Tailscale's 100.x and link-local; never more than
# MOST_ADDRS.
def test_a_link_gives_the_public_addresses_first_on_a_computer_on_a_vpn():
    found = ["10.0.0.5:4000", "100.101.102.103:4000", "172.17.0.1:4000", "172.18.0.1:4000",
             "172.19.0.1:4000", "172.20.0.1:4000", "192.168.1.4:4000", "192.168.122.1:4000",
             "[fe80::1]:4000", "81.2.69.160:4000", "[2a01:4f8::1]:4000"]
    got = transport.reachable_first(found)
    assert got[:2] == ["81.2.69.160:4000", "[2a01:4f8::1]:4000"]
    assert got[2:] == found[:1] + found[2:7]
    assert len(got) == transport.MOST_ADDRS
    assert transport.reachable_first(["100.101.102.103:4000", "192.168.1.4:4000"]) == \
        ["192.168.1.4:4000", "100.101.102.103:4000"]
