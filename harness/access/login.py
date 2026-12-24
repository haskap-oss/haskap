# harness/access/login.py
# Purpose: Emailed sign-in codes and the owner's sign-in with a password and a code.
# Used by: harness.access.web, harness.ui.setup_routes.
#
# A challenge is one step waiting for a code: a sign-in, the owner's enrollment
# or recovery on the setup page, or a change of the signed-in owner's password
# or address. Each challenge:
#   * belongs to one browser: it is found by its id and accepted only with its
#     binding, a secret only that browser holds (for a sign-in, one handed to
#     the browser that gave the password; on the setup page, the setup link's
#     token; for a change, the browser's session id). Only the binding's
#     SHA-256 is kept, compared in constant time;
#   * sends a six-digit code (secrets.randbelow) to each address it names: the
#     stored owner address for a sign-in (never one the request gives), or
#     both the current and the new address for a change of address. Every code
#     is needed;
#   * keeps each code only as HMAC-SHA256 under a key made when this process
#     starts, over the challenge id, purpose, owner subject, target and code.
#     A code expires after CODE_SECONDS, is replaced by a resent one, and works
#     once; the challenge ends when accepted and after MAX_ATTEMPTS wrong
#     codes, and lasts at most PENDING_SECONDS;
#   * may send again RESEND_SECONDS after the last send. An address receives at
#     most SENDS_PER_HOUR codes and RESENDS_PER_HOUR resends an hour, across
#     challenges.
#
# A wrong sign-in is refused with one sentence whatever was wrong (no owner,
# another address, the wrong password, no password stored), after the same
# scrypt work, and counted per client and account (FAILS_PER_ACCOUNT) and per
# client (FAILS_PER_CLIENT) in FAIL_WINDOW; past either limit every attempt
# waits.
#
# A sign-in whose code cannot be sent because the saved Gmail app password does
# not work (or none is saved) is held after the correct password: no code went
# out and nothing opens, but the same browser (its binding) may give a new app
# password (repair()). The code is then sent with it, still from the saved
# Gmail account and still to the stored owner address, and the caller saves the
# app password only once that code is entered.
#
# Challenges live in this process's memory only: a restart ends them all.
# Nothing here logs a code, a password, a binding or a session.

from __future__ import annotations

import collections
import hashlib
import hmac
import logging
import math
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from harness.access import config, mailer, owner, passwords

CODE_SECONDS = 600         # a code's life
PENDING_SECONDS = 1800     # a challenge's whole life, resends included
MAX_ATTEMPTS = 5           # wrong codes per challenge
RESEND_SECONDS = 30        # between two sends of one challenge
SENDS_PER_HOUR = 10        # codes per address an hour, first sends included
RESENDS_PER_HOUR = 5       # resends per address an hour
FAILS_PER_ACCOUNT = 5      # wrong passwords per client and account ...
FAILS_PER_CLIENT = 20      # ... and per client ...
FAIL_WINDOW = 900          # ... in this many seconds
MAX_PENDING = 256

log = logging.getLogger("harness.access")

START_AGAIN = "Start again."
WRONG = "That email address and password do not match. Check both and try again."


# A step that did not succeed: a short reason for the page, an actionable
# message, the HTTP status, and for a delivery failure the mailer's kind; wait
# is the retry delay in seconds and extra adds fields to the body.
class LoginError(Exception):
    # Stores the parts; the message is also the exception text.
    def __init__(self, reason: str, message: str, status: int = 400, *,
                 kind: str = "", wait: int = 0, extra: dict | None = None) -> None:
        super().__init__(message)
        self.reason, self.message, self.status = reason, message, status
        self.kind, self.wait = kind, wait
        self.extra = dict(extra or {})

    # Returns: The JSON error body the UI server sends: error, reason, extra fields,
    #   and kind and retry_in when set.
    def body(self) -> dict:
        out = {"error": self.message, "reason": self.reason, **self.extra}
        if self.kind:
            out["kind"] = self.kind
        if self.wait:
            out["retry_in"] = self.wait
        return out


# Returns: The SHA-256 hex digest of value ("" for None).
def _h(value: str) -> str:
    return hashlib.sha256((value or "").encode()).hexdigest()


# Returns: The address masked for display ("o***r@example.org"), or "your
#   address" when it has no domain.
def mask(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    if not domain:
        return "your address"
    shown = local[0] + "***" + (local[-1] if len(local) > 2 else "")
    return f"{shown}@{domain}"


# One address a challenge sends a code to: role "owner" (the stored address) or
# "new", and the stored HMAC of its current code.
@dataclass
class Target:
    role: str                                  # "owner" (stored address) or "new"
    to: str
    mac: str = field(default="", repr=False)


# One step waiting for codes (see the top of this file). data is applied by the
# caller on success; mail holds settings and credential to send with instead of
# the saved ones (memory only); held marks a sign-in waiting for a mail repair.
@dataclass
class Challenge:
    id: str
    purpose: str                               # sign_in, enroll, account, recover, password, email
    binding_hash: str = field(repr=False)
    subject: str                               # the owner it is for ("" for enroll)
    targets: list[Target]
    client: str
    origin: str
    created: float
    code_expires: float = 0.0
    attempts: int = 0
    sends: int = 0
    last_sent: float = 0.0
    data: dict = field(default_factory=dict, repr=False)   # what applies on success
    # Mail settings and credential to send with instead of the saved ones
    # (a Gmail app password being set up or repaired); memory only.
    mail: tuple | None = field(default=None, repr=False)
    held: bool = False                         # a sign-in waiting for a mail repair
    repairs: int = 0


# Counts events per key in a sliding window of window seconds (in memory).
class Window:
    # Inputs: window is the window length in seconds.
    def __init__(self, window: float) -> None:
        self.window = window
        self._events: dict[str, collections.deque] = {}

    # Returns: key's event times still inside the window (older ones dropped).
    # Side effects: Past 10,000 keys, drops keys with no recent event first, so
    #   memory stays bounded.
    def _q(self, key: str, now: float) -> collections.deque:
        if len(self._events) > 10_000:
            self._events = {k: q for k, q in self._events.items()
                            if q and q[-1] > now - self.window}
        q = self._events.setdefault(key, collections.deque())
        while q and q[0] <= now - self.window:
            q.popleft()
        return q

    # Returns: How many events key has in the window.
    def count(self, key: str, now: float) -> int:
        return len(self._q(key, now))

    # Returns: Seconds until one more event is allowed under limit (at least 1),
    #   0 when it is allowed now.
    def wait(self, key: str, now: float, limit: int) -> int:
        q = self._q(key, now)
        if len(q) < limit:
            return 0
        return max(1, math.ceil(q[len(q) - limit] + self.window - now))

    # Records one event for key at now.
    def add(self, key: str, now: float) -> None:
        self._q(key, now).append(now)

    # Forgets key's latest event (a reserved one that turned out not to count).
    def refund(self, key: str) -> None:
        q = self._events.get(key)
        if q:
            q.pop()

    # Forgets every event of key.
    def clear(self, key: str) -> None:
        self._events.pop(key, None)


# Password hashes (scrypt, about 128 MiB each) run at most this many at a time, so a burst
# of sign-ins cannot allocate memory without bound.
_HASHING = threading.BoundedSemaphore(2)


# Every open challenge of this process, and the rate limits on wrong passwords
# and code sends. Thread-safe (one lock); mail is sent outside the lock. clock
# and send are injectable for tests.
class Logins:
    # Makes this process's random HMAC key and empty challenge and rate tables.
    # Inputs: send defaults to mailer.send_code.
    def __init__(self, *, clock: Callable[[], float] = time.time,
                 send: Callable[..., str] | None = None) -> None:
        self.clock = clock
        self._send = send or mailer.send_code
        self._key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._pending: dict[str, Challenge] = {}
        self._fails = Window(FAIL_WINDOW)
        self._sent = Window(3600)
        self._resent = Window(3600)

    # Bookkeeping. Callers hold self._lock.

    # Drops challenges older than PENDING_SECONDS. The caller holds the lock.
    def _prune(self, now: float) -> None:
        for c in list(self._pending.values()):
            if now - c.created > PENDING_SECONDS:
                self._pending.pop(c.id, None)

    # Returns: The open challenge cid of one of purposes.
    # Errors: Raises LoginError 410 ("ended") when there is none, 403 ("binding")
    #   when binding is empty or its hash does not match (constant time).
    def _find(self, cid: str, binding: str, purposes: tuple[str, ...]) -> Challenge:
        c = self._pending.get(cid or "")
        if c is None or c.purpose not in purposes:
            raise LoginError("ended", "This code request has ended: it was used, it expired, "
                             "or Haskap restarted. " + START_AGAIN, 410)
        if not binding or not hmac.compare_digest(c.binding_hash, _h(binding)):
            raise LoginError("binding", "This code was asked for in another browser or tab. "
                             "Enter it there, or start again here.", 403)
        return c

    # Returns: The stored form of a code: HMAC-SHA256 under this process's key over
    #   the challenge id, purpose, subject, target role and address, and the code.
    def _mac(self, c: Challenge, t: Target, code: str) -> str:
        msg = f"{c.id}\0{c.purpose}\0{c.subject}\0{t.role}\0{t.to}\0{code}".encode()
        return hmac.new(self._key, msg, hashlib.sha256).hexdigest()

    # Returns: The rate-limit key of an address (a hash of it, normalised and
    #   lowercased).
    def _address_key(self, to: str) -> str:
        return _h("addr:" + config.normalise_email(to).lower())

    # Returns: Seconds until every target address may receive one more code under
    #   SENDS_PER_HOUR (and RESENDS_PER_HOUR with resend); 0 when now.
    def _send_wait(self, c: Challenge, now: float, *, resend: bool) -> int:
        wait = 0
        for t in c.targets:
            key = self._address_key(t.to)
            wait = max(wait, self._sent.wait(key, now, SENDS_PER_HOUR))
            if resend:
                wait = max(wait, self._resent.wait(key, now, RESENDS_PER_HOUR))
        return wait

    # Makes new codes for every target, stores their HMACs, counts the sends and
    # emails them, outside the lock (the caller holds none).
    # Errors: Raises LoginError 502 ("mail", with the mailer's kind) when a send
    #   fails; every code of the challenge is then invalidated.
    # Side effects: Sends email through the send function.
    def _deliver(self, c: Challenge, *, resend: bool) -> None:
        with self._lock:
            now = self.clock()
            codes = []
            for t in c.targets:
                code = f"{secrets.randbelow(1_000_000):06d}"
                t.mac = self._mac(c, t, code)
                codes.append((t, code))
                key = self._address_key(t.to)
                self._sent.add(key, now)
                if resend:
                    self._resent.add(key, now)
            c.code_expires = now + CODE_SECONDS
            c.sends += 1
            c.last_sent = now
        for t, code in codes:
            try:
                extra = {"mail": c.mail[0], "secret": c.mail[1]} if c.mail else {}
                transport = self._send(t.to, code, c.origin, purpose=c.purpose, **extra)
            except mailer.MailError as exc:
                with self._lock:
                    for x in c.targets:
                        x.mac = ""             # nothing sent works
                    c.code_expires = 0.0
                raise LoginError("mail", f"The code could not be emailed: {exc}.", 502,
                                 kind=exc.kind) from exc
            log.info("code sent for %s (%s)", c.purpose, transport)

    # Returns: What the page is shown of a challenge: its id, purpose, masked
    #   addresses and timings. Never a code or the binding.
    def _view(self, c: Challenge, now: float) -> dict:
        return {"pending": c.id, "purpose": c.purpose,
                "sent_to": [{"role": t.role, "address": mask(t.to)} for t in c.targets],
                "expires_in": max(0, int(c.code_expires - now)),
                "resend_in": max(0, math.ceil(c.last_sent + RESEND_SECONDS - now))}

    # Making a challenge.

    # Opens a challenge for purpose that binding alone can complete and sends a
    # code to each (role, address) in to.
    # Inputs: replace ends earlier challenges of the same purpose and binding
    #   first; mail is (MailSettings, credential) to send with instead of the
    #   saved settings; hold decides whether a delivery failure leaves the
    #   challenge open and held.
    # Returns: The challenge view.
    # Errors: Raises LoginError 503 ("busy") at MAX_PENDING open challenges, 429
    #   ("send_limit") past the hourly send limit, and the delivery LoginError;
    #   after a delivery failure the challenge is removed unless hold accepts it,
    #   in which case the error carries pending.
    def begin(self, purpose: str, *, binding: str, subject: str, to: list[tuple[str, str]],
              client: str = "", origin: str = "", data: dict | None = None,
              replace: bool = True, mail: tuple | None = None,
              hold: Callable[[LoginError], bool] | None = None) -> dict:
        with self._lock:
            now = self.clock()
            self._prune(now)
            if replace:
                for old in [x for x in self._pending.values() if x.purpose == purpose
                            and hmac.compare_digest(x.binding_hash, _h(binding))]:
                    self._pending.pop(old.id, None)
            if len(self._pending) >= MAX_PENDING:
                raise LoginError("busy", "Too many codes are waiting to be entered. Try again "
                                 "in a few minutes.", 503)
            c = Challenge(id=secrets.token_urlsafe(18), purpose=purpose,
                          binding_hash=_h(binding), subject=subject,
                          targets=[Target(role=r, to=a) for r, a in to], client=client,
                          origin=origin, created=now, data=dict(data or {}), mail=mail)
            wait = self._send_wait(c, now, resend=False)
            if wait:
                raise LoginError("send_limit", f"Too many codes were sent to this address in "
                                 f"the last hour. Try again in {_minutes(wait)}.", 429, wait=wait)
            self._pending[c.id] = c
        try:
            self._deliver(c, resend=False)
        except LoginError as exc:
            with self._lock:
                if hold is not None and hold(exc):
                    c.held = True
                    exc.extra["pending"] = c.id
                else:
                    self._pending.pop(c.id, None)
            raise
        with self._lock:
            return self._view(c, self.clock())

    # Sends a held challenge's code with mail ((MailSettings, credential)) instead
    # of the saved settings, to the addresses it already names. mail stays with
    # the challenge; the caller saves it once the code is entered.
    # Returns: The challenge view (no longer held).
    # Errors: Raises LoginError through _find(); 409 when the challenge is not
    #   held; 429 after MAX_ATTEMPTS repairs (the challenge ends) or past the send
    #   limit; the delivery LoginError (the challenge stays held, mail cleared).
    def repair(self, cid: str, binding: str, mail: tuple, purposes: tuple[str, ...]) -> dict:
        with self._lock:
            now = self.clock()
            self._prune(now)
            c = self._find(cid, binding, purposes)
            if not c.held:
                raise LoginError("ended", "This sign-in does not need a mail repair. "
                                 + START_AGAIN, 409)
            if c.repairs >= MAX_ATTEMPTS:
                self._pending.pop(c.id, None)
                raise LoginError("attempts", "Too many app passwords were tried. "
                                 + START_AGAIN, 429)
            wait = self._send_wait(c, now, resend=False)
            if wait:
                raise LoginError("send_limit", "Too many codes were sent to this address in the "
                                 f"last hour. Try again in {_minutes(wait)}.", 429, wait=wait)
            c.repairs += 1
            c.mail = mail
        try:
            self._deliver(c, resend=False)
        except LoginError:
            with self._lock:
                c.mail = None                  # held still; nothing saved
            raise
        with self._lock:
            c.held = False
            return self._view(c, self.clock())

    # Sends new codes for an open challenge, replacing the earlier ones.
    # Returns: The challenge view with sent True.
    # Errors: Raises LoginError through _find(); 429 before RESEND_SECONDS or past
    #   the hourly limits; 409 while held; the delivery LoginError (the challenge
    #   stays open).
    def resend(self, cid: str, binding: str, purposes: tuple[str, ...]) -> dict:
        with self._lock:
            now = self.clock()
            self._prune(now)
            c = self._find(cid, binding, purposes)
            wait = math.ceil(c.last_sent + RESEND_SECONDS - now)
            if wait > 0:
                raise LoginError("cooldown", f"Wait {wait} seconds before asking for another "
                                 "code.", 429, wait=wait)
            if c.held:
                raise LoginError("held", "No code was sent yet: the mail settings need a new "
                                 "app password first.", 409)
            wait = self._send_wait(c, now, resend=True)
            if wait:
                raise LoginError("send_limit", "Too many codes were sent to this address in the "
                                 f"last hour. Try again in {_minutes(wait)}.", 429, wait=wait)
        self._deliver(c, resend=True)        # the challenge stays open if this fails
        with self._lock:
            return {**self._view(c, self.clock()), "sent": True}

    # Checks the entered codes (keyed by target role; spaces and hyphens ignored).
    # Returns: The challenge, removed from the open ones, when every code matches
    #   its HMAC (constant time) before expiry.
    # Errors: Raises LoginError through _find(); 409 while held; 400 for a code that
    #   is not six digits; 410 when expired; 401 for a wrong code, and 429 at
    #   MAX_ATTEMPTS wrong codes (the challenge ends).
    def verify(self, cid: str, binding: str, codes: dict[str, str],
               purposes: tuple[str, ...]) -> Challenge:
        with self._lock:
            now = self.clock()
            self._prune(now)
            c = self._find(cid, binding, purposes)
            if c.held:
                raise LoginError("held", "No code was sent yet: the mail settings need a new "
                                 "app password first.", 409)
            entered = {t.role: re.sub(r"[\s-]", "", codes.get(t.role) or "") for t in c.targets}
            if any(not re.fullmatch(r"\d{6}", v) for v in entered.values()):
                raise LoginError("format", "Enter the 6-digit code from the email"
                                 + (" (one from each email)." if len(c.targets) > 1 else "."), 400)
            if not c.code_expires or now >= c.code_expires:
                raise LoginError("expired", "This code has expired. Ask for a new code.", 410)
            ok = all(t.mac and hmac.compare_digest(self._mac(c, t, entered[t.role]), t.mac)
                     for t in c.targets)
            if not ok:
                c.attempts += 1
                if c.attempts >= MAX_ATTEMPTS:
                    self._pending.pop(c.id, None)
                    log.info("%s ended after %d wrong codes", c.purpose, c.attempts)
                    raise LoginError("attempts", "Too many incorrect codes. " + START_AGAIN, 429)
                left = MAX_ATTEMPTS - c.attempts
                raise LoginError("code", f"That code is not correct. {left} "
                                 f"{'attempt' if left == 1 else 'attempts'} left.", 401)
            self._pending.pop(c.id, None)       # works once
            return c

    # Ends the challenge.
    # Returns: False when there is none that binding holds, else True.
    def cancel(self, cid: str, binding: str, purposes: tuple[str, ...]) -> bool:
        with self._lock:
            try:
                c = self._find(cid, binding, purposes)
            except LoginError:
                return False
            self._pending.pop(c.id, None)
            return True

    # Returns: The view of the open challenge of purpose that binding holds (after
    #   a reload of the setup page), or None.
    def pending_for(self, binding: str, purpose: str) -> dict | None:
        with self._lock:
            now = self.clock()
            self._prune(now)
            for c in self._pending.values():
                if c.purpose == purpose and hmac.compare_digest(c.binding_hash, _h(binding)):
                    return self._view(c, now)
        return None

    # Checks the signed-in owner's current password for an account change, under the same
    # limits as a sign-in: the failure is counted before the hash is computed, per client
    # and session (FAILS_PER_ACCOUNT) and per client (FAILS_PER_CLIENT), and the hash runs
    # under _HASHING.
    # Returns: True when the password is right (the count it took is given back), else False.
    # Errors: Raises LoginError 429 ("throttled") past the failure limits.
    def check_current_password(self, password: str, password_hash: str, *, client: str,
                               session: str) -> bool:
        with self._lock:
            now = self.clock()
            keys = (_h(f"change-fail:{client}:{session}"), _h(f"change-fail:{client}"))
            wait = max(self._fails.wait(keys[0], now, FAILS_PER_ACCOUNT),
                       self._fails.wait(keys[1], now, FAILS_PER_CLIENT))
            if not wait:
                for k in keys:
                    self._fails.add(k, now)
        if wait:
            raise LoginError("throttled", "Too many wrong passwords from here. Try again "
                             f"in {_minutes(wait)}.", 429, wait=wait)
        with _HASHING:
            good = passwords.verify(password or "", password_hash)
        if good:
            with self._lock:
                for k in keys:
                    self._fails.refund(k)
        return good

    # The owner's sign-in.

    # Step one of a sign-in: the address and password. A code is emailed, to the
    # stored address, only when both are the owner's.
    # Returns: The challenge view plus binding, the secret only this browser gets.
    # Errors: Raises LoginError 429 ("throttled") past the failure limits; 401
    #   ("wrong", one sentence for every cause) for no owner, another address or a
    #   wrong password, each after one scrypt hash; the begin() errors when the code
    #   cannot be sent (a repairable Gmail failure carries pending, binding and the
    #   repair sender).
    # Side effects: Counts failures per client and account and per client; clears
    #   the per-account count on success; stores a password hashed under older
    #   parameters again (owner.rehash()).
    def sign_in(self, email: str, password: str, *, client: str, origin: str) -> dict:
        account = config.normalise_email(email).lower()[:320]
        with self._lock:
            now = self.clock()
            keys = (_h(f"fail:{client}:{account}"), _h(f"fail:{client}"))
            wait = max(self._fails.wait(keys[0], now, FAILS_PER_ACCOUNT),
                       self._fails.wait(keys[1], now, FAILS_PER_CLIENT))
            if not wait:
                # The failure is counted before the hash is computed, in the same step as
                # the check, so a burst of requests cannot all pass it; a right password
                # gives it back below.
                for k in keys:
                    self._fails.add(k, now)
        if wait:
            raise LoginError("throttled", "Too many unsuccessful sign-ins from here. Try again "
                             f"in {_minutes(wait)}.", 429, wait=wait)
        current = owner.load()
        good = False
        with _HASHING:
            if current is None:
                passwords.burn(password)
            else:
                right_address = hmac.compare_digest(current.email.lower().encode(),
                                                    account.encode())
                right_password = passwords.verify(password or "", current.password_hash)
                good = right_address and right_password
        if not good:
            log.info("sign-in refused")
            raise LoginError("wrong", WRONG, 401)
        with self._lock:
            self._fails.clear(keys[0])
            self._fails.refund(keys[1])
        if passwords.needs_rehash(current.password_hash):
            # Stored under weaker parameters than this version's: the same
            # password stored again, now that it is known to be right.
            try:
                owner.rehash(current, passwords.hash_password(password))
            except (OSError, passwords.PasswordError):
                log.warning("the owner's password could not be stored again")
        binding = secrets.token_urlsafe(32)
        repair = mail_repair(current)
        try:
            view = self.begin("sign_in", binding=binding, subject=owner.subject(current),
                              to=[("owner", current.email)], client=client, origin=origin,
                              replace=False,
                              hold=lambda e: bool(repair) and e.kind in REPAIRABLE)
        except LoginError as exc:
            if "pending" in exc.extra:
                # The password was right; only this browser may repair the mail.
                exc.extra.update({"binding": binding, "repair": {"from": mask(repair)}})
                log.info("sign-in password accepted; mail needs a new app password")
            raise
        log.info("sign-in password accepted; code sent")
        return {**view, "binding": binding}


# Delivery failures a new Gmail app password can fix.
REPAIRABLE = ("auth", "app_password_required", "config")


# Returns: The address a repaired sign-in sends its code from: the saved Gmail
#   sender, else (no mail transport saved) the owner's own address; "" when
#   the saved settings are another service's (repaired only from the terminal,
#   ./setup.sh recover-owner). Never anything a request names.
def mail_repair(current: owner.Owner) -> str:
    from harness.access import mail_presets

    mail = config.load().mail
    if mail_presets.is_gmail(mail) and mail.sender:
        return mail.sender
    if not mail.transport and current.email:
        return current.email
    return ""


# Returns: A wait in words: seconds below 90, else whole minutes rounded up.
def _minutes(seconds: int) -> str:
    if seconds < 90:
        return f"{max(1, int(seconds))} seconds"
    return f"{math.ceil(seconds / 60)} minutes"
