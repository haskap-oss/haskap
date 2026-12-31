# harness/providers/availability.py
# Purpose: Judges whether a model on a connection is Available or Unavailable for a role, and which chain entry an agent uses.
# Used by: harness.catalog.capabilities, harness.haskap_agents.hosting,
#   harness.haskap_agents.spread, harness.providers.accounts, harness.providers.catalog_refresh,
#   harness.providers.connections and 7 other modules.
# One question, answered from what Haskap already knows and nothing it would have to
# ask a provider: the connection's current state (connected, permitted, signed in, key
# accepted, runtime installed, a usage limit not yet reset), what the model is
# recorded to do (``harness/catalog/models.yaml``: tool calls, image input) against
# the role's needs, and whether the connection serves the model. It sends no request
# and uses no quota: Available means eligible under the known configuration, never
# that a model was tested. Everything is read from local records
# (``accounts.routes``), so a sign-out, a disconnection, a key change or a recorded
# limit changes the answer everywhere at once. An Unavailable answer carries one short
# ``reason`` and a ``kind`` that tells a choice that can never work here
# (``INCOMPATIBLE``) from one that needs the person to connect something
# (``NEEDS_CONNECTION``) or to wait (``limited``; ``accounts.limit_state`` is the one
# rule, carried as ``limit``).

from __future__ import annotations

from dataclasses import dataclass, field

from harness import providers
from harness.platform import native
from harness.ui.words import saying

# The rules themselves (src/providers/availability.rs), and what a plan's tier gives (plans.rs).
_RULES = native.part("availability")
_PLANS = native.part("plans")

# A choice that cannot work for this role whatever is connected.
INCOMPATIBLE = frozenset({"capability", "route_mismatch", "unknown_model",
                          "not_offered", "credit_billed", "restricted", "retired",
                          "runtime_version", "not_in_plan", "unsupported", "context_limited"})
# A choice that would work once something is connected or turned on.
NEEDS_CONNECTION = frozenset({"not_connected", "not_permitted", "rejected", "expired",
                              "not_installed", "other_method"})
# A choice that would work once the person says (or a metadata read reports) the
# account's plan tier.
NEEDS_TIER = frozenset({"tier_unknown"})
WORDS = {"tool_calls": "tool calls", "vision": "image input", "text": "text"}
# The same words as sayings, so a sentence that names them is said in the person's language.
WORDS_SAID = {"tool_calls": saying("tool calls"), "vision": saying("image input"),
              "text": saying("text")}

# Every sentence the rules say, by the name they know it by (src/said.rs). Each is kept as its English
# with its saying (language.kept): models and a workflow's resolve read the English; the page says it
# in the person's language (page_form, language.shown).
SAID = {
    # Why a choice is Unavailable.
    "no_connection": saying("That connection does not exist."),
    "unknown_model": saying("Haskap has no record of this model."),
    "not_served": saying("{name} does not serve this model."),
    "retired_from": saying("The provider retired this model from {name} on {day}."),
    "retired": saying("The provider retired this model on {day}."),
    "runtime_version": saying("This model needs {name} {need} or later; Haskap runs {name} {have}."),
    "and": saying("{a} and {b}"),
    "role_needs_them": saying("This role needs {what}; this model does not offer them."),
    "role_needs_it": saying("This role needs {what}; this model does not offer it."),
    "agent_needs_them": saying("{role} needs {what}; this model does not offer them."),
    "agent_needs_it": saying("{role} needs {what}; this model does not offer it."),
    "claude_plan": saying("Your Claude plan"),
    "claude_plan_named": saying("Your Claude plan ({tier})"),
    "credits_by_seat": saying("{plan} includes this model on premium seats only, and Claude Code does "
                              "not report the seat; on a standard seat it would spend usage credits "
                              "without asking, so Haskap does not use it there."),
    "credits": saying("{plan} pays for this model with usage credits, and Claude Code would spend them "
                      "without asking, so Haskap does not use it there; Max and Ultra include it."),
    "not_offered": saying("{name} does not list this model for your account."),
    "at_limit": saying("At a usage limit."),
    "connect": saying("Connect {name}."),
    "choose_plan": saying("Choose your plan on the connection's card."),
    "not_in_plan": saying("Not included in your plan."),
    "small_reported": saying("{who} reports a {n}K-token context for this model on your account; this "
                             "needs {want}K."),
    "small_plan": saying("Your plan gives this model a {n}K-token context; this needs {want}K."),
    # What a plan includes.
    "tier_on": saying("{tier} on {ladder} plans"),
    "both": saying("{a}; {b}"),
    "plan_without": saying("Not included in your {plan} plan ({level}). {who} documents it for {least} "
                           "and above."),
    "plan_without_or": saying("Not included in your {plan} plan ({level}). {who} documents it for "
                              "{least} and above ({other})."),
    "tier_needed": saying("Needs the {least} plan or above; your {plan} plan is not known. Choose it "
                          "on the connection's card."),
    "codex_without": saying("Not included in your {plan} plan: Codex lists {name} for other plans "
                            "only."),
    "codex_unknown": saying("Codex does not list {name} for {plans}; your ChatGPT plan is not known. "
                            "Choose it on the connection's card."),
    # A connection's own status.
    "disconnected": saying("Disconnected."),
    "not_connected": saying("Not connected."),
    "turned_off": saying("Turned off."),
    "unavailable": saying("Unavailable."),
    # An entry of an agent's list.
    "task_too_large": saying("The task needs about {need}K tokens of context; this model has {have}K "
                             "here."),
    "family_wrote_part": saying("{family} wrote part of this candidate, so it cannot review it."),
    "family_wrote_it": saying("A {family} model wrote the candidate, so this one cannot review it."),
    "agent_primary": saying("{agent}’s primary"),
    "agent_backup": saying("{agent}’s backup {n}"),
    "this_primary": saying("this agent’s primary"),
    "this_backup": saying("this agent’s backup {n}"),
    "shares_backup": saying("{who} ({family}) shares a model family with {mine}; backup {n} will "
                            "review."),
    "share_backup": saying("{who} ({family}) share a model family with {mine}; backup {n} will "
                           "review."),
    "shares_none": saying("{who} ({family}) shares a model family with {mine}; no other model in its "
                          "list can review."),
    "share_none": saying("{who} ({family}) share a model family with {mine}; no other model in its "
                         "list can review."),
    # An agent's status.
    "primary_off": saying("Primary: {label} is unavailable: turned off"),
    "primary_unavailable": saying("Primary: {label} is unavailable. {why}"),
    "checked_at_start": saying("Independence from the models that build the change is checked at "
                               "Start."),
    "no_model": saying("No model is chosen."),
    "all_off": saying("Every connection in its list is turned off."),
    "one_off": saying("Its connection is turned off."),
    "no_independent": saying("No model in its list is outside the families that wrote {names}."),
    "not_now": saying("It cannot be used now."),
    "none_now": saying("None of its choices can be used now."),
    "summary_unavailable": saying("Unavailable: {reason}"),
    "using_backup": saying("Using backup {n}: {label}"),
    "reviews_on_primary": saying("Reviews {candidate} on its primary"),
    "reviews_on_backup": saying("Reviews {candidate} on backup {n}: {label}"),
    "paid_backup": saying("Backup {n} is a paid API route: it needs the run’s API spending limit."),
    "summary_paid_backup": saying("Available (backup {n} is a paid API route: it needs the run’s API "
                                  "spending limit)"),
    "summary_available": saying("Available"),
    # Why a conversation runs on a backup.
    "a_backup_model": saying("a backup model"),
    "fallback_not_connected": saying("{who} isn't connected, so this uses {model}."),
    "fallback_expired": saying("{who}'s sign-in has ended, so this uses {model}."),
    "fallback_not_installed": saying("{who} isn't installed, so this uses {model}."),
    "fallback_off": saying("{who} is turned off, so this uses {model}."),
    "fallback_limited": saying("{who} is at its usage limit, so this uses {model}."),
    "fallback": saying("{who} can't be used now, so this uses {model}."),
}

# An ``of`` answer: available, state word, kind, reason (only when unavailable), and
# ``limit`` (``accounts.limit_state``) when one stands or one attempt is allowed.
_result = _RULES._result


# The runtime each subscription connection runs its models in, by the
# declaration in config/toolchains.yaml, and its name as a reason says it.
RUNTIMES = {a.id: (a.toolchain, a.runtime_name) for a in providers.registry().values()
            if a.toolchain}


# A dotted version as a tuple of ints (non-digits dropped), for comparing.
_version = _RULES._version


# The version of the runtime Haskap pins for a subscription connection
# (config/toolchains.yaml, re-read when the file changes), or "".
def pinned_runtime(route_id: str) -> str:
    if route_id == "chatgpt":
        from harness.subscription import native_codex
        if native_codex.enabled():
            return native_codex.VERSION
    if route_id == "claude-code":
        from harness.subscription import native_claude
        if native_claude.enabled():
            return native_claude.SUPPORTED_VERSION
    tool = RUNTIMES.get(route_id)
    if tool is None:
        return ""
    from harness.runtime import toolchains

    path = toolchains.harness_root() / toolchains.DECLARED
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        stamp = None
    if _PINNED.get("stamp") != stamp or "declared" not in _PINNED:
        _PINNED.update(stamp=stamp, declared=toolchains.declared())
    return str((_PINNED["declared"].get(tool[0]) or {}).get("version") or "")


_PINNED: dict = {}


# What the catalogue's documented facts say against ``model`` on ``route_id``:
# ``retired`` (the provider retires it on this connection, or ``*`` everywhere, from
# that UTC day; an unreadable day counts as retired) or ``runtime_version`` (the
# oldest runtime the provider documents for it is newer than the pinned one).
# Returns: (kind, reason), or None. Nothing is sent.
catalogue_refusal = _RULES.catalogue_refusal


# ``(ladder, rank)`` of an account's recorded tier among the tiers the catalogue
# records for the connection (``models.yaml`` ``plans``): the one tier name found in
# ``level`` as a whole word, case-insensitively. None when none or more than one is
# found (the tier is then unknown).
plan_tier = _PLANS.plan_tier


# Why the account's tier ``level`` does not include ``model`` on ``route_id``, by the
# lowest tier the provider documents for it (``plan_min``). "" when it does, or when
# that cannot be told (no tier recorded for the model, or an unknown tier name): never
# Unavailable on a guess.
plan_refusal = _PLANS.plan_refusal


# The context window ``model`` has on ``route_id`` for tier ``level`` where the
# provider documents it by tier (``plan_context``), else None. No tier known yet gets
# the smallest documented window, never the largest. A tier the provider names that
# is on no ladder (a new one: Kimi added Max and Ultra above Pro) gets None, as the
# model's own window: it may be above every documented tier, so it is never held to
# a lower tier's window or refused for one.
plan_context = _PLANS.plan_context


# The plans the pinned Codex's own catalogue lists for each ChatGPT plan model
# (codex_runtime.plan_lists), read once per Codex version; {} when it cannot be read.
def codex_plans() -> dict[str, list[str]]:
    import contextlib

    with contextlib.suppress(Exception):
        from harness.paths import codex_home
        from harness.subscription import codex_runtime

        return codex_runtime.plan_lists(codex_home() / "models")
    return {}


# Why ChatGPT plan ``level`` (a plan type, as Codex or the person's choice names it) does not
# include ``model``, by the plans Codex's own catalogue lists for it (``plans``: codex_plans);
# when ``level`` is "", why it cannot be counted on until the plan is known (some personal plan
# is not listed for it). "" when it is listed, or Codex lists nothing for it.
def codex_plan_refusal(model: str, level: str, plans: dict | None = None) -> str:
    return _PLANS.codex_plan_refusal(model, level, codex_plans() if plans is None else plans)


# Why ``model`` cannot be counted on while the account's tier is not known: the
# provider documents it (``plan_min``) only from a tier above the connection's entry
# tier, so it is never assumed entitled. "" when every tier has it or no tiers are
# recorded.
tier_needed = _PLANS.tier_needed


# Whether ``selection`` ({"route", "model", optional "min_context"}) is Available in a
# role that ``needs`` these capabilities. ``needs=()`` asks nothing of a role (a
# connection's card); ``profile`` adds that profile's run mode, refused where the
# capability registry marks it not eligible for the connection.
# Returns: {"available", "state", "kind", "reason"} plus ``limit`` and ``context``
#   where they apply. Checked in order: connection exists, not unsupported or
#   restricted, model known and served, catalogue facts, capabilities, refused mode,
#   Claude models billed to usage credits on the subscription, the account's model
#   list, a usage limit, usable now, per-model limits (tier unknown, not in plan,
#   limited), the tier's context window against ``min_context``.
def of(selection: dict, needs=("tool_calls",), *, profile: str = "", rts=None) -> dict:
    return _RULES.of(selection, needs, profile, rts)


# A connection's own Available or Unavailable, as its card says it and as every agent
# entry on it is judged first: usable now (``ready``), else one short reason.
# Whether the connection is made is a detail of the card, never this status.
connection_status = _RULES.connection_status


# ------------------------------------------------------------------ an agent's status
#
# The one routing decision. Every place that says whether an agent can run and
# on what (the Agent profiles overview and editor, Haskap's line and
# its turns, the setup tree and its Start problems) asks ``agent_status``.
#
# An agent is **Available** when its saved chain has an eligible entry, and the
# first eligible one (in the person's own order) is the one used. An entry is
# eligible when:
#
# * capability and connection: ``of`` says Available (the model can do the
#   role, the connection is connected, turned on, not refused, not at a usage
#   limit or an API-limit record);
# * spending: an API entry behind the primary is paid fallback and needs the
#   approved allowance of the run or conversation (``Context.allowance``); in a
#   run its primary needs it too. Where no run exists yet (the profile pages: ``allowance`` None) it counts as
#   eligible *pending approval*, and the status says so ("approve spending at
#   Start"): no run can start, and no turn be sent, without that approval being
#   asked first (team setup's ``allowance_not_approved`` problem, the Task
#   Planner's allowance shown before the first message), and execution refuses
#   it with none. An allowance of 0 makes it ineligible;
# * reviewer independence: for a reviewer (or a reviewer's helper) where the
#   families that wrote each candidate are known (``Context.candidates``: team
#   setup and execution), an entry of such a family is not counted for that
#   candidate. Where they are not known (the profile pages) the status says it
#   is checked at Start;
# * a caller's own run-level refusal of an entry (``Context.veto``: a builder
#   backup that would leave a reviewer with no independent model, an entry the
#   run itself found unusable).


REVIEWER_PROFILES = frozenset({"reviewer-security", "reviewer-architecture", "evaluator"})


# Where an agent's status is asked and what is known there: ``where`` (``profile``,
# ``planner``, ``setup`` or ``run``), the approved ``allowance`` in dollars (None
# before a run exists or approval is still to come), whether the agent reviews and
# the families that wrote each candidate (None when not known here), a caller's
# ``veto`` per entry index, and what the work needs of each entry (web search, context
# tokens, families to avoid).
@dataclass
class Context:
    where: str = "profile"
    allowance: float | None = None
    reviewer: bool = False
    candidates: tuple[tuple[str, frozenset], ...] | None = None
    veto: dict = field(default_factory=dict)
    # Before Start: per candidate name, who brings each family to it
    # ({family: [agent label]}), and what the page calls this agent, so an
    # independence conflict names the contributing agent and the entry.
    authors: dict = field(default_factory=dict)
    agent_label: str = ""
    # What this agent's work needs of each entry, where it is known: the context the task
    # needs now in tokens (``need_tokens``), and the model families it may not be (a
    # reviewer's: the families that wrote the candidate it reviews).
    need_tokens: int | None = None
    avoid_families: frozenset = frozenset()


# An entry's model family: the capability registry's for its connection (GLM on the
# GLM Coding Plan is ``zai``, Kimi Code's aliases ``moonshot``), else what the model's
# name says.
entry_family = _RULES.entry_family


# The one per-entry check, asked before any request by the pages and a run's setup
# (``agent_status``). In order: ``of`` (connection, model, role, mode, limits), the caller's
# ``veto``, spending (the dispatch decision: a paid entry behind the primary, or any paid entry
# of a run, needs the approved allowance), the context the task needs, family independence.
# Inputs: ``row`` is ``of``'s answer when the caller has it.
# Returns: {"ok", "check" (the refusing rule, "" when none), "kind", "reason",
#   "billing", "family", "pending" ("spending" for a paid backup whose approval is
#   still to be asked)}, with ``limit`` and ``context`` from ``of``.
def entry_check(sel: dict, index: int, *, profile: str = "", needs=None, rts=None,
                ctx: Context | None = None, row: dict | None = None) -> dict:
    if row is None:
        row = _RULES.of(sel, needs, profile, rts)
    return _RULES.entry_check(sel, index, ctx or Context(), row)


# Why an entry is refused on spending, from ``dispatch_gate.decide``: an API entry
# behind the primary, or any API entry of a run (``where`` "run": the run's billing gave
# ``allowance``), needs an approved allowance above 0. "" when allowed, or when
# ``allowance`` is None (approval still to come).
def spending_refusal(route_id: str, index: int, allowance: float | None, *,
                     where: str = "run") -> str:
    if allowance is None:
        return ""
    from harness.runtime import dispatch_gate

    d = dispatch_gate.decide(route_id, auth=dispatch_gate.Authorization(
        position=index, approved_usd=float(allowance), where=where,
        in_run=where == "run"), state="on")

    return d.reason if not d.ok and d.code == dispatch_gate.NOT_APPROVED else ""


# 'GLM-5.3 · GLM Coding Plan (Subscription)': the model, its connection and, with
# ``kind_word``, how it is billed.
entry_label = _RULES.entry_label


# Returns: page form of value: each text in it kept with its saying (language.kept) in the
#   person's language (language.shown), in dicts, lists and tuples all the way down; anything
#   else as it is. For a route's answer to the page, never for what a model reads.
page_form = _RULES.page_form


# Why a conversation runs on a backup and on which model, in one plain sentence for the
# composer: "Claude isn't connected, so this uses GPT-6.1 Sol." ``primary`` and ``used``
# are ``agent_status`` entries (the first, and the one chosen).
# Kept as its English with its saying (language.kept): the page says it in the person's
# language (language.shown).
fallback_note = _RULES.fallback_note


# Whether an agent can run now and on which entry of its saved chain: the first
# eligible entry in the person's order (for a reviewer with known candidates, the
# first independent of every candidate's families). The chain is never changed and
# nothing outside it is chosen.
# Inputs: ``rows`` are the entries' ``of`` answers when the caller has them.
# Returns: {"available", "state", "index", "slot", "route", "model", "entries" (each
#   judged in this context), "note", "primary_note", "fallback_note" (on a backup: why,
#   in one plain sentence, ``fallback_note``), "caveat", "independence", "reason",
#   "summary", "per_candidate"}.
def agent_status(profile: str, chain: list[dict], context: Context | None = None, *,
                 rts=None, rows: list[dict] | None = None, needs=None) -> dict:
    return _RULES.agent_status(profile, chain, context or Context(), rts, rows, needs)


# ``agent_status``'s answer as the ``effective`` field the pages read, or None when
# unavailable.
def view_of(st: dict) -> dict | None:
    if not st["available"]:
        return None
    e = st["entries"][st["index"]]
    return {"index": st["index"], "slot": st["slot"], "route": st["route"], "model": st["model"],
            "note": st["note"], "primary_note": st["primary_note"],
            "fallback_note": st["fallback_note"], "caveat": st["caveat"],
            "label": e["label"], "name": e["name"], "route_name": e["route_name"],
            "route_kind": e["route_kind"]}


# When the usage limit recorded for a subscription connection resets, as its provider
# said (``accounts.limit_of``); None when none is recorded, no time was given, or it
# has passed. Nothing is asked of a provider.
def limit_reset(route_id: str) -> float | None:
    from harness.providers import accounts

    return accounts.limit_of(route_id)["reset_at"]


# The models a connection serves, as references (the registry's ``served_on``: a
# model on the OpenAI API is not thereby on the ChatGPT plan).
def route_models(route_id: str) -> list[str]:
    if route_id == "local":
        # The models the person named for their own server in Settings (recorded nowhere
        # in the capability registry: they are theirs).
        from harness.providers import local_models

        return local_models.refs()
    from harness.catalog import capabilities

    return capabilities.models_on(route_id)


# Every model on every offered connection for a profile, each with its availability,
# for the pickers, in ``pick_order``. Restricted and unsupported connections are left
# out. Not a recommendation: nothing is preselected.
options = _RULES.options


# A choice's sort key in every model picker: subscription before API, eligible before
# unavailable, never-workable last, then the connection's place in the Model
# providers page's order (the catalogue's order kept by the stable sort).
pick_rank = _RULES.pick_rank


# ``choices`` in picker order, as a new list.
pick_order = _RULES.pick_order
