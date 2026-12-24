# harness/access/setup.py
# Purpose: Setup links made in the terminal, which authorize the setup page.
# Used by: harness.cli, harness.access.commands, harness.setup_cli, harness.ui.setup_routes.
#
# Before an owner exists nothing may open the app, and nothing may configure
# sign-in just because no owner exists (whoever reached the page first would
# become the owner). So the setup page's routes (/api/setup/*,
# harness.ui.setup_routes) answer only a request carrying a setup grant:
#   * made by an operation on this computer (begin(): ./setup.sh, ./setup.sh
#     link, ./setup.sh recover-owner, or `harness ui` while no owner exists),
#     and shown only in that terminal, inside the link it prints
#     (http://127.0.0.1:<port>/#setup=<token>; a URL fragment, which the
#     browser never sends to the server by itself);
#   * stored only as a SHA-256 of the token, 0600, beside the owner record, so
#     the CLI that makes it and the server that checks it (separate processes)
#     agree, and the setup page survives a restart of either;
#   * valid for GRANT_SECONDS, and only for a browser on this computer
#     connected directly (harness.ui.setup_routes.authorize() refuses when
#     the server's _is_local() is false: a loopback Host and no gateway
#     forwarding header; an SSH tunnel counts as this computer);
#   * replaced by the next one made, and spent (finish()) once it has done its
#     work;
#   * never put on a command line or in a log: a browser that setup starts is
#     given a 0600 page in the settings folder that sends it to the link
#     (open_page(), removed once the setup page opened), since any user of the
#     computer can read a process's command line; and `harness ui` prints the
#     link only to a terminal.
#
# Three modes. first_run: no owner yet; the page starts Haskap for this
# computer alone (an owner without sign-in, harness.access.owner), or takes the
# owner's Gmail address, a Haskap password and a Gmail app password, emails a
# code from that address to that address, and enrolls the owner once the code
# is entered. open: the owner has no sign-in; the link signs one browser on
# this computer in, once, as the terminal it was made in is all there is to ask.
# recover: an owner exists and the terminal asked for recovery; the page sets
# a new password for that owner after a code sent to the stored address (or a
# code sent to a new address, to move the owner there), and may fix the mail
# settings. Recovery never makes another owner.
#
# The grant opens only these routes: every other route needs the owner's
# session (harness.access.web.authorize()). It is spent when it makes one.
#
# What the page has entered stays in a draft: the address, and the password
# only as its scrypt hash. Running ./setup.sh again before setup is finished
# makes a new link (the old token is never stored, so it cannot be shown
# again) and carries the draft over to it for DRAFT_SECONDS.

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from harness.access import files, owner

GRANT_SECONDS = 2 * 3600
DRAFT_SECONDS = 7 * 86400       # how long an unfinished setup page's entries carry over
FIRST_RUN, RECOVER, OPEN = "first_run", "recover", "open"
MODES = (FIRST_RUN, RECOVER, OPEN)


# A grant that cannot be made; the message says what to do instead.
class SetupError(RuntimeError):
    pass


# A grant just made: its token (shown once, in the terminal's link), its mode
# and when it expires.
@dataclass(frozen=True)
class Grant:
    token: str
    mode: str
    expires_at: float


# Returns: access-setup.json in the settings folder (the current grant's hash).
def grant_path() -> Path:
    return files.config_dir() / "access-setup.json"


# Returns: access-setup-draft.json in the settings folder.
def draft_path() -> Path:
    return files.config_dir() / "access-setup-draft.json"


# Returns: access-setup-open.html in the settings folder: the page that sends the browser
#   setup starts to the current link (open_page).
def page_path() -> Path:
    return files.config_dir() / "access-setup-open.html"


# Writes the page that sends a browser on this computer to url (a setup or recovery link).
# The browser is started with this file's address, never with the token: any user of the
# computer can read a process's command line, but not this file (0600, in the 0700
# settings folder).
# Returns: The page's file:// address.
# Side effects: Writes page_path(); a newer link, the setup page opening and the end of
#   setup remove it (forget_page).
def open_page(url: str) -> str:
    import html
    import json

    href = html.escape(url, quote=True)
    target = json.dumps(url).replace("</", "<\\/")
    files.write_text(page_path(), (
        '<!doctype html>\n<meta charset="utf-8">\n<meta name="referrer" content="no-referrer">\n'
        f'<meta http-equiv="refresh" content="0;url={href}">\n<title>Haskap setup</title>\n'
        f"<script>location.replace({target})</script>\n"
        f'<p><a href="{href}">Open the Haskap setup page</a></p>\n'))
    return page_path().resolve().as_uri()


# Removes the page open_page wrote.
# Returns: True when one was removed.
def forget_page() -> bool:
    return files.remove(page_path())


# Returns: The stored form of a setup token: a SHA-256 over a fixed prefix and
#   the token.
def grant_hash(token: str) -> str:
    return hashlib.sha256(("haskap-setup:" + (token or "")).encode()).hexdigest()


# Returns: The link a browser needs to get in: "first_run" when no owner exists, "open" when the
#   owner has no sign-in, else "" (recovery is asked for explicitly).
def needed() -> str:
    current = owner.load()
    return FIRST_RUN if current is None else OPEN if current.local else ""


# Makes a setup grant for the terminal: first_run with no owner, open with one
# without sign-in (there is nothing to recover then), recover with any other
# when recover is set.
# Returns: The Grant (its token is not stored).
# Errors: Raises SetupError when an owner exists and recover is not set.
# Side effects: Under the grant file's lock, replaces any earlier grant; moves
#   the earlier grant's draft to the new grant when the mode is the same and
#   the draft is younger than DRAFT_SECONDS, else deletes it.
def begin(*, now: float | None = None, recover: bool = False) -> Grant:
    current = owner.load()
    if current is None:
        mode = FIRST_RUN
    elif current.local:
        mode = OPEN
    elif recover:
        mode = RECOVER
    else:
        raise SetupError("Setup is complete: the owner signs in with their email address and "
                         "password. To set a new password (or recover access), run "
                         "./setup.sh recover-owner.")
    now = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    with files.locked(grant_path()):
        before = files.read_json(grant_path())
        kept = files.read_json(draft_path())
        files.write_json(grant_path(), {"version": 2, "token_sha256": grant_hash(token),
                                        "mode": mode, "created": now,
                                        "expires_at": now + GRANT_SECONDS})
        if (kept and before.get("mode") == mode and kept.get("grant_sha256")
                == before.get("token_sha256")
                and _young(kept, now)):
            kept["grant_sha256"] = grant_hash(token)
            kept["resumed"] = now
            files.write_json(draft_path(), kept)
        else:
            files.remove(draft_path())
        forget_page()                       # it held the replaced link
    return Grant(token=token, mode=mode, expires_at=now + GRANT_SECONDS)


# Removes a first-run or open grant and its draft once the owner signs in
# otherwise (check() would refuse them anyway).
# Returns: True when a grant file was removed.
def forget_stale() -> bool:
    if needed():
        return False
    with files.locked(grant_path()):
        if files.read_json(grant_path()).get("mode") not in (FIRST_RUN, OPEN):
            return False
        files.remove(draft_path())
        forget_page()
        return files.remove(grant_path())


# Returns: True when the current grant has a draft younger than DRAFT_SECONDS
#   that the next link would carry over.
def resumable(*, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    kept, rec = files.read_json(draft_path()), files.read_json(grant_path())
    return bool(kept and rec and kept.get("grant_sha256") == rec.get("token_sha256")
                and _young(kept, now))


# Returns: Whether the draft's created time is a sound time (files.stamp) less than
#   DRAFT_SECONDS before now; False for a missing or damaged one.
def _young(kept: dict, now: float) -> bool:
    created = files.stamp(kept.get("created"), now)
    return created is not None and now - created < DRAFT_SECONDS


# Returns: The grant record's expiry as a sound time (files.stamp: at most GRANT_SECONDS
#   ahead of now), or None when it is missing or damaged; such a grant reads as expired.
def _expiry(rec: dict, now: float) -> float | None:
    return files.stamp(rec.get("expires_at"), now, GRANT_SECONDS)


# Checks a setup token. Does not check where the request comes from: the
# caller does.
# Returns: The mode the token grants now, or "": the stored hash must match
#   (constant time), the grant must be unexpired, a first_run grant needs no
#   owner, a recover grant needs one and an open grant one without sign-in, and the
#   mode must be in MODES.
def check(token: str, *, now: float | None = None) -> str:
    rec = files.read_json(grant_path())
    stored = rec.get("token_sha256")
    now = time.time() if now is None else now
    if not (isinstance(stored, str) and token and hmac.compare_digest(stored, grant_hash(token))):
        return ""
    ends = _expiry(rec, now)
    if ends is None or ends <= now:
        return ""
    mode = str(rec.get("mode") or "")
    if mode == FIRST_RUN and owner.load() is not None:
        return ""
    if mode == RECOVER and owner.load() is None:
        return ""
    if mode == OPEN and needed() != OPEN:
        return ""
    return mode if mode in MODES else ""


# Spends the grant and removes its draft.
# Inputs: token, when given, must match the stored grant (constant time).
# Returns: True when a grant file was removed; False when token does not match.
def finish(token: str = "") -> bool:
    with files.locked(grant_path()):
        if token:
            stored = files.read_json(grant_path()).get("token_sha256")
            if not (isinstance(stored, str) and hmac.compare_digest(stored, grant_hash(token))):
                return False
        files.remove(draft_path())
        forget_page()
        return files.remove(grant_path())


# Returns: Whether a grant is open, its mode and expiry, and needed(). Never
#   the token or its hash.
def status(*, now: float | None = None) -> dict:
    rec = files.read_json(grant_path())
    now = time.time() if now is None else now
    ends = _expiry(rec, now)
    open_ = (ends is not None and ends > now and bool(rec.get("token_sha256"))
             and rec.get("mode") in MODES)
    return {"open": open_, "mode": rec.get("mode") if open_ else "",
            "expires_at": ends if open_ else None, "needed": needed()}


# ------------------------------------------------------------------ what the page entered

# Returns: The draft of the grant token names (email, password hash,
#   new_email for a recovery to another address, and bookkeeping), or {} when
#   the draft belongs to another grant.
def draft(token: str) -> dict:
    rec = files.read_json(draft_path())
    stored = rec.get("grant_sha256")
    if not (isinstance(stored, str) and token and hmac.compare_digest(stored, grant_hash(token))):
        return {}
    return rec


# Merges fields (None values skipped) into the draft of the grant token names,
# starting a new draft when it has none, under the draft file's lock.
# Inputs: A password is passed only as its hash.
# Returns: The draft.
def save_draft(token: str, **fields) -> dict:
    with files.locked(draft_path()):
        rec = draft(token) or {"version": 1, "grant_sha256": grant_hash(token),
                               "created": time.time()}
        rec.update({k: v for k, v in fields.items() if v is not None})
        files.write_json(draft_path(), rec)
        return rec


# Returns: The current grant's expiry time, or 0 when there is none or it is damaged.
def expires_at() -> float:
    return _expiry(files.read_json(grant_path()), time.time()) or 0.0
