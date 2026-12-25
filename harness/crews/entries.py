# harness/crews/entries.py
# Purpose: Custom entries sent in a crew's chat: a member's goes to the crew's host, which keeps it
#   for its own person and passes it on; each arrives as a card that waits for that person's
#   answer (harness.custom_entries.sharing), and nothing of it runs before.
# Used by: harness.crews.node (its "crew.entry" handler and its delivery worker), harness.ui
#   .custom_entries_routes.
#
# The message, sent like a step's working copy (a frame, then the file):
#   {"t": "crew.entry", "crew", "id" (16 hex, the same at every stop), "by" (who sent it first;
#    a member's own is always their connection's id, whatever it says)} + the archive
# What waits to be delivered is kept in <settings>/crews/entries/<id>.zip and .json ({"crew",
# "by", "to": [ids]}) until everyone it is for has it or is gone from the crew.

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
from pathlib import Path

from harness.crews import crew as crew_mod
from harness.crews import store, transport, wire
from harness.custom_entries import sharing
from harness.custom_entries.refusals import CustomRefused
from harness.runtime import file_lock, private_json
from harness.ui.words import saying

_log = logging.getLogger(__name__)
_ID = r"[0-9a-f]{16}"
# The ids taken lately, per crew, so one sent twice is one card.
SEEN = 200


# A node's custom entries, coming and going (an extension of the node: harness.crews.node).
class Entries:
    def __init__(self, node) -> None:
        self.node = node
        self.received = sharing.Received()
        self._mu = threading.RLock()
        node.handlers["crew.entry"] = self._h_entry
        node.extensions.append(self)

    @property
    def root(self) -> Path:
        return self.node.place.root / "entries"

    # Sends entry ``slug`` to everyone in crew ``cid``.
    # Returns: {"to": [the names of who it goes to]}.
    # Errors: store.CrewsError; CustomRefused when the entry may not be sent.
    def share(self, cid: str, slug: str) -> dict:
        data, _name = sharing.packed(slug)
        node = self.node
        with node.mu:
            doc = node._crew(cid)
            me = node.place.my_id()
            if doc.get("state") != "open" or crew_mod.member(doc, me) is None:
                raise store.CrewsError("You are no longer in this crew.")
            others = crew_mod.others(doc, me)
            names = [node._name_in(doc, p) for p in others]
        if not others:
            raise store.CrewsError("There is nobody else in this crew yet.")
        host = doc.get("role") == "host"
        self._queue(secrets.token_hex(8), cid, me, others if host else [doc["host"]], data)
        if host:
            self._said(cid, me)
        node.kick()
        return {"to": names}

    # Says in the crew's conversation that member ``by`` sent an entry (without its name: that is
    #   the entry's own text, which waits with it).
    def _said(self, cid: str, by: str) -> None:
        node = self.node
        with node.mu:
            doc = node._crew(cid)
        node._crew_line(doc, saying("{name} shared a custom entry with the crew.",
                                    name=node._name_in(doc, by)))

    # Keeps archive ``data`` until everyone in ``to`` has it.
    def _queue(self, eid: str, cid: str, by: str, to: list[str], data: bytes) -> None:
        with self._mu:
            file_lock.mkdir_private(self.root, parents=True, exist_ok=True)
            (self.root / f"{eid}.zip").write_bytes(data)
            private_json.write_json(self.root / f"{eid}.json", {"crew": cid, "by": by, "to": to})

    # Sends what waits to whoever can be reached (the node's delivery worker calls it, one round
    #   at a time; nothing else changes a file once it is queued).
    def deliver(self) -> None:
        with self._mu:
            waiting = sorted(self.root.glob("*.json")) if self.root.is_dir() else []
        for path in waiting:
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            left = self._send(path, row)
            if left and left != row.get("to"):
                private_json.write_json(path, {**row, "to": left})
            elif not left:
                path.unlink(missing_ok=True)
                path.with_suffix(".zip").unlink(missing_ok=True)

    # Returns: Who of ``row``'s "to" still has to be sent the file beside ``path``.
    def _send(self, path: Path, row: dict) -> list[str]:
        node, left = self.node, []
        doc = node.place.crew_doc(str(row.get("crew") or "")) or {}
        if doc.get("state") != "open":
            return left
        for pid in row.get("to") or []:
            if crew_mod.member(doc, pid) is None:
                continue
            if not node._due(pid):
                left.append(pid)
                continue
            try:
                out = node.send(pid, {"t": "crew.entry", "crew": doc["id"], "id": path.stem,
                                      "by": row["by"]}, path.with_suffix(".zip"))
            except (transport.Unreachable, store.CrewsError):
                node._unreached(pid)
                left.append(pid)
                continue
            if out.get("ok") is False:
                # (Their Haskap would not take it: sending it again would change nothing.)
                _log.info("crews: %s refused a custom entry", pid[:8])
        return left

    # A teammate's Haskap sends an entry.
    def _h_entry(self, peer, how, msg, body):
        cid = wire.token(msg, "crew", r"crew-[0-9a-f]{16}")
        eid = wire.token(msg, "id", _ID)
        by = wire.token(msg, "by", r"[0-9a-f]{64}")
        node = self.node
        if body is None:
            raise wire.BadMessage("a custom entry comes with its file")
        with node.mu:
            doc = node._crew(cid)
            host = doc.get("role") == "host"
            allowed = crew_mod.member(doc, peer) is not None if host else doc.get("host") == peer
            if not allowed or doc.get("state") != "open":
                raise store.CrewRefused("you are not in that crew")
            # (On its host an entry is always from who sent it, whatever the message says.)
            by = peer if host else by
            if crew_mod.member(doc, by) is None or by == node.place.my_id():
                raise store.CrewRefused("you are not in that crew")
            seen = [x for x in doc.get("entry_ids") or [] if re.fullmatch(_ID, str(x))]
            if eid in seen:
                return {"t": "ok", "ok": True, "repeated": True}
        data = Path(body).read_bytes()
        try:
            self.received.take(data, "crew", node._name_in(doc, by), by, cid)
        except CustomRefused as exc:
            raise store.CrewWrong(exc.say) from None
        with node.mu:
            doc = node._crew(cid)
            doc["entry_ids"] = [*seen, eid][-SEEN:]
            node.place.write_crew(doc)
        if host:
            others = [p for p in crew_mod.others(doc, node.place.my_id()) if p != by]
            if others:
                self._queue(eid, cid, by, others, data)
                node.kick()
            self._said(cid, by)
        return {"t": "ok", "ok": True}
