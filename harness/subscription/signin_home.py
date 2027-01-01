# harness/subscription/signin_home.py
# Purpose: The folders of the Claude plan's sign-in, apart by who may write in them, and what is
#   taken from one to another.
# Used by: harness.cli, harness.runtime.root_move, harness.subscription.{claude_code,claude_relay,tool_signins};
#   tests/subscriptions/test_claude_signin_home.py.
#
# A run on the plan is given the stored sign-in to write in, because Claude Code renews it there.
# Claude Code starts programs its configuration folder names (settings.json's hooks and BROWSER,
# plugins, tool servers), so the two are never one folder. In Haskap's folder for Claude Code:
# * STORED: the sign-in, those a person made in a run to their tool servers and what they gave its
#   plugins to keep (TOOLS_KEPT; only those of the projects at work: tool_signins.py), and Claude Code's mark of a renewal under way, nothing else
#   (CLAUDE_SECURESTORAGE_CONFIG_DIR). The one folder a run on the plan shares with others. No
#   Claude Code reads a setting there.
# * OWN: the configuration of Haskap's own Claude Code sessions (CLAUDE_CONFIG_DIR). No run is
#   given it.
# * TERMINAL: the configuration of the sign-in a person makes in their own terminal
#   (claude_signin.terminal_command), where Claude Code runs in no sandbox. Nothing but that
#   sign-in writes there: no run and no Claude Code of Haskap's. What it stored is taken over
#   (taken) before Claude Code next starts.
# * EARLIER: the one folder of all this in earlier versions. One of those that still runs gives it to
#   its runs to write in, and a sign-in command copied then names it, so it is kept without anything
#   that could start something (swept); a sign-in made there is taken over, and nothing else of it.
# * ASIDE: what a run may have left when all of this was one folder (arranged), and what came to
#   EARLIER since. Kept for the person and read by nothing.

from __future__ import annotations

import contextlib
import errno
import json
import math
import os
import re
import stat
import time
from pathlib import Path

from harness.runtime import anchored, file_lock

TERMINAL, OWN, STORED, ASIDE = "terminal", "haskap-config", "signin", "put-aside"
EARLIER = "config"
# Each project's own sign-ins to tool servers (tool_signins.py), which no Claude Code is given but through STORED.
TOOLS_APART = "tool-sign-ins"
CREDENTIALS, STATE = ".credentials.json", ".claude.json"
LOCK = "folders.lock"
# What stays of a configuration folder that runs could write: sessions and what goes with them, which
# start nothing. (Not session-env and shell-snapshots: Claude Code's shell reads them before each
# command, and it makes both anew.)
KEPT = re.compile(r"projects|sessions|todos|tasks|teams|plans|file-history|agent-memory"
                  r"|history\.jsonl|paste-cache|image-cache|stats-cache\.json|statsig")
# And of its .claude.json, which also names tool servers, folders to trust and an environment (a
# BROWSER to start, a proxy to send everything through), beside whose sign-in it is (_account).
STATE_KEPT = ("userID", "hasCompletedOnboarding", "theme", "lastOnboardingVersion")
# What of a stored sign-in is one with a Claude account. Claude Code keeps more there, a gateway among
# them: it would then ask the address that names for its settings and send it every prompt. (One
# written there while another Claude Code starts gets nothing either: Haskap's own and a run's
# reach Anthropic's hosts alone.)
CREDENTIALS_KEPT = ("claudeAiOauth", "organizationUuid", "trustedDeviceToken",
                    "trustedDeviceEnrolledAfterRefusalAtMs")
# And beside it: a person's sign-ins to their tool servers and what they gave plugins, each an object of
# entries. An entry is used only by a Claude Code whose configuration names that very server or plugin,
# which Haskap's own starts never do; a name in it starts nothing. Each is kept when it is plain
# (_fits): three objects deep, where Claude Code's own are two, and at most ENTRY_MOST long; and all of
# them, TOOLS_MOST.
TOOLS_KEPT = ("mcpOAuth", "mcpOAuthClientConfig", "pluginSecrets")
ENTRY_MOST, TOOLS_MOST = 1 << 18, 1 << 22
DROPPED = "stored-beside-the-sign-in.json"
# The longest a Claude Code that renews the sign-in is waited for, in seconds.
MARK_WAIT = 3.0
# The most of a stored sign-in that is read.
MOST = 1 << 24
# How often one that cannot be read is read before it is taken for something else.
READS = 5


# Parts the folders of ``home``, once: an earlier version kept everything in EARLIER, which runs on the
#   plan could write. What cannot start anything of it goes to a new OWN, file by file, its sign-in to
#   STORED, and the rest to ASIDE with the folder itself: a run of the earlier version that still goes
#   on has that one, and none of the new ones. EARLIER is made anew.
# Errors: OSError when a folder cannot be made or moved.
def arranged(home: Path) -> None:
    if (home / OWN).is_dir() or not home.is_dir():
        return
    with _locked(home):
        if (home / OWN).is_dir():
            return
        part, old = home / (OWN + ".part"), home / (EARLIER + ".part")
        # (Stopped half way, an earlier start left one of the two or both.)
        if (home / EARLIER).is_dir() and not old.is_dir() and not part.is_dir():
            os.replace(home / EARLIER, old)
        file_lock.mkdir_private(part, exist_ok=True)
        if old.is_dir():
            root = old.resolve()
            with contextlib.suppress(OSError):
                # (A run may have made it one nobody can list.)
                anchored.own_mode(root.parent, root.name)
            _stored(home, root)
            if state := _json(root, STATE):
                _put(part, STATE, {**{k: state[k] for k in STATE_KEPT if k in state and _plain(state[k])},
                                   **_account(state)})
            fd = anchored.open_anchor(root)
            try:
                for name in anchored.names_at(fd):
                    if KEPT.fullmatch(name):
                        _files(fd, root, name, part)
            finally:
                os.close(fd)
            _aside(home, old.name, home / ASIDE, EARLIER)
        for d in (home / EARLIER, home / TERMINAL, home / STORED):
            file_lock.mkdir_private(d, exist_ok=True)
        os.replace(part, home / OWN)


# Moves what is a file of ``name`` in the folder open as ``fd`` (at ``root``), or in a folder of that name,
#   to the same place in ``to``. Links, pipes and what cannot be reached stay where they are, as does a
#   name ``to`` has. Each folder is held while it is gone through: a run may put a link in its place.
def _files(fd: int, root: Path, name: str, to: Path) -> None:
    with contextlib.suppress(OSError, RecursionError):
        kind = stat.S_IFMT(anchored.lstat_at(fd, name).st_mode)
        if kind == stat.S_IFREG:
            _file(fd, root, name, to)
        elif kind == stat.S_IFDIR:
            inner = anchored.descend(fd, name)
            try:
                file_lock.mkdir_private(to / name, exist_ok=True)
                for n in anchored.names_at(inner):
                    _files(inner, root / name, n, to / name)
            finally:
                os.close(inner)


# One file of it. From another file system than ``to``'s (a folder the person had elsewhere, by a link) it
#   is copied.
def _file(fd: int, root: Path, name: str, to: Path) -> None:
    if os.path.lexists(to / name):
        return
    try:
        if os.rename in os.supports_dir_fd:
            os.rename(name, to / name, src_dir_fd=fd)
        else:
            os.rename(root / name, to / name)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        st = anchored.lstat_at(fd, name)
        anchored.put_bytes(to, name, anchored.read_at(fd, name, -1), mode=0o600)
        os.utime(to / name, ns=(st.st_atime_ns, st.st_mtime_ns))
    # (What was put in its place meanwhile is no file.)
    if _kind(to, name) != stat.S_IFREG:
        anchored.remove(to, name)


# Takes over what a person's sign-in in their terminal stored: the sign-in in place of the one before it,
#   and whose it is; the sign-ins to tool servers beside the one before it stay. What is stored is
#   cut down to those and a sign-in with a Claude account (CREDENTIALS_KEPT, TOOLS_KEPT), as a run can
#   write there. The caller holds the sign-in
#   (claude_code.SignInHold) and has waited for a renewal under way. The stored sign-in is not cut
#   down while a Claude Code renews it (``mark``, the folder it makes for that): what it stores then is
#   the only one that works. A next start does it. A new sign-in waits for no mark but MARK_WAIT
#   seconds: a run can make one that stays. All is in place before the terminal's file goes, so that a start
#   that is cut off is done again by the next.
# Returns: "", or why the person's new sign-in is not the one used yet, in plain words.
def taken(home: Path, mark: str) -> str:
    try:
        arranged(home)
    except OSError as exc:
        return f"Haskap's folder for Claude Code could not be set up ({exc.strerror or exc})"
    terminal, at = home / TERMINAL, home / STORED
    writable(home)
    whose = _account(_json(terminal, STATE))
    with contextlib.suppress(OSError):
        if whose:
            _put(home / OWN, STATE, {**_json(home / OWN, STATE), **whose})
            anchored.unlink(terminal, STATE)
    swept(home)
    # (That of a command copied earlier first: the one of the folder no run ever had stays. One that is
    # being written there, which cannot be read yet, is the next start's.)
    new = {d: doc for d in (home / EARLIER, terminal) if _kind(d, CREDENTIALS) == stat.S_IFREG
           and isinstance((doc := _stored_doc(d) or {}).get("claudeAiOauth"), dict)}
    if not new and not _changed(at, {})[0]:
        return ""
    placed = False
    try:
        with marked(home, mark, force=bool(new)):
            if list(new) == [home / EARLIER]:
                # (Only a run may have said whose it is: at least not that of the one before it.)
                _put(home / OWN, STATE, {k: v for k, v in _json(home / OWN, STATE).items() if k != "oauthAccount"})
            changed, clean, dropped = _changed(at, new)
            if not changed:
                return ""
            if dropped and not os.path.lexists(home / ASIDE / DROPPED):
                # (What a person may have given it themselves: kept for them.)
                file_lock.mkdir_private(home / ASIDE, exist_ok=True)
                with contextlib.suppress(ValueError, RecursionError):
                    _put(home / ASIDE, DROPPED, dropped)
            if _kind(at, CREDENTIALS) == stat.S_IFREG and _stored_doc(at) is None:
                # (Something is there, and nobody can say what.)
                _aside(at, CREDENTIALS, home / ASIDE)
            if clean:
                if _kind(at, CREDENTIALS) == stat.S_IFDIR:
                    away(at, CREDENTIALS, home / ASIDE)
                anchored.put_bytes(at, CREDENTIALS, _written(clean), mode=0o600)
            elif _kind(at, CREDENTIALS):
                away(at, CREDENTIALS, home / ASIDE)
            placed = True
            for d in new:
                anchored.unlink(d, CREDENTIALS)
    except OSError as exc:
        if new and not placed:
            return ("your new Claude sign-in from the terminal could not be put in place of the earlier "
                    f"one ({exc.strerror or exc})")
    return ""


# Puts what came to EARLIER aside, the newest of each name, but a sign-in (taken) and the sessions of an
#   earlier version that still runs, which start nothing.
def swept(home: Path) -> None:
    folder = home / EARLIER
    if _kind(home, EARLIER) != stat.S_IFDIR:
        return
    with contextlib.suppress(OSError):
        # (A run may have made it one nobody can list, which hides what is in it.)
        anchored.own_mode(home, EARLIER)
        for name in os.listdir(folder):
            if KEPT.fullmatch(name) or name == CREDENTIALS and _kind(folder, name) == stat.S_IFREG:
                continue
            with contextlib.suppress(OSError):
                anchored.remove(home / ASIDE / "config-since", name)
            with contextlib.suppress(OSError):
                _aside(folder, name, home / ASIDE / "config-since")


# Lets Haskap write in STORED again when a run took that right from it.
def writable(home: Path) -> None:
    with contextlib.suppress(OSError):
        if _kind(home, STORED) == stat.S_IFDIR and stat.S_IMODE(os.lstat(home / STORED).st_mode) != 0o700:
            anchored.own_mode(home, STORED)


# Takes ``name`` out of ``folder`` whatever it is; a folder that cannot be emptied goes to ``aside``.
# Errors: OSError when that does not work either.
def away(folder: Path, name: str, aside: Path) -> None:
    try:
        anchored.remove(folder, name)
    except OSError:
        _aside(folder, name, aside)


# Returns: (whether what is to be stored in ``at`` is not what is: a sign-in with a Claude account and what
#   TOOLS_KEPT names, of the sign-ins ``new`` ({the folder each is in: it}, the last one's) and of what is
#   stored now; that; what else there is).
def _changed(at: Path, new: dict) -> tuple[bool, dict, dict]:
    kind = _kind(at, CREDENTIALS)
    if kind == 0 and not new:
        return False, {}, {}
    now = _stored_doc(at) if kind == stat.S_IFREG else None
    docs = [d for d in (now, *new.values()) if isinstance(d, dict)]
    clean = {k: v for k, v in docs[-1].items() if k in CREDENTIALS_KEPT and _plain(v, 1)} if docs else {}
    dropped = {k: v for d in docs for k, v in d.items() if k not in (*TOOLS_KEPT, *CREDENTIALS_KEPT)
               or d is docs[-1] and k in CREDENTIALS_KEPT and k not in clean}
    left = TOOLS_MOST
    for k in TOOLS_KEPT:
        kept: dict = {}
        for d in docs:
            for name, entry in d[k].items() if isinstance(d.get(k), dict) else ():
                size = _fits(name, entry)
                if size and size <= left:
                    kept[name], left = entry, left - size
                else:
                    dropped.setdefault(k, {})[name] = entry
        if kept or any(d.get(k) == {} for d in docs):
            clean[k] = kept
        if odd := [d[k] for d in docs if k in d and not isinstance(d[k], dict)]:
            dropped[k] = odd[0]
    return bool(new) or now is None or clean != now, clean, dropped


# Returns: How long the stored entry ``name``: ``v`` is; 0 when it is no plain object, a deeper one than any
#   of Claude Code's own, or longer than ENTRY_MOST.
def _fits(name: str, v) -> int:
    size = len(json.dumps({name: v})) if isinstance(v, dict) and _plain({name: v}, 4) else 0
    return size if size <= ENTRY_MOST else 0


# Returns: The entries of TOOLS_KEPT stored now, by their kind, but what does not fit (_fits): that stays where it is
#   until Claude Code next starts (taken). None when nothing is stored, or nothing that can be read.
def tools(home: Path) -> dict[str, dict[str, dict]] | None:
    if (doc := _stored_doc(home / STORED)) is None:
        return None
    found = {k: {n: e for n, e in doc[k].items() if _fits(n, e)} for k in TOOLS_KEPT if isinstance(doc.get(k), dict)}
    return {k: v for k, v in found.items() if v}


# Puts the entries ``now`` in place of those ``tools`` gives; the sign-in to Claude beside them, and all else, stays.
#   The caller holds the renewal mark (marked).
# Errors: OSError when it cannot be written; what is stored is then as it was.
def set_tools(home: Path, now: dict[str, dict[str, dict]]) -> None:
    at = home / STORED
    if (doc := _stored_doc(at)) is None:
        return
    for k in TOOLS_KEPT:
        had = doc.get(k, {})
        if isinstance(had, dict):
            entries = {**{n: e for n, e in had.items() if not _fits(n, e)}, **now.get(k, {})}
            if entries or k in doc:
                doc[k] = entries
    data = json.dumps(doc).encode()
    if len(data) > MOST:
        raise OSError(errno.EFBIG, "it would be too long")
    anchored.put_bytes(at, CREDENTIALS, data, mode=0o600)


# Returns: The bytes of the sign-in ``doc``, which is read back as it is; of its Claude account's part alone
#   when it would not be.
def _written(doc: dict) -> bytes:
    for some in (doc, {k: v for k, v in doc.items() if k in CREDENTIALS_KEPT}):
        with contextlib.suppress(ValueError, RecursionError):
            data = json.dumps(some, allow_nan=False).encode()
            if json.loads(data) == some and len(data) <= MOST:
                return data
    raise OSError(errno.EINVAL, "it cannot be written")


# Holds the renewal mark ``mark`` as Claude Code does (a folder made where none is), so none renews
#   meanwhile. ``force``: after MARK_WAIT seconds, whatever has its name is taken away.
# Errors: FileExistsError when one is renewing for longer than that, and not ``force``; other OSError.
@contextlib.contextmanager
def marked(home: Path, mark: str, *, force: bool = False):
    until, made = time.monotonic() + MARK_WAIT, False
    while not made:
        try:
            os.mkdir(home / STORED / mark, 0o700)
            made = True
        except FileExistsError:
            if time.monotonic() > until:
                if not force:
                    raise
                away(home / STORED, mark, home / ASIDE)
                # (Another made at once is a run's: the sign-in is put in place all the same.)
                with contextlib.suppress(FileExistsError):
                    os.mkdir(home / STORED / mark, 0o700)
                    made = True
                break
            time.sleep(0.05)
    try:
        yield
    finally:
        if made:
            with contextlib.suppress(OSError):
                os.rmdir(home / STORED / mark)


# Returns: What Claude Code says of the account signed in (its oauthAccount), for a run's own
#   configuration; {} when it said nothing.
def account(home: Path) -> dict:
    return _account(_json(home / OWN, STATE)).get("oauthAccount", {})


# Returns: {"oauthAccount": what .claude.json ``state`` says of the account}, its plain values alone; {}
#   when it says nothing.
def _account(state: dict) -> dict:
    got = state.get("oauthAccount")
    got = {k: v for k, v in got.items() if _plain(v, 1)} if isinstance(got, dict) else {}
    return {"oauthAccount": got} if got else {}


# Returns: Whether ``v`` is a word, a number, yes, no or nothing, or a list of them; or, ``deep`` times,
#   an object of such. Only words and numbers every reader of JSON takes: no half of a character, no number
#   that is not one or that has more digits than a program keeps.
def _plain(v, deep: int = 0) -> bool:
    if isinstance(v, dict):
        return deep > 0 and all(_plain(k) and _plain(x, deep - 1) for k, x in v.items())
    if isinstance(v, list):
        return all(not isinstance(x, (dict, list)) and _plain(x) for x in v)
    if isinstance(v, str):
        return not any("\ud800" <= c <= "\udfff" for c in v)
    if isinstance(v, float):
        return math.isfinite(v)
    return v is None or isinstance(v, int) and abs(v) < 1 << 63


# Moves the sign-in in ``source``, when it holds one, to STORED of ``home``, unread.
def _stored(home: Path, source: Path) -> None:
    if _kind(source, CREDENTIALS) != stat.S_IFREG:
        return
    file_lock.mkdir_private(home / STORED, exist_ok=True)
    if _kind(home / STORED, CREDENTIALS) == stat.S_IFDIR:
        away(home / STORED, CREDENTIALS, home / ASIDE)
    os.replace(source / CREDENTIALS, home / STORED / CREDENTIALS)


# Moves ``name`` of folder ``root`` to folder ``to``, as ``called`` (its own name), beside what has that
#   name there.
def _aside(root: Path, name: str, to: Path, called: str = "") -> None:
    file_lock.mkdir_private(to, parents=True, exist_ok=True)
    if _kind(root, name) == stat.S_IFDIR and os.name != "nt":
        # (Only a folder one may write in can be moved.)
        with contextlib.suppress(OSError):
            anchored.own_mode(root, name)
    called = called or name
    out, n = to / called, 1
    while os.path.lexists(out):
        out, n = to / f"{called} ({n})", n + 1
    os.replace(root / name, out)


# Returns: The kind (stat.S_IFMT) of ``name`` in ``folder``, a link as itself; 0 when nothing is there.
def _kind(folder: Path, name: str) -> int:
    try:
        return stat.S_IFMT(os.lstat(folder / name).st_mode)
    except OSError:
        return 0


# Returns: The JSON object a sign-in is stored as in ``folder``; None when there is none that can be read, also
#   not a moment later (one could be being written).
def _stored_doc(folder: Path) -> dict | None:
    for n in range(READS):
        if n:
            time.sleep(0.05)
        with contextlib.suppress(OSError, ValueError, RecursionError):
            data = anchored.read_bytes(folder, CREDENTIALS, MOST + 1)
            if data is None or len(data) > MOST:
                continue
            # (A number no program keeps is none here, but no reason to lose the rest.)
            got = json.loads(data or b"{}", parse_int=lambda n: int(n) if len(n) < 40 else math.inf)
            if isinstance(got, dict):
                return got
    return None


# Returns: The JSON object in file ``name`` of ``folder``; {} for a link or anything else.
def _json(folder: Path, name: str) -> dict:
    try:
        got = json.loads(anchored.read_bytes(folder, name, MOST) or b"{}")
    except (OSError, ValueError, RecursionError):
        return {}
    return got if isinstance(got, dict) else {}


def _put(folder: Path, name: str, doc: dict) -> None:
    anchored.put_bytes(folder, name, json.dumps(doc, allow_nan=False).encode(), mode=0o600)


@contextlib.contextmanager
def _locked(home: Path):
    fd = os.open(home / LOCK, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)
