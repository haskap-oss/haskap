# harness/subscription/search_cap.py
# Purpose: Counts the web searches each session and role call starts, on every runtime, and
#   keeps a limit only where one is given (none by default: web search has no search limit,
#   by the owner's decision of 2026-11-20; each search is still recorded and still asks the
#   run's dispatch decision).
# Used by: harness.subscription (plan_role, codex_runtime, kimi_runtime, claude_runtime), harness.research
#   (tools, run, helper_search, dependency_search, refusals), harness.record.work_plan.
# A session granted web search gets an allowance (``broker.Session.search_cap``), with no
# cap unless one is given (an older run's record): a helper turn and a role on its own
# runtime search with no limit (``research.tools.native_grant``). Codex takes no cap of its own, Claude Code's
# (``CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION``) lasts one turn's process and does not
# cover the GLM plan's search server, and the Kimi Code CLI takes none, so Haskap
# counts the searches each session starts. Where the runtime asks before running a
# tool, the allowance is checked there and a search past it is refused before
# anything is sent (``sent: false``): Claude Code asks over its control channel
# (``--permission-prompt-tool stdio``) for ``WebSearch`` and the GLM plan's search
# server; the Kimi Code CLI and Codex's standalone search run Haskap's ``PreToolUse``
# hook (``search_gate_hook``). A Codex search that did not ask (OpenAI's hosted search,
# or a hook Codex could not run) is counted as it starts, and the first one past the
# allowance stops the turn with an interrupt; a request already sent is not recalled
# (``sent: "unknown"``) and is not counted as one of the run's searches. A Kimi Code
# search that did not ask fails the turn. Such a search is recorded as a failed
# ``webSearch`` item (``limit_item``) and no results are taken from it. A session may
# also draw on a budget shared by every session of its run (``Allowance.budget``):
# each allowed search takes one under the budget's lock, so agents searching at once
# cannot pass the run's limit together; ``Allowance.stamp`` marks such a search so
# the run's record counts it once.

from __future__ import annotations

CODE = "haskapSearchLimit"
# How many times a role's call goes on in its own session after a turn stopped
# at the allowance, told that no search is left (``plan_role``); after that the
# call fails as the role's.
CONTINUES = 2
CONTINUE_NOTE = (
    "Haskap stopped your last turn at a web search it could not allow under this task's "
    "search limits. That search gave no results and no further search is allowed. "
    "Do not search again: finish your work with what you already have.")
# The searches one call of a role may start, by role: none is limited (the dependency
# check's two-search allowance was removed with the other search limits).
# Kept on the call's research setup (``CallSearches``): a session on the role's own
# runtime is granted no more than what is left of it (``research.tools.native_grant``),
# checked before dispatch where the runtime asks, and by the interrupt for a Codex
# search that did not ask; Haskap's own ``web_search`` refuses past it before sending.
PER_CALL: dict[str, int] = {}

# What a runtime is told when Haskap refuses a search it asked to run.
REFUSED_NOTE = ("No web search is left for this task: this search was not run. Do not "
                "search again; finish with what you already have.")


# What a runtime is told of a refused search: none left, or (a call listing more
# queries than are left) how many queries it may still list.
def refused_note(left: int | None) -> str:
    if not left:
        return REFUSED_NOTE
    return (f"This search listed more queries than this task has web searches left ({left}): "
            f"it was not run. Search again with at most {left} "
            f"quer{'y' if left == 1 else 'ies'}, or finish with what you already have.")


# The failure text for a turn stopped at the allowance ``cap``.
def message(cap: int) -> str:
    return (f"stopped at the search allowance of {cap}: a search past it was started and "
            "stopped; its results were not used")


# Strict search limits (``search_gate_check``): a search the runtime
# ran without asking Haskap's hook, which it was set to ask; the turn is
# stopped there and the session's search turned off for its later turns.
GATE_MESSAGE = ("stopped at a web search the runtime ran without asking Haskap's search hook "
                "(the hook failed open); its results were not used, and search is off for the "
                "rest of this session")


# The record's words for one search stopped at the allowance.
# Inputs: ``refused`` (the runtime's own cap did not run it) and ``asked`` (Haskap
#   refused when the runtime asked) mean nothing was sent; otherwise Haskap's
#   interrupt stopped it and it may have been sent. ``run``: the run's shared
#   searches were used up. ``gate``: the runtime ran it without asking the hook.
def reason(cap: int, *, refused: bool = False, run: bool = False,
           asked: bool = False, gate: bool = False) -> str:
    if gate:
        return ("run without asking Haskap's search hook, which strict search limits require: "
                "Haskap stopped the turn when the search started, so it gave no results; the "
                "runtime may already have sent it")
    over = ("over this run's search limit: " if run else
            f"over this call's search allowance ({cap} search{'es' if cap != 1 else ''}): ")
    if asked:
        return over + "Haskap refused it when the runtime asked to run it, so it was not sent"
    if refused:
        return over + "the runtime's own search cap did not run it, so it was not sent"
    return (over + "Haskap stopped the turn when the search started, so it gave no results; "
            "the runtime may already have sent it")


# A session's search cap as given: a positive whole number, else None (no cap). True (a
# grant without a limit, ``research.tools.native_grant``) is no cap, never one search.
def cap_of(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


# The searches one session may start (``cap``; None: no session cap) and how many it
# started and had stopped. ``budget`` is the run's shared searches (anything with
# ``take()``, ``left`` and ``token``; None: the cap alone). ``gate``, set by the
# session, is the dispatch decision asked before every search, so a permission revoked
# for the run stops the next search of a session that was granted it.
class Allowance:
    # An allowance of ``cap`` searches, with an optional shared ``budget`` and ``gate``.
    def __init__(self, cap: int | None, budget=None, gate=None) -> None:
        self.cap = cap_of(cap)
        self.budget = budget
        # The dispatch decision for each search (``harness.runtime.
        # dispatch_gate``, set by the session): a callable answering why a
        # search may not be sent now ("" when it may), asked before every one,
        # so a permission revoked for the run stops the next search of a session
        # that was granted it. ``refusal``: its last answer.
        self.gate = gate
        self.refusal = ""
        self.started = 0
        self.stopped = 0
        # Why the last search past it was stopped: "session" (this session's
        # cap) or "run" (the run's shared searches were used up).
        self.why = ""
        # The searches (by the runtime's call id) taken from ``budget``.
        self.taken: set[str] = set()
        # A call that counted as more than one search (its listed queries).
        self.counts: dict[str, int] = {}

    # Decides whether one search call about to start is within the allowance.
    # Inputs: ``n`` is the searches the one call sends (Codex's standalone search lists
    #   queries, each a search): all fit or none.
    # Returns: True when allowed (counted, and taken from the budget); False when the
    #   gate refuses, the session cap or the run's budget would be passed. A refusal sets
    #   ``why`` (``gate``, ``session`` or ``run``) and counts one in ``stopped``.
    # Side effects: Calls ``gate``; takes from ``budget``.
    def start(self, call_id: str = "", n: int = 1) -> bool:
        n = max(1, int(n))
        if self.gate is not None:
            why = self.gate()
            if why:
                self.stopped += 1
                self.why, self.refusal = "gate", why
                return False
        if self.cap is not None and self.started + n > self.cap:
            self.stopped += 1
            self.why = "session"
            return False
        if self.budget is not None and not (self.budget.take(n) if n > 1 else self.budget.take()):
            self.stopped += 1
            self.why = "run"
            return False
        self.started += n
        if self.budget is not None and call_id:
            self.taken.add(str(call_id))
        if n > 1 and call_id:
            self.counts[str(call_id)] = n
        return True

    # What the runtime is told of a search refused here: the dispatch decision's reason,
    # or that none (or only ``left``) is left.
    def note(self, left: int | None = None) -> str:
        if self.why == "gate" and self.refusal:
            return (f"This search was not run: {self.refusal} Do not search again; finish "
                    "with what you already have.")
        return refused_note(left)

    # How many more searches it may start: the lower of the session's and the run's
    # remaining; None when neither is kept here.
    def left(self) -> int | None:
        own = None if self.cap is None else max(0, self.cap - self.started)
        if self.budget is None:
            return own
        if self.budget.left is None:
            # The run's searches have no limit.
            return own
        run = max(0, int(self.budget.left))
        return run if own is None else min(own, run)

    # Marks ``item`` (a search this session ran) with the budget's token when it was
    # taken from the budget, and with ``searches`` when the call counted as several.
    # Returns: ``item``, changed in place.
    def stamp(self, item: dict, call_id: str = "") -> dict:
        cid = str(call_id or item.get("id") or "")
        if self.budget is not None and cid and cid in self.taken:
            item["budget"] = str(getattr(self.budget, "token", "") or "")
        if cid in self.counts:
            # Counted as that many of the run's searches (``start``).
            item["searches"] = self.counts[cid]
        return item

    # The allowance as recorded: cap, started, stopped and, with a shared budget,
    # ``run_left``.
    def view(self) -> dict:
        out = {"cap": self.cap, "started": self.started, "stopped": self.stopped}
        if self.budget is not None:
            left = self.budget.left
            out["run_left"] = None if left is None else max(0, int(left))
        return out


# The searches one role call may make in all (``PER_CALL``), across its chain's
# sessions and Haskap's own tool; thread-safe. Taken as each is allowed, given back
# when one was not sent.
class CallSearches:
    # A per-call budget of ``cap`` searches.
    def __init__(self, cap: int) -> None:
        import threading

        self.cap, self.used = int(cap), 0
        self._lock = threading.Lock()

    # Searches still available to the call.
    @property
    def left(self) -> int:
        with self._lock:
            return max(0, self.cap - self.used)

    # Takes one search if any is left. Returns False when the cap is reached.
    def take(self) -> bool:
        with self._lock:
            if self.used >= self.cap:
                return False
            self.used += 1
            return True

    # Adds ``n`` searches a session ran within its grant (negative ``n`` gives back),
    # never below 0.
    def count(self, n: int = 1) -> None:
        with self._lock:
            self.used = max(0, self.used + n)


# The per-call budget for ``role``, or None when only the run's limit applies.
def per_call(role: str) -> CallSearches | None:
    cap = PER_CALL.get(str(role or ""))
    return CallSearches(cap) if cap is not None else None


# The record of a search stopped at the allowance: a failed ``webSearch`` item with
# its query, no results, the ``reason`` text and code ``CODE``.
# Returns: The item; ``sent`` is False when it was refused before it ran
#   (``refused`` or ``asked``), else "unknown".
def limit_item(started: dict, cap: int, *, tool: str = "", refused: bool = False,
               run: bool = False, asked: bool = False, gate: bool = False) -> dict:
    item = {"type": "webSearch", "id": str(started.get("id") or ""),
            "query": str(started.get("query") or ""), "action": None,
            "results": None, "status": "failed",
            "sent": False if (refused or asked) else "unknown",
            "error": {"message": reason(cap, refused=refused, run=run, asked=asked, gate=gate),
                      "codexErrorInfo": CODE, "code": CODE}}
    if tool:
        item["tool"] = tool
    if isinstance(started.get("arguments"), dict):
        item["arguments"] = started["arguments"]
    return item


# Whether ``item`` is a search record stopped at the allowance (carries ``CODE``).
def is_limit(item) -> bool:
    if not isinstance(item, dict) or item.get("type") != "webSearch":
        return False
    e = item.get("error") if isinstance(item.get("error"), dict) else {}
    return CODE in (e.get("codexErrorInfo"), e.get("code"))
