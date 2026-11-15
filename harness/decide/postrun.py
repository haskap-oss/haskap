# harness/decide/postrun.py
# Purpose: Post-run invariants that check a finished run's own records show every configured mechanism ran.
# Used by: harness.cli (verify after each run, format_report, uncharged_report),
#   scripts.negative_control.run.
# The rule: a mechanism is unproven until an artifact records that it ran, not merely that
# it did not fail. A required check hardcoded to True, a result nobody reads, and a guard
# hook that crashes (the SDK reports a crashed hook and an allowing one the same way) all
# produce no error. So each protection has an artifact that proves it executed, and an
# invariant here fails the run when that artifact is missing. A skip is allowed only as a
# `stage_skipped` event naming the stage and its condition; silence is not.
# These read the artifacts an actual run produced (ledger summary, audit log, trace, proxy
# log, guard records, archive marker) and fail the run when the wiring does not match the
# configuration (`verify` runs them all): every configured stage spent, skipped on record,
# or bought nothing on API keys; every configured model slot invoked; every configured gate
# rule evaluated; subscription calls held to their plan records and runtime evidence; proxy
# rows to spans and grants; tool-using roles to guard records; reviewers to scrub records;
# the archive to its marker; helpers to delegation records; reviews to the independence
# rules; web searches to their charges; a finished investigation to its findings.
# A run that stopped early is judged only on the stages it reached (not_applicable), and
# every excused stage is printed in the report. harness.cli records the result as the
# run's postrun_result; whether it blocks approval is harness.decide.integrity's decision.
# Deterministic: no SDK, litellm or HTTP imports; check_archive reads the archive marker on
# disk, every other check reads only its inputs.

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from harness.config import PipelineConfig
from harness.models import TOOL_ROLES, Role

# Named here rather than imported from harness.decide.archive so postrun
# does not depend on the module it audits.
ARCHIVE_MARKER = "archive.json"

# How far the proxy's token count and a span's may disagree before the gap is
# treated as spend nobody charged.
#
# The two count different things. The proxy reads each provider's usage block
# per HTTP call (cached prompt tokens included, so the number means the same
# thing for every provider); the SDK accumulates across a whole conversation,
# including calls it makes internally (condenser, retries). A few thousand
# tokens of disagreement is the normal state.
#
# 20k is chosen against the failure this exists to catch, a dead conversation
# whose calls were never charged: one observed case left 74,704 tokens over
# four calls uncharged, the smallest call 15,095. A threshold under one call's
# worth would fire on ordinary accounting noise; one above a whole
# conversation's worth would miss it.
UNMETERED_TOKEN_TOLERANCE = 20_000

# The single-slot roles, checked by role. Builders are checked per builder id
# and reviewers per pool, below.
_SINGLE_SLOT_ROLES = (
    Role.SPEC, Role.PLANNER, Role.RND_COMPARE, Role.SYNTHESIZER,
    Role.ESCALATION, Role.DEPENDENCY_CHECK,
)


# Every field an archive record must carry for the check below to mean
# anything. Absence is a violation in its own right.
REQUIRED_ARCHIVE_FIELDS = ("path", "files", "bytes_written", "missing")


# One failed invariant: its name (harness.decide.integrity sorts names into required,
# missing-evidence and informational) and what the records show.
@dataclass(frozen=True)
class Violation:
    invariant: str
    detail: str

    # Returns: "<invariant>: <detail>".
    def __str__(self) -> str:
        return f"{self.invariant}: {self.detail}"


# Returns: "<n> <word>", with "s" added to word unless n is 1.
def _counted(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Returns: True when a span is a role's model call rather than a tool call (no tool_name).
#   Tool spans carry the role's stage and role but no grant, so checks that count roles,
#   grants or reviewers count model calls only.
def is_model_call(span: Mapping) -> bool:
    return not span.get("tool_name")


# Returns: The model-call spans only.
def model_calls(spans: Iterable[Mapping]) -> list[Mapping]:
    return [s for s in spans if is_model_call(s)]


# Returns: True when the span's recorded outcome is "replayed" (a resumed run's call answered
#   from disk). Never inferred from an absent grant.
def is_replayed(span: Mapping) -> bool:
    return span.get("outcome") == "replayed"


# Returns: (role, round) of each call a run that ended `paused_scope` recorded pausing at
#   (`request_limit_paused`); empty for any other ending.
def _paused_at(audit: Iterable[Mapping]) -> set[tuple[str, int]]:
    audit = list(audit)
    outs = [str(e.get("status") or "") for e in audit if e.get("event") == "ticket_outcome"]
    if outs[-1:] != ["paused_scope"]:
        return set()
    return {(str(e.get("agent") or ""), int(e.get("round") or 0)) for e in audit
            if e.get("event") == "request_limit_paused" and e.get("agent")}


# Finds the calls the run paused at before they sent anything: outcome "paused", in a run
#   that ended paused_scope and recorded pausing at that role and round, with no tokens or
#   cost, no proxy row answered on its grant, and for a plan call no requests on the span
#   and a plan_call record that says paused with no requests. Such a call has no thread,
#   runtime evidence, conversation or proxy row to show, and each check excuses it
#   explicitly. A paused call that sent anything, one the run did not record pausing at, and
#   one recorded with outcome "error" are held to every check.
# Returns: Their span ids.
def paused_unsent(spans: Iterable[Mapping], audit: Iterable[Mapping],
                  proxy_calls: Iterable[Mapping] = ()) -> frozenset[str]:
    audit = list(audit)
    at = _paused_at(audit)
    if not at:
        return frozenset()
    answered = {str(c.get("grant_id")) for c in proxy_calls if int(c.get("status") or 0) < 400}
    # A plan call's record must say the same: paused, no requests.
    unsent_records = {str(e.get("call_id")) for e in audit if e.get("event") == "plan_call"
                      and e.get("outcome") == "paused"
                      and not int(e.get("requests") or 0)}
    out = set()
    for sp in model_calls(spans):
        attrs = sp.get("attributes") or {}
        if is_plan_labelled(sp) and str(attrs.get("harness.plan.call_id") or "") \
                not in unsent_records:
            continue
        if (sp.get("outcome") == "paused"
                and (str(sp.get("role") or ""), int(sp.get("round") or 0)) in at
                and not (sp.get("tokens_in") or sp.get("tokens_out") or float(sp.get("cost_usd") or 0))
                and not (sp.get("grant_id") and str(sp.get("grant_id")) in answered)
                and not int(attrs.get("harness.plan.requests") or 0)):
            out.add(str(sp.get("span_id")))
    return frozenset(out)


# Returns: True when the span says its call ran on a subscription plan. A claim, not
#   evidence: check_subscription_calls decides whether it holds.
def is_plan_labelled(span: Mapping) -> bool:
    return (span.get("attributes") or {}).get("harness.billing") == "plan"


# Returns: The last `billing_routes` record the run made at its start, or None.
def billing_routes(audit: Iterable[Mapping]) -> Mapping | None:
    found = [e for e in audit if e.get("event") == "billing_routes"]
    return found[-1] if found else None


# Returns: For a run whose agents carried their own chains, the (model, kind) pairs some chain
#   entry runs (kind "plan" or "api"); None for a run recorded without chains.
def chain_kinds(routes: Mapping | None) -> frozenset[tuple[str, str]] | None:
    rows = (routes or {}).get("chain_routes") or []
    if not rows:
        return None
    return frozenset((str(r.get("model") or ""), str(r.get("kind") or "")) for r in rows)


# Returns: True when an API call is off the run's recorded routes (no chain entry is that
#   model on an API connection); never for a run recorded without chains. `role` is unused.
def _unexpected_api(routes: Mapping, role: str, model: str) -> bool:
    kinds = chain_kinds(routes)
    return kinds is not None and (model, "api") not in kinds


# Returns: True when some chain entry puts this model on a subscription; never for a run
#   recorded without chains. `role` is unused.
def _on_plan_route(routes: Mapping, role: str, model: str) -> bool:
    kinds = chain_kinds(routes)
    return kinds is not None and (model, "plan") in kinds


# Returns: The subscription adapter whose calls go through the egress proxy (one that
#   declares wire protocols, such as Kimi Code), or None. Those calls carry a grant and leave
#   proxy rows; other plans' runtime calls carry neither.
def _proxied_subscription(adapter_id: str):
    from harness import providers

    a = providers.adapter(adapter_id or "")
    return a if a is not None and a.route == providers.SUBSCRIPTION and a.protocols else None


# Holds every model call the trace labels as a subscription plan call to the plan's own
#   execution record (it has no API grant or charge for the grant and ledger checks to see).
#   A span counts as a subscription call only when: its plan_call record exists (by call id,
#   or for a span without one by stage, role, model and thread when exactly one unused record
#   matches) and agrees on model, thread, request count, conversation and outcome; a Claude
#   Code or GLM Coding Plan record carries that runtime's evidence; it carries no cost and has
#   a conversation id; it carries no grant, unless its adapter goes through the proxy, when its
#   grant's proxy rows must all be that adapter's subscription requests and number what the
#   record says; its model is a plan route the run recorded; and a completed tool-using role
#   has a guard record of this run and role under its conversation for every tool call. A
#   replayed span is checked only against its record (replayed, no requests); a paused unsent
#   span against its record, grant, cost and route. Any other labelled span is judged as an
#   API call, so its missing grant and charge fail too.
# Returns: (violations, span ids shown to be subscription calls). Violations include
#   subscription-call-unverified, unexpected-billing-route (an API call no chain entry runs
#   on an API connection), billing-routes-unsupported (routes recorded without chains: not
#   verifiable) and plan-call-without-span (a plan record with no span).
def check_subscription_calls(
    spans: Sequence[Mapping], audit: Sequence[Mapping], hook_records: Sequence[Mapping] = (),
    proxy_calls: Sequence[Mapping] = (),
) -> tuple[list[Violation], frozenset[str]]:
    routes = billing_routes(audit)
    records = [e for e in audit if e.get("event") == "plan_call"]
    by_id = {str(e.get("call_id")): e for e in records if e.get("call_id")}
    hooks: dict[str, list[Mapping]] = {}
    for h in hook_records:
        if h.get("conversation_id"):
            hooks.setdefault(str(h["conversation_id"]), []).append(h)
    tool_calls = Counter(str(s.get("parent_span_id")) for s in spans
                         if s.get("tool_name") and s.get("tool_name") != "message")
    tool_roles = {r.value for r in TOOL_ROLES}
    # A helper is billed on its agent's route (harness.delegation).
    helper_roles = helper_billing_roles(audit)
    out: list[Violation] = []
    if routes is not None and chain_kinds(routes) is None:
        # Billing routes recorded without the agents' chains (a run-level
        # usage policy Haskap does not apply): its calls' routes cannot be
        # verified here, and nothing about them is read as verified.
        out.append(Violation(
            "billing-routes-unsupported",
            "the run recorded its billing routes without its agents' chains (an earlier "
            "build's record); its subscription and API calls cannot be verified."))
    verified: set[str] = set()
    used: set[int] = set()
    unsent = paused_unsent(spans, audit, proxy_calls)
    for s in model_calls(spans):
        attrs = s.get("attributes") or {}
        role, model, stage = str(s.get("role") or ""), str(s.get("model") or ""), s.get("stage")
        who = s.get("builder_id") or s.get("candidate_id") or model
        route_role = (helper_roles.get(str(s.get("builder_id") or ""), role)
                      if role == Role.HELPER.value else role)
        if is_replayed(s):
            # Answered from the run being resumed: no request, so its plan
            # record, if it has one, says so and counts none.
            rec = by_id.get(str(attrs.get("harness.plan.call_id") or "")) if is_plan_labelled(s) else None
            if rec is not None:
                used.add(id(rec))
                if rec.get("outcome") != "replayed" or int(rec.get("requests") or 0):
                    out.append(Violation(
                        "subscription-call-unverified",
                        f"the {stage} call by {role} ({who}) is marked replayed, but its plan "
                        "record says it was made."))
            continue
        if not is_plan_labelled(s):
            if routes is not None and _unexpected_api(routes, route_role, model):
                out.append(Violation(
                    "unexpected-billing-route",
                    f"the {stage} call by {role} ({who}) went on API keys, but the run's "
                    "recorded routes put it on the plan and no switch to API keys is recorded."))
            continue
        problems = []
        cid = str(attrs.get("harness.plan.call_id") or "")
        rec = by_id.get(cid) if cid else None
        if str(s.get("span_id")) in unsent:
            # Paused before it sent anything: no runtime session was
            # started, so there is no thread, runtime evidence or conversation
            # to show. Its plan record must exist by call id and say the same:
            # paused, no requests, this model; and it must be on a plan route
            # the run recorded, with no grant or cost.
            if rec is None:
                problems.append("no plan_call record matches it" + (f" (call id {cid})" if cid else ""))
            else:
                used.add(id(rec))
                if rec.get("outcome") != "paused" or int(rec.get("requests") or 0):
                    problems.append("its plan record does not say it paused with no requests")
                if rec.get("model") != model:
                    problems.append("its model differs from its plan record's")
            if s.get("grant_id") or float(s.get("cost_usd") or 0):
                problems.append("it carries an API grant or cost")
            if routes is None:
                problems.append("the run recorded no billing routes to hold it to")
            elif not _on_plan_route(routes, route_role, model):
                problems.append(f"{role} on {model} is not a plan route the run recorded")
            if problems:
                out.append(Violation(
                    "subscription-call-unverified",
                    f"the {stage} call by {role} ({who}) is labelled a plan call that paused "
                    "before sending, but " + "; ".join(problems) + ". It is not counted as a "
                    "subscription call, so the API checks apply to it."))
            else:
                verified.add(str(s.get("span_id")))
            continue
        if rec is None and not cid:
            same = [e for e in records if id(e) not in used and e.get("stage") == stage
                    and e.get("role") == role and e.get("model") == model
                    and e.get("thread_id") == attrs.get("harness.plan.thread_id")]
            rec = same[0] if len(same) == 1 else None
        proxied = _proxied_subscription(str((rec or {}).get("provider")
                                            or attrs.get("harness.plan.provider") or ""))
        if rec is None:
            problems.append("no plan_call record matches it" + (f" (call id {cid})" if cid else ""))
        else:
            used.add(id(rec))
            if not rec.get("thread_id") and proxied is None:
                problems.append("its plan record names no runtime thread")
            for what, a, b in (("model", rec.get("model"), model),
                               ("runtime thread", rec.get("thread_id"), attrs.get("harness.plan.thread_id")),
                               ("request count", int(rec.get("requests") or 0),
                                int(attrs.get("harness.plan.requests") or 0))):
                if a != b:
                    problems.append(f"its {what} differs from its plan record's")
            if rec.get("conversation_id") and rec.get("conversation_id") != s.get("conversation_id"):
                problems.append("its conversation differs from its plan record's")
            if rec.get("provider") == "claude-code":
                problems += claude_evidence_problems(rec, routes)
            elif rec.get("provider") == "glm-coding":
                problems += glm_evidence_problems(rec, routes)
            if (s.get("outcome") == "ok") != (rec.get("outcome") == "ok"):
                problems.append("its outcome differs from its plan record's")
        if proxied is not None:
            # Through the egress proxy: its grant's rows are its evidence.
            # Every one must be a subscription request on this adapter, and
            # the ones forwarded must number what its plan record says.
            grant = str(s.get("grant_id") or "")
            rows = [r for r in proxy_calls if str(r.get("grant_id") or "") == grant] if grant else []
            if not grant:
                problems.append("it went through the proxy but carries no grant")
            elif any(r.get("billing") != "subscription" or r.get("provider") != proxied.id
                     for r in rows):
                problems.append(f"its grant's proxy rows are not all {proxied.name} "
                                "subscription requests")
            elif rec is not None and len([r for r in rows if not r.get("reason")]) != int(
                    rec.get("requests") or 0):
                problems.append("the proxy forwarded a different number of requests than its "
                                "plan record says")
            if float(s.get("cost_usd") or 0):
                problems.append("it carries a cost")
        elif s.get("grant_id") or float(s.get("cost_usd") or 0):
            problems.append("it carries an API grant or cost")
        conv = str(s.get("conversation_id") or "")
        if not conv:
            problems.append("it records no conversation id")
        if routes is None:
            problems.append("the run recorded no billing routes to hold it to")
        elif not _on_plan_route(routes, route_role, model):
            problems.append(f"{role} on {model} is not a plan route the run recorded")
        if role in tool_roles and s.get("outcome") == "ok":
            mine = hooks.get(conv, []) if conv else []
            # The tool calls the trace shows, or the tool server's count when
            # its record says more: each was checked by the guard first.
            served = (rec or {}).get("tool_calls")
            made = max(tool_calls.get(str(s.get("span_id")), 0), int(served or 0))
            if len(mine) < made:
                problems.append(f"the guard recorded {_counted(len(mine), 'invocation')} under "
                                f"its conversation for its {_counted(made, 'tool call')}")
            if any(h.get("run_id") and s.get("run_id") and h.get("run_id") != s.get("run_id")
                   for h in mine):
                problems.append("guard records under its conversation name another run")
            if any(h.get("role") and h.get("role") != role for h in mine):
                problems.append("guard records under its conversation name another role")
        if problems:
            out.append(Violation(
                "subscription-call-unverified",
                f"the {stage} call by {role} ({who}) is labelled a plan call, but "
                + "; ".join(problems) + ". It is not counted as a subscription call, so the "
                "API checks apply to it."))
        else:
            verified.add(str(s.get("span_id")))
    for e in records:
        if id(e) not in used:
            out.append(Violation(
                "plan-call-without-span",
                f"a plan call by {e.get('role')} on {e.get('model')} in {e.get('stage')} "
                f"(call id {e.get('call_id')}) has no span, so the trace does not account for it."))
    return out, frozenset(verified)


# Returns: True when a tool Claude Code offered is Haskap's (mcp__haskap__*), its answer tool
#   (StructuredOutput), or exactly the one search tool the session's record says it was granted.
def _haskap_or_granted(tool: str, rt: Mapping, search: str) -> bool:
    return (tool.startswith("mcp__haskap__") or tool == "StructuredOutput"
            or (tool == search and rt.get("search_tool") == search))


# Lists what a Claude Code subscription call's record lacks or contradicts. Claude Code's own
#   report of the session (plan_call.runtime) must show the pinned version, the claude.ai
#   sign-in, no sub-agents of its own and the account the run started with; when the call made
#   requests or reported a credential source, also credential source "none", the session the
#   record names, the model, and only Haskap's tools and MCP server (plus WebSearch when granted).
# Returns: The problems; one when there is no runtime evidence at all (a missing grant is
#   never an exemption).
def claude_evidence_problems(rec: Mapping, routes: Mapping | None) -> list[str]:
    rt = rec.get("runtime") or {}
    made = int(rec.get("requests") or 0) > 0
    if not rt:
        return ["its plan record carries no evidence from Claude Code of where it ran"]
    out = []
    if not rt.get("cli_version") or (rt.get("cli_version_reported") or rt["cli_version"]) \
            != rt["cli_version"]:
        out.append("Claude Code's reported version is not the pinned one")
    if rt.get("auth_method") != "claude.ai":
        out.append("Claude Code was not signed in with a Claude subscription")
    if made or rt.get("api_key_source") is not None:
        if rt.get("api_key_source") != "none":
            out.append(f"Claude Code reported credential source {rt.get('api_key_source')!r}, "
                       "not the subscription sign-in")
        if not rt.get("session") or rt.get("session") != rec.get("thread_id"):
            out.append("Claude Code's session is not the one its plan record names")
        model = str(rec.get("model") or "").split("/", 1)[-1]
        if rt.get("model") and rt.get("model") != model:
            out.append("Claude Code reported another model than its plan record's")
        tools = [str(t) for t in rt.get("tools_offered") or []]
        if any(not _haskap_or_granted(t, rt, "WebSearch") for t in tools):
            out.append("Claude Code offered the model tools other than Haskap's")
        if set(rt.get("mcp_servers") or {}) - {"haskap"}:
            out.append("Claude Code connected MCP servers other than Haskap's")
    if int(rt.get("subagents_spawned") or 0):
        out.append("Claude Code started sub-agents of its own")
    want = ((routes or {}).get("accounts") or {}).get("claude-code")
    if want is not None and rt.get("account") != want:
        out.append("it ran on another Claude account than the run started with")
    return out


# Lists what a GLM Coding Plan call's record lacks or contradicts: it must show the GLM
#   Coding Plan's own Claude Code profile, the pinned version, Z.ai's coding endpoint, a
#   sandbox network allow-list of api.z.ai only and no connection elsewhere, no Anthropic
#   credential in use, no sub-agents of its own and the plan key the run started with; when
#   it made requests or reported a credential source, also no credential source, the session
#   the record names, and only Haskap's tools and MCP server (plus the granted web search).
# Returns: The problems; one when there is no runtime evidence at all.
def glm_evidence_problems(rec: Mapping, routes: Mapping | None) -> list[str]:
    rt = rec.get("runtime") or {}
    made = int(rec.get("requests") or 0) > 0
    if not rt:
        return ["its plan record carries no evidence from Claude Code of where it ran"]
    out = []
    if rt.get("runtime") != "glm-coding":
        out.append("it did not run in the GLM Coding Plan's own Claude Code profile")
    if not rt.get("cli_version") or (rt.get("cli_version_reported") or rt["cli_version"]) \
            != rt["cli_version"]:
        out.append("Claude Code's reported version is not the pinned one")
    if rt.get("endpoint") != "https://api.z.ai/api/anthropic":
        out.append("it did not use Z.ai's coding endpoint")
    if rt.get("network") != "allow-list" or list(rt.get("allowed_hosts") or []) != ["api.z.ai"]:
        out.append("its sandbox network was not the api.z.ai allow-list")
    if rt.get("anthropic_credential_in_use") is not False:
        out.append("it was not shown to run without an Anthropic credential")
    reached = [str(h) for h in rt.get("network_reached") or []]
    if any(not h.startswith("api.z.ai:") for h in reached):
        out.append("it connected to a host other than api.z.ai")
    if made or rt.get("api_key_source") is not None:
        if rt.get("api_key_source") not in (None, "none"):
            out.append(f"Claude Code reported credential source {rt.get('api_key_source')!r}")
        if not rt.get("session") or rt.get("session") != rec.get("thread_id"):
            out.append("Claude Code's session is not the one its plan record names")
        tools = [str(t) for t in rt.get("tools_offered") or []]
        search = "mcp__web-search-prime__web_search_prime"
        if any(not _haskap_or_granted(t, rt, search) for t in tools):
            out.append("Claude Code offered the model tools other than Haskap's")
        granted = {"web-search-prime"} if rt.get("search_tool") == search else set()
        if set(rt.get("mcp_servers") or {}) - {"haskap"} - granted:
            out.append("Claude Code connected MCP servers other than Haskap's")
    if int(rt.get("subagents_spawned") or 0):
        out.append("Claude Code started sub-agents of its own")
    want = ((routes or {}).get("accounts") or {}).get("glm-coding")
    if want is not None and rt.get("account") != want:
        out.append("it ran on another GLM Coding Plan key than the run started with")
    return out


# Returns: The span ids shown to be subscription calls (check_subscription_calls).
def subscription_calls(spans: Sequence[Mapping], audit: Sequence[Mapping],
                       hook_records: Sequence[Mapping] = (),
                       proxy_calls: Sequence[Mapping] = ()) -> frozenset[str]:
    return check_subscription_calls(spans, audit, hook_records, proxy_calls)[1]


# A stage's model calls by whether anything was bought: replayed, unanswered (failed and no
# answered proxy row on its grant), interrupted, answered (should have charged), ungranted
# (failed without a grant: whether an answer came back cannot be shown), plan (shown to be
# subscription calls) and paused (paused before sending).
@dataclass(frozen=True)
class StageCalls:
    replayed: int = 0
    # Made, failed, and the proxy forwarded no answer on the span's grant.
    unanswered: int = 0
    # Made and cut by the operator's interrupt before the proxy forwarded an
    # answer. Counted apart from `unanswered` only so the report says what
    # happened: nothing failed.
    interrupted: int = 0
    # Finished, or failed after the proxy forwarded an answer. Should have
    # charged.
    answered: int = 0
    # Failed with no grant, so whether an answer came back cannot be shown.
    ungranted: int = 0
    plan: int = 0
    # Paused before it sent anything (``paused_unsent``): nothing was bought.
    paused: int = 0

    # True when there is no answered API call and no failed call without a grant.
    @property
    def bought_nothing(self) -> bool:
        return not (self.answered or self.ungranted)


# Splits each stage's model calls by whether the provider answered. A failed call counts as
#   unanswered only when the proxy forwarded no answer on its grant (the proxy is the one
#   party that saw the reply); tokens on the span count as answered whatever the proxy log
#   holds. A plan call cut by the run's stop without a grant counts as interrupted.
# Returns: {stage: StageCalls}.
def stage_calls(spans: Iterable[Mapping], proxy_calls: Iterable[Mapping],
                subscription: frozenset[str] = frozenset(),
                unsent: frozenset[str] = frozenset()) -> dict[str, StageCalls]:
    answered_grants = {str(c.get("grant_id")) for c in proxy_calls
                       if int(c.get("status") or 0) < 400}
    counts: dict[str, dict[str, int]] = {}
    for s in model_calls(spans):
        n = counts.setdefault(str(s.get("stage")), {
            "replayed": 0, "unanswered": 0, "interrupted": 0, "answered": 0,
            "ungranted": 0, "plan": 0, "paused": 0})
        grant = s.get("grant_id")
        if str(s.get("span_id")) in subscription:
            n["plan"] += 1
        elif is_replayed(s):
            n["replayed"] += 1
        elif str(s.get("span_id")) in unsent:
            n["paused"] += 1
        elif (s.get("outcome") == "ok" or s.get("tokens_in") or s.get("tokens_out")
              or (grant and str(grant) in answered_grants)):
            n["answered"] += 1
        elif (s.get("outcome") == "interrupted" and not grant
              and (s.get("attributes") or {}).get("harness.billing") == "plan"):
            # A plan call the run's stop cut off: it holds no grant because a
            # plan call never goes through the API proxy, not because its
            # answer cannot be shown. It bought no API dollars; whether it is
            # shown to have run on the plan is check_subscription_calls'.
            n["interrupted"] += 1
        elif not grant:
            n["ungranted"] += 1
        elif s.get("outcome") == "interrupted":
            n["interrupted"] += 1
        else:
            n["unanswered"] += 1
    return {stage: StageCalls(**n) for stage, n in counts.items()}


# Returns: The stages that ran and bought nothing on API keys, each with why that excuses
#   them from being charged (plan calls, replays, failures or interruptions before an answer,
#   pauses before sending). A stage with one answered API call or one ungranted failed call is
#   not included.
def uncharged_stages(spans: Iterable[Mapping], proxy_calls: Iterable[Mapping],
                     subscription: frozenset[str] = frozenset(),
                     unsent: frozenset[str] = frozenset()) -> dict[str, str]:
    out: dict[str, str] = {}
    for stage, n in stage_calls(spans, proxy_calls, subscription, unsent).items():
        if not n.bought_nothing:
            continue
        parts = []
        if n.plan:
            parts.append(f"{_counted(n.plan, 'model call')} ran on the subscription plan, which "
                         "reserves and charges no API dollars")
        if n.replayed:
            parts.append(f"{_counted(n.replayed, 'model call')} replayed from the run "
                         "being resumed")
        if n.unanswered:
            parts.append(f"{n.unanswered} failed before the provider answered")
        if n.interrupted:
            parts.append(f"{n.interrupted} interrupted before the provider answered")
        if n.paused:
            parts.append(f"{n.paused} paused before sending (the run's request limit or its "
                         "approved resume plan)")
        out[stage] = " and ".join(parts) + "; nothing was bought, so nothing was charged"
    return out


# Returns: uncharged_stages as the run-end report says it, read the way verify reads the
#   spans (so a call paused before sending is said as paused, never as failed).
def uncharged_report(spans: Sequence[Mapping], audit: Sequence[Mapping],
                     proxy_calls: Sequence[Mapping] = (),
                     hook_records: Sequence[Mapping] = ()) -> dict[str, str]:
    return uncharged_stages(spans, proxy_calls,
                            subscription_calls(spans, audit, hook_records, proxy_calls),
                            paused_unsent(spans, audit, proxy_calls))


# Returns: The ticket-producing stages and roles that did not run, with why, derived from the
#   recorded `ticket_source` (spec session, planner or handed-in file; a file excuses both
#   the spec agent and the planner).
def ticket_origin(audit: Iterable[Mapping]) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in audit:
        if e.get("event") != "ticket_source":
            continue
        origin = str(e.get("origin") or "")
        detail = str(e.get("detail") or "")
        if origin == "spec":
            out["plan"] = out["planner"] = f"the ticket came from a spec session: {detail}"
        elif origin in ("planner", "file"):
            out["spec"] = out["spec_agent"] = f"the ticket came from {origin}: {detail}"
        if origin == "file":
            out["plan"] = out["planner"] = f"the ticket was handed in: {detail}"
    return out


# Returns: The builder slots a revision run (one with a `revision_started` record,
#   harness.record.revision) never uses, by builder id, with why: it gives its one approach,
#   the reviewed candidate's, to the first builder (harness.cli), so the others have nothing
#   to build. {} for any other run.
def revision_unused_builders(config: PipelineConfig, audit: Iterable[Mapping]) -> dict[str, str]:
    started = next((e for e in audit if e.get("event") == "revision_started"), None)
    if started is None:
        return {}
    why = (f"revision {started.get('revision')}: one builder works from the reviewed "
           "candidate; the run's other builders have no approach of their own")
    return {b.id: why for b in config.builders[1:]}


# Returns: The stage and role names recorded as skipped (`stage_skipped`), with the stated condition.
def skipped_stages(audit: Iterable[Mapping]) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in audit:
        if e.get("event") != "stage_skipped":
            continue
        condition = str(e.get("condition") or "no condition recorded")
        for key in ("stage", "role"):
            name = e.get(key)
            if name:
                out[str(name)] = condition
    return out


# Returns: True when a round began that was not stopped at its own admission (a
#   `round_admission` not admitted, or a build-stage budget stop before any builder started).
def _builders_reached(events, audit) -> bool:
    stopped, started = set(), set()
    for e in audit:
        ev, rnd = e.get("event"), e.get("round")
        if ev == "round_admission" and e.get("admitted") is False:
            stopped.add(rnd)
        elif ev in ("role_started", "call_dispatched") and e.get("stage") == "build":
            started.add(rnd)
        elif ev == "budget_exceeded" and e.get("stage") == "build" and rnd not in started:
            stopped.add(rnd)
    return any(e.get("event") == "round_start" and e.get("round") not in stopped
               for e in audit)


# What each pipeline phase needs to have happened before it could run, as an
# event the pipeline already writes. Derived from the audit rather than mapped
# from the terminal status: a status -> stages table would be pipeline knowledge
# duplicated here, and it would go stale the next time a status is added.
_PHASE_EVIDENCE = {
    # A ticket existed to compare approaches for. A run whose planner produced
    # none never reached anything downstream of planning, and one whose every
    # ticket another run held (``claim_refused``) worked on none of them.
    "compare": lambda events, audit: any(
        str(t.get("id")) not in {str(c.get("ticket_id")) for c in audit
                                 if c.get("event") == "claim_refused"}
        for e in audit if e.get("event") == "plan"
        for t in e.get("tickets") or [] if isinstance(t, dict)
    ),
    # A round began and was let start, so the builders were reached.
    "build": _builders_reached,
    # At least one candidate did not abstain, so there was something to
    # review. An abstention is its own event, so any `build` is reviewable.
    "review": lambda events, audit: "build" in events,
    # Reviewers reached consensus, so the synthesiser had outcomes to judge.
    "synthesize": lambda events, audit: "consensus" in events,
    # Something escalated, so the escalation role had something to narrate.
    "escalate": lambda events, audit: "escalated" in events,
    # The gate ran, so the change it judged existed to be judged. Everything
    # the gate itself calls hangs off this.
    "gate": lambda events, audit: "gate" in events,
    # The specialists' stages (harness.specialists): the test engineer starts
    # once the ticket is validated, before any round; browser acceptance and visual inspection
    # check a built candidate. A run that stopped before these has them
    # unreached, not missing (a run that stopped in research must not fail
    # on its test_design and acceptance ceilings).
    "test_design": lambda events, audit: "ticket_validated" in events,
    "acceptance": lambda events, audit: "build" in events,
    "inspection": lambda events, audit: "build" in events,
    # Documentation works on a builder's commit (harness.specialists.documentation).
    "document": lambda events, audit: "build" in events,
}

# The phases in the order a round reaches them, for a run that paused at a
# limit: its budget_checkpoint names the stage it paused in, and nothing after
# that stage could have run. Escalation comes after all of them.
# The specialists' stages in their place in a round: the test engineer before
# it, a candidate's browser checks after its build and before its review, so
# a pause in browser acceptance excuses review.
_PHASE_ORDER = ("compare", "test_design", "build", "document", "acceptance",
                "inspection", "review", "synthesize", "gate", "escalate")
_PAUSED = ("paused_limit", "paused_budget", "escalated_request_bound", "paused_scope")
# The record a stage's work leaves even when no call of it is on record as started.
_STAGE_RECORD = {"review": "verdict", "synthesize": "candidate_selected"}
# The stages a loop's own states run (harness.loop.engine). They follow its
# plan's transitions, not _PHASE_ORDER, and the loop says why each one it did
# not use did not run when it ends (``record_unused``). A loop the owner
# stopped never ends that way: every one of these that had not started was
# not reached.
_LOOP_PHASES = ("compare", "build", "document", "evaluate", "acceptance", "inspection",
                "review", "synthesize", "gate", "escalate")

# Stage labels that share a phase with a model slot, so one scoping decision
# covers both checks.
_SLOT_PHASE = {
    "rnd_compare": "compare",
    "synthesizer": "synthesize",
    "escalation": "escalate",
    # The dependency check runs *at the gate*, on the selected candidate, and
    # records a skip there when no manifest changed. Scoped to the gate, not
    # to review, so a run that ended before the gate (interrupted, undecided,
    # out of rounds) is not failed for a slot that could not have run.
    "dependency_check": "gate",
    "security_reviewer": "review",
    "architecture_reviewer": "review",
}


# Returns: The status of the run's last `ticket_outcome`, or "".
def terminal_status(audit: Iterable[Mapping]) -> str:
    last = ""
    for e in audit:
        if e.get("event") == "ticket_outcome":
            last = str(e.get("status") or "")
    return last


# Returns: The stage a run that ended early was in: the stage its last run_failed or
#   budget_checkpoint names, else the last stage a role started in; "" when nothing says.
def stopped_at(audit: Sequence[Mapping]) -> str:
    for e in reversed(audit):
        if e.get("event") in ("run_failed", "budget_checkpoint") and e.get("stage"):
            return str(e["stage"])
    for e in reversed(audit):
        if e.get("event") == "role_started" and e.get("stage"):
            return str(e["stage"])
    return ""


# Returns: The browser stages (acceptance, inspection) no agent was asked in because no
#   candidate's application started (every app_readiness not ready), with why; only when no
#   agent of the stage started and each such candidate's browser check is recorded failed
#   (or incomplete) with evidence. {} when any application started.
def launch_failed_stages(audit: Sequence[Mapping]) -> dict[str, str]:
    ready = [bool(e.get("ready")) for e in audit if e.get("event") == "app_readiness"]
    if not ready or any(ready):
        return {}
    why = ("no candidate's application started (app_readiness), so no browser agent was "
           "asked; each candidate's browser check is recorded as failed")
    # Excused only as what it is: no browser agent of the stage started, and
    # each candidate whose application did not start has its browser check on
    # record as failed with the evidence (``specialist_checked``). A launch
    # failure with no such record, or one recorded as anything but a failure,
    # is not explained by this and stays for the stage checks to report.
    started = {str(e.get("stage")) for e in audit
               if e.get("event") in ("role_started", "call_dispatched", "plan_call")}
    down = {(e.get("candidate_id"), e.get("round")) for e in audit
            if e.get("event") == "app_readiness" and not e.get("ready")}
    checked: dict[str, dict] = {"acceptance": {}, "inspection": {}}
    for e in audit:
        if e.get("event") == "specialist_checked" and e.get("stage") in checked:
            checked[str(e["stage"])][(e.get("candidate_id"), e.get("round"))] = e
    out: dict[str, str] = {}
    for stage, outcomes in (("acceptance", ("failed", "incomplete")), ("inspection", ("incomplete", "failed"))):
        if stage in started:
            continue
        got = checked[stage]
        if stage == "inspection" and not got:
            out[stage] = why          # no visual inspector in the team: nothing to record
            continue
        if all((got.get(k) or {}).get("outcome") in outcomes and (got.get(k) or {}).get("evidence")
               for k in down):
            out[stage] = why
    return out


# Lists the stages this run could not have reached, and why, for check_stage_spend and
#   check_slot_invocation. Nothing is excused for a run that ended ready_for_pr,
#   awaiting_approval or escalated_gate, for a run with no outcome that has not ended, or for
#   one that had a ticket, ended without an outcome and recorded no stop. Otherwise a phase
#   whose prerequisite evidence (_PHASE_EVIDENCE) is absent is excused; a stage that started
#   is never excused. Paused and interrupted runs also excuse the phases after the one they
#   stopped in (every unstarted loop phase for a stopped loop); a paused run also the phase it
#   paused in, but build, when no call in it started and it left no record of work. A
#   model slot shares its phase's excuse (_SLOT_PHASE).
# Returns: {stage or slot: reason}.
def not_applicable(audit: Sequence[Mapping]) -> dict[str, str]:
    status = terminal_status(audit)
    events = {e.get("event") for e in audit}
    if status in ("ready_for_pr", "awaiting_approval", "escalated_gate"):
        # Completed the full path. Expect everything.
        return {}
    if not status:
        # No `ticket_outcome`, which is two different situations. A run still
        # in flight, or one whose log cannot be read, must expect everything:
        # excusing stages there would excuse the bug these checks exist for. A
        # run that *finished* without ever having a ticket (its planner
        # returned none) is an early exit like any other.
        reached_a_ticket = bool(events & {"ticket_validated", "ticket_rejected"})
        if "run_end" not in events:
            return {}
        if events & {"run_failed", "run_interrupted"} and stopped_at(audit):
            # It recorded where it stopped: said as that, whether or not a
            # ticket was validated yet (one in research had its ticket).
            at = stopped_at(audit)
            because = (f"the run stopped at {at} "
                       f"({'interrupted' if 'run_interrupted' in events else 'run_failed'})")
        elif reached_a_ticket:
            # A ticket existed and the run ended without its outcome: it stopped
            # early (a fault, or an agent that could not go on), and recorded
            # so. What it reached is still judged on its evidence below; only
            # what it never reached is excused. A run that recorded no stop is
            # still expected to have run everything.
            if not events & {"run_failed", "run_interrupted"}:
                return {}
            at = stopped_at(audit)
            because = (f"the run stopped at {at or 'an earlier stage'} "
                       f"({'interrupted' if 'run_interrupted' in events else 'run_failed'})")
        else:
            # Stopped before there was a ticket to give an outcome to. Said as
            # itself: "the planner produced no ticket" would blame the planner
            # for a Ctrl+C.
            because = ("the run was interrupted before it had a ticket, so nothing "
                       "downstream of planning was reached"
                       if "run_interrupted" in events else
                       "the planner produced no ticket, so nothing downstream of "
                       "planning was reached")
    else:
        at = stopped_at(audit) if status in _PAUSED else ""
        because = (f"the run stopped at {at} (it ended as {status!r}) before this stage "
                   "was reached" if at else
                   f"the run ended as {status!r} before this stage was reached")
    out: dict[str, str] = {}
    # A stage that started (an agent's call began in it) was reached, whatever
    # else the record holds: it is judged on its evidence, never excused as
    # unreached.
    started = {str(e.get("stage")) for e in audit
               if e.get("event") in ("role_started", "call_dispatched", "plan_call")
               and e.get("stage")}
    for phase, has_evidence in _PHASE_EVIDENCE.items():
        if phase in started or has_evidence(events, audit):
            continue
        out[phase] = (
            f"{because}; nothing in the audit shows its prerequisite happening"
        )
    if status in _PAUSED:
        # A pause in a stage ends the run there, with its work saved: a
        # builder stopped mid-way is committed as a candidate, so `build` is
        # on record although nothing reviewed it. Stages after the one named
        # by the pause could not have run; stages before it are judged on
        # their evidence above.
        stops = [str(e.get("stage")) for e in audit
                 if e.get("event") == "budget_checkpoint" and e.get("stage") in _PHASE_ORDER]
        # A dropped connection pauses as ``paused_limit`` too (its last move to a
        # pause says so: harness.subscription.continuation.paused_on_connection);
        # said as what it was.
        moves = [str(e.get("reason")) for e in audit if e.get("event") == "billing_transition"
                 and e.get("billed_to") == "paused"]
        dropped = status == "paused_limit" and moves[-1:] in (["connection_ambiguous"],
                                                              ["provider_outage"])
        if stops:
            at = stops[-1]
            if at != "build" and at not in started and _STAGE_RECORD.get(at, "") not in events:
                # Paused as the stage began, before any call in it was sent (its
                # agents could not be admitted on what was left): not reached. The
                # build stage has its own rule (_builders_reached: per round).
                out.setdefault(at, f"the run paused at a limit as its {at} stage began, before "
                                   "any call in it was sent, with its work saved")
            for phase in _PHASE_ORDER[_PHASE_ORDER.index(at) + 1:]:
                if phase in started:
                    continue
                what = ("at an agent's request bound" if status == "escalated_request_bound"
                        else "when the connection to the provider dropped" if dropped
                        else "at a limit")
                out.setdefault(phase, f"the run paused {what} in its {at} stage, before "
                                      "this stage, with its work saved")
    if status == "interrupted" or "run_interrupted" in events:
        # Stopped by the owner (the run page's Stop, Ctrl+C): as a pause, the
        # stages after the one it stopped in could not have run; those before
        # it are judged on their evidence above. A loop's stages have no fixed
        # order, so a stopped loop excuses each of its stages that had not
        # started.
        at = stopped_at(audit)
        if "loop_started" in events:
            later = _LOOP_PHASES
        else:
            later = _PHASE_ORDER[_PHASE_ORDER.index(at) + 1:] if at in _PHASE_ORDER else ()
        for phase in later:
            if phase not in started:
                out.setdefault(phase, "the run was stopped (interrupted)"
                                      + (f" in its {at} stage" if at else "")
                                      + ", before this stage was reached")
    if status == "escalated_request_bound":
        # Its `escalated` record is the pause's own: no escalation summary was
        # asked for, the run goes on when it is resumed.
        out.setdefault("escalate", f"{because}; the run paused for a resume, so nothing was "
                                   "escalated to summarise")
    for slot, phase in _SLOT_PHASE.items():
        if phase in out:
            out[slot] = out[phase]
    # Builders share the build phase.
    return out


# Returns: The stages whose work this run took up from the run it resumes (`resume_take_up`),
#   with the origin run id.
def taken_up_stages(audit: Sequence[Mapping]) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in audit:
        if e.get("event") == "resume_take_up" and e.get("stage"):
            out.setdefault(str(e["stage"]), str(e.get("origin_run_id") or ""))
    return out


# The resume_take_up kinds that are a finished call of the run being resumed, used here as it is.
_TOOK_A_CALL = frozenset({"answer", "recovered_from_runtime_record", "not_corrected"})


# Returns: The model slots whose finished calls this run took up from the run it resumes, with
#   the origin run id: the role a take-up names (agent_role); the builder its builder_id names
#   when that is a configured builder; the builder a candidate_taken_up names (the build record
#   of the run that built it); and, with exactly one configured builder, that builder for a
#   loop's taken-up build (a loop builds every step through the configured builders by index,
#   harness.loop.calls.build, so with one it is that one). Checks are not calls.
def taken_up_slots(config: PipelineConfig, audit: Sequence[Mapping]) -> dict[str, str]:
    ids = {b.id for b in config.builders}
    out: dict[str, str] = {}
    for e in audit:
        ev, origin = e.get("event"), str(e.get("origin_run_id") or e.get("built_in") or "")
        if ev == "candidate_taken_up" and str(e.get("builder_id") or "") in ids and origin:
            out.setdefault(str(e["builder_id"]), origin)
        if ev != "resume_take_up" or e.get("kind") not in _TOOK_A_CALL or not origin:
            continue
        role, builder = str(e.get("agent_role") or ""), str(e.get("builder_id") or "")
        if builder in ids:
            out.setdefault(builder, origin)
        elif role == Role.BUILDER.value and e.get("stage") == "build" and len(ids) == 1:
            out.setdefault(next(iter(ids)), origin)
        elif role and role != Role.BUILDER.value:
            out.setdefault(role, origin)
    return out


# Requires every stage with a configured USD ceiling to have been charged, skipped on record,
#   unreachable (not_applicable), or to have bought nothing on API keys
#   (StageCalls.bought_nothing). A stage with no call here whose work was taken up from the
#   run being resumed ran there and is excused.
# Returns: A stage-ceiling-unused violation per other stage, saying whether it had answered
#   calls (spend not reaching the ledger), no calls and no skip record, or ungranted failures.
def check_stage_spend(
    config: PipelineConfig, spend: Mapping, skipped: Mapping[str, str],
    unreachable: Mapping[str, str] = MappingProxyType({}),
    spans: Sequence[Mapping] = (), proxy_calls: Sequence[Mapping] = (),
    subscription: frozenset[str] = frozenset(),
    taken_up: Mapping[str, str] = MappingProxyType({}),
    unsent: frozenset[str] = frozenset(),
) -> list[Violation]:
    by_stage = dict(spend.get("usd_by_stage") or {})
    calls = stage_calls(spans, proxy_calls, subscription, unsent)
    violations = []
    for stage in sorted(config.budget.stage_usd):
        if stage in by_stage:
            continue
        if stage in skipped or stage in unreachable:
            continue
        n = calls.get(stage)
        if n is not None and n.bought_nothing:
            continue
        if n is None and stage in taken_up:
            continue
        ceiling = f"${config.budget.stage_usd[stage]:.2f}"
        # Different faults, told apart by the trace: a stage with answered
        # calls ran and its spend did not reach the ledger; a stage with no
        # calls at all did not run, and nothing on record says why.
        if n is None:
            detail = (f"stage {stage!r} has a configured ceiling of {ceiling} "
                      "but no model call was recorded in it and no "
                      "stage_skipped event says why it did not run.")
        elif n.answered:
            detail = (f"stage {stage!r} has a configured ceiling of {ceiling} "
                      f"and {n.answered} of its model calls got an answer, "
                      "but nothing was charged to it. Its spend is not "
                      "reaching the ledger, so the ceiling bounds nothing.")
        else:
            detail = (f"stage {stage!r} has a configured ceiling of {ceiling} "
                      f"and nothing was charged to it, but {n.ungranted} of its "
                      f"failed model calls {'carries' if n.ungranted == 1 else 'carry'} "
                      "no grant, so whether the "
                      "provider answered them cannot be shown.")
        violations.append(Violation("stage-ceiling-unused", detail))
    return violations


# Requires every configured model slot to have been invoked (any span counts, tool spans
#   included), skipped on record, or unreachable: the single-slot roles by role, each builder
#   by id (also excused when `build` is), and each configured reviewer pool. A slot whose
#   finished call this run took up from the run it resumes ran there (taken_up_slots).
# Returns: A model-slot-never-invoked violation per slot that is none of these.
def check_slot_invocation(
    config: PipelineConfig, spans: Sequence[Mapping], skipped: Mapping[str, str],
    unreachable: Mapping[str, str] = MappingProxyType({}),
    taken_up: Mapping[str, str] = MappingProxyType({}),
) -> list[Violation]:
    seen_roles = {str(s.get("role")) for s in spans if s.get("role")}
    seen_builders = {str(s.get("builder_id")) for s in spans if s.get("builder_id")}
    violations = []

    expected: list[tuple[str, str, bool]] = [
        (r.value, f"role {r.value!r} ({config.roles[r].model})", False)
        for r in sorted(config.roles, key=lambda r: r.value)
        if r in _SINGLE_SLOT_ROLES
    ]
    expected += [(b.id, f"builder {b.id!r} ({b.llm.model})", True)
                 for b in config.builders]
    if config.security_reviewers:
        expected.append(("security_reviewer", "the security reviewer pool", False))
    if config.architecture_reviewers:
        expected.append(("architecture_reviewer", "the architecture reviewer pool", False))

    for label, described, is_builder in expected:
        seen = seen_builders if is_builder else seen_roles
        if label in seen or label in skipped or label in unreachable or label in taken_up:
            continue
        if is_builder and ("build" in unreachable or "build" in skipped):
            continue
        violations.append(
            Violation(
                "model-slot-never-invoked",
                f"{described} is configured and routed but produced no span, "
                "and no stage_skipped event names it. A slot that is configured "
                "and unconditional must run; one that is conditional must record "
                "the condition.",
            )
        )
    return violations


# Requires every configured gate rule to have produced a finding in the run's gate events:
#   each required check, the denylist, diff size and consensus rules, human approval when
#   required, and protected_files when a planned ticket has protected inputs. The consensus
#   rule only where shared code review was due: a gate recorded with reviewed false (the
#   artifact kinds declare other reviewers) has no reviewer consensus.
# Returns: A gate-rule-not-evaluated violation per missing rule; [] when no gate finding was
#   recorded at all (the run ended before the gate).
def check_limits_evaluated(
    config: PipelineConfig, audit: Sequence[Mapping]
) -> list[Violation]:
    evaluated: set[str] = set()
    reviewed = False
    for e in audit:
        if e.get("event") != "gate":
            continue
        reviewed = reviewed or e.get("reviewed", True) is not False
        for f in e.get("findings") or []:
            name = f.get("check") if isinstance(f, Mapping) else None
            if name:
                evaluated.add(str(name))

    if not evaluated:
        # No gate ran at all. That is legitimate (the run escalated earlier);
        # there is nothing to say about rules that were never reached.
        return []

    expected = {f"required_check:{n}" for n in config.gate.required_checks}
    expected |= {"denylist_paths", "max_diff_files", "max_diff_lines"}
    if reviewed:
        expected.add("reviewer_consensus")
    if config.gate.require_human_approval:
        expected.add("human_approval")
    # A ticket with protected inputs (Ticket.protected_files, recorded in the
    # run's `plan` event) must have had them checked by the gate.
    if any(isinstance(t, Mapping) and t.get("protected_files")
           for e in audit if e.get("event") == "plan" for t in e.get("tickets") or []):
        expected.add("protected_files")

    return [
        Violation(
            "gate-rule-not-evaluated",
            f"gate rule {name!r} is configured but produced no finding, so it "
            "cannot have been applied to the change that was gated.",
        )
        for name in sorted(expected - evaluated)
    ]


# Requires every tool-using role whose model call completed to have pathguard records under
#   its own conversation (per conversation, so one role's records cannot stand in for
#   another's). The SDK reports a crashed hook as an allow, so a missing record means the
#   guard was absent; every such role ends with its finish tool call, a PreToolUse event.
#   Calls shown to be subscription calls are held per tool call by check_subscription_calls
#   instead; failed and replayed calls are not judged.
# Returns: pathguard-not-enforced violations (no conversation id, or no record under it).
def check_hook_enforcement(
    spans: Sequence[Mapping], hook_records: Sequence[Mapping],
    subscription: frozenset[str] = frozenset(),
) -> list[Violation]:
    # Only roles that completed. A role that died before its first tool call
    # made no PreToolUse event, so counting it here would blame pathguard for
    # a provider outage (every reviewer lost to provider errors, say). Spans
    # are recorded with outcome="error" in that case, so the distinction is
    # available. A replayed span made no calls at all.
    tool_roles = {r.value for r in TOOL_ROLES}
    # A call shown to have run on a subscription plan has no `finish` tool:
    # the runtime's last message is its answer, so it may end with no tool
    # call at all. Its guard evidence is held per tool call instead, by
    # check_subscription_calls. A span merely labelled a plan call stays here.
    ran = [
        s for s in model_calls(spans)
        if s.get("role") in tool_roles and s.get("outcome") == "ok"
        and str(s.get("span_id")) not in subscription
    ]
    if not ran:
        return []
    logged = {str(h.get("conversation_id")) for h in hook_records
              if h.get("conversation_id")}
    out: list[Violation] = []
    for s in ran:
        conv = s.get("conversation_id")
        if not conv:
            out.append(Violation(
                "pathguard-not-enforced",
                f"the {s.get('role')} span for {s.get('candidate_id')} records "
                "no conversation id, so its hook records cannot be found; "
                "the guard is unverifiable for that role.",
            ))
        elif str(conv) not in logged:
            out.append(Violation(
                "pathguard-not-enforced",
                f"{s.get('role')} ({s.get('builder_id') or s.get('candidate_id')}) "
                "ran and made tool calls, but pathguard recorded no invocation "
                f"under its conversation {conv}. The guard is configured and "
                "not running for that role: denylisted-path scoping and sandbox "
                "containment are unenforced, and the SDK reports a crashed "
                "hook as an allow.",
            ))
    return out


# Requires each reviewer call that completed in the review stage (helpers excluded) to have a
#   recorded scrub: at least as many `scrub_verified` events as such reviewers, and none
#   recorded verified=False. Blind review depends on the snapshot redaction
#   (harness.review.snapshot.verify_scrubbed raises on a survivor); this proves it ran.
# Returns: scrub-not-recorded and scrub-not-verified violations.
def check_scrub_evidence(
    spans: Sequence[Mapping], audit: Sequence[Mapping]
) -> list[Violation]:
    # A snapshot is built before the reviewer runs, so a failed reviewer still
    # has one, but counting failed reviewers would make the shortfall test
    # below fire on a provider outage rather than on a missing scrub.
    # A reviewer's helpers (harness.delegation) run in the review stage too,
    # on a private copy of their reviewer's snapshot: that snapshot's scrub is
    # theirs, and they are not reviewers. Their own evidence is checked by
    # check_delegation.
    reviews = [
        s for s in model_calls(spans)
        if s.get("stage") == "review" and s.get("outcome") == "ok" and s.get("role") != "helper"
    ]
    if not reviews:
        return []

    scrubs = [e for e in audit if e.get("event") == "scrub_verified"]
    unverified = [e for e in scrubs if not e.get("verified")]

    out: list[Violation] = []
    if not scrubs:
        out.append(
            Violation(
                "scrub-not-recorded",
                f"{_counted(len(reviews), 'reviewer')} ran but no scrub_verified event was "
                "recorded. Either snapshots were produced without the redaction "
                "check or the check is no longer instrumented; from the run's "
                "artifacts these are indistinguishable, and blindness rests on it.",
            )
        )
    elif len(scrubs) < len(reviews):
        out.append(
            Violation(
                "scrub-not-recorded",
                f"{_counted(len(reviews), 'reviewer')} ran but only "
                f"{_counted(len(scrubs), 'scrub')} {'was' if len(scrubs) == 1 else 'were'} recorded. Each reviewer gets its own snapshot, so a "
                "shortfall means at least one reviewer read an unverified tree.",
            )
        )
    for e in unverified:
        out.append(
            Violation(
                "scrub-not-verified",
                f"snapshot for {e.get('candidate_id')}/{e.get('role')} "
                "recorded verified=False",
            )
        )
    return out


# Requires the run's artifacts to have been copied somewhere durable: an archive record
#   exists, has every REQUIRED_ARCHIVE_FIELDS key (presence, not truthiness), names a path
#   whose archive.json marker exists on disk (the only filesystem read here), reports nothing
#   missing and wrote some bytes.
# Returns: archive-not-written, archive-record-incomplete, archive-unverified,
#   archive-incomplete or archive-empty violations.
def check_archive(archive: Mapping | None) -> list[Violation]:
    if not archive:
        return [
            Violation(
                "archive-not-written",
                "no archive was recorded for this run; artifacts live only in "
                "the gitignored runs directory and will not survive the session",
            )
        ]

    # Presence, not truthiness. `missing: []` and `bytes_written: 0` are
    # meaningful values, so a `.get()` that reads absent and empty alike cannot
    # tell "the archiver reported nothing wrong" from "nothing reported": a
    # record with neither field would pass silently, which is the failure the
    # assertion exists to catch.
    absent = [k for k in REQUIRED_ARCHIVE_FIELDS if k not in archive]
    if absent:
        return [
            Violation(
                "archive-record-incomplete",
                f"the archive record is missing {absent}. An incomplete record "
                "cannot be distinguished from a successful archive, so it is "
                "treated as no archive at all.",
            )
        ]

    # The marker is the only proof that survives the run. The `archived` audit
    # event is written into the live audit.jsonl *after* the copy, so it is not
    # in the copy. Checking only the audit record would verify the archiver's
    # own claim about itself rather than the artifact on disk.
    #
    # An archive without the marker fails here even if its copy is otherwise
    # whole: it is not verified, and tolerating the marker's absence would
    # assume it was fine.
    violations = []
    dest = archive.get("path")
    if not dest:
        violations.append(
            Violation(
                "archive-record-incomplete",
                "the archive record names no path, so the copy cannot be "
                "verified on disk",
            )
        )
    else:
        marker = Path(str(dest)) / ARCHIVE_MARKER
        if not marker.exists():
            violations.append(
                Violation(
                    "archive-unverified",
                    f"{marker} does not exist, so nothing in the archived copy "
                    "proves it was archived. An archive written before the "
                    "marker existed is not verifiable by this version.",
                )
            )

    if archive.get("missing"):
        violations.append(
            Violation(
                "archive-incomplete",
                f"archived run is missing {list(archive['missing'])}; the copy "
                "exists but does not contain the artifacts a later audit needs",
            )
        )
    if not archive.get("bytes_written"):
        violations.append(
            Violation("archive-empty", f"archive at {archive.get('path')} is empty")
        )
    return violations


# Returns: Each admitted helper's `delegation_admitted` record by the identity its calls carry
#   ("<parent>.<node id>", or its recorded builder_id).
def _helper_admissions(audit: Sequence[Mapping]) -> dict[str, Mapping]:
    parents = {str(e.get("node_id")): str(e.get("parent") or "") for e in audit
               if e.get("event") == "delegation_requested"}
    out: dict[str, Mapping] = {}
    for e in audit:
        if e.get("event") == "delegation_admitted":
            nid = str(e.get("node_id"))
            out[str(e.get("builder_id") or f"{parents.get(nid, '')}.{nid}")] = e
    return out


# Returns: The role whose billing route each helper's calls take (its top-level agent's), by identity.
def helper_billing_roles(audit: Sequence[Mapping]) -> dict[str, str]:
    return {ident: str(a.get("billing_role") or a.get("parent_role") or "helper")
            for ident, a in _helper_admissions(audit).items()}


# Requires every admitted helper (harness.delegation) to be accounted for and every helper
#   call to be one of them as admitted: an admitted helper was requested and ended on the
#   record and its route serves its model's provider; every chain entry it ran on is in its
#   declared chain; a helper call names an admitted helper, in its round, on its admitted
#   model, a declared chain entry or a recorded switch target, billed as admitted (or as its
#   chain entry says; never a plan call when admitted on API keys); a helper that finished
#   made a model call of its own; and work a builder took came from its own finished helper.
#   A missing or mismatched record fails whether or not the asking agent completed.
# Returns: delegation-unaccounted and delegation-misattributed violations.
def check_delegation(audit: Sequence[Mapping], spans: Sequence[Mapping]) -> list[Violation]:
    from harness import providers

    requested = {str(e.get("node_id")): e for e in audit
                 if e.get("event") == "delegation_requested"}
    admitted = {str(e.get("node_id")): e for e in audit
                if e.get("event") == "delegation_admitted"}
    ended: dict[str, Mapping] = {}
    for e in audit:
        if e.get("event") == "delegation_finished":
            ended[str(e.get("node_id"))] = e
    by_ident = _helper_admissions(audit)
    switched = {str(e.get("model") or "") for e in audit
                if e.get("event") == "billing_transition" and e.get("billed_to") == "api_fallback"}
    # The chain entries each helper's calls ran on, as they started
    # (``delegation_routed``).
    routed: dict[str, list[Mapping]] = {}
    for e in audit:
        if e.get("event") == "delegation_routed":
            routed.setdefault(str(e.get("node_id")), []).append(e)
    out: list[Violation] = []
    for nid, rs in routed.items():
        for r in rs:
            if r.get("in_chain") is False:
                out.append(Violation("delegation-misattributed",
                                     f"helper {nid} ran on {r.get('model')} through {r.get('route')}, "
                                     "which is not an entry of the chain it was declared with: "
                                     "no model is run that the approved configuration does not list"))
    for nid, a in admitted.items():
        if nid not in requested:
            out.append(Violation("delegation-misattributed",
                                 f"helper {nid} was admitted, but no request for it is recorded"))
        if nid not in ended:
            out.append(Violation("delegation-unaccounted",
                                 f"helper {nid} was admitted and never recorded as ending"))
        model, route = str(a.get("model") or ""), str(a.get("route") or "")
        ad = providers.adapter_of(model) if model else None
        # A model is served by its own API route and by a subscription route that
        # serves its provider's models (Claude Code, the ChatGPT plan): the route's
        # adapter names whose models it serves.
        served = providers.adapter(route).serves if route and providers.adapter(route) else route
        if route and ad is not None and ad.serves != served:
            out.append(Violation("delegation-misattributed",
                                 f"helper {nid} was admitted on route {route}, which is not "
                                 f"{model}'s ({ad.id})"))
    helper_calls = [s for s in model_calls(spans) if s.get("role") == Role.HELPER.value]
    calls_of: Counter = Counter()
    for sp in helper_calls:
        ident = str(sp.get("builder_id") or "")
        a = by_ident.get(ident)
        where = f"a helper call in {sp.get('stage')} ({ident or 'no identity'})"
        if a is None:
            out.append(Violation("delegation-misattributed",
                                 f"{where} belongs to no admitted helper"))
            continue
        calls_of[ident] += 1
        model = str(sp.get("model") or "")
        # A helper declared with a chain (``chain``) may run on any entry of
        # it; the entry a call ran on says how that call was billed.
        declared = {str(c.get("model") or "") for c in a.get("chain") or []}
        entry = next((r for r in routed.get(str(a.get("node_id")), [])
                      if r.get("model") == model), None)
        if model != a.get("model") and model not in switched and model not in declared:
            out.append(Violation("delegation-misattributed",
                                 f"{where} ran on {model}, but the helper was admitted on "
                                 f"{a.get('model')} and no switch to it is recorded"))
        if a.get("round") is not None and sp.get("round") is not None \
                and sp.get("round") != a.get("round"):
            out.append(Violation("delegation-misattributed",
                                 f"{where} is recorded in round {sp.get('round')}, but the "
                                 f"helper was admitted in round {a.get('round')}"))
        if is_replayed(sp):
            continue
        billed = str((entry or {}).get("billing") or a.get("billing") or "")
        if billed == "subscription" and not is_plan_labelled(sp) \
                and model not in switched:
            out.append(Violation("delegation-misattributed",
                                 f"{where} went on API keys, but the helper was admitted on the "
                                 f"{a.get('account') or 'subscription'} account and no switch "
                                 "to API keys is recorded"))
        if billed == "api" and is_plan_labelled(sp):
            out.append(Violation("delegation-misattributed",
                                 f"{where} is labelled a plan call, but the helper was admitted "
                                 "on API keys"))
    for nid, e in ended.items():
        if e.get("outcome") != "done":
            continue
        a = admitted.get(nid)
        if a is None:
            out.append(Violation("delegation-unaccounted",
                                 f"helper {nid} finished its work but was never admitted"))
            continue
        ident = str(a.get("builder_id") or f"{(requested.get(nid) or {}).get('parent', '')}.{nid}")
        if not calls_of.get(ident):
            out.append(Violation("delegation-unaccounted",
                                 f"helper {nid} finished its work, but the trace holds no model "
                                 f"call of its own ({ident})"))
    for e in audit:
        if e.get("event") != "delegation_integrated":
            continue
        nid = str(e.get("node_id"))
        fin = ended.get(nid)
        if fin is None or fin.get("outcome") not in ("done", "replayed"):
            out.append(Violation("delegation-misattributed",
                                 f"{e.get('builder_id')} took helper {nid}'s work, which is not "
                                 "recorded as finished"))
        parent = str((requested.get(nid) or {}).get("parent") or "")
        if parent and parent != str(e.get("builder_id") or ""):
            out.append(Violation("delegation-misattributed",
                                 f"{e.get('builder_id')} took helper {nid}'s work, but {parent} "
                                 "asked for that helper"))
    return out


# Returns: {node id: reviewer role} for every helper working for a review at any depth (its
#   chain of parent_node ids leads to a helper a reviewer role asked for).
def _review_subtree(audit: Sequence[Mapping]) -> dict[str, str]:
    from harness.models import REVIEWER_ROLES

    reviewers = {r.value for r in REVIEWER_ROLES}
    requested = {str(e.get("node_id")): e for e in audit if e.get("event") == "delegation_requested"}
    out: dict[str, str] = {}
    for nid in requested:
        cur, seen = nid, set()
        while cur in requested and cur not in seen:
            seen.add(cur)
            up = str(requested[cur].get("parent_node") or "")
            if not up:
                role = str(requested[cur].get("parent_role") or "")
                if role in reviewers:
                    out[nid] = role
                break
            cur = up
    return out


# Requires a reviewer's whole helper tree, at every depth, to only inspect and to be
#   independent of the candidate's authors: no helper below a reviewer admitted with builder
#   (edit) permissions, and no chain entry any of them ran on of a family that wrote part of
#   the candidate (`contributing`, by ticket, round and candidate).
# Returns: review-independence violations.
def check_review_subtree(audit: Sequence[Mapping],
                         contributing: Mapping[tuple, set[str]]) -> list[Violation]:
    below = _review_subtree(audit)
    if not below:
        return []
    admitted = {str(e.get("node_id")): e for e in audit if e.get("event") == "delegation_admitted"}
    out: list[Violation] = []
    for nid, role in sorted(below.items()):
        a = admitted.get(nid)
        if a is not None and a.get("permissions") == "builder":
            out.append(Violation(
                "review-independence",
                f"helper {nid} (depth {a.get('depth')}) works for the {role} of "
                f"{a.get('candidate_id')} with builder permissions: nothing in a reviewer's tree "
                "may change files, because a review must not change the candidate it judges"))
    from harness.review.families import model_family

    for e in audit:
        if e.get("event") != "delegation_routed":
            continue
        nid = str(e.get("node_id"))
        a = admitted.get(nid)
        if nid not in below or a is None:
            continue
        key = (a.get("ticket_id"), a.get("round"), a.get("candidate_id"))
        wrote = contributing.get(key) or set()
        family = str(e.get("family") or "") or (
            model_family(str(e.get("model") or "")) if e.get("model") else "")
        if family and family in wrote:
            out.append(Violation(
                "review-independence",
                f"helper {nid} (depth {a.get('depth')}) in the {below[nid]}'s tree for "
                f"{a.get('candidate_id')} ran on {e.get('model')}, of the {family} family, which "
                f"wrote part of the candidate ({', '.join(sorted(wrote))}): a family that wrote a "
                "candidate never takes part in reviewing it, at any depth"))
    return out


# Requires that no reviewer is from a family that wrote any of the candidate (its builder's
#   model and every chain entry that ran its work, and every helper whose work the builder
#   took, at any depth), and that a candidate's verdicts are its reviewer roles' own: one per
#   role, none from a helper or without a role. Includes check_review_subtree.
# Returns: review-independence violations.
def check_review_independence(audit: Sequence[Mapping]) -> list[Violation]:
    from harness.review.families import model_family

    builds: dict[tuple, set[str]] = {}
    builder_of: dict[str, tuple] = {}
    for e in audit:
        if e.get("event") != "build":
            continue
        key = (e.get("ticket_id"), e.get("round"), e.get("candidate_id"))
        fams = {str(e.get("family") or model_family(str(e.get("model") or "")))}
        fams |= {model_family(str(m)) for m in e.get("ran") or []}
        fams |= {str(h.get("family") or model_family(str(h.get("model") or "")))
                 for h in e.get("helpers") or [] if isinstance(h, Mapping)}
        builds[key] = {f for f in fams if f}
        builder_of[str(e.get("builder_id") or "")] = key
    # What the delegation tree recorded as integrated, with every family that
    # ran the helper's work: the same candidate's, from the other side.
    for e in audit:
        if e.get("event") == "delegation_integrated":
            key = builder_of.get(str(e.get("builder_id") or ""))
            if key is not None:
                builds[key] |= {str(f) for f in e.get("families") or [] if f}
    out: list[Violation] = check_review_subtree(audit, builds)
    seen: set[tuple] = set()
    for e in audit:
        if e.get("event") != "verdict":
            continue
        key = (e.get("ticket_id"), e.get("round"), e.get("candidate_id"))
        role = str(e.get("role") or "")
        who = f"{role} for {e.get('candidate_id')}"
        if role in (Role.HELPER.value, ""):
            out.append(Violation("review-independence",
                                 f"a verdict by {role or 'no role'} for {e.get('candidate_id')}: "
                                 "a helper's findings are evidence for its reviewer's verdict, "
                                 "never a verdict of their own"))
        if (*key, role) in seen:
            out.append(Violation("review-independence",
                                 f"two verdicts for {who} in round {e.get('round')}: a role's "
                                 "verdict is the only one, and a reviewer's helpers are not "
                                 "additional independent reviews"))
        seen.add((*key, role))
        contributing = builds.get(key)
        if not contributing:
            continue
        family = model_family(str(e.get("model") or "")) if e.get("model") else ""
        for fam in {family, str(e.get("family") or "")} - {""}:
            if fam in contributing:
                out.append(Violation(
                    "review-independence",
                    f"{who} came from the {fam} family, which wrote part of the candidate "
                    f"({', '.join(sorted(contributing))}): a family that wrote a candidate never "
                    "reviews it, and changing models within a family does not change that"))
                break
    return out


# Requires every billed web search in research.jsonl to be charged on the record
#   (`research_charged`) at the same total cost, and the reverse.
# Returns: One research-unaccounted violation when the counts or totals differ, else [].
def check_research(audit: Sequence[Mapping], research: Sequence[Mapping]) -> list[Violation]:
    billed = [r for r in research if r.get("kind") in ("search", "failure")
              and float(r.get("cost_usd") or 0) > 0]
    charged = [e for e in audit if e.get("event") == "research_charged"]
    b_usd = round(sum(float(r.get("cost_usd") or 0) for r in billed), 6)
    c_usd = round(sum(float(e.get("cost_usd") or 0) for e in charged), 6)
    if len(billed) != len(charged) or abs(b_usd - c_usd) > 1e-6:
        return [Violation("research-unaccounted",
                          f"research.jsonl records {len(billed)} billed "
                          f"search{'' if len(billed) == 1 else 'es'} costing "
                          f"${b_usd:.3f}, and the audit log charges {len(charged)} costing "
                          f"${c_usd:.3f}")]
    return []


# Requires an investigation that ended report_ready (a ticket with both `approaches` and
#   `investigation_report` events) to have reported something: an approach recorded by research
#   or a specialist result. The record-level check that harness.decide.research_acceptance
#   refused an empty answer.
# Returns: report-without-findings violations.
def check_investigation_report(audit: Sequence[Mapping]) -> list[Violation]:
    out: list[Violation] = []
    ready = {str(e.get("ticket_id")) for e in audit
             if e.get("event") == "ticket_outcome" and e.get("status") == "report_ready"}
    for tid in sorted(ready):
        mine = [e for e in audit if str(e.get("ticket_id")) == tid]
        researched = [e for e in mine if e.get("event") == "approaches"]
        if not researched or not [e for e in mine if e.get("event") == "investigation_report"]:
            continue
        found = any(e.get("approaches") for e in researched)
        checked = any(e.get("event") == "specialist_checked" for e in mine)
        if not found and not checked:
            out.append(Violation(
                "report-without-findings",
                f"{tid} ended report_ready, but research recorded no approach and no "
                "specialist recorded a result: the report holds nothing it was asked for."))
    return out


# Requires every proxied model call to have carried its role's whole instructions: the proxy
#   checks each request body against the role its grant names
#   (harness.runtime.proxy.instructions_in) and logs only the verdict. Any verdict but
#   "present" fails; rows without a verdict (refusals, non-JSON bodies) are not judged.
# Returns: One role-instructions-missing violation, or [].
def check_instructions_sent(proxy_calls: Sequence[Mapping]) -> list[Violation]:
    missing = [c for c in proxy_calls if c.get("instructions") not in (None, "", "present")]
    if not missing:
        return []
    roles = sorted({str(c.get("role") or "?") for c in missing})
    how = sorted({str(c.get("instructions")) for c in missing})
    return [Violation(
        "role-instructions-missing",
        f"{_counted(len(missing), 'model call')} left without the role's whole instructions "
        f"(roles: {roles}; {', '.join(how)}); those answers are not from the instructed roles.",
    )]


# Reconciles proxied model calls with spans by grant identity (exact match), not by count: a
#   span wraps a whole agent loop, and a forwarded call carrying a grant no span claims is a
#   model call the orchestrator did not initiate. Subscription calls shown by
#   check_subscription_calls, and the proxy rows of their grants, are left out.
# Returns: replayed-span-spent (a replayed span with a grant or spend), proxy-log-missing
#   (model calls that should have rows and an empty proxy log; interrupted calls without
#   tokens and paused unsent calls expect none), span-without-grant, proxy-call-without-span,
#   and one informational proxy-refused-a-call per 403 row.
def check_proxy_calls(
    spans: Sequence[Mapping], proxy_calls: Sequence[Mapping],
    subscription: frozenset[str] = frozenset(),
    unsent: frozenset[str] = frozenset(),
) -> list[Violation]:
    out: list[Violation] = []

    # Every model call goes through the proxy, so spans without proxy calls
    # means the proxy did not see calls that certainly happened. Returning
    # nothing here would read as "nothing wrong" exactly when the check's
    # subject is missing.
    # Model calls only, in the condition and in the count. A run whose only
    # spans are tool calls made no provider request, so a silent proxy log is
    # correct there, and tool spans would inflate the count.
    # A call shown to have run on a subscription plan went through the plan's
    # runtime, not the proxy: it has no grant and no row, and is held to its
    # plan record instead (check_subscription_calls). A span merely labelled
    # a plan call stays here.
    calls = [s for s in model_calls(spans) if str(s.get("span_id")) not in subscription]
    # A subscription call through the proxy (Kimi Code) has a grant and rows;
    # once shown to be one, its rows are its own evidence, not unclaimed calls.
    sub_grants = {str(s.get("grant_id")) for s in model_calls(spans)
                  if str(s.get("span_id")) in subscription and s.get("grant_id")}
    proxy_calls = [c for c in proxy_calls if str(c.get("grant_id") or "") not in sub_grants]
    # A replayed span made no call, so it expects no proxy row and carries no
    # grant. One that has either is claiming "replayed" for something that
    # happened: recorded as itself, so the label cannot excuse spend.
    for s in calls:
        if is_replayed(s) and (s.get("grant_id") or s.get("cost_usd")
                               or s.get("tokens_in") or s.get("tokens_out")):
            out.append(Violation(
                "replayed-span-spent",
                f"a {s.get('stage')} span is marked replayed but carries a grant "
                "or spend; a replayed call is one that was not made.",
            ))
    made = [s for s in calls if not is_replayed(s)]
    # The proxy writes a call's row when the provider's answer comes back, so a
    # call the operator interrupted before any answer leaves none, and a run
    # stopped during its first call has an empty proxy log for that reason
    # alone. Only such a span is set aside here: one that carries tokens was
    # answered before it was cut, and those answers must have rows.
    # So does a call the run paused at before it sent anything (``unsent``):
    # it made no provider request, so there is no row to find.
    expecting_rows = [s for s in made
                      if not (s.get("outcome") == "interrupted"
                              and not (s.get("tokens_in") or s.get("tokens_out")))
                      and str(s.get("span_id")) not in unsent]
    if expecting_rows and not proxy_calls:
        return out + [
            Violation(
                "proxy-log-missing",
                f"{_counted(len(expecting_rows), 'span')} recorded model calls but the proxy "
                "logged none. Either the calls bypassed the proxy or its log "
                "was not written; both are unaccountable.",
            )
        ]
    if not proxy_calls:
        return out

    # A span that carries no grant cannot be reconciled against anything, so
    # it is a violation in its own right, never dropped from the comparison
    # (a run where every span lost its grant must not pass silently).
    # Model calls only: a tool span makes no provider request, so it has no
    # grant to carry and its absence is not a gap in attribution.
    ungranted = [s for s in made if not s.get("grant_id")]
    if ungranted:
        stages = sorted({str(s.get("stage") or "?") for s in ungranted})
        out.append(
            Violation(
                "span-without-grant",
                f"{_counted(len(ungranted), 'span')} "
                f"carr{'ies' if len(ungranted) == 1 else 'y'} no grant id "
                f"(stages: {stages}), so the calls they made cannot be "
                "attributed.",
            )
        )

    # The same public id on both sides. Equality, not a prefix.
    known = {str(s.get("grant_id")) for s in made if s.get("grant_id")}

    unattributed = [
        c for c in proxy_calls
        if int(c.get("status") or 0) < 400
        and str(c.get("grant_id", "")) not in known
    ]
    if unattributed:
        seen = sorted({c.get("route", "?") for c in unattributed})
        out.append(
            Violation(
                "proxy-call-without-span",
                f"{len(unattributed)} forwarded "
                f"{'model call' if len(unattributed) == 1 else 'model calls'} carried a grant no "
                f"span claims (routes: {seen}). Those were not initiated by the "
                "orchestrator and are unmetered.",
            )
        )

    for c in proxy_calls:
        if int(c.get("status") or 0) == 403:
            out.append(
                Violation(
                    "proxy-refused-a-call",
                    f"{c.get('role')} attempted {c.get('route')}: "
                    f"{c.get('reason', 'refused')}",
                )
            )
    return out


# Compares, per grant, the tokens the proxy forwarded with those its spans recorded; more than
#   UNMETERED_TOKEN_TOLERANCE over is spend no ceiling bounded (for example a conversation that
#   died after answered calls). Reconciled against spans, not ledger totals, so a shortfall is
#   named by grant. Refused rows forwarded nothing and are skipped.
# Returns: One unmetered-spend violation naming the worst grants, or [].
def check_unmetered_spend(
    spans: Sequence[Mapping], proxy_calls: Sequence[Mapping]
) -> list[Violation]:
    if not proxy_calls or not spans:
        return []

    by_grant: dict[str, int] = {}
    for c in proxy_calls:
        if int(c.get("status") or 0) >= 400:
            continue                      # a refusal forwarded nothing
        grant = str(c.get("grant_id") or "")
        if grant:
            by_grant[grant] = by_grant.get(grant, 0) + int(c.get("tokens") or 0)

    charged: dict[str, int] = {}
    for sp in spans:
        grant = str(sp.get("grant_id") or "")
        if grant:
            charged[grant] = charged.get(grant, 0) + (
                int(sp.get("tokens_in") or 0) + int(sp.get("tokens_out") or 0)
            )

    out: list[Violation] = []
    unmetered = {
        g: n - charged.get(g, 0)
        for g, n in by_grant.items()
        if n - charged.get(g, 0) > UNMETERED_TOKEN_TOLERANCE
    }
    if unmetered:
        worst = sorted(unmetered.items(), key=lambda kv: -kv[1])[:3]
        out.append(
            Violation(
                "unmetered-spend",
                f"{sum(unmetered.values()):,} token{'' if sum(unmetered.values()) == 1 else 's'} "
                f"across {_counted(len(unmetered), 'grant')} were forwarded by the proxy but "
                f"charged to no span, so no ceiling bounded them. Worst: "
                + ", ".join(f"{g} (+{n:,})" for g, n in worst),
            )
        )
    return out


# Returns: The proxy grants catalog entries ran on (their adapter_started events): an entry's
#   requests are claimed by its run on the audit, not by an agent's span, and charged to the
#   ledger call it was admitted under (harness.entries.step), not to a span's tokens.
def entry_grants(audit: Sequence[Mapping]) -> set[str]:
    out = set()
    for e in audit:
        if e.get("event") != "adapter_started":
            continue
        # An entry that held a second connection ran on a grant for each.
        for g in (e.get("grant_id"), *(c.get("grant_id") for c in e.get("connections") or ()
                                       if isinstance(c, Mapping))):
            if g:
                out.add(str(g))
    return out


# Requires every catalog entry run that started to have finished on the record
#   (adapter_finished on the same grant): an entry that started and has no end may still have
#   been spending or changing its workspace when the run's records stop.
# Returns: An entry-run-unfinished violation per such run.
def check_entry_runs(audit: Sequence[Mapping]) -> list[Violation]:
    finished = {str(e.get("grant_id")) for e in audit if e.get("event") == "adapter_finished"}
    return [Violation("entry-run-unfinished",
                      f"catalog entry {e.get('entry_id')!r} started in {e.get('state')!r} "
                      f"(grant {e.get('grant_id')}) and its end is not on the record.")
            for e in audit if e.get("event") == "adapter_started"
            and str(e.get("grant_id")) not in finished]


# Runs every invariant over one run's records.
# Inputs: spend is the ledger summary (usd_by_stage); spans the trace; audit the audit
#   records; hook_records the guard's; archive the archive record; proxy_calls the proxy's
#   rows; research the research log.
# Returns: Every violation, informational ones included; [] means the wiring matches the
#   configuration. Reads nothing else except the archive marker (check_archive).
def verify(
    *, config: PipelineConfig, spend: Mapping,
    spans: Sequence[Mapping], audit: Sequence[Mapping],
    hook_records: Sequence[Mapping] = (),
    archive: Mapping | None = None,
    proxy_calls: Sequence[Mapping] = (),
    research: Sequence[Mapping] = (),
) -> list[Violation]:
    # A declared skip, plus what the ticket's origin makes unreachable and the builders a
    # revision run does not use.
    skipped = {**ticket_origin(audit), **skipped_stages(audit),
               **revision_unused_builders(config, audit)}
    # A run that stopped early is judged on the stages it reached. See
    # `not_applicable`: the distinction is read from the audit's own
    # prerequisites, so "stopped before this" and "should have run and did not"
    # stay separable.
    unreachable = {**launch_failed_stages(audit), **not_applicable(audit)}
    # A call paused at, as itself: the paused calls that sent nothing.
    unsent = paused_unsent(spans, audit, proxy_calls)
    plan_violations, subscription = check_subscription_calls(spans, audit, hook_records,
                                                             proxy_calls)
    # Catalog entries' requests: accounted by check_entry_runs and the ledger, not by spans.
    by_entries = entry_grants(audit)
    agent_calls = [c for c in proxy_calls if str(c.get("grant_id") or "") not in by_entries]
    return [
        *check_stage_spend(config, spend, skipped, unreachable, spans, proxy_calls, subscription,
                           taken_up_stages(audit), unsent),
        *check_slot_invocation(config, spans, skipped, unreachable, taken_up_slots(config, audit)),
        *check_limits_evaluated(config, audit),
        *check_hook_enforcement(spans, hook_records, subscription),
        *check_scrub_evidence(spans, audit),
        *check_archive(archive),
        *plan_violations,
        *check_proxy_calls(spans, agent_calls, subscription, unsent),
        *check_instructions_sent(proxy_calls),
        *check_unmetered_spend(spans, agent_calls),
        *check_entry_runs(audit),
        *check_delegation(audit, spans),
        *check_review_independence(audit),
        *check_research(audit, research),
        *check_investigation_report(audit),
    ]


# Returns: The report a person reads: the excused stages (bought nothing, skipped on record,
#   not applicable), informational violations as warnings, then "POST-RUN INVARIANTS OK" or
#   "POST-RUN INVARIANTS FAILED (n)" with the other violations (split by
#   harness.decide.integrity.INFORMATIONAL).
def format_report(violations: Sequence[Violation], skipped: Mapping[str, str],
                  unreachable: Mapping[str, str] = MappingProxyType({}),
                  uncharged: Mapping[str, str] = MappingProxyType({})) -> str:
    lines: list[str] = []
    if uncharged:
        # Printed for the same reason as the two below: an excused stage is
        # named, so "nothing was bought" stays a claim a reader can check.
        lines.append("stages that ran and bought nothing:")
        lines += [f"  {name}: {why}" for name, why in sorted(uncharged.items())]
        lines.append("")
    if skipped:
        lines.append("stages skipped on record:")
        lines += [f"  {name}: {why}" for name, why in sorted(skipped.items())]
        lines.append("")
    if unreachable:
        # Printed, not silent. A stage excused from a check still has to appear
        # in the report, or scoping becomes indistinguishable from suppressing.
        lines.append("stages not applicable to this run:")
        lines += [f"  {name}: {why}" for name, why in sorted(unreachable.items())]
        lines.append("")
    from harness.decide.integrity import INFORMATIONAL

    required = [v for v in violations if v.invariant not in INFORMATIONAL]
    warnings = [v for v in violations if v.invariant in INFORMATIONAL]
    if warnings:
        # Informational: shown, never blocking approval.
        lines.append(f"post-run warnings ({len(warnings)}, informational):")
        lines += [f"  - {v}" for v in warnings]
        lines.append("")
    if not required:
        lines.append("POST-RUN INVARIANTS OK")
        return "\n".join(lines)
    lines.append(f"POST-RUN INVARIANTS FAILED ({len(required)})")
    lines += [f"  - {v}" for v in required]
    return "\n".join(lines)
