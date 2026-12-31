# harness/subscription/search_cap.py
# Purpose: Counts the web searches each session and role call starts, on every runtime, and
#   keeps a limit only where one is given (none by default: web search has no search limit,
#   by the owner's decision of 2026-11-20; each search is still recorded and still asks the
#   run's dispatch decision).
# Used by: harness.providers.search.helper_search, harness.providers.search.refusals,
#   harness.subscription.broker, harness.subscription.claude_runtime,
#   harness.subscription.codex_runtime, harness.subscription.kimi_runtime.
# A session granted web search gets an allowance (``broker.Session.search_cap``), with no
# cap unless one is given. Codex takes no cap of its own, Claude Code's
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
# The counting is Rust (harness/platform/shared/native/src/subscription/search_cap.rs).

from __future__ import annotations

from harness.platform import native

_RULES = native.part("search_cap")

CODE = _RULES.CODE
# How many times a role's call goes on in its own session after a turn stopped
# at the allowance, told that no search is left; after that the
# call fails as the role's.
CONTINUES = 2
CONTINUE_NOTE = (
    "Haskap stopped your last turn at a web search it could not allow under this task's "
    "search limits. That search gave no results and no further search is allowed. "
    "Do not search again: finish your work with what you already have.")
# The searches one call of a role may start, by role: none is limited (the dependency
# check's two-search allowance was removed with the other search limits).
# Kept on the call's research setup: a session on the role's own runtime is granted no
# more than what is left of it, checked before dispatch where the runtime asks, and by the interrupt for a Codex
# search that did not ask; Haskap's own ``web_search`` refuses past it before sending.
PER_CALL: dict[str, int] = {}

# What a runtime is told when Haskap refuses a search it asked to run.
REFUSED_NOTE = _RULES.REFUSED_NOTE


# What a runtime is told of a refused search: none left, or (a call listing more
# queries than are left) how many queries it may still list.
def refused_note(left: int | None) -> str:
    return _RULES.refused_note(left)


# The failure text for a turn stopped at the allowance ``cap``.
def message(cap: int) -> str:
    return _RULES.message(cap)


# Strict search limits (``search_gate_check``): a search the runtime
# ran without asking Haskap's hook, which it was set to ask; the turn is
# stopped there and the session's search turned off for its later turns.
GATE_MESSAGE = _RULES.GATE_MESSAGE


# The record's words for one search stopped at the allowance.
# Inputs: ``refused`` (the runtime's own cap did not run it) and ``asked`` (Haskap
#   refused when the runtime asked) mean nothing was sent; otherwise Haskap's
#   interrupt stopped it and it may have been sent. ``run``: the run's shared
#   searches were used up. ``gate``: the runtime ran it without asking the hook.
def reason(cap: int, *, refused: bool = False, run: bool = False,
           asked: bool = False, gate: bool = False) -> str:
    return _RULES.reason(cap, refused=refused, run=run, asked=asked, gate=gate)


# A session's search cap as given: a positive whole number, else None (no cap). True (a
# grant without a limit) is no cap, never one search.
def cap_of(value) -> int | None:
    return _RULES.cap_of(value)


# The searches one session may start (``cap``; None: no session cap) and how many it
# started and had stopped. ``budget`` is the run's shared searches (anything with
# ``take()``, ``left`` and ``token``; None: the cap alone). ``gate``, set by the
# session, is the dispatch decision asked before every search, so a permission revoked
# for the run stops the next search of a session that was granted it.
Allowance = _RULES.Allowance


# The record of a search stopped at the allowance: a failed ``webSearch`` item with
# its query, no results, the ``reason`` text and code ``CODE``.
# Returns: The item; ``sent`` is False when it was refused before it ran
#   (``refused`` or ``asked``), else "unknown".
def limit_item(started: dict, cap: int, *, tool: str = "", refused: bool = False,
               run: bool = False, asked: bool = False, gate: bool = False) -> dict:
    return _RULES.limit_item(started, cap, tool=tool, refused=refused, run=run, asked=asked, gate=gate)


# Whether ``item`` is a search record stopped at the allowance (carries ``CODE``).
def is_limit(item) -> bool:
    return _RULES.is_limit(item)
