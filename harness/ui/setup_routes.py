# harness/ui/setup_routes.py
# Purpose: The setup link's routes: start Haskap on this computer, enroll the first owner, or recover the owner's sign-in, from a browser on this computer.
# Used by: harness.ui.server.
#
# The setup page's routes: what a browser on this computer holding a setup link's grant
# (harness.access.setup) may do: enroll the first owner or, with a recovery link, set a
# new password (and optionally a new address) for the existing owner.
#   GET  /api/setup/status   where setup stands, for the page.
#   POST /api/setup/start    without sign-in: the first run's owner gets neither an address nor a
#   password, and this browser a session; an "open" link signs this browser in to such a Haskap.
#   Never while other devices can reach Haskap. The link is spent.
#   POST /api/setup/owner    the owner's details are kept as a draft and a code is emailed.
#   POST /api/setup/resend   a new code.
#   POST /api/setup/verify   the code: the owner is enrolled (or recovered), the setup
#   link is spent and this browser gets a session.
# What the server enforces before these run (Handler._setup, Handler.do_GET/do_POST):
# a loopback Host header (or the remote-access address through the gateway), then for
# POST the same-site rule (JSON content type and a same-server Origin), then
# authorize(): the request must be local (Handler._is_local: loopback Host and no
# forwarding header, so an SSH tunnel counts as this computer and the HTTPS gateway does
# not) and its X-Haskap-Setup header must hold the current, unexpired grant whose mode
# still fits (access_setup.check). These routes need no owner session and open nothing
# else. The first run is Gmail only: one address is the owner's, the sender's and the
# recipient's, and a new Gmail app password is saved only after Gmail accepted the code
# message sent with it; the advanced part's mail settings (recovery) likewise are saved
# only after the first code went out with them. Secrets arrive only in a request body
# and are not answered back.

from __future__ import annotations

from harness import desktop_host
from harness.access import config, mail_presets, owner, passwords
from harness.access import setup as access_setup
from harness.access.login import LoginError
from harness.runtime.language import shown
from harness.ui.words import tr

SETUP_HEADER = "X-Haskap-Setup"
PURPOSE = {access_setup.FIRST_RUN: "enroll", access_setup.RECOVER: "recover"}


# Returns: Whether Haskap may be started without sign-in now: not while another device can reach
#   it (remote access on), which only the owner's password and code keep out.
def may_start() -> bool:
    from harness.runtime import remote_access

    return not remote_access.load().enabled


# The refusals, by reason, in English (the Mac wording and tests read them); the page gets them in
# its language (_refused_text, the same sentences).
REFUSED = {
    "no_link": "Open the setup link that ./setup.sh printed on the computer that runs Haskap.",
    "remote": ("Setup works only in a browser on the computer that runs Haskap, or through an SSH "
               "tunnel to it."),
    "setup_closed": ("This setup link is not valid any more: it expired, it was replaced by a newer "
                     "one, or setup is complete. On the computer that runs Haskap, run ./setup.sh "
                     "again for a new link."),
}


# Returns the sentence for the refusal reason (a REFUSED key), in the page's language.
def _refused_text(reason: str) -> str:
    if reason == "no_link":
        return tr("Open the setup link that ./setup.sh printed on the computer that runs Haskap.")
    if reason == "remote":
        return tr("Setup works only in a browser on the computer that runs Haskap, or through an "
                  "SSH tunnel to it.")
    return tr("This setup link is not valid any more: it expired, it was replaced by a newer one, "
              "or setup is complete. On the computer that runs Haskap, run ./setup.sh again for a "
              "new link.")


# The same refusals behind a desktop app (harness.desktop_host), whose user has no
# ./setup.sh to run: the app's own Start / Reconnect opens a fresh setup link.
def _desktop_refused(reason: str) -> str | None:
    if desktop_host.kind() is None or reason == "remote":
        return None
    if reason == "no_link":
        return desktop_host.say("", "link", tr("This page needs a setup link"))
    return desktop_host.say("", "link", tr("This setup link is not valid any more: it expired, it "
                                           "was replaced by a newer one, or setup is complete"))


# Returns the 403 answer for reason (a REFUSED key; any other key reads as setup_closed).
def refused(reason: str = "setup_closed") -> tuple[int, dict]:
    reason_key = reason if reason in REFUSED else "setup_closed"
    text = shown(_desktop_refused(reason_key)) or _refused_text(reason_key)
    return 403, {"error": text, "reason": reason}


# Returns why a request authorize turned away is refused: "remote" when not local,
# "setup_closed" with a token that no longer works, "no_link" without one.
def refusal(token: str, *, local: bool) -> str:
    if not local:
        return "remote"
    return "setup_closed" if token else "no_link"


# Returns the grant's mode for token (access_setup.check), or "" when the request is
# not local or the token grants nothing now.
def authorize(token: str, *, local: bool) -> str:
    if not local:
        return ""
    return access_setup.check(token or "")


# Returns the process's sign-in flow object (harness.access.web.default().logins).
def _logins():
    from harness.access import web

    return web.default().logins


# ------------------------------------------------------------------ status

# Builds what the setup page shows for the grant token in mode.
# Returns: {"mode", "start" (whether Start on this computer is offered: may_start, first run
#   and open only), "address", "malformed", "expires_at", "owner" (email and whether it
#   has a password, recovery only), "mail" (public settings, readiness, problems,
#   presets; no secret), "gmail", "kept_mail", "draft" (the password only as
#   "password_saved"), "pending", "password_min"}.
# Side effects: Removes the page that opened the link (access_setup.forget_page): the
#   setup page is open.
def status(mode: str, token: str, *, origin: str) -> dict:
    access_setup.forget_page()
    cfg, malformed = config.load_checked()
    own = owner.load()
    d = access_setup.draft(token)
    mail = cfg.mail
    gmail = mail_presets.is_gmail(mail)
    other = config.mail_ready(mail) and not gmail
    preset = mail_presets.by_id(mail.preset or mail_presets.guess(mail.host))
    return {
        "mode": mode, "start": mode != access_setup.RECOVER and may_start(),
        "address": origin, "malformed": malformed,
        "expires_at": access_setup.expires_at(),
        "owner": ({"email": own.email, "has_password": own.has_password}
                  if own is not None and mode == access_setup.RECOVER else None),
        "mail": {**mail.public(), "ready": config.mail_ready(mail),
                 "problems": config.mail_problems(mail),
                 "preset": mail.preset or (mail_presets.guess(mail.host) if mail.host else ""),
                 "presets": [mail_presets.shown(p) for p in mail_presets.PRESETS]},
        # The first run's Gmail form: the address an app password is saved
        # for (so it may be left empty), or the other service whose working
        # settings are kept.
        "gmail": {"saved_for": mail.sender if gmail and config.mail_ready(mail) else "",
                  "app_passwords_url": mail_presets.APP_PASSWORDS_URL},
        "kept_mail": ({"service": mail_presets.shown(preset)["name"] if preset else "",
                       "sender": mail.sender}
                      if other else None),
        "draft": {"email": str(d.get("email") or ""), "new_email": str(d.get("new_email") or ""),
                  "password_saved": bool(d.get("password"))},
        "pending": _logins().pending_for(token, PURPOSE[mode]) if mode in PURPOSE else None,
        "password_min": passwords.MIN_LENGTH,
    }


# ------------------------------------------------------------------ without sign-in

# Handles POST /api/setup/start: on the first run makes the owner without sign-in
# (owner.enroll_local); with an "open" link, signs this browser in to that owner's Haskap.
# Inputs: session is what the browser holds already: one still valid is kept, so opening the
#   desktop app every day adds no browser to the list.
# Returns: (200, {"session", "device", "expires_at", "enrolled", "local": True}); 409 while other
#   devices can reach Haskap, on a recovery link, or when an owner was made meanwhile; 403 when
#   the link was spent meanwhile.
# Side effects: Spends the setup grant and its draft (access_setup.finish) and issues a session;
#   on the first run writes the owner record and ends every earlier session.
def start(mode: str, token: str, *, client: str, user_agent: str = "",
          session: str = "") -> tuple[int, dict]:
    from harness.access import web

    if mode == access_setup.RECOVER or not may_start():
        return 409, {"error": tr("Other devices can reach this Haskap, so it needs sign-in: enter "
                                 "your email address and a password."), "reason": "remote_on"}
    access = web.default()
    first = mode == access_setup.FIRST_RUN
    if first:
        try:
            current = owner.enroll_local()
        except owner.OwnerError as exc:
            return 409, {"error": str(exc), "reason": "owner"}
        access.sessions.revoke_all()              # none can exist; none survives
        access_setup.finish(token)
    else:
        current = owner.load()
        if not access_setup.finish(token) or current is None or not current.local:
            return refused()
    held = None if first else access.authorize(session, client=client)
    if held is not None:
        return 200, {"session": session, "device": held.device, "expires_at": held.expires_at,
                     "enrolled": False, "local": True}
    sid, made = access.issue(current, client=client, user_agent=user_agent)
    return 200, {"session": sid, "device": made.device, "expires_at": made.expires_at,
                 "enrolled": first, "local": True}


# ------------------------------------------------------------------ the owner

# Reads the advanced part's mail settings m (preset, sender, host, port, security,
# username, password), filling gaps from the preset; an empty password keeps the saved
# one, and a Gmail app password has its spaces removed.
# Returns: The keyword arguments of config.check_mail and config.configure_mail.
# Errors: config.ConfigError for a port that is not a number.
def _mail_args(m: dict) -> dict:
    preset = mail_presets.by_id(str(m.get("preset") or "")) or mail_presets.by_id("other")
    sender = str(m.get("sender") or "").strip()
    username = (sender if preset["username"] == "address" else
                str(m.get("username") or "").strip())
    secret = m.get("password")
    secret = secret if isinstance(secret, str) and secret != "" else None
    if secret is not None and preset["id"] == "gmail":
        secret = "".join(secret.split())        # Google shows it in groups of four
    try:
        port = int(m.get("port") or preset["port"] or 0) or None
    except (TypeError, ValueError):
        raise config.ConfigError("the port is a number, such as 465 or 587") from None
    return {"sender": sender, "host": str(m.get("host") or preset["host"] or ""),
            "port": port, "security": str(m.get("security") or preset["security"]),
            "username": username, "password": secret, "preset": preset["id"]}


# Handles POST /api/setup/owner: checks the owner's details, keeps them for the link's
# life and emails a code.
# Inputs: body holds "email" (first run) or an optional "new_email" (recovery),
#   "password" (or the hash already in the draft), "app_password" on the first run's
#   Gmail form, and "mail" for the advanced part.
# Returns: (200, the pending login's view); (400, {"error", "reason", "field"}) for what
#   to fix; (409, ...) on recovery when no owner exists any more; a LoginError's status
#   with "kept": True when sending failed (for Gmail, the field and advice from
#   mail_presets.gmail_failure).
# Side effects: Saves the draft for token (password only as its hash) and emails a code
#   (SMTP through login.Logins.begin) with the advanced mail settings or a new Gmail app
#   password when given; either is saved (config.configure_mail, configure_gmail) only
#   after that send succeeded.
def submit(mode: str, token: str, body: dict, *, client: str, origin: str) -> tuple[int, dict]:
    d = access_setup.draft(token)
    current = owner.load()
    if mode == access_setup.FIRST_RUN:
        email = config.normalise_email(str(body.get("email") or d.get("email") or ""))
        if not config.valid_email(email):
            return 400, {"error": tr("Enter your Gmail or Google Workspace address."),
                         "reason": "email", "field": "email"}
        target, new_email = email, ""
    else:
        if current is None:
            # The recovery link was checked while an owner existed; the
            # owner record is gone now, so there is nothing to recover.
            return 409, {"error": shown(desktop_host.say(
                             tr("There is no owner to recover: run ./setup.sh to set Haskap "
                                "up."), "link", tr("There is no owner to recover"))),
                         "reason": "mode"}
        email = current.email
        new_email = config.normalise_email(str(body.get("new_email") or ""))
        if new_email and not config.valid_email(new_email):
            return 400, {"error": tr("Enter the new address in full, or leave it empty to keep "
                                     "the owner's address."),
                         "reason": "email", "field": "new_email"}
        if new_email.lower() == email.lower():
            new_email = ""
        target = new_email or email
    pw = body.get("password") if isinstance(body.get("password"), str) else ""
    if pw:
        found = passwords.problems(pw, email=target)
        if found:
            return 400, {"error": " ".join(found), "reason": "password", "field": "password"}
        hashed = passwords.hash_password(pw)
    elif d.get("password"):
        hashed = str(d["password"])
    else:
        return 400, {"error": tr("Choose a password of at least {n} characters.",
                                 n=passwords.MIN_LENGTH),
                     "reason": "password", "field": "password"}
    m = body.get("mail")
    gmail, app_password = False, ""
    if isinstance(m, dict) and m:
        pass
    elif mode == access_setup.FIRST_RUN and (
            body.get("app_password") or not config.mail_ready()
            or mail_presets.is_gmail(config.load().mail)):
        # The first run's form: Gmail, as the owner's own address.
        gmail = True
        problem = mail_presets.google_problem(email)
        if problem:
            return 400, {"error": problem, "reason": "email", "field": "email"}
        try:
            app_password = config.app_password(str(body.get("app_password") or ""))
        except config.ConfigError as exc:
            return 400, {"error": _sentence(str(exc)), "reason": "mail",
                         "field": "app_password"}
        if not app_password and not config.gmail_saved_for(email):
            access_setup.save_draft(token, email=email, new_email=new_email, password=hashed)
            return 400, {"error": tr("Paste the Gmail app password Google created for Haskap."),
                         "reason": "mail", "field": "app_password", "kept": True}
    access_setup.save_draft(token, email=email, new_email=new_email, password=hashed)
    # The advanced part's settings are checked, not saved: the first code is sent with
    # them, and they are saved only once it was sent (a failed repair keeps the
    # working settings).
    advanced: dict | None = None
    trial = (config.gmail_settings(email), app_password) if app_password else None
    if isinstance(m, dict) and m:
        try:
            advanced = _mail_args(m)
            trial = config.check_mail(**advanced)
        except config.ConfigError as exc:
            return 400, {"error": _sentence(str(exc)), "reason": "mail", "field": "mail"}
    if not gmail and advanced is None and not config.mail_ready():
        return 400, {"error": tr("Enter how Haskap sends email: {problems}",
                                 problems=" ".join(config.mail_problems())),
                     "reason": "mail", "field": "mail"}
    role = "owner" if mode == access_setup.RECOVER and not new_email else "new"
    try:
        view = _logins().begin(PURPOSE[mode], binding=token,
                               subject=owner.subject(current) if current else "",
                               to=[(role, target)], client=client, origin=origin, mail=trial)
    except LoginError as exc:
        out = {**exc.body(), "kept": True}
        if gmail and exc.reason == "mail":
            out["field"], out["error"] = mail_presets.gmail_failure(exc.kind, email)
        return exc.status, out
    if advanced is not None:
        # The code went out with them: saved for every code from now on.
        config.configure_mail(**advanced)
    elif trial is not None:
        # Gmail accepted it: saved (0600) for every code from now on.
        config.configure_gmail(email, app_password)
    return 200, view


# Handles POST /api/setup/resend: emails a new code for the pending login body["pending"].
# Returns: (200, the login view), or a LoginError's status and body when refused.
def resend(mode: str, token: str, body: dict) -> tuple[int, dict]:
    try:
        return 200, _logins().resend(str(body.get("pending") or ""), token, (PURPOSE[mode],))
    except LoginError as exc:
        return exc.status, exc.body()


# Handles POST /api/setup/verify: checks the code against the pending login bound to
# token, then enrolls (first run, with the draft's password hash) or updates the owner
# (recovery: password, and address when a new one was given, only if the owner is still
# the one the code was sent for).
# Returns: (200, {"session", "device", "expires_at", "enrolled", "recovered"}); a
#   LoginError's status for a wrong or expired code; 409 when the draft lost its
#   password or the owner record refused the change.
# Side effects: Revokes every existing session, spends the setup grant and its draft
#   (access_setup.finish), and issues a session for this browser.
def verify(mode: str, token: str, body: dict, *, client: str,
           user_agent: str = "") -> tuple[int, dict]:
    from harness.access import web

    code = str(body.get("code") or "")
    try:
        c = _logins().verify(str(body.get("pending") or ""), token,
                             {"new": code, "owner": code}, (PURPOSE[mode],))
    except LoginError as exc:
        return exc.status, exc.body()
    d = access_setup.draft(token)
    if not d.get("password"):
        return 409, {"error": tr("This setup page lost what was entered. Enter it again."),
                     "reason": "draft"}
    access = web.default()
    try:
        if mode == access_setup.FIRST_RUN:
            done = owner.enroll(c.targets[0].to, str(d["password"]))
            access.sessions.revoke_all()          # none can exist; none survives
        else:
            current = owner.load()
            if current is None or owner.subject(current) != c.subject:
                raise owner.OwnerError(tr("The owner changed while this was in progress; "
                                          "nothing was changed."))
            done = owner.update(current, password_hash=str(d["password"]),
                                email=c.targets[0].to if d.get("new_email") else None)
            # Recovery: every browser signs in again with the new password.
            access.sessions.revoke_all()
    except owner.OwnerError as exc:
        return 409, {"error": str(exc), "reason": "owner"}
    access_setup.finish(token)
    sid, session = access.issue(done, client=client, user_agent=user_agent)
    return 200, {"session": sid, "device": session.device, "expires_at": session.expires_at,
                 "enrolled": mode == access_setup.FIRST_RUN,
                 "recovered": mode == access_setup.RECOVER}


# Returns text capitalised and ending in a full stop ("That did not work." when empty).
def _sentence(text: str) -> str:
    text = text.strip()
    if not text:
        return tr("That did not work.")
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."
