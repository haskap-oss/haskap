# harness/subscription/account_slots.py
# Purpose: Limits plan sessions per subscription account across runs on this computer, with flock-held lock files.
# Used by: harness.providers.eligibility, harness.providers.search.helper_search.
# This module counts plan sessions per subscription account (``account_of``: the ChatGPT plan, the Claude subscription,
# the GLM Coding Plan, Kimi Code; each on its own) across every run, conversation turn
# and helper on this computer. A place is one of ``cap()`` lock files under
# ``paths.state_dir()/plan-slots``, held with ``flock`` for as long as a session holds
# its place in the run's own gate. The kernel releases a lock when its holder exits,
# so a crashed or killed run frees its place at once. ``HASKAP_PLAN_MAX_CONCURRENT``
# sets the places per account (the caller passes ``broker.PLAN_CONCURRENCY``, 2, as
# the default; at most ``MAX``). A caller that finds every place taken polls every
# ``POLL_SECONDS``. Not counted: other computers, and the providers' own apps used
# directly with the same account.

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from pathlib import Path

from harness.runtime import file_lock

DEFAULT = 2
MAX = 16
ENV = "PLAN_MAX_CONCURRENT"          # HASKAP_PLAN_MAX_CONCURRENT
POLL_SECONDS = 0.5
DIR = "plan-slots"
# The account a plan provider's sessions use (``broker.ROUTE_OF``, kept here
# so this module imports nothing of the broker's).
_ACCOUNT_OF = {"openai": "chatgpt", "chatgpt": "chatgpt", "kimi-code-signin": "kimi-code",
               "kimi-code": "kimi-code", "claude-code": "claude-code", "glm-coding": "glm-coding"}
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


# The account (subscription route) a plan provider id's sessions use; an unknown id
# is its own account.
def account_of(provider: str) -> str:
    return _ACCOUNT_OF.get(provider, provider)


# The places per account: ``HASKAP_PLAN_MAX_CONCURRENT`` when it is a whole number
# of at least 1 (capped at ``MAX``), else ``default``.
def cap(default: int = DEFAULT) -> int:
    from harness.paths import env

    raw = (env(ENV, "") or "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return min(int(raw), MAX)
    return default


# One place held: a locked file. ``release`` is idempotent and also runs when the object
# is collected.
class Slot:
    # Keeps the account and the held file descriptor.
    def __init__(self, account: str, *, fd: int | None = None):
        self.account, self.fd = account, fd

    # Gives the place back: empties and unlocks the file. OS errors are ignored.
    def release(self) -> None:
        fd, self.fd = self.fd, None
        if fd is not None:
            with contextlib.suppress(OSError):
                os.ftruncate(fd, 0)
            with contextlib.suppress(OSError):
                file_lock.flock(fd, file_lock.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)

    # Releases a place nobody holds any more.
    def __del__(self):  # a place is never kept by an object nobody holds
        with contextlib.suppress(Exception):
            self.release()


# ``<state>/plan-slots``, created with mode 0700 when missing.
def _folder() -> Path:
    from harness.paths import state_dir

    d = state_dir() / DIR
    file_lock.mkdir_private(d, parents=True, exist_ok=True)
    return d


# The account's ``n`` lock file paths (account name made filename-safe).
def _files(account: str, n: int) -> list[Path]:
    d = _folder()
    return [d / f"{_SAFE.sub('_', account)}.{i}.lock" for i in range(n)]


# Takes one of the account's ``n`` places now, without waiting.
# Returns: A Slot holding the locked file, which records ``holder``, this pid and the
#   time; None when all are held.
# Errors: OSError through ``os.open`` when a lock file cannot be created.
def try_local(account: str, n: int, holder: dict | None = None) -> Slot | None:
    for p in _files(account, n):
        fd = os.open(p, os.O_RDWR | os.O_CREAT | file_lock.CLOEXEC, 0o600)
        try:
            file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
        except OSError:
            os.close(fd)
            continue
        with contextlib.suppress(OSError):
            os.ftruncate(fd, 0)
            file_lock.pwrite(fd, json.dumps({**(holder or {}), "pid": os.getpid(),
                                             "since": time.time()}).encode(), 0)
        return Slot(account, fd=fd)
    return None


# Who holds the account's places now, as each lock file records it: the run id, or
# "process <pid>" for a holder that is not a run.
def holders(account: str, n: int) -> list[str]:
    out = []
    for p in _files(account, n):
        try:
            raw = p.read_text(encoding="utf-8")
            who = json.loads(raw) if raw.strip() else {}
        except (OSError, ValueError):
            who = {}
        if who:
            out.append(str(who.get("run_id") or f"process {who.get('pid')}"))
    return out


# A place on ``provider``'s account now, from the lock files.
# Returns: (Slot, []) or (None, who holds the places).
def try_take(provider: str, n: int, holder: dict | None = None) -> tuple[Slot | None, list[str]]:
    account = account_of(provider)
    slot = try_local(account, n, holder)
    return slot, ([] if slot is not None else holders(account, n))
