# harness/entries/vendor_signins.py
# Purpose: A skill pack's own account with its vendor (manifest pack.account, Impeccable's):
#   the folder Haskap keeps it in for that entry (in its state folder, private to the person,
#   among the sandbox's secret paths), bound read-write into its host's jail on every run on this
#   computer; the vendor's own sign-in and sign-out commands as words for the person's own
#   terminal (as "Sign in with Claude" shows a command); and whether it is signed in, from the
#   vendor's own signed-in marker. Haskap never runs the sign-in and never reads the credential.
#   A program that updates itself (SteamCMD) has its own folder in the account folder, seeded
#   once from its pinned bootstrapper (seed), run by name through a launcher there
#   (launchers), and what it updated itself to recorded after each run, beside the folder
#   (record_update).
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


# Returns: ``template`` (a sign-in or sign-out command) as words for the person's terminal: the
#   account's settings before it, "{account}" and "{install}" filled in, each path quoted.
def command(account, template: str, where: Path, install: Path | None) -> str:
    words = " ".join(f"{k}={shlex.quote(v)}" for k, v in env(account, where, install).items())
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
    if inst is not None and account.seed:
        # A self-updating program's own folder, there before the person's first sign-in.
        seed(account, ensure(m.id), inst)
    last = updates(m.id)[-1:] if account.version_files else []
    return {"name": account.name, "signed_in": signed_in(account, where),
            "signin": command(account, account.signin, where, inst) if inst else "",
            "signout": (command(account, account.signout, where, inst)
                        if inst and account.signout else ""),
            "folder": str(where),
            # The version a self-updating program updated itself to, as last recorded.
            **({"updated_to": last[0].get("version") or "", "updated_at": last[0].get("at")}
               if last else {})}
