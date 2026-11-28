# harness/runtime/output_allowance.py
# Purpose: A call's output allowance on an API route: per-answer and per-call limits, and what
#   happens at a cut-off.
# Used by: harness.runtime.proxy, harness.agents.roles.
#   Moved from harness.agents.output_allowance, kept there as a re-export of this module for the old
#   system until it is deleted.
#
# Every API request carries the provider's own output limit (the model's
# max_output_tokens, usually its documented ceiling), so one Documentation call
# could otherwise write up to its step bound times that. For the roles in ROLES
# (the Documentation role) a call has:
# - a limit for each answer: the smaller of the model's and
#   documentation_output_per_request (default PER_REQUEST), sent in the
#   provider's own field (roles.build_llm through Allowance.for_request);
# - an allowance for the whole call: documentation_output_per_call (default
#   PER_CALL). The egress proxy lowers each request's limit to what is left
#   (Allowance.limit) and counts what each answer wrote (answered). Once less than
#   one answer's room (FLOOR, or per_request when smaller) is left, the call is
#   paused before its next request and fails with OutputLimitReached;
# - an answer cut off at its limit is never used as it is: a cut tool call does
#   not parse, so the SDK never runs it. The call is paused after that answer and
#   sent CUT_NOTE (make the change in smaller edits), at most
#   documentation_output_continuations times (default CONTINUATIONS) and within
#   the call's steps left; then it fails with what to change.
# Each continuation is an ordinary model request: it goes through the egress
# proxy and counts against the run's request limit (request_limit.take_one).

from __future__ import annotations

import contextvars
import threading
from dataclasses import dataclass, field

from harness.models import Role

# The roles whose calls have their own output allowance.
ROLES = frozenset({Role.DOCUMENTATION})
# Below this much left for the call, no request is sent: one answer's room,
# above the 4,096-token thinking budget an Anthropic request must exceed.
FLOOR = 8192
PER_REQUEST = 32_000
PER_CALL = 128_000
CONTINUATIONS = 2

CUT_NOTE = ("Your last reply was cut off at the output limit of {limit} tokens for one reply, so "
            "nothing in it was done: a tool call that was cut off was not run. Go on from where "
            "you were, in smaller steps: change a long document one section at a time (a "
            "str_replace or an insert for each), and keep each reply well under that limit.")



# Raised when a call stops at its output allowance, or after an answer was cut off once too
# often. conversation is the call's, for its record.
class OutputLimitReached(RuntimeError):
    # Stores the message and the call's conversation.
    def __init__(self, message: str, conversation=None) -> None:
        super().__init__(message)
        self.conversation = conversation


# One call's output allowance and what its answers have used of it. Shared between the
# call's own thread and the egress proxy's, so the counters change under _lock (left and
# spent read without it).
@dataclass
class Allowance:
    role: str
    per_request: int
    per_call: int
    continuations: int
    used: int = 0              # output tokens the call's answers reported
    answers: int = 0
    cut: int = 0               # answers cut off at their limit
    handled: int = 0           # of those, the ones already acted on
    asked: int = 0             # continuations sent
    last_limit: int = 0        # the limit the latest request was sent with
    proxied: bool = False      # counted by the egress proxy (else from the SDK's metrics)
    seen_usages: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # Returns the output tokens left of the call's allowance (never below 0).
    def left(self) -> int:
        return max(0, self.per_call - self.used)

    # Tells whether less than one answer's room (FLOOR, or per_request when smaller) is left.
    def spent(self) -> bool:
        return self.left() < min(FLOOR, self.per_request)

    # Returns the limit each answer is built with: the model's limit, capped at per_request,
    # at least 1.
    def for_request(self, model_limit: int) -> int:
        return max(1, min(int(model_limit), self.per_request))

    # Returns the limit a request is forwarded with: at most the requested limit, per_request
    # and what is left of the call's allowance, at least 1.
    # Side effects: records it as last_limit.
    def limit(self, requested: int) -> int:
        with self._lock:
            self.last_limit = max(1, min(int(requested), self.per_request, self.left()))
            return self.last_limit

    # Counts one answer: output tokens written, and cut when it stopped at its limit.
    def answered(self, output: int, cut: bool) -> None:
        with self._lock:
            self.used += max(0, int(output or 0))
            self.answers += 1
            self.cut += 1 if cut else 0

    # Returns why the call must not go on as it is: "spent" when the allowance is spent (a cut
    # answer too: no continuation could be written), "cut" when a cut answer is not yet
    # handled, else "".
    def pending(self) -> str:
        with self._lock:
            if self.spent():
                return "spent"
            return "cut" if self.cut > self.handled else ""

    # Returns the allowance's figures for the call's record.
    def view(self) -> dict:
        return {"per_request": self.per_request, "per_call": self.per_call, "used": self.used,
                "answers": self.answers, "cut": self.cut, "continued": self.asked}


# Set around the building of a call's agent (``run_role``): ``build_llm``
# gives the call's grants their allowance.
ACTIVE: contextvars.ContextVar[Allowance | None] = contextvars.ContextVar(
    "haskap_output_allowance", default=None)
_LOCK = threading.Lock()
_BY_GRANT: dict[str, Allowance] = {}


# Returns a new allowance from the configuration when role is in ROLES, else None.
def for_role(role: Role, config) -> Allowance | None:
    if role not in ROLES:
        return None
    return Allowance(
        role=role.value,
        per_request=int(getattr(config, "documentation_output_per_request", PER_REQUEST)),
        per_call=int(getattr(config, "documentation_output_per_call", PER_CALL)),
        continuations=int(getattr(config, "documentation_output_continuations", CONTINUATIONS)))


# Binds the proxy's requests on grant_id to this allowance and marks it as counted by the
# proxy.
# Side effects: updates the module-level grant map.
def bind(grant_id: str, allowance: Allowance) -> None:
    with _LOCK:
        _BY_GRANT[grant_id] = allowance
    allowance.proxied = True


# Returns the allowance bound to grant_id, or None.
def of_grant(grant_id: str) -> Allowance | None:
    with _LOCK:
        return _BY_GRANT.get(grant_id)


# Forgets every grant bound to allowance; None is ignored.
def release(allowance: Allowance | None) -> None:
    if allowance is None:
        return
    with _LOCK:
        for k in [k for k, v in _BY_GRANT.items() if v is allowance]:
            del _BY_GRANT[k]


# Records one proxied answer on grant_id: its reported output tokens, or for a 2xx answer
# without usage the output the proxy forwarded (forwarded_output), and whether it stopped
# at its limit (truncated, counted only for a 2xx answer). Does nothing for an unbound grant.
def answered(grant_id: str, call) -> None:
    allowance = of_grant(grant_id)
    if allowance is None:
        return
    usage = getattr(call, "usage", None) or {}
    status = int(getattr(call, "status", 0) or 0)
    output = usage.get("output") if usage else (
        getattr(call, "forwarded_output", 0) if 200 <= status < 300 else 0)
    allowance.answered(int(output or 0), bool(getattr(call, "truncated", False))
                       and 200 <= status < 300)


# Builds a conversation callback that pauses the loop (holder[0].pause()) after an agent
# event when the last answer was cut off or the allowance is spent. Without the proxy it
# reads new answers from the SDK's token usage metrics, counting an answer that reached
# max_output_tokens as cut off.
# Returns: the callback.
def watcher(allowance: Allowance, holder: list, llm):
    # Checks the allowance after each agent event and pauses the conversation when needed.
    def on_event(event) -> None:
        if getattr(event, "source", "") != "agent" or not holder:
            return
        if not allowance.proxied:
            usages = list(getattr(getattr(llm, "metrics", None), "token_usages", []) or [])
            for u in usages[allowance.seen_usages:]:
                out = int(getattr(u, "completion_tokens", 0) or 0)
                allowance.answered(out, out >= int(llm.max_output_tokens or 0) > 0)
            allowance.seen_usages = len(usages)
        if allowance.pending():
            holder[0].pause()

    return on_event


# Returns the OutputLimitReached message: why is "spent" or "cut".
def _words(allowance: Allowance, why: str) -> str:
    if why == "spent":
        return (f"the {allowance.role} call stopped at its output allowance: its answers wrote "
                f"{allowance.used} of {allowance.per_call} tokens. Raise "
                f"documentation_output_per_call in config/pipeline.yaml, or ask for a smaller "
                "change")
    return (f"the {allowance.role} call's reply was cut off at its output limit of "
            f"{allowance.last_limit or allowance.per_request} tokens "
            f"{allowance.cut} times (it was asked {allowance.asked} times to go on in smaller "
            "steps); nothing from a cut-off reply was written. Raise "
            "documentation_output_per_request in config/pipeline.yaml, or ask for a smaller "
            "change")


# After a run of the call's loop: while its last answer was cut off and the call has no
# answer yet (finished()), sends CUT_NOTE and runs the loop again, with the steps left
# (steps minus answers so far) as its iteration bound.
# Returns: None when nothing is pending or the call has finished; does nothing when
#   allowance is None.
# Errors: OutputLimitReached when the allowance is spent, the continuations are used up, or
#   no steps are left. cancelled() is called after each run and may raise.
# Side effects: sends a message to the conversation and runs it.
async def go_on(conversation, allowance: Allowance | None, *, finished, steps: int,
                cancelled) -> None:
    while allowance is not None:
        why = allowance.pending()
        if not why or finished():
            return
        left = int(steps) - allowance.answers
        if why == "spent" or allowance.asked >= allowance.continuations or left <= 0:
            raise OutputLimitReached(_words(allowance, why), conversation)
        with allowance._lock:
            allowance.asked += 1
            allowance.handled = allowance.cut
        conversation.max_iteration_per_run = left
        conversation.send_message(CUT_NOTE.format(limit=allowance.last_limit
                                                  or allowance.per_request))
        await conversation.arun()
        cancelled()
