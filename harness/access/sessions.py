# harness/access/sessions.py
# Purpose: Remembered, revocable browser sessions of the owner.
# Used by: harness.cli, harness.access.commands, harness.access.web.
#
# A session is what a browser holds after the owner's password and the emailed
# code both succeeded: a random id (secrets.token_urlsafe(32)), sent with each
# request in the X-Haskap-Session header (harness.ui.server). The file keeps
# only the SHA-256 of each id, so reading it gives nothing a browser could
# present. Beside the hash: a device label (from the browser's User-Agent, as
# reported), when the session was made and last used, the address it was last
# used from, and the owner subject it was made for (owner.subject(): a hash of
# the owner's id). harness.access.web accepts a session only for the enrolled
# owner's subject.
#
# Two limits, checked on every check() call, not only when the file is loaded:
# a session unused for the idle timeout ends, and every session ends at its
# maximum age however often it is used.
#
# The `harness access sessions` commands change this file from another
# process. Each check notices a changed file (inode, size, mtime) and reads it
# again, so a session revoked from the terminal is refused on its next
# request. Every change is a read-edit-write under the file's cross-process
# lock, so the server's periodic "last used" write cannot bring back a session
# the terminal just revoked.
#
# The file also names the sessions that ended by themselves or by signing out there
# ("ended": the same hash, the owner subject, when): a browser that was signed in
# before is known again when it signs in, so that what others guess does not count
# against it (known()). Such a one opens nothing. One that was revoked is not known.
#
# Each write also appends a line to access-sessions.writers.log beside the
# file: when, which process (pid, start time, command line) and why (created,
# touch, expired, revoke, ...). No session id or hash is in it; it keeps about
# the newest 64 KiB.

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harness.access import files
from harness.runtime import file_lock

# How often a session's last use is written back: often enough to keep the
# idle limit honest across a restart, rarely enough that polling does not
# write the file on every request.
TOUCH_SECONDS = 600
_MAX_ID = 200
WRITERS_MAX = 64 * 1024       # bytes of the writers log kept
ENDED_MAX = 100               # ended sessions kept, those that ended last
ENDED_SECONDS = 365 * 86400   # and how long
# The reasons of a write for which a browser whose session ends stays known.
_STAYS_KNOWN = ("created", "expired", "sign-out")


# Returns: The writers log beside the sessions file path.
def writers_path(path: Path) -> Path:
    return path.with_name(path.stem + ".writers.log")


# Returns: Epoch seconds as an ISO 8601 UTC time.
def _utc(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# Returns: This process's start time (UTC) from the kernel, or "" when unknown.
def _process_started() -> str:
    if sys.platform == "darwin":
        try:
            from harness.runtime import run_control

            start = (run_control.proc_stat(os.getpid()) or {}).get("start") or ""
            if not start:
                return ""
            return _utc(int(start) / 1_000_000)
        except (OSError, ValueError, ImportError):
            return ""
    if sys.platform == "win32":
        try:
            from harness.platform.windows import windows_process

            # Its creation time: 100 ns ticks since 1601-01-01 (UTC).
            start = (windows_process.stat(os.getpid()) or {}).get("start") or ""
            if not start:
                return ""
            return _utc(int(start) / 10_000_000 - 11_644_473_600)
        except (OSError, ValueError, ImportError):
            return ""
    try:
        fields = Path("/proc/self/stat").read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
        boot = next(float(line.split()[1]) for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
                    if line.startswith("btime "))
        return _utc(boot + int(fields[19]) / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError, StopIteration):
        return ""


# Appends one diagnostic line for a write of path to its writers log (opened
# 0600 with O_NOFOLLOW); called under the file's lock. When the log passes
# WRITERS_MAX bytes it is cut to the newest half, at a line boundary. Any
# OSError is ignored, so it never fails the write. argv is recorded because
# Haskap puts no secret on a command line.
def _record_writer(path: Path, reason: str, count: int) -> None:
    line = json.dumps({"at": _utc(time.time()), "reason": reason, "sessions": count,
                       "pid": os.getpid(), "process_started": _process_started(),
                       "argv": [a[:120] for a in sys.argv[:12]]}) + "\n"
    log = writers_path(path)
    try:
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | file_lock.NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(line)
        if log.stat().st_size > WRITERS_MAX:
            # The newest half kept, whole lines only.
            kept = log.read_bytes()[-WRITERS_MAX // 2:]
            files.write_bytes(log, kept[kept.find(b"\n") + 1:])
    except OSError:
        pass


# Returns: What the sessions file ``data`` has under ``name``, by the hash of each session's id.
def _rows(data: dict, name: str) -> dict[str, dict]:
    raw = data.get(name)
    return {k: v for k, v in (raw if isinstance(raw, dict) else {}).items() if isinstance(v, dict)}


# Returns: The stored form of a session id: its SHA-256 hex digest.
def _key(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


# Returns: True when the stored owner subject is a non-empty string equal to
#   subject (non-empty), compared with hmac.compare_digest.
def _same(stored, subject: str) -> bool:
    return (isinstance(stored, str) and bool(stored) and bool(subject)
            and hmac.compare_digest(stored, subject))


# Returns: A session's short public name (16 hex characters of a SHA-256 over
#   its stored hash): enough to revoke it by, useless to sign in with.
def handle(key: str) -> str:
    return hashlib.sha256(("haskap-device:" + key).encode()).hexdigest()[:16]


# A session as the page sees it: its public handle (device), never its id or
# hash.
@dataclass(frozen=True)
class Session:
    device: str
    label: str
    created: float
    last_seen: float
    client: str
    expires_at: float

    # Returns: The session as a JSON-able dict, with current saying whether it is
    #   the requesting browser's.
    def public(self, *, current: bool = False) -> dict:
        return {"device": self.device, "label": self.label or "A browser",
                "created": self.created, "last_seen": self.last_seen, "client": self.client,
                "expires_at": self.expires_at, "current": current}


# The sessions file, cached in memory and read again when another process
# changes it. Thread-safe within a process (one lock); across processes every
# change takes the file's lock (files.locked). Last uses not yet written back
# are kept in _used and count toward the idle limit.
class SessionStore:
    # Inputs: idle_seconds and max_age_seconds are the two lifetimes; clock is
    #   injectable for tests. Reads nothing until first use.
    def __init__(self, path: Path, *, idle_seconds: float, max_age_seconds: float,
                 clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self.idle, self.max_age, self.clock = idle_seconds, max_age_seconds, clock
        self._lock = threading.Lock()
        self._records: dict[str, dict] = {}
        self._signature: tuple | None = ("unread",)
        self._used: dict[str, float] = {}     # last use not yet written back
        self._ended: dict[str, dict] = {}

    # Reading.

    # Returns: The file's (inode, size, mtime_ns), or None when it is missing.
    def _stat(self) -> tuple | None:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_size, st.st_mtime_ns)

    # Reads the file again when its _stat() signature changed (another process
    # wrote it); drops unwritten last uses of sessions no longer present.
    def _refresh(self) -> None:
        sig = self._stat()
        if sig == self._signature:
            return
        data = files.read_json(self.path)
        self._records, self._ended = _rows(data, "sessions"), _rows(data, "ended")
        self._signature = sig
        self._used = {k: v for k, v in self._used.items() if k in self._records}

    # Returns: The record's (created, last_seen) as files.stamp reads them now: either is
    #   None when it is missing or damaged (not a finite number, or in the future).
    def _times(self, rec: dict) -> tuple[float | None, float | None]:
        now = self.clock()
        return files.stamp(rec.get("created"), now), files.stamp(rec.get("last_seen"), now)

    # Returns: When the session ends: the earlier of its last use (written or not
    #   yet written) plus the idle timeout, and its creation plus the maximum age;
    #   0.0 (ended) when its created or last_seen time is missing or damaged.
    def _expires_at(self, key: str, rec: dict) -> float:
        created, seen = self._times(rec)
        if created is None or seen is None:
            return 0.0
        last = max(seen, self._used.get(key, 0.0))
        return min(last + self.idle, created + self.max_age)

    # Returns: The Session view of a stored record (a damaged time reads as 0).
    def _view(self, key: str, rec: dict) -> Session:
        created, seen = self._times(rec)
        return Session(device=handle(key), label=str(rec.get("label") or ""),
                       created=created or 0.0,
                       last_seen=max(seen or 0.0, self._used.get(key, 0.0)),
                       client=str(rec.get("client") or ""),
                       expires_at=self._expires_at(key, rec))

    # Returns: Whether the ended session ``rec`` is one still known: it ended less than ENDED_SECONDS ago.
    def _is_kept(self, rec: dict) -> bool:
        now = self.clock()
        at = files.stamp(rec.get("at"), now)
        return at is not None and now - at < ENDED_SECONDS

    # Writing.

    # Reads, edits and writes the sessions file under the shared lock.
    # Inputs: edit changes the records dict in place; reason goes to the writers
    #   log.
    # Returns: What edit returned.
    # Side effects: Writes the sessions file (0600, atomic) and the writers log;
    #   replaces the in-memory cache.
    def _change(self, edit: Callable[[dict], object], reason: str) -> object:
        with files.locked(self.path):
            data = files.read_json(self.path)
            records, ended = _rows(data, "sessions"), _rows(data, "ended")
            before = dict(records)
            result = edit(records)
            if reason == "revoke-all" or reason == "revoke-others":
                ended = {}
            elif reason in _STAYS_KNOWN:
                now = self.clock()
                ended |= {k: {"subject": r.get("subject"), "at": now} for k, r in before.items() if k not in records}
                # (The file has them by name, not as they came.)
                left = sorted((k for k in ended if self._is_kept(ended[k])), key=lambda k: ended[k]["at"])
                ended = {k: ended[k] for k in left[-ENDED_MAX:]}
            files.write_json(self.path, {"version": 1, "sessions": records, "ended": ended})
            self._records, self._ended, self._signature = records, ended, self._stat()
            _record_writer(self.path, reason, len(records))
            return result

    # Drops the expired sessions from records (and their unwritten last uses).
    def _prune(self, records: dict, now: float) -> None:
        for key in [k for k, r in records.items() if self._expires_at(k, r) <= now]:
            records.pop(key)
            self._used.pop(key, None)

    # The API.

    # Creates a session for the owner subject names, pruning expired ones in the
    # same write.
    # Inputs: label is cut to 60 characters, client to 64.
    # Returns: (session id, Session). The id is returned only here; only its
    #   hash is stored.
    def issue(self, *, label: str = "", client: str = "",
              subject: str = "") -> tuple[str, Session]:
        sid = secrets.token_urlsafe(32)
        key = _key(sid)
        with self._lock:
            now = self.clock()
            rec = {"label": " ".join((label or "").split())[:60], "created": now,
                   "last_seen": now, "client": (client or "")[:64], "subject": subject}

            # Prunes expired records and adds the new one.
            def add(records: dict) -> None:
                self._prune(records, now)
                records[key] = rec

            self._change(add, "created")
            return sid, self._view(key, rec)

    # Validates a session id presented by a request.
    # Inputs: sid longer than 200 characters or not a string is refused; with
    #   subject, the stored subject must equal it (constant-time compare).
    # Returns: The Session while it is valid, else None (also for a record whose
    #   created or last_seen time is missing or damaged, files.stamp).
    # Side effects: Rereads a changed file; removes an expired session from the
    #   file (not a damaged one); notes the use, and writes last use and client back at most every
    #   TOUCH_SECONDS.
    def check(self, sid: str | None, *, client: str = "",
              subject: str | None = None) -> Session | None:
        if not sid or not isinstance(sid, str) or len(sid) > _MAX_ID:
            return None
        key = _key(sid)
        with self._lock:
            self._refresh()
            rec = self._records.get(key)
            if rec is None:
                return None
            if subject is not None and not _same(rec.get("subject"), subject):
                return None
            now = self.clock()
            if None in self._times(rec):
                # Damaged: refused as expired, and left in the file as it is (the
                # next sign-in's prune removes it).
                return None
            if self._expires_at(key, rec) <= now:
                self._change(lambda records: records.pop(key, None), "expired")
                self._used.pop(key, None)
                return None
            self._used[key] = now
            if now - (self._times(rec)[1] or 0.0) >= TOUCH_SECONDS:
                self._touch(key, now, client)
            return self._view(key, self._records.get(key, rec))

    # Writes the session's last use (and client address) back, unless it was
    # revoked meanwhile.
    def _touch(self, key: str, now: float, client: str) -> None:
        # Updates the record only when it is still present.
        def write(records: dict) -> None:
            if key in records:       # revoked meanwhile: stays revoked
                records[key]["last_seen"] = now
                if client:
                    records[key]["client"] = client[:64]

        self._change(write, "touch")

    # Returns: Every unexpired session (with subject, only that owner's) as public
    #   dicts, newest first; current_sid's is marked current.
    def devices(self, current_sid: str | None = None, *,
                subject: str | None = None) -> list[dict]:
        current = _key(current_sid) if current_sid else ""
        with self._lock:
            self._refresh()
            now = self.clock()
            out = [self._view(k, r).public(current=k == current)
                   for k, r in self._records.items() if self._expires_at(k, r) > now
                   and (subject is None or _same(r.get("subject"), subject))]
        return sorted(out, key=lambda d: -d["created"])

    # Returns: The handle of the session that ``sid`` is or was the id of, for a browser that was signed in as the owner
    #   ``subject`` names and was not revoked since; "" for any other. Ending every session, or every other one, clears
    #   those that ended too, and one is forgotten a year after it ended.
    def known(self, sid: str, subject: str) -> str:
        if not sid or len(sid) > _MAX_ID:
            return ""
        key = _key(sid)
        with self._lock:
            self._refresh()
            ended = self._ended.get(key)
            rec = self._records.get(key) or (ended if ended and self._is_kept(ended) else None)
            return handle(key) if rec and _same(rec.get("subject"), subject) else ""

    # Ends the session with this public handle; ``reason``: why, for the writers log ("sign-out": its browser stays
    #   known).
    # Returns: True when one was removed.
    def revoke(self, device: str, reason: str = "revoke") -> bool:
        with self._lock:
            # Removes the record whose handle matches device; True when one did.
            def drop(records: dict) -> bool:
                key = next((k for k in records if handle(k) == device), None)
                return key is not None and records.pop(key, None) is not None

            return bool(self._change(drop, reason))

    # Ends the session sid names (sign-out).
    # Returns: True when one was removed; False for an empty or over-long sid or
    #   none found.
    def revoke_sid(self, sid: str) -> bool:
        if not sid or len(sid) > _MAX_ID:
            return False
        return self.revoke(handle(_key(sid)), "sign-out")

    # Ends every session except keep_sid's.
    # Returns: How many ended.
    def revoke_others(self, keep_sid: str) -> int:
        keep = _key(keep_sid) if keep_sid else ""
        with self._lock:
            # Removes every record but the kept one; returns how many.
            def drop(records: dict) -> int:
                gone = [k for k in records if k != keep]
                for k in gone:
                    records.pop(k, None)
                    self._used.pop(k, None)
                return len(gone)

            return int(self._change(drop, "revoke-others"))  # type: ignore[arg-type]

    # Ends every session.
    # Returns: How many ended.
    def revoke_all(self) -> int:
        with self._lock:
            # Empties the records; returns how many there were.
            def clear(records: dict) -> int:
                n = len(records)
                records.clear()
                return n

            self._used.clear()
            return int(self._change(clear, "revoke-all"))  # type: ignore[arg-type]


# Returns: A SessionStore on the configured sessions file with the configured
#   lifetimes (harness.access.config).
def default_store(clock: Callable[[], float] = time.time) -> SessionStore:
    from harness.access import config

    cfg = config.load()
    return SessionStore(config.sessions_path(), idle_seconds=cfg.idle_seconds,
                        max_age_seconds=cfg.max_age_seconds, clock=clock)


# Returns: The browser and system a User-Agent names ("Chrome on Linux"), one
#   of them, or "". What the browser reported, not a device identity.
def browser_summary(user_agent: str) -> str:
    ua = user_agent or ""
    browser = next((name for token, name in (("Edg/", "Edge"), ("OPR/", "Opera"),
                                             ("Firefox/", "Firefox"), ("Chrome/", "Chrome"),
                                             ("Safari/", "Safari")) if token in ua), "")
    system = next((name for token, name in (("Android", "Android"), ("iPhone", "iOS"),
                                            ("iPad", "iPadOS"), ("Windows", "Windows"),
                                            ("Mac OS X", "macOS"), ("CrOS", "ChromeOS"),
                                            ("Linux", "Linux")) if token in ua), "")
    if browser and system:
        return f"{browser} on {system}"
    return browser or system
