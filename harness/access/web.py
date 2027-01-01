# harness/access/web.py
# Purpose: The sign-in and account operations the UI server calls.
# Used by: harness.ui.server, harness.ui.setup_routes.
#
# The server owns HTTP; this module owns the decisions. Each function takes
# plain inputs (the JSON body as a dict, the client address, the User-Agent,
# the session id the request carries) and returns a Result: the HTTP status and
# a JSON-able body. Every error body is {"error": <a sentence saying what to
# do>, "reason": <a short slug>}.
#
# The sign-in, answered without a session:
#
#     GET  /api/auth/status        public_status(): which screen a signed-out page shows
#     POST /api/auth/sign-in       sign_in({email, password}): a code to the owner's address
#     POST /api/auth/verify        verify({pending, binding, code}): the session
#     POST /api/auth/resend        resend({pending, binding})
#     POST /api/auth/cancel        cancel({pending, binding})
#     POST /api/auth/repair        repair({pending, binding, app_password}): a held
#                                  sign-in's code, sent with a new Gmail app password
#
# A correct password makes only a pending sign-in, which no route accepts as a
# session. When the code cannot be sent because the saved Gmail app password
# stopped working, the sign-in answers reason "mail" with repair and stays held
# (login.Logins.repair): only that browser may give a new app password, the
# code still goes from the saved Gmail account to the stored owner address, and
# the app password is saved only once the code is entered. authorize() is the
# same check for every request, from whatever address: there is no loopback
# exemption. Until an owner is enrolled, no session is valid.
#
# Signed in, the owner manages their account and their browsers:
#
#     GET  /api/access                     the Access page (the server's handler)
#     POST /api/access/account             change_start(session, body): a new password or address,
#                                          or sign-in added to an owner who has none
#     POST /api/access/account/verify      change_verify(session, body)
#     POST /api/access/account/resend      change_resend(session, body)
#     POST /api/access/revoke              revoke(session, body.get("device")); "all" for every one
#     POST /api/access/sign-out            sign_out(session)
#
# A change needs a valid session, the current password and a code sent to the
# stored address; a new address also needs a second code sent to the new
# address. So a password alone can never move the codes to another inbox. An
# owner without sign-in (harness.access.owner, local) has no password to confirm
# with: from this computer, they add a Gmail address, a password and an app
# password, and a code sent to that address turns sign-in on.

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from harness.access import config, login, mail_presets, owner, passwords
from harness.access.login import LoginError, Logins
from harness.access.sessions import (
    Session,
    SessionStore,
    browser_summary,
    default_store,
)
from harness.ui.words import tr


# An HTTP status and its JSON body.
@dataclass(frozen=True)
class Result:
    status: int
    body: dict = field(default_factory=dict)


# Returns: The Result for a LoginError (its status and body()).
def _error(exc: LoginError) -> Result:
    return Result(exc.status, exc.body())


# Returns: False for a string with a lone surrogate (valid JSON, but no UTF-8), else True.
def _encodable(value) -> bool:
    try:
        if isinstance(value, str):
            value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


# Returns: source[name] when it is an encodable string, else "".
def _one(source: dict | None, name: str) -> str:
    value = (source or {}).get(name, "")
    return value if isinstance(value, str) and _encodable(value) else ""


# Returns: The 401 Result for a request without a valid session.
def _signed_out() -> Result:
    return Result(401, {"error": tr("This browser is not signed in. Sign in again."),
                        "reason": "signed_out", "locked": True})


SIGN_IN = ("sign_in",)
# What a signed-in owner confirms with an emailed code and, but for sign-in being added
# ("account"), their current password: a new password, a new address, or turning on Crews
# (harness.ui.crews_routes, which turns it on only once the code is right; nothing of the owner
# record changes for it).
CHANGES = ("account", "password", "email", "crews")
# What each route confirms: the account routes a new password or address, Crews' route turning
# it on. A change started for one is never verified, resent or applied through the other.
ACCOUNT = ("account", "password", "email")
CREWS = ("crews",)


# One server's sign-in state: the codes in progress (login.Logins, memory only)
# and the sessions file (SessionStore).
class Access:
    # Inputs: sessions defaults to the configured store; clock and send are
    #   injectable for tests.
    def __init__(self, *, sessions: SessionStore | None = None,
                 clock: Callable[[], float] = time.time,
                 send: Callable[..., str] | None = None) -> None:
        self.clock = clock
        self.sessions = sessions or default_store(clock)
        self.logins = Logins(clock=clock, send=send)

    # The session.

    # Returns: (session id, Session): a new session bound to current's subject,
    #   labelled from the User-Agent.
    def issue(self, current: owner.Owner, *, client: str, user_agent: str) -> tuple[str, Session]:
        return self.sessions.issue(label=browser_summary(user_agent), client=client,
                                   subject=owner.subject(current))

    # Checks the session id a request carries.
    # Returns: The Session when it is valid and was made for the enrolled owner's
    #   subject; None for no id, no enrolled owner, or an invalid, expired or other
    #   owner's session. A pending sign-in is not a session.
    def authorize(self, session_id: str | None, *, client: str = "") -> Session | None:
        if not session_id:
            return None
        current = owner.load()
        if current is None:
            return None
        return self.sessions.check(session_id, client=client, subject=owner.subject(current))

    # Signing in.

    # Step one of a sign-in (login.Logins.sign_in()). Wrong passwords count against where they come from (``client``); those of
    #   a browser that was signed in before ("known": its last session id, which opens nothing any more) against that browser
    #   alone, so others who guess from the same address do not keep it out.
    # Returns: 200 with the challenge view and binding, or the LoginError's Result.
    def sign_in(self, body: dict, *, client: str, origin: str) -> Result:
        if not all(_encodable(v) for v in (body or {}).values()):
            return Result(400, {"error": tr("That sign-in has characters that cannot be sent."),
                                "reason": "input"})
        current = owner.load()
        known = self.sessions.known(_one(body, "known"), owner.subject(current)) if current is not None else ""
        try:
            out = self.logins.sign_in(_one(body, "email"), _one(body, "password"),
                                      client=f"browser:{known}" if known else client, origin=origin)
        except LoginError as exc:
            return _error(exc)
        return Result(200, out)

    # Step two of a sign-in: the code.
    # Returns: 200 with the new session id (in the body, once), its handle and
    #   expiry when the code is right and the enrolled owner is still the one the
    #   sign-in began for; 403 ("ended") when the owner changed; the LoginError's
    #   Result otherwise.
    # Side effects: For a repaired sign-in, saves the new Gmail app password now
    #   (config.configure_gmail()); writes the sessions file.
    def verify(self, body: dict, *, client: str, user_agent: str = "") -> Result:
        try:
            c = self.logins.verify(_one(body, "pending"), _one(body, "binding"),
                                   {"owner": _one(body, "code")}, SIGN_IN)
        except LoginError as exc:
            return _error(exc)
        current = owner.load()
        if current is None or owner.subject(current) != c.subject:
            # The owner changed while the code was on its way.
            return Result(403, {"error": tr("The owner of this Haskap changed meanwhile. Sign in "
                                            "again."), "reason": "ended"})
        if c.mail is not None:
            # A repaired sign-in: the app password worked and the owner
            # entered its code, so it is saved now.
            config.configure_gmail(c.mail[0].sender, c.mail[1])
            login.log.info("Gmail app password replaced at sign-in")
        sid, session = self.issue(current, client=client, user_agent=user_agent)
        login.log.info("session issued for device %s", session.device)
        return Result(200, {"session": sid, "device": session.device,
                            "expires_at": session.expires_at})

    # Returns: 200 with new codes sent for a pending sign-in, or the LoginError's
    #   Result.
    def resend(self, body: dict) -> Result:
        try:
            return Result(200, self.logins.resend(_one(body, "pending"), _one(body, "binding"),
                                                  SIGN_IN))
        except LoginError as exc:
            return _error(exc)

    # Sends a held sign-in's code with the app password the body gives, from the
    # saved Gmail sender (login.mail_repair(), never an address the request names)
    # to the stored owner address.
    # Returns: 200 with the challenge view; 409 ("no_repair") when there is no
    #   owner or the mail settings are another service's; 400 for a missing or
    #   malformed app password; the LoginError's Result (a Gmail failure gets a
    #   field and sentence from mail_presets.gmail_failure()).
    def repair(self, body: dict) -> Result:
        current = owner.load()
        sender = login.mail_repair(current) if current is not None else ""
        if not sender:
            return Result(409, {"error": tr("The mail settings are repaired on the computer that "
                                            "runs Haskap: ./setup.sh recover-owner."),
                                "reason": "no_repair"})
        try:
            secret = config.app_password(_one(body, "app_password"))
        except config.ConfigError as exc:
            return Result(400, {"error": str(exc).capitalize() + ".", "reason": "mail",
                                "field": "app_password"})
        if not secret:
            return Result(400, {"error": tr("Paste the new Gmail app password."), "reason": "mail",
                                "field": "app_password"})
        try:
            view = self.logins.repair(_one(body, "pending"), _one(body, "binding"),
                                      (config.gmail_settings(sender), secret), SIGN_IN)
        except LoginError as exc:
            out = exc.body()
            if exc.reason == "mail":
                out["field"], out["error"] = mail_presets.gmail_failure(exc.kind, sender)
            return Result(exc.status, out)
        return Result(200, view)

    # Ends a pending sign-in.
    # Returns: 200 always, so the answer says nothing about whether one existed.
    def cancel(self, body: dict) -> Result:
        self.logins.cancel(_one(body, "pending"), _one(body, "binding"), SIGN_IN)
        return Result(200, {"cancelled": True})

    # The signed-in owner's account.

    # Starts a change of the owner's password or address: {what: "password",
    # current_password, new_password, confirm_password} or {what: "email",
    # current_password, new_email}; or the check before Crews is turned on: {what:
    # "crews", current_password, name}. Nothing changes yet.
    # Returns: 200 with the challenge view (codes sent to the stored address, and
    #   for an address change also to the new one); 401 without a valid session or
    #   when current_password does not verify against the stored hash (an owner
    #   record without a hash always fails here); 400 for a weak or mismatched new
    #   password, an invalid or unchanged address, or an unknown what; the
    #   LoginError's Result. ``purposes``: what this route may start (ACCOUNT, or CREWS).
    # Side effects: The challenge is bound to this session id and carries the new
    #   password hash or address to apply.
    def change_start(self, session_id: str | None, body: dict, *, client: str,
                     origin: str, purposes: tuple[str, ...] = ACCOUNT) -> Result:
        me = self.authorize(session_id, client=client)
        current = owner.load()
        if me is None or current is None:
            return _signed_out()
        what = _one(body, "what")
        if what not in CHANGES or what not in purposes:
            return Result(400, {"error": tr("Choose what to change."), "reason": "input"})
        if current.local != (what == "account"):
            return Result(409, {"error": tr("Add sign-in first, in Settings, Access & devices.")
                                if current.local else tr("This Haskap has sign-in already."),
                                "reason": "no_sign_in" if current.local else "input"})
        if what == "account":
            return self._add_sign_in(session_id or "", current, body, client=client,
                                     origin=origin)
        try:
            right = self.logins.check_current_password(
                _one(body, "current_password"), current.password_hash, client=client,
                session=session_id or "")
        except LoginError as exc:
            return _error(exc)
        if not right:
            return Result(401, {"error": tr("The current password is not correct."),
                                "reason": "wrong"})
        to = [("owner", current.email)]
        data: dict = {}
        if what == "crews":
            from harness.crews import store as crews_store

            try:
                data["name"] = crews_store.clean_name(_one(body, "name"))
            except crews_store.CrewsError as exc:
                return Result(400, {"error": str(exc), "reason": "input"})
        elif what == "password":
            new = _one(body, "new_password")
            found = passwords.problems(new, email=current.email)
            if not found and new != _one(body, "confirm_password"):
                found = ["The two new passwords do not match."]
            if found:
                return Result(400, {"error": " ".join(found), "reason": "password"})
            data["password_hash"] = passwords.hash_password(new)
        else:
            new_email = config.normalise_email(_one(body, "new_email"))
            if not config.valid_email(new_email):
                return Result(400, {"error": tr("Enter the new email address."), "reason": "input"})
            if new_email.lower() == current.email.lower():
                return Result(400, {"error": tr("That is already the owner's address."),
                                    "reason": "input"})
            to.append(("new", new_email))
            data["email"] = new_email
        try:
            view = self.logins.begin(what, binding=session_id or "",
                                     subject=owner.subject(current), to=to, client=client,
                                     origin=origin, data=data)
        except LoginError as exc:
            return _error(exc)
        return Result(200, view)

    # Starts adding sign-in to an owner who has none: {email, password, app_password}, the first
    # run's Gmail form (harness.ui.setup_routes.submit).
    # Returns: 200 with the challenge view (a code sent to the address with the app password); 400
    #   with "field" for what to fix; the LoginError's Result (a Gmail failure gets a field and a
    #   sentence from mail_presets.gmail_failure()).
    # Side effects: Saves the Gmail settings once Gmail accepted the code message sent with them.
    def _add_sign_in(self, session_id: str, current: owner.Owner, body: dict, *, client: str,
                     origin: str) -> Result:
        # One field's refusal.
        def wrong(field_: str, text: str, reason: str = "input") -> Result:
            return Result(400, {"error": text, "reason": reason, "field": field_})

        email = config.normalise_email(_one(body, "email"))
        if not config.valid_email(email):
            return wrong("email", tr("Enter your Gmail or Google Workspace address."))
        if problem := mail_presets.google_problem(email):
            return wrong("email", problem)
        new = _one(body, "password")
        if found := passwords.problems(new, email=email):
            return wrong("password", " ".join(found))
        try:
            secret = config.app_password(_one(body, "app_password"))
        except config.ConfigError as exc:
            return wrong("app_password", str(exc).capitalize() + ".")
        if not secret:
            return wrong("app_password",
                         tr("Paste the Gmail app password Google created for Haskap."))
        try:
            view = self.logins.begin(
                "account", binding=session_id, subject=owner.subject(current),
                to=[("owner", email)], client=client, origin=origin,
                data={"email": email, "password_hash": passwords.hash_password(new)},
                mail=(config.gmail_settings(email), secret))
        except LoginError as exc:
            out = exc.body()
            if exc.reason == "mail":
                out["field"], out["error"] = mail_presets.gmail_failure(exc.kind, email)
            return Result(exc.status, out)
        config.configure_gmail(email, secret)
        return Result(200, view)

    # Applies a change once every code it sent is right.
    # Returns: 200 with what changed: sign-in added or a new password (every other session of
    #   this owner ends), a new address, or {"changed": "crews", "name"} (nothing changes
    #   here: the caller turns Crews on); 401 without a valid session; 409 when the
    #   owner changed meanwhile (nothing changed); the LoginError's Result. ``purposes``:
    #   what this route confirms (ACCOUNT, or CREWS): a change started for another is not
    #   found here.
    # Side effects: Rewrites the owner record; for a password, the sessions file.
    def change_verify(self, session_id: str | None, body: dict, *, client: str,
                      purposes: tuple[str, ...] = ACCOUNT) -> Result:
        if self.authorize(session_id, client=client) is None:
            return _signed_out()
        try:
            c = self.logins.verify(_one(body, "pending"), session_id or "",
                                   {"owner": _one(body, "code"), "new": _one(body, "new_code")},
                                   tuple(x for x in purposes if x in CHANGES))
        except LoginError as exc:
            return _error(exc)
        current = owner.load()
        if current is None or owner.subject(current) != c.subject:
            return Result(409, {"error": tr("The owner changed meanwhile; nothing was changed."),
                                "reason": "ended"})
        try:
            if c.purpose == "crews":
                # Confirmed: the caller turns Crews on with this name (harness.ui.crews_routes).
                return Result(200, {"changed": "crews", "name": c.data["name"]})
            if c.purpose == "account":
                if not current.local:
                    raise owner.OwnerError(tr("This Haskap has sign-in already."))
                owner.update(current, email=c.data["email"],
                             password_hash=c.data["password_hash"])
                kept = self.sessions.revoke_others(session_id or "")
                login.log.info("sign-in added; %d other sessions ended", kept)
                return Result(200, {"changed": "account", "email": c.data["email"],
                                    "other_sessions_ended": kept})
            if c.purpose == "password":
                owner.update(current, password_hash=c.data["password_hash"])
                # Every other browser signs in again with the new password.
                kept = self.sessions.revoke_others(session_id or "")
                login.log.info("owner password changed; %d other sessions ended", kept)
                return Result(200, {"changed": "password", "other_sessions_ended": kept})
            owner.update(current, email=c.data["email"])
            login.log.info("owner address changed")
            return Result(200, {"changed": "email", "email": c.data["email"]})
        except owner.OwnerError as exc:
            return Result(409, {"error": str(exc), "reason": "ended"})

    # Returns: 200 with new codes for a pending change of this session; 401 without
    #   a valid session; the LoginError's Result.
    def change_resend(self, session_id: str | None, body: dict, *, client: str,
                      purposes: tuple[str, ...] = ACCOUNT) -> Result:
        if self.authorize(session_id, client=client) is None:
            return _signed_out()
        try:
            return Result(200, self.logins.resend(_one(body, "pending"), session_id or "",
                                                  tuple(x for x in purposes if x in CHANGES)))
        except LoginError as exc:
            return _error(exc)

    # Browsers.

    # Returns: The enrolled owner's valid sessions, session_id's marked current;
    #   [] without an owner. Makes no authorization check: callers have.
    def owner_devices(self, session_id: str | None) -> list[dict]:
        current = owner.load()
        if current is None:
            return []
        return self.sessions.devices(session_id, subject=owner.subject(current))

    # Returns: 200 with the owner's sessions, or 401 without a valid session.
    def devices(self, session_id: str | None) -> Result:
        if self.authorize(session_id) is None:
            return _signed_out()
        return Result(200, {"devices": self.owner_devices(session_id)})

    # Ends one session by its public handle, or every session with device="all".
    # Returns: 200 with what was revoked and whether this browser is signed out;
    #   401 without a valid session; 404 when no handle is given or no session
    #   has it.
    def revoke(self, session_id: str | None, device: str | None) -> Result:
        current = self.authorize(session_id)
        if current is None:
            return _signed_out()
        if device == "all":
            n = self.sessions.revoke_all()
            return Result(200, {"revoked": n, "signed_out": True, "devices": []})
        if not device or not self.sessions.revoke(device, "sign-out" if device == current.device else "revoke"):
            return Result(404, {"error": tr("No signed-in device has that name; reload the list."),
                                "reason": "no_device"})
        return Result(200, {"revoked": 1, "signed_out": device == current.device,
                            "devices": self.owner_devices(session_id)})

    # Ends the session the request carries (if any).
    # Returns: 200 always.
    def sign_out(self, session_id: str | None) -> Result:
        self.sessions.revoke_sid(session_id or "")
        return Result(200, {"signed_out": True})


# ------------------------------------------------------------------ one per process

_default: Access | None = None
_default_lock = threading.Lock()


# Returns: This process's Access, made again when the configured sessions file
#   path changed (a test's own settings folder).
def default() -> Access:
    global _default
    with _default_lock:
        if _default is None or _default.sessions.path != config.sessions_path():
            _default = Access()
        return _default


# Returns: default().authorize() for the session id.
def authorize(session_id: str | None, *, client: str = "") -> Session | None:
    return default().authorize(session_id, client=client)


# Returns: default().devices() for the session id.
def devices(session_id: str | None) -> Result:
    return default().devices(session_id)


# Returns: default().revoke() for the session id and handle.
def revoke(session_id: str | None, device: str | None) -> Result:
    return default().revoke(session_id, device)


# Returns: default().sign_out() for the session id.
def sign_out(session_id: str | None) -> Result:
    return default().sign_out(session_id)


# Returns: What a signed-out page may know to choose its screen: whether an
#   owner exists, whether it has a password and whether it has no sign-in at all (local: the
#   browser needs a link made on this computer). Not who the owner is.
def public_status() -> dict:
    current = owner.load()
    return {"owner": current is not None,
            "ready": current is not None and current.has_password,
            "password_set": bool(current and current.has_password),
            "local": bool(current and current.local)}
