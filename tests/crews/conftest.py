# tests/crews/conftest.py
# Purpose: Several Haskaps in one test process for the Crews tests: each a Place of its own
#   (key, people, crews), a conversation store of its own and a Node on a shared in-memory
#   network (harness.crews.transport.MemoryTransport), or on real Iroh bound to 127.0.0.1 with
#   no relay and no discovery (``iroh_haskaps``).
# Used by: tests/crews/*.

from __future__ import annotations

import json
import secrets
import time

import pytest

from harness.crews import node as node_mod
from harness.crews import store, transport


class Haskap:
    def __init__(self, root, name, net=None, local_iroh=False):
        self.place = store.Place(root / name / "crews", copies=root / name / "copies")
        self.place.turn_on(name)
        self.conversations = root / name / "conversations"
        self.conversations.mkdir(parents=True)
        self.name = name
        if local_iroh:
            make = None
        else:
            def make(node):
                return transport.MemoryTransport(node.place.my_id(), net,
                                                 node.place.root / "incoming",
                                                 node.authorize, node.handle)
        self.node = node_mod.Node(self.place, self.conversations, make_transport=make,
                                  local=local_iroh)
        self.node.start()

    @property
    def id(self):
        return self.place.my_id()

    # Returns: The id of a new conversation with Haskap here (no model: written as a record).
    def conversation(self, request="Build Pantry Pal"):
        cid = f"planner-{secrets.token_hex(8)}"
        doc = {"version": 1, "id": cid, "kind": "planner", "created": time.time(),
               "updated": time.time(), "connection": "claude-code/x", "host": "claude-code",
               "state": "open", "messages": [], "guests": [], "cards": [], "suggestions": [],
               "request": request, "usage": {"turns": 0, "input_tokens": 0, "output_tokens": 0}}
        (self.conversations / f"{cid}.json").write_text(json.dumps(doc))
        return cid

    def conv(self, cid):
        return json.loads((self.conversations / f"{cid}.json").read_text())

    def crew(self, crew_id):
        return self.place.crew_doc(crew_id)


# Adds ``a`` and ``b`` to each other's people (as the link and emoji would).
def befriend(a, b):
    a.place.add_person(b.id, b.name)
    b.place.add_person(a.id, a.name)


# Returns: Once ``check()`` is true (within ``seconds``), its value.
def until(check, seconds=10.0):
    end = time.monotonic() + seconds
    while True:
        got = check()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError("timed out waiting")
        time.sleep(0.02)


# Waits until every member of crew ``crew_id`` has everything its host sent.
def settled(host, members, crew_id, seconds=10.0):
    def done():
        seq = host.crew(crew_id)["seq"]
        return all(m.crew(crew_id) and m.crew(crew_id)["seq"] == seq for m in members) and \
            all(v == seq for v in host.crew(crew_id)["sent"].values())
    until(done, seconds)


@pytest.fixture
def haskaps(tmp_path):
    net: dict = {}
    made = []

    def make(name):
        h = Haskap(tmp_path, name, net)
        made.append(h)
        return h

    yield make
    for h in made:
        h.node.stop()


@pytest.fixture
def iroh_haskaps(tmp_path):
    made = []

    def make(name):
        h = Haskap(tmp_path, name, local_iroh=True)
        made.append(h)
        return h

    yield make
    for h in made:
        h.node.stop()
