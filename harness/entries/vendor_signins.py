# harness/entries/vendor_signins.py
# Purpose: A skill pack's own account with its vendor (manifest pack.account, Impeccable's):
#   the folder Haskap keeps it in for that entry (in its state folder, private to the person,
#   among the sandbox's secret paths), bound read-write into its host's jail on every run on this
#   computer; the vendor's own sign-in and sign-out commands (launch), which the page's Sign in
#   and Sign out buttons run in a sandbox of their own (harness.entries.vendor_signin_session);
#   whether it is signed in, from the vendor's own signed-in marker; whether the pack needs it
#   (a required account's sign-in is a plan's blocker until done: blocker) and the sign-in's
#   steps in words. Haskap never reads the credential, and the page is never shown a path.
# Used by: harness.entries.broker (the folder and its settings in the host's jail),
#   harness.ui.entries_routes (the entry's card), harness.ui.plan_runs and harness.ui.host_runs
#   (a required sign-in's blocker), harness.entries.vendor_signin_session (launch),
#   tests/entries/test_vendor_signins.py.

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

from harness import paths

FOLDER = "entry-accounts"


# Returns: The folder every entry's own account is kept under (not created).
def root() -> Path:
    return paths.state_dir() / FOLDER


# Returns: The folder entry ``entry_id``'s own account is kept in (not created).
def folder(entry_id: str) -> Path:
    return root() / entry_id


# Returns: The folder for ``entry_id``, made private (0700) when missing.
def ensure(entry_id: str) -> Path:
    d = folder(entry_id)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Returns: (each folder of ``account``'s ``home`` in account folder ``where``, made when
#   missing, the path it is bound at under ``home``) for its host's jail.
def home_binds(account, where: Path, home: Path) -> list[tuple[Path, Path]]:
    out = []
    for rel in account.home:
        kept = where / "home" / rel
        kept.mkdir(parents=True, exist_ok=True)
        out.append((kept, home / rel))
    return out


# Returns: The pack's account settings for its tools, "{account}" filled in with ``where``.
def env(account, where: Path) -> dict[str, str]:
    return {k: v.replace("{account}", str(where)) for k, v in account.env.items()}


# Returns: Whether the account in ``where`` is signed in: some file of the account's
#   state_file glob holds its state_key as true (the vendor's own marker, never a secret), or,
#   for an account with no state_key, some such file is there (it is never read), or a file of
#   its state_also globs is there (a licence activated alone; never read).
def signed_in(account, where: Path) -> bool:
    if not where.is_dir():
        return False
    # A licence activated alone (state_also): there or not, never read.
    if any(f.is_file() for g in account.state_also for f in where.glob(g)):
        return True
    if not account.state_key:
        # A marker that is not JSON (a licence file): there or not, never read.
        return any(f.is_file() for f in where.glob(account.state_file))
    for f in sorted(where.glob(account.state_file)):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get(account.state_key) is True:
            return True
    return False


# Returns: The installation of ``entry`` as pinned, or None when it is not installed (or its
#   installation cannot be read).
def _installation(entry) -> Path | None:
    from harness.entries import install

    try:
        return install.installed(entry)
    except Exception:  # noqa: BLE001 - not installed as pinned: nothing to sign in with yet
        return None


# Returns: The vendor's name as "Sign in to <vendor>" says it: its manifest's ``vendor``, else
#   the account's name without " account" or " licence".
def vendor_of(account) -> str:
    if account.vendor:
        return account.vendor
    name = account.name
    for tail in (" account", " licence", " license"):
        if name.lower().endswith(tail):
            return name[: -len(tail)]
    return name


# Returns: The steps of ``account``'s sign-in, as its page and a plan's blocker say them.
def steps_of(account) -> list[str]:
    vendor = vendor_of(account)
    if account.signin_how == "window":
        return [(f"Press Sign in: {vendor}'s own window opens on your screen, in a sandbox of "
                 "its own."),
                f"Sign in there with your {account.name}, then close the window.",
                "Haskap sees that you are signed in; nothing else is needed."]
    return ["Press Sign in.",
            (f"Answer {vendor}'s own questions in the box that opens (some show a link to "
             "open, some ask for a code)."),
            "Haskap sees that you are signed in; nothing else is needed."]


# Returns: Why a run of ``entry`` cannot start for its own account, in the person's words
#   ("Sign in to Steam first."), or "" when it has none, it is optional, or the person is
#   signed in.
def blocker(entry) -> str:
    from harness.ui.words import saying_text

    said = blocker_saying(entry)
    return saying_text(said) if said else ""


# Returns: blocker(entry) as its saying (harness.ui.words.saying: shown in each reader's
#   language, as a crew's member's refusal is), or None.
def blocker_saying(entry) -> dict | None:
    from harness.ui.words import saying

    m = entry.manifest
    account = m.pack.account if m.pack is not None else None
    if account is None or not account.required or signed_in(account, folder(m.id)):
        return None
    return saying("Sign in to {vendor} first.", vendor=vendor_of(account))


# Returns: What an entry's card says of its own account, or None for one with none: {"name",
#   "vendor", "signed_in", "required", "adds" (what signing in adds, for an optional one),
#   "how" ("window" | "terminal"), "steps", "can_sign_in" (it is installed, so its sign-in can
#   run), "can_sign_out" (the vendor has a sign-out command)}. No command, folder or path is
#   said: the page has Sign in and Sign out buttons (harness.entries.vendor_signin_session).
def card(entry) -> dict | None:
    m = entry.manifest
    account = m.pack.account if m.pack is not None else None
    if account is None:
        return None
    where = folder(m.id)
    inst = _installation(entry)
    return {"name": account.name, "vendor": vendor_of(account),
            "signed_in": signed_in(account, where), "required": account.required,
            "adds": account.adds, "how": account.signin_how, "steps": steps_of(account), "can_sign_in": inst is not None,
            "can_sign_out": inst is not None and bool(account.signout)}


# Returns: The vendor's own sign-in (``action`` "signin") or sign-out ("signout") of entry
#   ``entry``'s account, before it is put in its sandbox: {"argv" (the command, "{account}" and
#   "{install}" filled in after the words were split), "env" (the account's settings, then the
#   settings the command names before itself, "HOME=..."), "how", "folder", "install"}.
# Errors: ValueError when it has no own account, no such command, or is not installed.
def launch(entry, action: str = "signin") -> dict:
    import re as _re

    m = entry.manifest
    account = m.pack.account if m.pack is not None else None
    if account is None:
        raise ValueError(f"{m.name} has no account of its own to sign in to")
    template = account.signin if action == "signin" else account.signout \
        if action == "signout" else ""
    if not template:
        raise ValueError(f"{vendor_of(account)} has no sign-out of its own: sign out in its "
                         "own window" if action == "signout" else "no such action")
    inst = _installation(entry)
    if inst is None:
        raise ValueError(f"Install {m.name} first; then you can sign in.")
    where = ensure(m.id)
    words = shlex.split(template)
    settings = env(account, where)
    while words and _re.fullmatch(r"[A-Z][A-Z0-9_]*=.*", words[0]):
        k, v = words.pop(0).split("=", 1)
        settings[k] = v.replace("{account}", str(where)).replace("{install}", str(inst))
    argv = [w.replace("{account}", str(where)).replace("{install}", str(inst)) for w in words]
    return {"argv": argv, "env": settings, "how": account.signin_how, "folder": where,
            "install": inst}
