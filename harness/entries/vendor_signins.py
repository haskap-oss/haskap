# harness/entries/vendor_signins.py
# Purpose: A skill pack's own account with its vendor (manifest pack.account, Impeccable's):
#   the folder Haskap keeps it in for that entry (in its state folder, private to the person,
#   among the sandbox's secret paths), bound read-write into its host's jail on every run on this
#   computer; the vendor's own sign-in and sign-out commands as words for the person's own
#   terminal (as "Sign in with Claude" shows a command); and whether it is signed in, from the
#   vendor's own signed-in marker. Haskap never runs the sign-in and never reads the credential.
# Used by: harness.entries.broker (the folder and its settings in the host's jail),
#   harness.ui.entries_routes (the entry's card), tests/entries/test_vendor_signins.py.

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


# Returns: ``template`` (a sign-in or sign-out command) as words for the person's terminal: the
#   account's settings before it, "{account}" and "{install}" filled in, each path quoted.
def command(account, template: str, where: Path, install: Path | None) -> str:
    words = " ".join(f"{k}={shlex.quote(v)}" for k, v in env(account, where).items())
    text = template.replace("{account}", shlex.quote(str(where)))
    if install is not None:
        text = text.replace("{install}", str(install))
    return f"{words} {text}".strip()


# Returns: Whether the account in ``where`` is signed in: some file of the account's
#   state_file glob holds its state_key as true (the vendor's own marker, never a secret), or,
#   for an account with no state_key, some such file is there (it is never read).
def signed_in(account, where: Path) -> bool:
    if not where.is_dir():
        return False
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


# Returns: What an entry's card says of its own account, or None for one with none:
#   {"name", "signed_in", "signin" (the command for the person's terminal, "" when it is not
#   installed yet), "signout", "folder"}.
def card(entry) -> dict | None:
    m = entry.manifest
    account = m.pack.account if m.pack is not None else None
    if account is None:
        return None
    from harness.entries import install

    where = folder(m.id)
    try:
        inst = install.installed(entry)
    except Exception:  # noqa: BLE001 - not installed as pinned: no command to give yet
        inst = None
    return {"name": account.name, "signed_in": signed_in(account, where),
            "signin": command(account, account.signin, where, inst) if inst else "",
            "signout": (command(account, account.signout, where, inst)
                        if inst and account.signout else ""),
            "folder": str(where)}
