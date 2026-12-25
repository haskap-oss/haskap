# harness/subscription/account_slots.py
# Purpose: How many steps may work on one subscription account at once, on this computer: the
#   person's choice (Settings, Models: "Steps at once on each plan", 4 unless changed), and the
#   places that hold the runs to it, as flock-held lock files.
# Used by: harness.entries.run (each run of an entry on a plan holds a place while it works, and
#   waits for one), harness.host.lead (a leader and its team), harness.providers.search.
#   helper_search, harness.providers.eligibility (account_of), harness.ui.entries_routes
#   (Settings), harness.haskap_agents.entry_choice (how many are in use), tests/subscriptions/test_account_slots.py.
#
# An account is ``account_of``: the ChatGPT plan, the Claude subscription, the GLM Coding Plan,
# Kimi Code, GitHub Copilot, Antigravity; each has its own places. A place is one of ``cap()``
# lock files under ``paths.state_dir()/plan-slots``, held with ``flock``: the kernel releases it
# when its holder exits, so a crashed or killed run frees its place at once. A run that finds
# every place taken looks again every ``POLL_SECONDS``, reading the setting anew, so a larger
# number lets waiting runs go on at once.
#
# What does not wait for a run's place: a conversation's own turns, so that the person is always
# answered, and web searches, which have as many places of their own (a run waits for its search,
# so one that needed a run's place could wait for itself). Not counted: other computers, and the
# providers' own apps used with the same account.
#
# An agent that leads a team waits while its members work, so a member that finds no place free
# works on its leader's (``Loan``): leaders that hold every place never wait for ever for members
# that cannot start.
#
# The choice is kept in <config dir>/run-requests.json as {"plan_steps": 4} beside the other
# request settings; HASKAP_PLAN_MAX_CONCURRENT, when set, wins over it.

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from harness.runtime import file_lock, private_json, request_settings
from harness.ui.words import tr

DEFAULT = 4
MIN, MAX = 1, 16
KEY = "plan_steps"
ENV = "PLAN_MAX_CONCURRENT"          # HASKAP_PLAN_MAX_CONCURRENT
POLL_SECONDS = 0.5
DIR = "plan-slots"
# What places a session takes: a run's, or a web search's.
RUN, SEARCH = "", ".search"
# The account a plan provider's sessions use (``broker.ROUTE_OF``, kept here
# so this module imports nothing of the broker's).
_ACCOUNT_OF = {"openai": "chatgpt", "chatgpt": "chatgpt", "kimi-code-signin": "kimi-code",
               "kimi-code": "kimi-code", "claude-code": "claude-code", "glm-coding": "glm-coding"}
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


# The account (subscription route) a plan provider id's sessions use; an unknown id
# is its own account.
def account_of(provider: str) -> str:
    return _ACCOUNT_OF.get(provider, provider)


# Returns: HASKAP_PLAN_MAX_CONCURRENT when it is a whole number of at least 1 (at most MAX), or
#   None.
def _from_env() -> int | None:
    from harness.paths import env

    raw = (env(ENV, "") or "").strip()
    return min(int(raw), MAX) if raw.isdigit() and int(raw) >= 1 else None


def _path() -> Path:
    return private_json.config_dir() / request_settings.NAME


# Returns: The whole settings file ({} when it cannot be read).
def _file() -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: The places per account now: the environment's, else the person's choice, else
#   DEFAULT. A saved value that cannot be used reads as DEFAULT.
def cap() -> int:
    return _from_env() or private_json.whole(_file().get(KEY), MIN, MAX) or DEFAULT


# Returns: The setting for the page: the number in force, its range, its default, and whether
#   the environment sets it ("fixed": the person cannot change it on the page).
def view() -> dict:
    return {"value": cap(), "min": MIN, "max": MAX, "default": DEFAULT,
            "fixed": _from_env() is not None}


# Saves the person's choice.
# Returns: {"ok": True, "settings"} or {"ok": False, "error"}; nothing is written on a refusal.
def save(value) -> dict:
    n = private_json.whole(value, MIN, MAX)
    if n is None:
        return {"ok": False, "error": tr("Steps at once on each plan: choose a whole number from "
                                         "{min} to {max}.", min=MIN, max=MAX)}
    with private_json.locked(request_settings.LOCK):
        doc = _file()
        doc[KEY] = n
        doc.setdefault("version", 1)
        private_json.write_json(_path(), doc)
    return {"ok": True, "settings": view()}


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


# Returns: How many of ``account``'s places a run holds now. A place is emptied as it is given
#   back; one whose holder crashed keeps its name, so a holder no longer alive is not counted.
#   Only read: no place is tried, so nobody who wants one is kept from it.
def in_use(account: str) -> int:
    from harness.runtime import run_control

    held = 0
    for p in _files(account, MAX):
        try:
            who = json.loads(p.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            continue
        held += isinstance(who, dict) and run_control.pid_alive(who.get("pid"))
    return held


# A place of ``kind`` (RUN or SEARCH) on ``provider``'s account now, from the lock files.
# Returns: (Slot, []) or (None, who holds the places).
def try_take(provider: str, n: int, holder: dict | None = None,
             kind: str = RUN) -> tuple[Slot | None, list[str]]:
    account = account_of(provider) + kind
    slot = try_local(account, n, holder)
    return slot, ([] if slot is not None else holders(account, n))


# ----------------------------------------------------------------- a run's places

# The places of an agent that leads a team, which its members work on when none is free: one
# member at a time on each account. ``upper`` is the loan the leader itself works under, when it
# is a member of another team.
class Loan:
    def __init__(self, upper: Loan | None = None):
        self.upper = upper
        self._slots: dict[str, object] = {}
        self._lent: set[str] = set()
        self._mu = threading.Lock()

    # Offers the leader's own places to its members (Places.taken).
    def offer(self, slots: dict[str, object]) -> None:
        with self._mu:
            self._slots = dict(slots)

    # Returns: The leader's place on ``account``, lent until it is released; None when it has
    #   none or a member works on it already.
    def borrow(self, account: str) -> _Lent | None:
        with self._mu:
            if account not in self._slots or account in self._lent:
                return None
            self._lent.add(account)
            return _Lent(self, account)

    # Takes the place on ``account`` back from the member that worked on it.
    def back(self, account: str) -> None:
        with self._mu:
            self._lent.discard(account)


# A leader's place a member works on.
class _Lent:
    def __init__(self, loan: Loan, account: str):
        self._loan, self.account = loan, account

    # Gives it back to the leader; idempotent.
    def release(self) -> None:
        loan, self._loan = self._loan, None
        if loan is not None:
            loan.back(self.account)

    # Gives back a place nobody holds any more.
    def __del__(self):
        self.release()


# The loan the runs started in this context work under (harness.host.lead sets it).
TEAM: contextvars.ContextVar[Loan | None] = contextvars.ContextVar("plan_places", default=None)


# Takes a place on the account of each plan in ``providers`` for a run, waiting while they are
#   taken: in the order of their names, so two runs that need the same two never hold one each.
#   ``stop`` and ``paused`` say whether the person stopped or holds the run (a held one takes no
#   place); ``waiting(provider)`` is told once for each account it waits for.
# Returns: The places by account (release each when the run ends); None when it was stopped.
def wait_for(providers: Iterable[str], holder: dict, *, loan: Loan | None = None,
             stop: Callable[[], bool] = lambda: False,
             paused: Callable[[], bool] = lambda: False,
             waiting: Callable[[str], None] = lambda provider: None) -> dict[str, object] | None:
    got: dict[str, object] = {}
    try:
        for provider in sorted(providers, key=account_of):
            account, said = account_of(provider), False
            while account not in got:
                if stop():
                    release(got)
                    return None
                if not paused():
                    n = cap()
                    slot = try_take(provider, n, holder)[0] or (loan and loan.borrow(account))
                    if slot:
                        got[account] = slot
                        break
                    if not said:
                        said = True
                        waiting(provider)
                time.sleep(POLL_SECONDS)
    except BaseException:
        release(got)
        raise
    return got


# Gives back every place of ``places`` (wait_for's).
def release(places: dict[str, object] | None) -> None:
    for slot in (places or {}).values():
        slot.release()
