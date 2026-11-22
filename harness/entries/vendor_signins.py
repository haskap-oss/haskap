# harness/entries/vendor_signins.py
# Purpose: A skill pack's own account with its vendor (manifest pack.account, Impeccable's):
#   the folder Haskap keeps it in for that entry (in its state folder, private to the person,
#   among the sandbox's secret paths), bound read-write into its host's jail on every run on this
#   computer; the vendor's own sign-in and sign-out commands (launch), which the page's Sign in
#   and Sign out buttons run in a sandbox of their own (harness.entries.vendor_signin_session);
#   whether it is signed in, from the vendor's own signed-in marker; whether the pack needs it
#   (a required account's sign-in is a plan's blocker until done: blocker) and the sign-in's
#   steps in words. Haskap never reads the credential, and the page is never shown a path.
#   A program that updates itself (SteamCMD) has its own folder in the account folder, seeded
#   once from its pinned bootstrapper (seed), run by name through a launcher there
#   (launchers), and what it updated itself to recorded after each run, beside the folder
#   (record_update).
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


# Returns: The pack's account settings for its tools, "{account}" filled in with ``where`` and
#   "{install}" with ``install`` (the pack's installation). A setting whose first word is a
#   program of its installation that this computer's installation does not have (SteamCMD's
#   Linux loader on a Mac) is not set, so the tool runs as it does without it; with no
#   installation given, a setting naming it is not set either.
def env(account, where: Path, install: Path | None = None) -> dict[str, str]:
    out = {}
    for k, v in account.env.items():
        v = v.replace("{account}", str(where))
        if "{install}" in v:
            if install is None:
                continue
            v = v.replace("{install}", str(install))
            first = v.split(" ", 1)[0]
            if first.startswith(str(install) + "/") and not Path(first).exists():
                continue
        out[k] = v
    return out


# Copies each folder of the account's seed (pack.account seed: a self-updating program's own
# folder, SteamCMD's) from installation ``install`` into account folder ``where`` when it is not
# there yet, user-writable, so the program updates itself there and nowhere else. One already
# there is the program's own and is left as it is.
# Returns: The folders copied now.
def seed(account, where: Path, install: Path | None) -> list[Path]:
    import shutil

    made = []
    if install is None:
        return made
    for to_rel, from_rel in sorted(account.seed.items()):
        dest = where / to_rel
        src = Path(install) / from_rel
        if dest.exists() or not src.is_dir():
            continue
        staged = dest.with_name(dest.name + ".seeding")
        shutil.rmtree(staged, ignore_errors=True)
        shutil.copytree(src, staged, symlinks=True)
        for p in [staged, *staged.rglob("*")]:
            if not p.is_symlink():
                os.chmod(p, p.stat().st_mode | 0o200 | (0o100 if p.is_dir() else 0))
        staged.rename(dest)
        made.append(dest)
    return made


# Writes a one-line launcher in account folder ``where`` for each of the account's tools
# (pack.account tools), which starts the program at its own path, so a program that finds its
# folder from its own path (SteamCMD's steamcmd.sh) works when run by name.
# Returns: {command name: its launcher}.
def launchers(account, where: Path) -> dict[str, Path]:
    out = {}
    if not account.tools:
        return out
    d = where / ".haskap-bin"
    d.mkdir(parents=True, exist_ok=True)
    for name, rel in sorted(account.tools.items()):
        f = d / name
        f.write_text(f'#!/bin/sh\nexec {shlex.quote(str(where / rel))} "$@"\n', encoding="utf-8")
        os.chmod(f, 0o755)
        out[name] = f
    return out


# Returns: What a self-updating program in account folder ``where`` is now (pack.account
#   version_files): {"version": the version its update's manifests name ("" when none does),
#   "files": {path in the folder: sha256}}, or None for an account with no version_files.
def version_of(account, where: Path) -> dict | None:
    import hashlib
    import re

    if not account.version_files:
        return None
    files, version = {}, ""
    for pattern in account.version_files:
        for f in sorted(where.glob(pattern)):
            rel = str(f.relative_to(where))
            if not f.is_file() or f.is_symlink() or rel in files:
                continue
            h = hashlib.sha256()
            with f.open("rb") as fh:
                head = fh.read(1 << 20)
                h.update(head)
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            files[rel] = h.hexdigest()
            m = re.search(rb'"version"\s+"([^"\n]{1,64})"', head) if f.stat().st_size < (
                1 << 20) else None
            if m and not version:
                version = m.group(1).decode("ascii", "replace")
    return {"version": version, "files": files}


# Returns: The file entry ``entry_id``'s self-updates are recorded in: beside its account
#   folder, never in it, so a run (which may write the folder) cannot change the record.
def updates_path(entry_id: str) -> Path:
    return root() / f"{entry_id}.updates.jsonl"


# Records what the self-updating program of ``entry_id``'s account is after a run (version_of),
# one JSON line with the time and whether it changed since the last record.
# Returns: The record, or None for an account with no version_files.
def record_update(entry_id: str, account, where: Path) -> dict | None:
    import datetime as dt

    now = version_of(account, where)
    if now is None:
        return None
    path = updates_path(entry_id)
    last = None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        last = json.loads(lines[-1]) if lines else None
    except (OSError, ValueError):
        last = None
    changed = last is None or (last.get("version"), last.get("files")) != (now["version"],
                                                                          now["files"])
    rec = {"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), **now,
           "changed": changed}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
    os.chmod(path, 0o600)
    return rec


# Returns: The records of ``entry_id``'s self-updates, newest last ([] when none).
def updates(entry_id: str) -> list[dict]:
    try:
        lines = updates_path(entry_id).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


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
    ask = f", then give {account.signin_asks[:1].lower() + account.signin_asks[1:]}" \
        if account.signin_asks else ""
    return [f"Press Sign in{ask}.",
            (f"Answer {vendor}'s own questions in the box that opens (some show a link to "
             "open, some ask for a code)."),
            "Haskap sees that you are signed in; nothing else is needed."]


# Returns: Why a run of ``entry`` cannot start for its own account, in plain words ("Sign in to
#   Unity first."), or "" when it has none, it is optional, or the person is signed in.
def blocker(entry) -> str:
    m = entry.manifest
    account = m.pack.account if m.pack is not None else None
    if account is None or not account.required or signed_in(account, folder(m.id)):
        return ""
    return f"Sign in to {vendor_of(account)} first."


# Returns: What an entry's card says of its own account, or None for one with none: {"name",
#   "vendor", "signed_in", "required", "adds" (what signing in adds, for an optional one),
#   "how" ("window" | "terminal"), "asks" (the question asked first, or ""), "steps",
#   "can_sign_in" (it is installed, so its sign-in can run), "can_sign_out" (the vendor has a
#   sign-out command), "updated_to"?, "updated_at"?}. No command, folder or path is said: the
#   page has Sign in and Sign out buttons (harness.entries.vendor_signin_session).
def card(entry) -> dict | None:
    m = entry.manifest
    account = m.pack.account if m.pack is not None else None
    if account is None:
        return None
    where = folder(m.id)
    inst = _installation(entry)
    if inst is not None and account.seed:
        # A self-updating program's own folder, there before the person's first sign-in.
        seed(account, ensure(m.id), inst)
    last = updates(m.id)[-1:] if account.version_files else []
    return {"name": account.name, "vendor": vendor_of(account),
            "signed_in": signed_in(account, where), "required": account.required,
            "adds": account.adds, "how": account.signin_how, "asks": account.signin_asks,
            "steps": steps_of(account), "can_sign_in": inst is not None,
            "can_sign_out": inst is not None and bool(account.signout),
            # The version a self-updating program updated itself to, as last recorded.
            **({"updated_to": last[0].get("version") or "", "updated_at": last[0].get("at")}
               if last else {})}


# Returns: The vendor's own sign-in (``action`` "signin") or sign-out ("signout") of entry
#   ``entry``'s account, before it is put in its sandbox: {"argv" (the command, each word one
#   argument, "{account}", "{install}" and "{answer}" filled in after the words were split, so
#   an answer is always one argument), "env" (the account's settings, then the settings the
#   command names before itself, "HOME=..."), "how", "folder", "install"}.
# Errors: ValueError when it has no own account, no such command, is not installed, or a
#   required answer is missing or not one word of letters, digits and . _ - @.
def launch(entry, action: str = "signin", answer: str = "") -> dict:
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
    answer = str(answer or "").strip()
    if action == "signin" and account.signin_asks \
            and not _re.fullmatch(r"[A-Za-z0-9._@-]{1,64}", answer):
        raise ValueError(f"Give {account.signin_asks[:1].lower()}"
                         f"{account.signin_asks[1:]}: letters, digits and . _ - @ only.")
    where = ensure(m.id)
    if account.seed:
        seed(account, where, inst)
    words = shlex.split(template)
    settings = env(account, where, inst)
    while words and _re.fullmatch(r"[A-Z][A-Z0-9_]*=.*", words[0]):
        k, v = words.pop(0).split("=", 1)
        settings[k] = v.replace("{account}", str(where)).replace("{install}", str(inst))
    argv = [w.replace("{account}", str(where)).replace("{install}", str(inst))
            .replace("{answer}", answer) for w in words]
    return {"argv": argv, "env": settings, "how": account.signin_how, "folder": where,
            "install": inst}
