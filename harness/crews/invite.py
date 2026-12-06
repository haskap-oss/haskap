# harness/crews/invite.py
# Purpose: Adding a person: the one-time link you send them, and the six emoji you both check
#   before either Haskap trusts the other. Keeps each invite's state in this process's memory
#   and makes the link and the emoji; the messages that carry them are harness.crews.node's.
# Used by: harness.crews.node, harness.ui.crews_routes, tests/crews.
#
# How adding Sam works:
#   1. You make a link: haskap://add#<payload>, the payload base64url JSON {"v": 2, "id": your
#      Crew ID, "r": your home relay, "a": your direct addresses, "s": a one-time secret (16
#      random bytes), "x": when it stops working, "n": your name}. It works once and for
#      LINK_SECONDS; only the secret's SHA-256 is kept here.
#   2. Sam pastes it into their Haskap, which connects to your Crew ID (Iroh's QUIC with TLS
#      checks the far end holds that key, so Sam reaches you and no one else) and sends the
#      secret, Sam's name and a commitment: the SHA-256 of 32 random bytes of its own (Sam's
#      nonce), not the bytes. Your Haskap takes the first right secret and refuses any later
#      one, and answers with 32 random bytes of its own (your nonce); it does not trust Sam yet.
#   3. Sam's Haskap then reveals its nonce (add.reveal); yours checks it against the commitment
#      and ends the adding when it does not hold.
#   4. Both Haskaps show six emoji from SHA-256 over both Crew IDs, the secret and both nonces
#      (sas). Anyone who took the link first, or changed it on the way, has another key, so
#      their emoji differ. And no one can choose a key or a nonce that makes them agree: each
#      side's nonce is fixed (Sam's by its commitment) before it sees the other's, so someone in
#      between gets one guess in 2^36, not a search through keys within the link's ten minutes.
#      You check them together in person or on a call (not by text: someone in between could
#      change both), and each presses "They match".
#   5. Each Haskap adds the other only once both pressed it; either "They're different" ends
#      it, and so does the link's time running out first.
# A secret is compared in constant time. Wrong secrets are counted per Crew ID that sent them;
# past MAX_BAD that ID is refused for the rest of the hour. Nothing here is written to disk.

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass, field

from harness.crews import store
from harness.ui.words import saying, saying_text

# How long a link works.
LINK_SECONDS = 600
# How far another computer's clock may differ before its link is refused here unopened.
CLOCK_SLACK = 3600
# How long both of you have to check the emoji once the link was opened.
CHECK_SECONDS = 600
# Wrong secrets one Crew ID may send in BAD_WINDOW before it is refused.
MAX_BAD = 5
BAD_WINDOW = 3600
# The most links waiting at once.
MAX_OPEN = 20
SCHEME = "haskap://add#"
# The emoji both of you compare (64, so each carries 6 bits), each with its name.
EMOJI = (
    ("🐶", "Dog"), ("🐱", "Cat"), ("🦁", "Lion"), ("🐎", "Horse"), ("🦄", "Unicorn"),
    ("🐷", "Pig"), ("🐘", "Elephant"), ("🐰", "Rabbit"), ("🐼", "Panda"), ("🐓", "Rooster"),
    ("🐧", "Penguin"), ("🐢", "Turtle"), ("🐟", "Fish"), ("🐙", "Octopus"),
    ("🦋", "Butterfly"), ("🌷", "Flower"), ("🌳", "Tree"), ("🌵", "Cactus"),
    ("🍄", "Mushroom"), ("🌏", "Globe"), ("🌙", "Moon"), ("☁️", "Cloud"), ("🔥", "Fire"),
    ("🍌", "Banana"), ("🍎", "Apple"), ("🍓", "Strawberry"), ("🌽", "Corn"), ("🍕", "Pizza"),
    ("🎂", "Cake"), ("❤️", "Heart"), ("😀", "Smiley"), ("🤖", "Robot"), ("🎩", "Hat"),
    ("👓", "Glasses"), ("🔧", "Spanner"), ("🎅", "Santa"), ("👍", "Thumbs up"),
    ("☂️", "Umbrella"), ("⌛", "Hourglass"), ("⏰", "Clock"), ("🎁", "Gift"),
    ("💡", "Light bulb"), ("📕", "Book"), ("✏️", "Pencil"), ("📎", "Paperclip"),
    ("✂️", "Scissors"), ("🔒", "Lock"), ("🔑", "Key"), ("🔨", "Hammer"), ("☎️", "Telephone"),
    ("🏁", "Flag"), ("🚂", "Train"), ("🚲", "Bicycle"), ("✈️", "Aeroplane"), ("🚀", "Rocket"),
    ("🏆", "Trophy"), ("⚽", "Ball"), ("🎸", "Guitar"), ("🎺", "Trumpet"), ("🔔", "Bell"),
    ("⚓", "Anchor"), ("🎧", "Headphones"), ("📁", "Folder"), ("📌", "Pin"),
)
assert len(EMOJI) == 64


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _h(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# How many random bytes each side's nonce has.
NONCE_BYTES = 32


# Returns: The commitment to ``nonce``: what the joiner sends before it sees the inviter's.
def commitment(nonce: bytes) -> str:
    return hashlib.sha256(b"haskap-crews-commit/2\x00" + nonce).hexdigest()


# Returns: The six emoji (each {"emoji", "name"}) both Haskaps show for adding the person
#   with Crew ID ``joiner`` through the link of ``inviter`` with ``secret``, with each side's
#   nonce (the joiner's committed to before it saw the inviter's).
def sas(inviter: str, joiner: str, secret: bytes, inviter_nonce: bytes,
        joiner_nonce: bytes) -> list[dict]:
    digest = hashlib.sha256(b"haskap-crews-sas/2\x00" + inviter.encode() + b"\x00"
                            + joiner.encode() + b"\x00" + secret + b"\x00" + inviter_nonce
                            + b"\x00" + joiner_nonce).digest()
    bits = int.from_bytes(digest[:5], "big") >> 4        # 36 bits
    return [{"emoji": EMOJI[(bits >> (6 * (5 - i))) & 63][0],
             "name": EMOJI[(bits >> (6 * (5 - i))) & 63][1]} for i in range(6)]


# What a link carries, once read.
@dataclass(frozen=True)
class Link:
    id: str
    relay: str
    addrs: tuple[str, ...]
    secret: bytes
    expires: float
    name: str


# Returns: The link text for an invite.
def link_text(*, inviter: str, relay: str, addrs, secret: bytes, expires: float,
              name: str) -> str:
    doc = {"v": 2, "id": inviter, "r": relay or "", "a": [str(a) for a in addrs][:8],
           "s": _b64(secret), "x": int(expires), "n": name}
    return SCHEME + _b64(json.dumps(doc, separators=(",", ":")).encode())


# Returns: The link pasted as ``text`` (spaces around it allowed).
# Errors: store.CrewsError in the person's words when it is not a Haskap link, is damaged or
#   has stopped working.
def read_link(text, now: float | None = None) -> Link:
    raw = str(text or "").strip()
    if not raw.startswith(SCHEME):
        raise store.CrewsError("That is not a Haskap add link. It starts with haskap://add#.")
    try:
        doc = json.loads(_unb64(raw[len(SCHEME):]))
    except (ValueError, UnicodeDecodeError):
        raise store.CrewsError("That link is damaged. Ask for a new one.") from None
    if not isinstance(doc, dict) or doc.get("v") != 2:
        raise store.CrewsError("That link is from another version of Haskap. Both of you need "
                               "the latest Haskap to add each other: update, then make a new "
                               "link.")
    pid, secret_text = doc.get("id"), doc.get("s")
    if not isinstance(pid, str) or not store.ID.match(pid) or not isinstance(secret_text, str):
        raise store.CrewsError("That link is damaged. Ask for a new one.")
    try:
        secret = _unb64(secret_text)
    except ValueError:
        raise store.CrewsError("That link is damaged. Ask for a new one.") from None
    if len(secret) != 16:
        raise store.CrewsError("That link is damaged. Ask for a new one.")
    expires = doc.get("x")
    if not isinstance(expires, int) or isinstance(expires, bool):
        raise store.CrewsError("That link is damaged. Ask for a new one.")
    # (Its time is the inviter's clock, which may differ from this one: here it is refused only
    # well past it; the inviter's Haskap keeps its own time exactly.)
    if (now if now is not None else time.time()) >= expires + CLOCK_SLACK:
        raise store.CrewsError("That link has stopped working (links work for 10 minutes). "
                               "Ask for a new one.")
    relay = doc.get("r") if isinstance(doc.get("r"), str) else ""
    addrs = tuple(a for a in (doc.get("a") or []) if isinstance(a, str) and len(a) <= 64)[:8]
    name = doc.get("n") if isinstance(doc.get("n"), str) else ""
    try:
        name = store.clean_name(name)
    except store.CrewsError:
        name = pid[:8]
    return Link(id=pid, relay=relay[:300], addrs=addrs, secret=secret, expires=float(expires),
                name=name)


# One adding, on either side. ``side`` is "inviter" (you made the link) or "joiner" (you
# pasted it).
@dataclass
class Adding:
    id: str
    side: str
    created: float
    expires: float
    secret_hash: str = ""
    secret: bytes = b""            # kept until the emoji are made, then only for sas
    nonce: bytes = b""             # this side's random bytes for the emoji
    commit_there: str = ""         # the inviter's: the joiner's commitment to its nonce
    other_id: str = ""
    other_name: str = ""
    emoji: list = field(default_factory=list)
    state: str = "waiting"         # waiting, opened, done, failed
    confirmed_here: bool = False
    confirmed_there: bool = False
    why: object = ""               # for failed: a saying (or plain text), in the person's words

    def view(self, now: float) -> dict:
        return {"id": self.id, "side": self.side, "state": self.state,
                "other": {"id": self.other_id, "name": self.other_name} if self.other_id
                else None, "emoji": list(self.emoji), "confirmed_here": self.confirmed_here,
                "confirmed_there": self.confirmed_there, "why": saying_text(self.why),
                "seconds_left": max(0, int(self.expires - now))}


# Every adding in progress on this Haskap (in memory only).
class Addings:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.mu = threading.Lock()
        self.items: dict[str, Adding] = {}
        self.bad: dict[str, list[float]] = {}

    def _expire(self, now: float) -> None:
        for a in self.items.values():
            if a.state in ("waiting", "opened") and now >= a.expires:
                a.state, a.why = "failed", (saying("The link stopped working before it was "
                                                   "opened.") if a.state == "waiting" else
                                            saying("The time to check the emoji ran out."))
        # Finished ones are kept a while for the page to show, then dropped.
        for k in [k for k, a in self.items.items()
                  if a.state in ("done", "failed") and now - a.expires > 3600]:
            del self.items[k]

    # Returns: (the adding, the secret for the link) for a new link of yours.
    def make_link(self) -> tuple[Adding, bytes]:
        with self.mu:
            now = self.clock()
            self._expire(now)
            if sum(a.state == "waiting" for a in self.items.values()) >= MAX_OPEN:
                raise store.CrewsError("Too many links are waiting to be opened. Cancel one, "
                                       "or wait for them to stop working.")
            secret = secrets.token_bytes(16)
            a = Adding(id=secrets.token_hex(8), side="inviter", created=now,
                       expires=now + LINK_SECONDS, secret_hash=_h(secret))
            self.items[a.id] = a
            return a, secret

    # Your link was opened by Crew ID ``joiner`` with ``secret``, their name and ``commit``
    #   (their commitment to their nonce): the first right secret takes the link. Its emoji wait
    #   for their nonce (revealed).
    # Returns: The adding it opened (its ``nonce`` is what to answer with).
    # Errors: store.CrewsError when the secret is not one of a waiting link (counted against
    #   ``joiner``), the link stopped working or was already used, or ``joiner`` is refused.
    def opened(self, joiner: str, secret: bytes, name: str, me: str, commit: str) -> Adding:
        with self.mu:
            now = self.clock()
            self._expire(now)
            recent = [t for t in self.bad.get(joiner, []) if now - t < BAD_WINDOW]
            self.bad[joiner] = recent
            if len(recent) >= MAX_BAD:
                raise store.CrewsError("refused")
            got = _h(secret) if isinstance(secret, bytes) and len(secret) == 16 else ""
            match = next((a for a in self.items.values() if a.side == "inviter"
                          and got and hmac.compare_digest(a.secret_hash, got)), None)
            if match is None:
                recent.append(now)
                raise store.CrewsError("That link is not one this Haskap made, or it was "
                                       "cancelled.")
            if match.state == "failed":
                raise store.CrewsError("That link has stopped working or was cancelled. Ask "
                                       "for a new one.")
            if match.state != "waiting":
                raise store.CrewsError("That link was already used. Ask for a new one.")
            if joiner == me:
                raise store.CrewsError("That is your own link.")
            match.state, match.other_id = "opened", joiner
            try:
                match.other_name = store.clean_name(name)
            except store.CrewsError:
                match.other_name = joiner[:8]
            # (Its emoji once their nonce is revealed and holds to their commitment.)
            match.secret, match.commit_there = secret, commit
            match.nonce = secrets.token_bytes(NONCE_BYTES)
            match.expires = now + CHECK_SECONDS
            return match

    # The joiner ``joiner`` revealed its ``nonce`` for your link it opened: checked against the
    #   commitment it sent first, then the emoji are made.
    # Returns: The adding.
    # Errors: store.CrewsError when no adding of yours waits for it, or the nonce does not
    #   hold to its commitment (the adding then ends: someone in between, or a fault).
    def revealed(self, joiner: str, nonce: bytes, me: str) -> Adding:
        with self.mu:
            self._expire(self.clock())
            a = next((x for x in self.items.values() if x.side == "inviter"
                      and x.other_id == joiner and x.state == "opened" and not x.emoji), None)
            if a is None:
                raise store.CrewsError("That adding has ended.")
            good = isinstance(nonce, bytes) and len(nonce) == NONCE_BYTES \
                and hmac.compare_digest(commitment(nonce), a.commit_there)
            if not good:
                a.state, a.secret = "failed", b""
                a.why = saying("Their Haskap's check did not hold, so no one was added. Start "
                               "again with a new link.")
                raise store.CrewsError("That check did not hold. The adding has ended.")
            a.emoji = sas(me, joiner, a.secret, a.nonce, nonce)
            return a

    # Returns: A joiner's adding for a link you pasted (to be opened by node).
    def joining(self, link: Link) -> Adding:
        with self.mu:
            now = self.clock()
            self._expire(now)
            a = Adding(id=secrets.token_hex(8), side="joiner", created=now,
                       expires=min(link.expires, now + LINK_SECONDS), secret=link.secret,
                       other_id=link.id, other_name=link.name,
                       nonce=secrets.token_bytes(NONCE_BYTES))
            self.items[a.id] = a
            return a

    # The inviter answered your opening with its nonce, and took your revealed one: show the
    #   emoji.
    def joined(self, aid: str, me: str, inviter_nonce: bytes) -> Adding:
        with self.mu:
            a = self.items[aid]
            a.state = "opened"
            a.emoji = sas(a.other_id, me, a.secret, inviter_nonce, a.nonce)
            a.expires = self.clock() + CHECK_SECONDS
            return a

    # Returns: The adding ``aid``.
    # Errors: store.CrewsError when there is none.
    def get(self, aid: str) -> Adding:
        with self.mu:
            self._expire(self.clock())
            a = self.items.get(aid)
            if a is None:
                raise store.CrewsError("That adding has ended. Start again.")
            return a

    # Records a "They match" (``here``: yours; else theirs).
    # Returns: Whether both have now pressed it (the adding is then done).
    def confirm(self, aid: str, *, here: bool) -> bool:
        with self.mu:
            self._expire(self.clock())
            a = self.items.get(aid)
            if a is None or a.state != "opened":
                if a is not None and a.state == "waiting":
                    raise store.CrewsError("The link has not been opened yet.")
                raise store.CrewsError("That adding has ended. Start again.")
            # (Nothing is matched before both sides' emoji exist.)
            if not a.emoji:
                raise store.CrewsError("The emoji are not ready yet. Try again in a moment.")
            if here:
                a.confirmed_here = True
            else:
                a.confirmed_there = True
            if a.confirmed_here and a.confirmed_there:
                a.state, a.secret, a.nonce = "done", b"", b""
                return True
            return False

    # Ends the adding ``aid`` as failed with ``why`` (a saying or plain text: a "They're
    #   different", a cancel, a lost connection). One already done stays done.
    def fail(self, aid: str, why) -> None:
        with self.mu:
            a = self.items.get(aid)
            if a is not None and a.state != "done":
                a.state, a.why, a.secret, a.nonce = "failed", why, b"", b""

    # Returns: Every adding's view, newest first.
    def views(self) -> list[dict]:
        with self.mu:
            now = self.clock()
            self._expire(now)
            return [a.view(now) for a in sorted(self.items.values(), key=lambda a: -a.created)]
