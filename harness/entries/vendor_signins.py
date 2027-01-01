# harness/entries/vendor_signins.py
# Purpose: A skill pack's own account with its vendor (manifest pack.account, Impeccable's):
#   the folder Haskap keeps it in for that entry (in its state folder, private to the person,
#   among the sandbox's secret paths), bound read-write into its host's jail on every run on this
#   computer (of one kept in the vendor's own folders under a home, those folders); the vendor's
#   own sign-in and sign-out commands (launch), which the page's Sign in and Sign out buttons run
#   in a sandbox of their own (harness.entries.vendor_signin_session);
#   whether it is signed in, from the vendor's own signed-in marker; whether the pack needs it
#   (a required account's sign-in is a plan's blocker until done: blocker) and the sign-in's
#   steps in words. Haskap never reads the credential, and the page is never shown a path.
#   What runs in those jails writes in that folder, and it is kept for the next run, so no link in
#   it is ever followed on the way to a folder Haskap gives a jail (inside), and the sign-in, which
#   is typed a password, has a home of its own (signin_home) and none of the programs kept there.
#   Those programs, and whatever else they start with (manifest pack.account programs), are each
#   project's own (programs_home): a run on one project can leave nothing there that a run on another
#   starts, while the account itself is every run's.
# Used by: harness.entries.broker (the folder and its settings in the host's jail),
#   harness.ui.entries_routes (the entry's card), harness.ui.plan_runs and harness.ui.host_runs
#   (a required sign-in's blocker), harness.entries.vendor_signin_session (launch),
#   tests/entries/test_vendor_signins.py.

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import sys
import uuid
from pathlib import Path

from harness import paths
from harness.entries import file_lock, project_names
from harness.runtime import anchored, once

FOLDER = "entry-accounts"
# Beside an entry's account folder: its projects' own programs, and the last sign-in's mark (a new one each
# time), which a project that was given the sign-in's programs since keeps in GIVEN, where its runs see nothing.
PROJECTS, LAST, GIVEN = "projects", "signin-last", "given"
_PROJECT = re.compile(r"[A-Za-z0-9_-]{1,64}")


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


# Returns: The folders under a home ``account``'s vendor keeps its own in, on this computer's
#   platform (manifest pack.account home, platform_home).
def homes_of(account) -> tuple[str, ...]:
    from harness.entries import install

    return tuple(account.platform_home.get(install.platform_key(), account.home))


# Returns: The folders under a home that hold ``account`` itself, what its sign-in and its runs both
#   write: its homes_of, those its programs are kept in left out but for the account's own folders in
#   them (manifest pack.account programs: SteamCMD's Steam/config, not Steam).
def shared(account) -> tuple[str, ...]:
    return tuple(f"{rel}/{own}" if own else rel for rel in homes_of(account)
                 for own in account.programs.get(rel, ("",)))


# Returns: The home the sign-in and sign-out of entry ``entry_id`` run in, made private (0700) when
#   missing: beside the account folder, never in it, and given to no run. A program, a start-up file
#   or a setting a run left in the account folder's own home is not what the vendor's command finds
#   in its home as the person types a password.
def signin_home(entry_id: str) -> Path:
    d = root() / f"{entry_id}.signin"
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# Notes that the sign-in or sign-out of entry ``entry_id`` ended: what it has in its home is given to
#   each project before its next run (programs_home).
def signin_ended(entry_id: str) -> None:
    anchored.put_bytes(root(), f"{entry_id}.{LAST}", uuid.uuid4().hex.encode())


# Returns: The home that holds ``account``'s programs for the runs of entry ``entry_id`` on project
#   ``project`` (its name: harness.entries.project_names; "" for the runs on none), its folders made, with
#   nothing of another project's. They are given those the sign-in has in its home (SteamCMD, which updates
#   itself as it signs in; on Windows its first update is that one alone) when it ended since the last time,
#   or where theirs lack a file or folder those have. Never the other way. What earlier versions kept for
#   every project together, in the account folder, is given to none.
# Errors: ValueError for what is no project's name; OSError.
def programs_home(entry_id: str, account, project: str = "") -> Path:
    name = project or project_names.NONE
    if not _PROJECT.fullmatch(name):
        raise ValueError(f"{name!r} is not a project's name")
    top = anchored.folder(ensure(entry_id).parent, f"{entry_id}.{PROJECTS}/{name}", mode=0o700)
    rels = [rel for rel in account.programs if rel in homes_of(account)]
    with file_lock.held(top / ".lock"):
        for rel in rels:
            # (A link an earlier run left there is taken away alone: nothing in there is the person's.)
            inside(top, f"home/{rel}", repair=True)
        home, last = signin_home(entry_id), anchored.read_bytes(root(), f"{entry_id}.{LAST}", 100) or b""
        new = last != (anchored.read_bytes(top, GIVEN, 100) or b"")
        for rel in rels:
            _give(account, rel, home, top, new)
        if new:
            anchored.put_bytes(top, GIVEN, last)
        if sys.platform != "win32":     # (there link_home puts a junction in the account's place)
            for rel in rels:
                for own in account.programs[rel]:
                    inside(top, f"home/{rel}/{own}", repair=True)
    return top / "home"


# Copies what the sign-in's ``home`` has in ``rel`` beside the account itself to project folder ``top``, when
#   that lacks some of it or it is ``new``.
def _give(account, rel: str, home: Path, top: Path, new: bool) -> None:
    if not (home / rel).is_dir():
        return
    own = {Path(o).parts[0] for o in account.programs[rel]}
    theirs = [p for p in (home / rel).iterdir() if p.name not in own and not p.is_symlink()]
    if not new and all(os.path.lexists(top / "home" / rel / p.name) for p in theirs):
        return
    for p in theirs:
        to = f"home/{rel}/{p.name}"
        anchored.remove(top, to)
        if p.is_dir():
            anchored.put_tree(p, top, to)
        elif p.is_file():
            anchored.put_file(home, f"{rel}/{p.name}", top, to)


# Returns: What a run whose home is ``home`` sets so ``account``'s programs find those of its
#   folders that are in AppData: a Windows program asks these names for it, not its home.
def home_env(account, home: Path) -> dict[str, str]:
    if not any(rel.startswith("AppData/") for rel in homes_of(account)):
        return {}
    from harness.platform.windows import windows_jail

    return {name: str(home.joinpath(*parts))
            for name, parts in windows_jail.APPDATA_VARS.items()
            if any(Path(rel).parts[:2] == parts for rel in homes_of(account))}


# Returns: Folder ``rel`` ("home/.config/unity3d") of account folder ``where``, made when missing,
#   each folder on the way opened in the one before it and no link followed: what ran in a jail
#   may have put one there to have a later jail given a folder of the person's. With ``repair``
#   (the person signs in or out) a link there is taken away, itself alone and never what it leads
#   to, and a folder made in its place.
# Errors: ValueError, in the person's words, for a link, or for anything else that is no folder.
def inside(where: Path, rel: str, *, repair: bool = False) -> Path:
    at = anchored.open_anchor(os.path.realpath(where))
    try:
        for name in anchored.parts_of(rel):
            try:
                deeper = anchored.descend(at, name, create=True)
            except anchored.UnsafePath:
                if not stat.S_ISLNK(anchored.lstat_at(at, name).st_mode):
                    raise ValueError(f"{name} in the folder Haskap keeps for it is not a "
                                     "folder") from None
                if not repair:
                    raise ValueError(
                        f"{name} in the folder Haskap keeps for it is a link, which Haskap does "
                        "not follow (a program of an earlier run may have left it there). Press "
                        "Sign in on its page in the Catalog: Haskap takes the link away, "
                        "nothing it leads to is touched, and you sign in again") from None
                anchored.remove_at(at, name)
                deeper = anchored.descend(at, name, create=True)
            os.close(at)
            at = deeper
    finally:
        os.close(at)
    return Path(where).joinpath(*anchored.parts_of(rel))


# Returns: (each folder of ``account``'s ``home`` in account folder ``where``, made when
#   missing, the path it is bound at under ``home``) for its host's jail, one inside another
#   after it: the account's own folders among its programs too (shared), so no run can put a link in
#   the place of one for the sign-in. Its programs' folders are those in ``mine`` (programs_home).
# Errors: ValueError (inside).
def home_binds(account, where: Path, home: Path, mine: Path | None = None) -> list[tuple[Path, Path]]:
    if mine is None and account.programs:
        raise ValueError("its programs are kept for each project apart, and no project was said")
    return [(mine / rel if rel in account.programs else inside(where, f"home/{rel}"), home / rel)
            for rel in sorted({*homes_of(account), *shared(account)},
                              key=lambda r: (len(Path(r).parts), r))]


# Returns: Every folder of ``account``'s ``home`` in account folder ``where`` and those on the way
#   to them, outermost first: a jail that may write ``where`` itself is given each again at its
#   own place, where bubblewrap's mounts cannot be moved aside, so nothing in that jail can put a
#   link in the place of one. () for an account with no ``home``, and on a system whose sandbox
#   has no mounts (there only ``inside`` finds such a link, before the next jail starts).
# Errors: ValueError (inside, ``repair`` given to it).
def held(account, where: Path, *, repair: bool = False) -> tuple[Path, ...]:
    rels = {f"home/{rel}" for rel in (*homes_of(account), *shared(account))}
    for rel in sorted(rels):
        inside(where, rel, repair=repair)
    if not sys.platform.startswith("linux"):
        return ()
    ways = {Path(where).joinpath(*Path(rel).parts[:n])
            for rel in rels for n in range(1, len(Path(rel).parts) + 1)}
    return tuple(sorted(ways, key=lambda p: (len(p.parts), str(p))))


# Returns: Whether ``account``'s settings name its folder itself ("{account}"), so its tools must
#   reach that folder at its own path.
def names_folder(account) -> bool:
    return not homes_of(account) or any("{account}" in v for v in account.env.values())


# Puts ``kept``, a folder of an account's ``home``, at ``at`` under a run's home on Windows, where
#   a jail shows no folder at a place other than its own (an AppContainer is given folders where
#   they are): as a junction, which a program follows as it would the folder itself. The run
#   reaches the folder through it because its jail is given the account folder.
# Errors: ValueError when something of the run's own is already there.
def link_home(kept: Path, at: Path) -> None:
    import _winapi

    if at.is_junction() or at.is_dir():
        if os.path.realpath(at) == os.path.realpath(kept):
            return
        try:
            os.rmdir(at)   # (a junction alone, never what it leads to; or an empty folder)
        except OSError as exc:
            raise ValueError(f"{at.name} is already in this run's home folder") from exc
    at.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(os.path.realpath(kept), str(at))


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
        return once.about(install.installed, entry)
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
#   "{install}" filled in after the words were split; on Windows a program of its installation
#   named without .exe is its Windows build's, the name with .exe, as a pack's tools are), "env"
#   (the account's settings, then the settings the command names before itself, "HOME=..."),
#   "how", "folder", "install", "reads" (folders it runs from beside its installation: on
#   Windows a script's interpreter's)}.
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
    if sys.platform == "win32" and argv and not os.path.exists(argv[0]) \
            and os.path.isfile(argv[0] + ".exe"):
        argv[0] += ".exe"
    reads: list[Path] = []
    if sys.platform == "win32" and argv and Path(argv[0]).is_file() \
            and Path(argv[0]).suffix.lower() != ".exe":
        # A script of its installation, which Windows cannot start by its first line: started
        # on the interpreter that names, as a pack's tools are there.
        from harness.entries import packs

        argv[:1] = packs.windows_command(entry, inst, Path(argv[0]))
        reads = [Path(argv[0]).parent]
    return {"argv": argv, "env": settings, "how": account.signin_how, "folder": where,
            "install": inst, "reads": reads}
