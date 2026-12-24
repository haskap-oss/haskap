# harness/access/owner.py
# Purpose: The owner record: the one person allowed to use this Haskap.
# Used by: harness.cli, harness.ui.server, harness.ui.setup_routes, harness.access.commands,
#   harness.access.login, harness.access.setup, harness.access.web, harness.install.
#
# One owner per installation, kept in access-owner.json (0600, beside the other
# sign-in files, in the settings folder the sandbox hides from every agent):
#   * id: random, made at enrollment; what sessions are bound to (subject());
#   * email: the address sign-in codes go to; email_verified_at says when a
#     code sent to it was last accepted;
#   * password: its scrypt hash (harness.access.passwords), never the password;
#   * created_at;
#   * local: true for an owner without sign-in (enroll_local(): started on this
#     computer with the setup link alone, no email and no password). Only a
#     browser connected directly to this computer is let in, by a link made in
#     the terminal (harness.access.setup, mode "open"); adding sign-in (update()
#     with both) ends it, and nothing puts it back.
# A record without an id is no owner: ./setup.sh sets one up.
#
# There is no registration. enroll() makes the owner only when there is none;
# in the product only the setup page's route (harness.ui.setup_routes) calls
# it, after checking a setup grant made in the terminal and a code sent to the
# address (enroll_local(): the grant alone). Every change after that edits this
# record, keeping its id.

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.access import files

VERSION = 2


# An ownership step that cannot happen; the message says what to do instead.
class OwnerError(RuntimeError):
    pass


# The enrolled owner as loaded from access-owner.json. password_hash is kept
# out of repr.
@dataclass(frozen=True)
class Owner:
    id: str
    email: str
    password_hash: str = field(default="", repr=False)
    created_at: float = 0.0
    email_verified_at: float = 0.0
    local: bool = False

    # Returns: True when a password hash is stored.
    @property
    def has_password(self) -> bool:
        return bool(self.password_hash)

    # Returns: What a page may show: email, has_password and times; never the
    #   password hash or the id.
    def public(self) -> dict:
        return {"email": self.email, "has_password": self.has_password, "local": self.local,
                "created_at": self.created_at, "email_verified_at": self.email_verified_at}


# Returns: The owner record's path, access-owner.json in the settings folder.
def owner_path() -> Path:
    return files.config_dir() / "access-owner.json"


# Returns: The Owner in a raw record, or None when it has no id. It is without sign-in (local)
#   only when the record says so and holds neither an address nor a password: one that lost
#   them is an owner who cannot sign in.
def _from(raw: dict) -> Owner | None:
    oid = str(raw.get("id") or "")
    if not oid:
        return None
    return Owner(id=oid, email=str(raw.get("email") or ""),
                 password_hash=str(raw.get("password") or ""),
                 created_at=float(raw.get("created_at") or 0),
                 email_verified_at=float(raw.get("email_verified_at") or 0),
                 local=raw.get("local") is True and not (raw.get("email") or raw.get("password")))


# Returns: The enrolled owner, or None when there is no record or it has no id
#   (an unreadable file reads as none).
def load() -> Owner | None:
    return _from(files.read_json(owner_path()))


# Returns: What a session is bound to: a SHA-256 of the owner's id. It does not
#   change with the password or the email address.
def subject(who: Owner) -> str:
    return hashlib.sha256(("haskap-owner-id:" + who.id).encode()).hexdigest()


# Returns: True when both are owners with the same subject (hmac.compare_digest);
#   False when either is None.
def same(a: Owner | None, b: Owner | None) -> bool:
    return a is not None and b is not None and hmac.compare_digest(subject(a), subject(b))


# Writes the raw record (with VERSION) atomically, mode 0600.
def _write(raw: dict) -> None:
    raw["version"] = VERSION
    files.write_json(owner_path(), raw)


# Makes the owner under the owner file's lock. Does not check a setup grant or
# a code: the caller has.
# Returns: The new Owner, read back.
# Errors: Raises OwnerError when an owner is already enrolled (nothing changes).
# Side effects: Writes access-owner.json with a new random id.
def enroll(email: str, password_hash: str, *, now: float | None = None) -> Owner:
    now = time.time() if now is None else now
    return _enroll({"email": email, "password": password_hash, "created_at": now,
                    "email_verified_at": now})


# Makes an owner without sign-in (local), as enroll() makes one. Does not check a setup grant:
# the caller has.
# Returns: The new Owner.  Errors: OwnerError as enroll().
def enroll_local(*, now: float | None = None) -> Owner:
    return _enroll({"email": "", "password": "", "local": True,
                    "created_at": time.time() if now is None else now})


# Writes the first owner record with a new random id, as enroll() says.
def _enroll(raw: dict) -> Owner:
    with files.locked(owner_path()):
        if load() is not None:
            raise OwnerError("An owner is already enrolled; nothing was changed.")
        _write({"id": secrets.token_urlsafe(18), **raw})
    found = load()
    assert found is not None
    return found


# Changes the owner's password hash or email under the owner file's lock,
# keeping the rest of the record; sets password_changed_at or
# email_verified_at.
# Returns: The updated Owner, read back.
# Errors: Raises OwnerError when the stored owner is no longer current (by
#   subject).
def update(current: Owner, *, password_hash: str | None = None, email: str | None = None,
           now: float | None = None) -> Owner:
    now = time.time() if now is None else now
    with files.locked(owner_path()):
        raw = files.read_json(owner_path())
        if not same(_from(raw), current):
            raise OwnerError("The owner changed while this was in progress; nothing was "
                             "changed.")
        if password_hash is not None:
            raw["password"] = password_hash
            raw["password_changed_at"] = now
        if email is not None:
            raw["email"] = email
            raw["email_verified_at"] = now
            raw.pop("local", None)
        _write(raw)
    found = load()
    assert found is not None
    return found


# Stores the owner's same password again under a new hash (after
# passwords.needs_rehash()). Writes nothing when the stored owner or stored hash
# changed meanwhile.
def rehash(current: Owner, password_hash: str) -> None:
    with files.locked(owner_path()):
        raw = files.read_json(owner_path())
        if not same(_from(raw), current) or raw.get("password") != current.password_hash:
            return
        raw["password"] = password_hash
        _write(raw)


# Returns: {"enrolled": bool} plus Owner.public() when enrolled. No secret.
def status() -> dict:
    current = load()
    return {"enrolled": current is not None, **(current.public() if current else {})}
