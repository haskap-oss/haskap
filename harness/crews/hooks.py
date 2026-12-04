# harness/crews/hooks.py
# Purpose: Where the rest of Haskap meets Crews without knowing about it: a conversation saved
#   (harness.haskap_agents.conversation.Conversation.save, harness.crews.chat) reaches this
#   process's Node when it is a crew's conversation hosted here, so what changed goes to the
#   crew; and a teammate's message taken on the host is said in the conversation and answered
#   by Haskap (teammate_says).
# Used by: harness.haskap_agents.conversation, harness.crews.chat, harness.crews.node,
#   tests/crews.
# Never fails its caller: a conversation saves whether or not Crews could send it.

from __future__ import annotations

import copy
import logging
import time

_log = logging.getLogger(__name__)
# How long a teammate's message waits for Haskap to finish a turn before it is answered.
BUSY_RETRY = 2.0
WAIT_SECONDS = 900.0
# Nodes by conversation store, so tests with several Haskaps in one process reach the right one.
_NODES: dict[str, object] = {}


# Registers ``node`` for the conversations in its store.
def register(node) -> None:
    _NODES[str(node.conversations)] = node


def unregister(node) -> None:
    if _NODES.get(str(node.conversations)) is node:
        del _NODES[str(node.conversations)]


def _node_for(doc: dict, root=None):
    if root is not None:
        return _NODES.get(str(root))
    from harness.crews import node as node_mod

    cur = node_mod.current()
    if cur is not None:
        return cur
    return next(iter(_NODES.values()), None) if len(_NODES) == 1 else None


# Conversation record ``doc`` was saved (in store ``root`` when known).
def saved(doc: dict, root=None) -> None:
    crew = doc.get("crew") if isinstance(doc, dict) else None
    if not isinstance(crew, dict) or crew.get("role") != "host":
        return
    try:
        node = _node_for(doc, root)
        if node is None:
            return
        node.conversation_saved(str(crew.get("id") or ""), copy.deepcopy(doc))
    except Exception:  # noqa: BLE001 - never fails the save
        _log.exception("crews: a crew conversation's change could not be sent")


# On the host: teammate ``peer`` (``name``) said ``text`` (their message id ``mid``) in crew
#   ``doc``'s conversation. It is said there as theirs at once; then, unless it is only for
#   people, Haskap answers it as soon as no one else is speaking (within WAIT_SECONDS), given
#   it as their words.
def teammate_says(node, doc: dict, peer: str, name: str, text: str, mid: str) -> None:
    from harness.crews import chat
    from harness.haskap_agents import conversation, groupchat
    from harness.haskap_agents.planner import Planner

    cid = doc["conversation"]
    root = node.conversations
    people = [m["name"] for m in doc.get("members") or []]

    def record(c):
        c.setdefault("messages", []).append({"who": "person", "text": text, "at": time.time(),
                                             "from": peer, "name": name, "mid": mid})
        return [g.get("name") or g.get("id") for g in c.get("guests") or []
                if isinstance(g, dict)]

    agents = chat.edit(root, cid, record)
    if chat.only_for_people(text, people, [a for a in agents if isinstance(a, str)]):
        return
    # Each turn is paid on the host's connections: a teammate gets at most TURNS_MOST of them
    # in TURN_WINDOW; past that their messages are said, unanswered, and the chat says so once.
    allowed, first_refusal = node.turn_allowed(doc["id"], peer)
    if not allowed:
        if first_refusal:
            chat.edit(root, cid, lambda c: c["messages"].append(
                {"who": "system", "text": f"{name} has asked Haskap {node.TURNS_MOST} times in "
                                          f"{int(node.TURN_WINDOW // 60)} minutes, so Haskap "
                                          "doesn't answer their messages for a few minutes. "
                                          "Their messages still reach everyone.",
                 "at": time.time(), "crew_notice": True}))
        return
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            with chat.speaking_as(peer, name):
                conv = groupchat._load_conv(Planner, cid, root)
                conv.run(chat.without_people(text, people))
            return
        except conversation.Busy:
            # Someone is speaking: Haskap answers when they finish (as a message of yours waits).
            if time.monotonic() > deadline:
                break
            time.sleep(BUSY_RETRY)
    chat.edit(root, cid, lambda c: c["messages"].append(
        {"who": "system", "text": f"Haskap was busy, so it did not answer {name}'s message. "
                                  "Mention @Haskap to ask again.",
         "at": time.time(), "crew_notice": True}))
