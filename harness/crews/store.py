# harness/crews/store.py
# Purpose: Where Crews keeps what it knows on this computer: whether Crews is on, your key and
#   the name your teammates see, the people you added, your crew defaults
#   (harness.crews.rules) and each crew's record, all in Haskap's settings folder, which every
#   sandbox hides; and the crews' working copies in Haskap's data folder.
# Used by: harness.crews.node (the running side), harness.crews.invite, harness.ui.crews_routes,
#   tests/crews.
#
# <settings>/crews/
#   key            your Crews key: 32 random bytes (an Ed25519 secret key), 0600. It never
#                  leaves this computer; your Crew ID is its public half.
#   me.json        {"version": 1, "on": bool, "name": <the name teammates see>,
#                   "turned_on_at", "relay": <a relay address of your own, "" for Iroh's
#                   public relays>, "translate": bool (teammates' messages translated for you;
#                   on unless false), "ask_first": bool (an invite to a crew waits for your
#                   Join; off, as before, you are in a crew as soon as someone brings you)}
#   invites.json   {"version": 1, "invites": [{"crew", "name", "host", "host_name", "via",
#                   "at", "joining" (Join was pressed; the host's invite is taken)}]}: the crews
#                   you were asked to join, waiting for Join or Decline
#   people.json    {"version": 1, "people": [{"id": <their Crew ID, 64 hex>, "name": <the
#                   name they gave>, "added": <time>, "how": "emoji", "relay", "addrs" (how
#                   their Haskap was last reached)}]}
#   defaults.json  your crew defaults (harness.crews.rules)
#   crews/<id>.json  one crew's record (harness.crews.crew)
# <data>/crews/<crew id>/   that crew's working copies (harness.crews.copies)
# Every file is written 0600 and atomically (harness.runtime.private_json). Nothing here sends
# anything.

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path

from harness.runtime import file_lock, private_json
from harness.ui.words import Said, said_error_text

# A Crew ID: an Iroh endpoint id, the hex of an Ed25519 public key.
ID = re.compile(r"^[0-9a-f]{64}$")
# The longest name a person gives themselves.
MAX_NAME = 40
# The most people one Haskap keeps.
MAX_PEOPLE = 200
# The most crew invites kept waiting for Join or Decline (the oldest go first).
MAX_INVITES = 50
_MU = threading.RLock()


# A refusal kept as its saying (harness.ui.words.Said): whoever reads it is shown it in their
#   own language: the person here (shown), or the person on another Haskap a handler's refusal
#   goes back to (the transport sends the saying beside its English). str() is its English.
# Crews cannot do what was asked (shown to the person in their language).
class CrewsError(Said, RuntimeError):
    pass


# Another Haskap may not ask that of this one (a PermissionError, sent back as its saying).
class CrewRefused(Said, PermissionError):
    pass


# What another Haskap asked is not right (a ValueError, sent back as its saying).
class CrewWrong(Said, ValueError):
    pass


# Returns: An error's saying when it has one (a crews refusal), else its text.
def saying_of(exc: BaseException):
    return getattr(exc, "say", None) or str(exc)


# Returns: An error as the person here is shown it: a crews refusal in their language, any
#   other as it is.
def shown(exc: BaseException) -> str:
    return said_error_text(exc)


# Returns: (True, "") when Crews can run on this computer, else (False, why in the person's
#   words): it needs Iroh's library, which has builds for Linux (x86-64, arm64), macOS on
#   Apple silicon and Windows x64 only.
def available() -> tuple[bool, str]:
    try:
        import iroh  # noqa: F401
    except ImportError:
        return False, ("Crews can't run on this computer yet: the secure connection library it "
                       "uses has no build for it. It runs on Linux, Macs with Apple silicon "
                       "and Windows x64.")
    except OSError as exc:
        return False, f"Crews can't run on this computer: its connection library would not load ({exc})."
    return True, ""


# Returns: ``name`` tidied (spaces joined, control characters out, at most MAX_NAME).
# Errors: CrewsError when nothing is left.
# Returns: ``value`` as plain text on one line: control characters, line breaks and invisible
#   formatting (text-direction overrides, zero-width spaces) left out or made spaces, spaces
#   run together. (A joiner inside an emoji stays.)
def plain_text(value) -> str:
    out = []
    for ch in str(value or ""):
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat in ("Cf", "Co", "Cs", "Cn") and ch != "\u200d":
            continue
        else:
            out.append(ch)
    return unicodedata.normalize("NFC", " ".join("".join(out).split()))


def clean_name(name) -> str:
    text = plain_text(name)[:MAX_NAME].strip()
    if not text:
        raise CrewsError("Enter the name your teammates will see.")
    return text


# Where one Haskap's Crews state lives. Tests make two in one process.
class Place:
    def __init__(self, root: Path | None = None, copies: Path | None = None):
        self.root = Path(root) if root is not None else private_json.config_dir() / "crews"
        if copies is not None:
            self.copies = Path(copies)
        else:
            from harness import paths

            self.copies = paths.data_dir() / "crews" if root is None else self.root / "copies"

    # ---- reading and writing

    def _read(self, name: str) -> dict:
        try:
            doc = json.loads(file_lock.read_text(self.root / name, encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return {}
        return doc if isinstance(doc, dict) else {}

    def _write(self, name: str, doc: dict) -> None:
        private_json.write_json(self.root / name, doc)

    # ---- you

    # Returns: {"on", "name", "turned_on_at", "relay", "id" (your Crew ID, "" before your key
    #   is made)}.
    def me(self) -> dict:
        doc = self._read("me.json")
        name = doc.get("name") if isinstance(doc.get("name"), str) else ""
        relay = doc.get("relay") if isinstance(doc.get("relay"), str) else ""
        return {"on": doc.get("on") is True, "name": name[:MAX_NAME],
                "turned_on_at": private_json.number(doc.get("turned_on_at")),
                "relay": relay[:300], "id": self.my_id(), "ask_first": doc.get("ask_first") is True,
                "translate": doc.get("translate") is not False}

    # Returns: Your key's 32 secret bytes, made on first use (0600, never rewritten).
    def secret(self) -> bytes:
        path = self.root / "key"
        with _MU:
            try:
                raw = file_lock.read_bytes(path)
            except FileNotFoundError:
                raw = b""
            if len(raw) == 32:
                return raw
            if raw:
                raise CrewsError("Your Crews key on this computer is damaged. Turn Crews off "
                                 "and remove it to make a new one (your people will need to "
                                 "add you again).")
            from harness import paths

            paths.guard_write(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            os.chmod(path.parent, 0o700)
            raw = secrets.token_bytes(32)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.BINARY, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            return raw

    # Returns: Your Crew ID (the public half of your key), "" before the key is made or when
    #   Crews cannot run here.
    def my_id(self) -> str:
        try:
            raw = file_lock.read_bytes(self.root / "key")
        except OSError:
            return ""
        if len(raw) != 32:
            return ""
        try:
            return public_id(raw)
        except (ImportError, OSError):
            return ""

    # Turns Crews on with the name your teammates see (the person's own step-up check, a
    # password and an emailed code, is the caller's: harness.ui.crews_routes).
    def turn_on(self, name) -> dict:
        ok, why = available()
        if not ok:
            raise CrewsError(why)
        name = clean_name(name)
        self.secret()
        with _MU:
            doc = self._read("me.json")
            doc.update(version=1, on=True, name=name, turned_on_at=time.time())
            self._write("me.json", doc)
        return self.me()

    # Turns Crews off: this Haskap stops listening and reaching out. Your key, your people
    # and your crews stay, so turning it on again needs no one to add you again.
    def turn_off(self) -> dict:
        with _MU:
            doc = self._read("me.json")
            doc.update(version=1, on=False)
            self._write("me.json", doc)
        return self.me()

    # Changes the name your teammates see.
    def set_name(self, name) -> dict:
        name = clean_name(name)
        with _MU:
            doc = self._read("me.json")
            doc.update(version=1, name=name)
            self._write("me.json", doc)
        return self.me()

    # Sets whether an invite to a crew waits for your Join ("Ask before joining a crew").
    def set_ask_first(self, on: bool) -> dict:
        with _MU:
            doc = self._read("me.json")
            doc.update(version=1, ask_first=bool(on))
            self._write("me.json", doc)
        return self.me()

    # Sets whether your teammates' messages are translated into your language ("Translate
    #   teammates' messages", harness.crews.translate; on until turned off).
    def set_translate(self, on: bool) -> dict:
        with _MU:
            doc = self._read("me.json")
            doc.update(version=1, translate=bool(on))
            self._write("me.json", doc)
        return self.me()

    # ---- the crews you were asked to join

    # Returns: The invites waiting for your Join or Decline, oldest first.
    def invites(self) -> list[dict]:
        out = []
        for row in self._read("invites.json").get("invites") or []:
            if isinstance(row, dict) and isinstance(row.get("crew"), str) \
                    and re.fullmatch(r"crew-[0-9a-f]{16}", row["crew"]) \
                    and isinstance(row.get("host"), str) and ID.match(row["host"]):
                out.append({"crew": row["crew"], "name": str(row.get("name") or "")[:MAX_NAME],
                            "host": row["host"],
                            "host_name": str(row.get("host_name") or "")[:MAX_NAME],
                            "via": row.get("via") if isinstance(row.get("via"), str) else "",
                            "at": private_json.number(row.get("at")),
                            "joining": row.get("joining") is True})
        return out

    # Keeps ``row`` as an invite waiting for you (in place of an earlier one to that crew); the
    #   oldest go past MAX_INVITES.
    def keep_invite(self, row: dict) -> None:
        with _MU:
            rows = [r for r in self.invites() if r["crew"] != row["crew"]] + [row]
            self._write("invites.json", {"version": 1, "invites": rows[-MAX_INVITES:]})

    # Removes the invite to crew ``cid``.
    # Returns: It, or None when there was none.
    def drop_invite(self, cid: str) -> dict | None:
        with _MU:
            rows = self.invites()
            found = next((r for r in rows if r["crew"] == cid), None)
            if found is not None:
                self._write("invites.json", {"version": 1,
                                             "invites": [r for r in rows if r["crew"] != cid]})
        return found

    # ---- your people

    # Returns: The people you added, oldest first: [{"id", "name", "added", "how"}]. Entries
    #   that are not well formed are passed over.
    def people(self) -> list[dict]:
        out, seen = [], set()
        for p in self._read("people.json").get("people") or []:
            if not isinstance(p, dict) or not isinstance(p.get("id"), str) \
                    or not ID.match(p["id"]) or p["id"] in seen:
                continue
            seen.add(p["id"])
            name = p.get("name") if isinstance(p.get("name"), str) else ""
            relay = p.get("relay") if isinstance(p.get("relay"), str) else ""
            addrs = [a for a in p.get("addrs") or [] if isinstance(a, str) and len(a) <= 64][:8]
            out.append({"id": p["id"], "name": name[:MAX_NAME] or p["id"][:8],
                        "added": private_json.number(p.get("added")),
                        "how": p.get("how") if p.get("how") in ("emoji",) else "emoji",
                        "relay": relay[:300], "addrs": addrs})
        return out

    # Remembers how the person ``pid`` was last reached (their relay and direct addresses), so
    #   this Haskap reaches them after a restart even without Iroh's discovery.
    def note_address(self, pid: str, relay: str, addrs) -> None:
        with _MU:
            people = self.people()
            for p in people:
                if p["id"] == pid:
                    new_addrs = [str(a)[:64] for a in addrs or []][:8]
                    if p["relay"] == relay and p["addrs"] == new_addrs:
                        return
                    p["relay"], p["addrs"] = str(relay or "")[:300], new_addrs
                    self._write("people.json", {"version": 1, "people": people})
                    return

    # Returns: The person with Crew ID ``pid``, or None when you have not added them.
    def person(self, pid: str) -> dict | None:
        return next((p for p in self.people() if p["id"] == pid), None)

    # Adds (or renames) the person with Crew ID ``pid`` after the six-emoji check.
    # Returns: Their entry.
    def add_person(self, pid: str, name, how: str = "emoji") -> dict:
        if not isinstance(pid, str) or not ID.match(pid):
            raise CrewsError("That is not a Crew ID.")
        if pid == self.my_id():
            raise CrewsError("That is your own Crew ID.")
        try:
            name = clean_name(name)
        except CrewsError:
            name = pid[:8]
        with _MU:
            people = [p for p in self.people() if p["id"] != pid]
            if len(people) >= MAX_PEOPLE:
                raise CrewsError("You can add at most {n} people.", n=MAX_PEOPLE)
            entry = {"id": pid, "name": name, "added": time.time(), "how": how, "relay": "",
                     "addrs": []}
            self._write("people.json", {"version": 1, "people": people + [entry]})
        return entry

    # Removes the person with Crew ID ``pid``: nothing from them is accepted from now on.
    # Returns: Whether they were on your list.
    def remove_person(self, pid: str) -> bool:
        with _MU:
            people = self.people()
            kept = [p for p in people if p["id"] != pid]
            if len(kept) == len(people):
                return False
            self._write("people.json", {"version": 1, "people": kept})
        return True

    # ---- crews

    def crew_path(self, cid: str) -> Path:
        if not re.fullmatch(r"crew-[0-9a-f]{16}", cid or ""):
            raise CrewsError("That is not a crew.")
        return self.root / "crews" / f"{cid}.json"

    # Returns: The record of crew ``cid``, or None when this Haskap has none.
    def crew_doc(self, cid: str) -> dict | None:
        try:
            doc = json.loads(file_lock.read_text(self.crew_path(cid), encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return doc if isinstance(doc, dict) else None

    def write_crew(self, doc: dict) -> None:
        private_json.write_json(self.crew_path(doc["id"]), doc)

    # Returns: Every crew's id this Haskap keeps.
    def crew_ids(self) -> list[str]:
        try:
            names = sorted((self.root / "crews").iterdir())
        except OSError:
            return []
        return [p.stem for p in names if re.fullmatch(r"crew-[0-9a-f]{16}\.json", p.name)]


# Returns: The Crew ID of the secret key ``raw`` (32 bytes).
def public_id(raw: bytes) -> str:
    import iroh

    return str(iroh.SecretKey.from_bytes(raw).public())
