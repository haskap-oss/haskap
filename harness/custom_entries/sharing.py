# harness/custom_entries/sharing.py
# Purpose: Sending a custom entry to somebody (what is sent, looked at first) and taking one in:
#   as a file, or from a teammate over a crew. One received waits here, inert, until the person
#   has seen what it can access and approved it.
# Used by: harness.crews.entries (a crew's chat), harness.ui.custom_entries_routes.
#
# What is sent is Haskap's own copy of the version the person approved, so it is what they looked
# at and what passed the checks: its files alone, never a key, an account, a run's record or
# this computer's paths. A likely secret or a path of the person's in it stops the sending.
#
# What is received is unpacked into Haskap's private data and only read: nothing of it is run,
# imported or installed, it is not in the person's folder, and Haskap's model is not told of it.
# Approving it puts it into the person's folder and starts Haskap's own checks: the sender's
# word that it passed is not even carried.

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path

from harness.custom_entries import archive, checking, folder, manifest, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.runtime import file_lock, private_json
from harness.ui.words import said_error_text

# The most received entries that wait for an answer, and from one sender.
MAX_WAITING, MAX_FROM_ONE = 20, 5
_ID = re.compile(r"^[0-9a-f]{16}$")
_HOME = re.compile(r"(/home/|/Users/|[A-Za-z]:\\+Users\\+)([^/\\\s\"'<>]+)")


# ------------------------------------------------------------------ sending one

# Returns: What sending entry ``slug`` would send: {"name", "files": [{"path", "size"}], "bytes",
#   "stops": [{"file", "line", "kind": "secret" | "path", "said"}]}: what is in it that may not be
#   sent, in words too.
# Errors: CustomRefused when it is not an approved entry that passed its checks.
def outgoing(slug: str) -> dict:
    e, where = _sendable(slug)
    items = folder.files(where)
    stops = [{"file": f, "line": n, "kind": "secret"} for f, n, _k in checking.secrets_in(where)]
    stops += [{"file": f, "line": n, "kind": "path"} for f, n in personal_paths(where)]
    return {"name": e.manifest.name, "bytes": sum(i.size for i in items),
            "files": [{"path": i.rel, "size": i.size} for i in items],
            "stops": [{**x, "said": said_error_text(_stopped(x))} for x in stops[:20]]}


# Returns: Why the entry cannot be sent, for one of its stops ``x`` (outgoing).
def _stopped(x: dict) -> CustomRefused:
    if x["kind"] == "secret":
        return CustomRefused("It cannot be sent: {file} has what looks like a secret on line "
                             "{line}.", file=x["file"], line=x["line"])
    return CustomRefused("It cannot be sent: {file} names a folder of this computer on line "
                         "{line}.", file=x["file"], line=x["line"])


# Returns: Entry ``slug`` as one file: (its bytes, a name for it).
# Errors: CustomRefused, as outgoing, and when it holds something that may not be sent.
def packed(slug: str) -> tuple[bytes, str]:
    stops = outgoing(slug)["stops"]
    if stops:
        raise _stopped(stops[0])
    return archive.pack(_sendable(slug)[1]), slug + archive.SUFFIX


# Returns: Entry ``slug``, and the folder of the version of it that is sent.
def _sendable(slug: str):
    e = registry.get(manifest.PREFIX + slug)
    if e is None:
        raise CustomRefused("Approve it first.")
    why = registry.why_not(e)
    if why is not None:
        raise why
    return e, store.version_dir(e.slug, e.digest)


# Returns: Where the entry in ``where`` names this person's home folder or somebody's:
#   [(file, line)].
def personal_paths(where: Path) -> list[tuple[str, int]]:
    homes = [h for h in {str(Path.home()), os.path.realpath(Path.home())} if len(h) > 3]
    out = []
    for i in folder.files(where):
        text = folder.read(where, i.rel).decode("utf-8", errors="replace")
        for n, line in enumerate(text.split("\n"), 1):
            named = _HOME.search(line)
            if any(h in line for h in homes) or (named and named[2].lower() not in (
                    "user", "you", "me", "name", "username", "example", "alice", "bob")):
                out.append((i.rel, n))
                break
    return out


# ------------------------------------------------------------------ receiving one

# The entries somebody sent, each in a folder of its own: entry/ (its files as they came) and
# received.json (who sent it, and when).
class Received:
    def __init__(self, root: Path | None = None) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root or store.place() / "received"

    def _at(self, rid: str) -> Path:
        if not _ID.match(str(rid or "")):
            raise CustomRefused("There is no such custom entry.")
        return self.root / rid

    # Keeps the entry in archive ``data``, from ``origin`` ("file" | "crew"), sent by ``sender``
    #   (their name) with id ``by`` in crew ``crew``. The same bytes from the same sender are
    #   kept once.
    # Returns: Its id here.
    # Errors: CustomRefused: not an entry, or too many are waiting.
    def take(self, data: bytes, origin: str, sender: str = "", by: str = "", crew: str = ""
             ) -> str:
        waiting = self.rows()
        if len(waiting) >= MAX_WAITING or (by and sum(r["by"] == by for r in waiting)
                                           >= MAX_FROM_ONE):
            raise CustomRefused("Too many custom entries wait for an answer already.")
        rid = secrets.token_hex(8)
        work = self.root / f".new-{rid}"
        file_lock.mkdir_private(self.root, parents=True, exist_ok=True)
        try:
            archive.unpack(data, work / "entry")
            digest = folder.digest(work / "entry")
            again = next((r["id"] for r in waiting if (r["digest"], r["by"]) == (digest, by)),
                         None)
            if again:
                return again
            private_json.write_json(work / "received.json", {
                "origin": origin, "from": str(sender)[:80], "by": by, "crew": crew,
                "digest": digest, "at": time.time()})
            file_lock.replace(work, self.root / rid)
        finally:
            if work.exists():
                file_lock.rmtree(work, ignore_errors=True)
        return rid

    # Returns: What waits, newest first: [{"id", "origin", "from", "by", "crew", "digest", "at"}].
    def rows(self) -> list[dict]:
        out = []
        for p in self.root.glob("*/received.json") if self.root.is_dir() else ():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if _ID.match(p.parent.name) and isinstance(doc, dict):
                out.append({**{k: str(doc.get(k) or "") for k in (
                    "origin", "from", "by", "crew", "digest")}, "id": p.parent.name,
                    "at": private_json.number(doc.get("at"))})
        return sorted(out, key=lambda r: -r["at"])

    # Returns: Row ``rid`` with its entry read (never run): {..., "authored", "packages",
    #   "problem", "slug": the entry of the person's it is a new version of, "" for a new one}.
    def look(self, rid: str) -> dict:
        where = self._at(rid)
        row = next((r for r in self.rows() if r["id"] == rid), None)
        if row is None:
            raise CustomRefused("There is no such custom entry.")
        digest, a, packages, why = store.examined(where / "entry")
        slug = self._newer(row, a) if a is not None else ""
        if why is None:
            why = store.name_refusal(a.name, slug)
        if why is None and digest != row["digest"]:
            why = CustomRefused("There is no such custom entry.")
        return {**row, "authored": a, "packages": packages, "problem": why, "slug": slug,
                "where": where / "entry"}

    # Returns: The person's entry that a received one named as ``a`` replaces when approved: one
    #   of the same name that the same teammate sent; "" for none.
    @staticmethod
    def _newer(row: dict, a: manifest.Authored) -> str:
        for slug in folder.slugs() if row["by"] else ():
            rec = store.record(slug)
            if rec.get("by") != row["by"]:
                continue
            try:
                name = manifest.authored(folder.of(slug)).name
            except CustomRefused:
                continue
            if manifest.plain_name(name) == manifest.plain_name(a.name):
                return slug
        return ""

    # Adds received entry ``rid`` as the version ``seen``, the hash of what the person was shown:
    #   into their folder, approved, still to be checked before it can run.
    # Returns: The entry (store.View).
    # Errors: CustomRefused.
    def approve(self, rid: str, seen: str) -> store.View:
        got = self.look(rid)
        if got["problem"] is not None:
            raise got["problem"]
        if got["digest"] != seen:
            raise CustomRefused("Its folder changed since you looked at it. Look at it again "
                                "before you approve it.")
        slug = got["slug"] or store.free_slug(got["authored"].name)
        store.place_in_folder(slug, got["where"])
        store.came_from(slug, got["origin"], got["from"], by=got["by"])
        v = store.approve(slug, seen)
        self.discard(rid)
        return v

    # Deletes received entry ``rid``: Not now.
    def discard(self, rid: str) -> None:
        where = self._at(rid)
        if where.is_dir() and not where.is_symlink():
            shutil.rmtree(where, ignore_errors=True)
