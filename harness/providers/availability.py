# harness/providers/availability.py
# Purpose: Judges whether a model on a connection is Available or Unavailable for a role, and which chain entry an agent uses.
# Used by: harness.agents (chain, spec), harness.providers (accounts, connections, quota), harness.catalog.capabilities,
#   harness.cli, harness.runtime (agent_profiles, recommend),
#   harness.subscription.continuation, harness.ui.server, harness.workflow (agents, connection_problems,
#   resolve, v4).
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
from harness.runtime.language import kept, shown
from harness.ui.words import SaidStr, saying, saying_text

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


# The first sentence of a longer explanation, capitalised and ending with a full stop. One
# kept with its saying (language.kept) keeps it when the first sentence is all of it, or all
# of it without its closing "{reading}" (accounts.limit_reason), so the page says it in the
# person's language (language.shown).
def _short(text: str) -> str:
    t = " ".join((text or "").split())
    cut = t.split(". ")[0].rstrip(".")
    out = (cut[:1].upper() + cut[1:] + ".") if cut else ""
    say = getattr(text, "say", None)
    if out and isinstance(say, dict) and isinstance(say.get("v"), dict):
        for s in (say, {**say, "v": {**say["v"], "reading": ""}} if "reading" in say["v"]
                  else None):
            if s is not None and " ".join(saying_text(s, english=True).split()) == out:
                return kept(s)
    return out


# Why a model cannot take a role: the role's name, what it needs, and that this model
# does not offer it. Only said where a role is chosen. Kept as its English with its saying
# (language.kept): models and a workflow's resolve read the English; the page says it in the
# person's language (language.shown).
def _lacks(profile: str, lacking: list[str]) -> str:
    from harness.runtime.agent_profiles import BY_ID

    d = BY_ID.get(profile)
    said = [WORDS_SAID.get(c) or c for c in lacking]
    what = said[0]
    for w in said[1:]:
        what = saying("{a} and {b}", a=what, b=w)
    plural = len(lacking) > 1 or lacking[0] == "tool_calls"
    if d is None:
        return kept(saying("This role needs {what}; this model does not offer them.", what=what)
                    if plural else
                    saying("This role needs {what}; this model does not offer it.", what=what))
    return kept(saying("{role} needs {what}; this model does not offer them.", role=d.name,
                       what=what) if plural else
                saying("{role} needs {what}; this model does not offer it.", role=d.name,
                       what=what))


# An ``of`` answer: available, state word, kind, reason (only when unavailable), and
# ``limit`` (``accounts.limit_state``) when one stands or one attempt is allowed.
def _result(available: bool, kind: str = "", reason: str = "", limit: dict | None = None) -> dict:
    return {"available": available, "state": "Available" if available else "Unavailable",
            "kind": kind or ("available" if available else "unavailable"),
            "reason": "" if available else reason, **({"limit": limit} if limit else {})}


# The runtime each subscription connection runs its models in, by the
# declaration in config/toolchains.yaml, and its name as a reason says it.
RUNTIMES = {a.id: (a.toolchain, a.runtime_name) for a in providers.registry().values()
            if a.toolchain}


# A dotted version as a tuple of ints (non-digits dropped), for comparing.
def _version(v: str) -> tuple[int, ...]:
    out = []
    for part in str(v or "").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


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


# An ISO date as "14 Oct 2026"; unchanged when it is not one.
def _day(text: str) -> str:
    import datetime as _dt

    try:
        d = _dt.date.fromisoformat(str(text))
    except ValueError:
        return str(text)
    return f"{d.day} {d.strftime('%b')} {d.year}"


# What the catalogue's documented facts say against ``model`` on ``route_id``:
# ``retired`` (the provider retires it on this connection, or ``*`` everywhere, from
# that UTC day; an unreadable day counts as retired) or ``runtime_version`` (the
# oldest runtime the provider documents for it is newer than the pinned one).
# Returns: (kind, reason), or None. Nothing is sent.
def catalogue_refusal(route_id: str, model: str, today=None) -> tuple[str, str] | None:
    import datetime as _dt

    from harness.catalog.enforcement import model_info

    info = model_info(model)
    a = providers.adapter(route_id)
    retired = info.get("retired") if isinstance(info.get("retired"), dict) else {}
    day = retired.get(route_id) or retired.get("*")
    if day:
        # The provider's day, in UTC: retired from the start of that day.
        today = today or _dt.datetime.now(_dt.UTC).date()
        try:
            gone = _dt.date.fromisoformat(str(day)) <= today
        except ValueError:
            gone = True     # a retirement without a readable day: retired
        if gone:
            if a is not None and "*" not in retired:
                return "retired", kept(saying("The provider retired this model from {name} on "
                                              "{day}.", name=a.name, day=_day(day)))
            return "retired", kept(saying("The provider retired this model on {day}.",
                                          day=_day(day)))
    need = (info.get("runtime_min") or {}).get(route_id) if isinstance(
        info.get("runtime_min"), dict) else None
    have = pinned_runtime(route_id)
    if need and have and _version(have) < _version(need):
        name = RUNTIMES[route_id][1]
        return "runtime_version", kept(saying("This model needs {name} {need} or later; Haskap "
                                              "runs {name} {have}.", name=name, need=need,
                                              have=have))
    return None


# How a reason names a connection's membership plan, and who documents its tiers.
PLAN_NAMES = {"kimi-code": ("Kimi Code", "Kimi"), "chatgpt": ("ChatGPT", "OpenAI"),
              "claude-code": ("Claude", "Anthropic"), "glm-coding": ("GLM Coding", "Z.ai"),
              "copilot": ("GitHub Copilot", "GitHub")}


# ``(ladder, rank)`` of an account's recorded tier among the tiers the catalogue
# records for the connection (``models.yaml`` ``plans``): the one tier name found in
# ``level`` as a whole word, case-insensitively. None when none or more than one is
# found (the tier is then unknown).
def plan_tier(route_id: str, level: str) -> tuple[str, int] | None:
    import re

    from harness.catalog.enforcement import plan_ladders

    # Latin words apart from other letters, so a tier word run together with Chinese ("Plus会员")
    # is still that tier; Kimi's Chinese pages name the tiers in the Latin words themselves.
    words = {w.lower() for w in re.findall(r"[A-Za-z]+|[^\W\dA-Za-z_]+", level or "")}
    found = [(ladder, i) for ladder, names in plan_ladders(route_id).items()
             for i, n in enumerate(names) if n.lower() in words]
    return found[0] if len(found) == 1 else None


# Why the account's tier ``level`` does not include ``model`` on ``route_id``, by the
# lowest tier the provider documents for it (``plan_min``). "" when it does, or when
# that cannot be told (no tier recorded for the model, or an unknown tier name): never
# Unavailable on a guess.
def plan_refusal(route_id: str, model: str, level: str) -> str:
    from harness.catalog.enforcement import model_info, plan_ladders

    need = (model_info(model).get("plan_min") or {}).get(route_id)
    tier = plan_tier(route_id, level) if isinstance(need, dict) and need else None
    if tier is None:
        return ""
    ladder, rank = tier
    names = [n.lower() for n in plan_ladders(route_id).get(ladder, [])]
    least = str(need.get(ladder) or "")
    if least.lower() not in names or rank >= names.index(least.lower()):
        return ""
    plan, who = PLAN_NAMES.get(route_id, (getattr(providers.adapter(route_id), "name", route_id),
                                         "The provider"))
    other = [saying("{tier} on {ladder} plans", tier=need[k], ladder=k)
             for k in sorted(need) if k != ladder and need[k]]
    if other:
        return kept(saying("Not included in your {plan} plan ({level}). {who} documents it for "
                           "{least} and above ({other}).", plan=plan, level=level, who=who,
                           least=least, other=_joined(other)))
    return kept(saying("Not included in your {plan} plan ({level}). {who} documents it for "
                       "{least} and above.", plan=plan, level=level, who=who, least=least))


# Returns: sayings as one saying, said one after another with "; " between them.
def _joined(sayings: list[dict]) -> dict:
    out = sayings[0]
    for s in sayings[1:]:
        out = saying("{a}; {b}", a=out, b=s)
    return out


# The context window ``model`` has on ``route_id`` for tier ``level`` where the
# provider documents it by tier (``plan_context``), else None. No tier known yet gets
# the smallest documented window, never the largest. A tier the provider names that
# is on no ladder (a new one: Kimi added Max and Ultra above Pro) gets None, as the
# model's own window: it may be above every documented tier, so it is never held to
# a lower tier's window or refused for one.
def plan_context(route_id: str, model: str, level: str) -> int | None:
    from harness.catalog.enforcement import model_info, plan_ladders

    table = (model_info(model).get("plan_context") or {}).get(route_id)
    if not isinstance(table, dict) or not table:
        return None
    sizes = [int(v) for steps in table.values() if isinstance(steps, dict)
             for v in steps.values() if isinstance(v, int)]
    if not sizes:
        return None
    tier = plan_tier(route_id, level) if level else None
    if tier is None:
        return None if str(level or "").strip() else min(sizes)
    ladder, rank = tier
    names = [n.lower() for n in plan_ladders(route_id).get(ladder, [])]
    got = None
    for name, size in (table.get(ladder) or {}).items():
        at = names.index(str(name).lower()) if str(name).lower() in names else None
        if at is not None and at <= rank and isinstance(size, int) and (got is None or at >= got[0]):
            got = (at, size)
    return got[1] if got else min(sizes)


# The plans the pinned Codex's own catalogue lists for each ChatGPT plan model
# (codex_runtime.plan_lists), read once per Codex version; {} when it cannot be read.
def codex_plans() -> dict[str, list[str]]:
    import contextlib

    with contextlib.suppress(Exception):
        from harness.paths import codex_home
        from harness.subscription import codex_runtime

        return codex_runtime.plan_lists(codex_home() / "models")
    return {}


# The personal ChatGPT plans, as Codex names them: the ones a sign-in whose plan is not known
# may be on (models.yaml plans.chatgpt.personal).
def _chatgpt_personal() -> list[str]:
    from harness.catalog.enforcement import plan_ladders

    return [n.lower() for n in plan_ladders("chatgpt").get("personal", [])]


# Why ChatGPT plan ``level`` (a plan type, as Codex or the person's choice names it) does not
# include ``model``, by the plans Codex's own catalogue lists for it (``plans``: codex_plans);
# when ``level`` is "", why it cannot be counted on until the plan is known (some personal plan
# is not listed for it). "" when it is listed, or Codex lists nothing for it.
def codex_plan_refusal(model: str, level: str, plans: dict | None = None) -> str:
    from harness.catalog.enforcement import model_info
    from harness.providers import plan_names

    plans = codex_plans() if plans is None else plans
    slug = providers.split(model)[1] or model
    listed = plans.get(slug)
    if not listed:
        return ""
    name = str(model_info(model).get("name") or slug)
    lvl = str(level or "").strip().lower()
    if lvl:
        # Codex reads "hc" as Enterprise and "education" as Edu (plan_names.CHATGPT_TIERS).
        same = {lvl, {"hc": "enterprise", "enterprise": "hc", "education": "edu",
                      "edu": "education"}.get(lvl, lvl)}
        if same & set(listed):
            return ""
        if not same & {p for ps in plans.values() for p in ps}:
            # A plan word Codex's catalogue names for no model: a plan Haskap cannot place,
            # never taken as one without the model (plan_names: an unknown tier refuses nothing).
            return ""
        plan = plan_names.plan("chatgpt", {"tier": lvl})["name"]
        return kept(saying("Not included in your {plan} plan: Codex lists {name} for other "
                           "plans only.", plan=plan, name=name))
    missing = [p for p in _chatgpt_personal() if p not in listed]
    if not missing:
        return ""
    words = ", ".join(plan_names.plan("chatgpt", {"tier": p})["name"] for p in missing)
    return kept(saying("Codex does not list {name} for {plans}; your ChatGPT plan is not known. "
                       "Choose it on the connection's card.", name=name, plans=words))


# Why ``model`` cannot be counted on while the account's tier is not known: the
# provider documents it (``plan_min``) only from a tier above the connection's entry
# tier, so it is never assumed entitled. "" when every tier has it or no tiers are
# recorded.
def tier_needed(route_id: str, model: str) -> str:
    from harness.catalog.enforcement import model_info, plan_entry, plan_ladders

    need = (model_info(model).get("plan_min") or {}).get(route_id)
    ladders = plan_ladders(route_id)
    if not isinstance(need, dict) or not need or not ladders:
        return ""
    entry = {k: v.lower() for k, v in plan_entry(route_id).items()}

    # Whether the model's minimum on ``ladder`` is above that ladder's entry tier.
    def above_entry(ladder: str, names: list[str]) -> bool:
        low = [n.lower() for n in names]
        want = str(need.get(ladder) or "").lower()
        if want not in low:
            return False
        floor = low.index(entry[ladder]) if entry.get(ladder) in low else 0
        return low.index(want) > floor

    if not any(above_entry(k, names) for k, names in ladders.items()):
        return ""
    plan, _ = PLAN_NAMES.get(route_id, (getattr(providers.adapter(route_id), "name", route_id),
                                       "The provider"))
    least = " or ".join(f"{need[k]}" for k in sorted(need) if need[k])
    return kept(saying("Needs the {least} plan or above; your {plan} plan is not known. Choose "
                       "it on the connection's card.", least=least, plan=plan))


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
    from harness.catalog.enforcement import known_models, model_info
    from harness.runtime.agent_profiles import BY_ID

    route_id = str((selection or {}).get("route") or "")
    model = str((selection or {}).get("model") or "")
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    route = rts.get(route_id)
    if route is None:
        return _result(False, "route_mismatch", kept(saying("That connection does not exist.")))
    if route.state == "unsupported":
        # A connection Haskap no longer supports (none at present): a saved
        # choice of it stays saved, says this, and is never used or replaced.
        return _result(False, "unsupported", route.reason)
    if route.state == "restricted":
        # The provider's rules do not let Haskap use it (route_policy): never
        # eligible, whatever is connected or saved.
        return _result(False, "restricted", route.reason)
    head, _ = providers.split(model)
    if model not in known_models():
        return _result(False, "unknown_model", kept(saying("Haskap has no record of this model.")))
    from harness.catalog import capabilities

    if route.adapter.serves != head or capabilities.capability(route_id, model) is None:
        return _result(False, "route_mismatch",
                       kept(saying("{name} does not serve this model.", name=route.adapter.name)))
    from harness.providers import client_models

    # A model the connection's own client (or provider) lists for this account is available
    # there: no list of Haskap's second-guesses it (client_models).
    listed = client_models.listed(route_id, model)
    if not listed and (refusal := catalogue_refusal(route_id, model)):
        # What the provider documents for the model on this connection: retired
        # there, or newer than the runtime Haskap pins for it.
        return _result(False, *refusal)
    caps = set(model_info(model).get("caps") or ())
    lacking = [c for c in needs if c != "text" and c not in caps]
    if lacking:
        return _result(False, "capability", _lacks(profile, lacking))
    d = BY_ID.get(profile)
    if d is not None and (why := (route.refused_modes or {}).get(d.mode)):
        # The provider's rules do not allow the connection run this way
        # (a mode the capability registry marks not eligible): restricted for
        # this profile, as route_policy refuses it at dispatch.
        return _result(False, "restricted", why)
    if route_id == "claude-code":
        from harness.subscription.claude_runtime import _claude_tier, credit_billed

        tier = _claude_tier()
        if credit_billed(model, tier):
            # code.claude.com/docs/en/model-config: Fable "can bill to usage credits" by
            # plan and seat, and with -p "Claude Code bills it without asking"; Max, Ultra
            # and premium seats include it in the plan (claude_runtime.FABLE_INCLUDED).
            plan = saying("Your Claude plan ({tier})", tier=tier.title()) if tier else \
                saying("Your Claude plan")
            if any(w in tier.lower() for w in ("team", "enterprise")):
                # Claude Code reports the plan but not the seat: a premium seat includes
                # Fable, a standard one pays for it with usage credits.
                return _result(False, "credit_billed", kept(saying(
                    "{plan} includes this model on premium seats only, and Claude Code does not "
                    "report the seat; on a standard seat it would spend usage credits without "
                    "asking, so Haskap does not use it there.", plan=plan)))
            return _result(False, "credit_billed", kept(saying(
                "{plan} pays for this model with usage credits, and Claude Code would spend them "
                "without asking, so Haskap does not use it there; Max and Ultra include it.",
                plan=plan)))
    if not listed and route.offered is not None and providers.split(model)[1] not in route.offered:
        return _result(False, "not_offered", kept(saying(
            "{name} does not list this model for your account.", name=route.adapter.name)))
    if route.state == "limited":
        return _result(False, "limited", _short(route.reason)
                       or kept(saying("At a usage limit.")), route.limit)
    if not route.usable:
        kind = route.state if route.state in NEEDS_CONNECTION else "not_connected"
        return _result(False, kind, _short(route.reason)
                       or kept(saying("Connect {name}.", name=route.adapter.name)))
    # An API key's provider refused this model only (``api_limits``: a model the
    # account is not given, a rate limit that named it): the key's other models
    # are untouched.
    ml = (route.model_limits or {}).get(providers.split(model)[1])
    if ml and ml.get("problem") == "tier" and ml.get("limited"):
        # The provider documents this model for some tiers only, and the
        # account's tier is not known: never assumed entitled. The person chooses
        # the plan on the card (or a metadata read reports it).
        return _result(False, "tier_unknown", ml.get("reason") or kept(saying(
            "Choose your plan on the connection's card.")),
            {k: v for k, v in ml.items() if k != "reason"})
    if ml and ml.get("problem") == "plan" and ml.get("limited"):
        # The account's plan does not include this model: the tier the
        # provider documents for it is above the account's, or the provider
        # refused it for this account (``accounts.plan_limits``). A saved
        # choice of it stays saved, never eligible, until that changes.
        return _result(False, "not_in_plan",
                       ml.get("reason") or kept(saying("Not included in your plan.")),
                       {k: v for k, v in ml.items() if k != "reason"})
    if ml and ml.get("limited"):
        return _result(False, "limited",
                       _short(ml.get("reason") or "") or kept(saying("At a usage limit.")),
                       {k: v for k, v in ml.items() if k != "reason"})
    # The context window this account has for the model: as the connection's own
    # client reported it for the account (capabilities.limits), else where the
    # provider documents it by tier (Kimi Code's k3: 256K on Plus, 1M on Pro);
    # a choice that needs more (``min_context``) cannot use it.
    ctx = None
    cap = capabilities.capability(route_id, model)
    if cap is not None and cap.limit_source.get("context") == capabilities.FROM_CLIENT:
        ctx = cap.context
    elif route_id in (model_info(model).get("plan_context") or {}):
        from harness.providers import accounts

        ctx = plan_context(route_id, model, accounts.plan_level(route_id))
    want = (selection or {}).get("min_context")
    if ctx is not None and isinstance(want, int) and want > ctx:
        told = cap is not None and cap.limit_source.get("context") == capabilities.FROM_CLIENT
        said = (saying("{who} reports a {n}K-token context for this model on your account; this "
                       "needs {want}K.", who=cap.reported_by, n=ctx // 1024, want=want // 1024)
                if told and cap.reported_by else
                saying("Your plan gives this model a {n}K-token context; this needs {want}K.",
                       n=ctx // 1024, want=want // 1024))
        return {**_result(False, "context_limited", kept(said)), "context": ctx}
    out = _result(True, limit=route.limit or (
        {k: v for k, v in ml.items() if k != "reason"} if ml else None))
    return {**out, "context": ctx} if ctx is not None else out


# A connection's own Available or Unavailable, as its card says it and as every agent
# entry on it is judged first: usable now (``ready``), else one short reason.
# Whether the connection is made is a detail of the card, never this status.
def connection_status(route) -> dict:
    if route.state == "ready":
        return {"available": True, "state": "Available", "kind": "available", "reason": ""}
    if route.state in ("restricted", "unsupported"):
        return {"available": False, "state": "Unavailable", "kind": route.state,
                "reason": route.reason}
    if route.disconnected:
        why = kept(saying("Disconnected."))
    elif route.state == "not_connected":
        why = kept(saying("Not connected."))
    elif route.state == "not_permitted":
        why = kept(saying("Turned off."))
    else:
        why = _short(_here(route.reason)) or kept(saying("Unavailable."))
    kind = route.state if route.state in NEEDS_CONNECTION | {"limited"} else "not_connected"
    return {"available": False, "state": "Unavailable", "kind": kind, "reason": why}


# A reason without its pointer to the Model providers page (said on that page). One kept
# with its saying (language.kept) that has no such pointer is kept as it is.
def _here(text: str) -> str:
    t = " ".join((text or "").split())
    for tail in ("; connect it again in Settings, Models", " in Settings, Models"):
        t = t.replace(tail, "")
    return text if t == text else t


# ------------------------------------------------------------------ an agent's status
#
# The one routing decision. Every place that says whether an agent can run and
# on what (the Agent profiles overview and editor, Haskap's line and
# its turns, the setup tree and its Start problems) asks ``agent_status``; a
# run's own moves along a chain (``harness.agents.chain.evaluate``) apply the
# same checks entry by entry, and tests/providers/test_availability_routing.py holds the
# two to the same answer for the same records.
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


REVIEWER_PROFILES = frozenset({"reviewer-security", "reviewer-architecture", "lead-reviewer",
                               "reviewer-helper", "evaluator"})
KIND_WORD = {"subscription": "Subscription", "api": "API"}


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
    # What this agent's work needs of each entry, where it is known: web
    # search the run requires of it (``search_params``: the run's parameters,
    # which say how it may search), the context the task needs now in tokens
    # (``need_tokens``), and the model families it may not be (a reviewer's:
    # the families that wrote the candidate it reviews).
    search_required: bool = False
    search_params: dict | None = None
    need_tokens: int | None = None
    avoid_families: frozenset = frozenset()


# An entry's model family: the capability registry's for its connection (GLM on the
# GLM Coding Plan is ``zai``, Kimi Code's aliases ``moonshot``), else what the model's
# name says.
def entry_family(route_id: str, model: str) -> str:
    from harness.catalog import capabilities

    fam = capabilities.family_of(route_id) if route_id else ""
    if fam:
        return fam
    from harness.review.families import model_family

    return model_family(model)


# The one per-entry check, asked before any request by the pages and the run's setup
# (``agent_status``) and by a run moving along a chain (``chain.evaluate``). In order:
# ``of`` (connection, model, role, mode, limits), the caller's ``veto``, spending (the
# dispatch decision: a paid entry behind the primary, or any paid entry of a run, needs the
# approved allowance),
# web search the run requires, the context the task needs, family independence.
# Inputs: ``row`` is ``of``'s answer when the caller has it.
# Returns: {"ok", "check" (the refusing rule, "" when none), "kind", "reason",
#   "billing", "family", "pending" ("spending" for a paid backup whose approval is
#   still to be asked)}, with ``limit`` and ``context`` from ``of``.
def entry_check(sel: dict, index: int, *, profile: str = "", needs=None, rts=None,
                ctx: Context | None = None, row: dict | None = None) -> dict:
    from harness.runtime.agent_profiles import BY_ID

    ctx = ctx or Context()
    d = BY_ID.get(profile)
    needs = tuple(needs if needs is not None else (d.needs if d is not None else ("tool_calls",)))
    route_id = str((sel or {}).get("route") or "")
    model = str((sel or {}).get("model") or "")
    if row is None:
        if rts is None:
            from harness.providers import accounts

            rts = accounts.routes()
        row = of(sel, needs, profile=profile, rts=rts)
    ad = providers.adapter(route_id)
    billing = ad.route if ad is not None else ""
    out = {"ok": bool(row.get("available")), "check": "", "kind": row.get("kind") or "",
           "reason": row.get("reason") or "", "billing": billing,
           "family": entry_family(route_id, model), "pending": "",
           **({"limit": row["limit"]} if row.get("limit") else {}),
           **({"context": row["context"]} if row.get("context") else {})}

    # Marks the result refused by ``check`` with ``kind`` and ``reason``.
    def refuse(check: str, kind: str, reason: str) -> dict:
        out.update(ok=False, check=check, kind=kind, reason=reason)
        return out

    if not out["ok"]:
        out["check"] = ("capability" if out["kind"] in INCOMPATIBLE else
                        "permitted" if out["kind"] == "not_permitted" else "availability")
        return out
    if index in ctx.veto:
        return refuse("veto", "refused", str(ctx.veto[index]))
    if why := spending_refusal(route_id, index, ctx.allowance, where=ctx.where):
        return refuse("spending", "spending", why)
    if billing == providers.API and index > 0 and ctx.allowance is None:
        out["pending"] = "spending"
    if ctx.search_required:
        from harness.providers.search import routes as search_routes

        if why := search_routes.entry_refusal(ctx.search_params or {}, route_id, model, rts=rts):
            return refuse("search", "search", kept(saying(
                "This task needs web search, and this model cannot search here: {why}.",
                why=why.rstrip("."))))
    if ctx.need_tokens:
        from harness.catalog import capabilities

        window = capabilities.window(route_id, model)
        if window and ctx.need_tokens > window:
            return refuse("context", "context_limited", kept(saying(
                "The task needs about {need}K tokens of context; this model has {have}K here.",
                need=ctx.need_tokens // 1000, have=window // 1000)))
    if out["family"] and out["family"] in ctx.avoid_families:
        return refuse("independence", "independence", kept(saying(
            "{family} wrote part of this candidate, so it cannot review it.",
            family=out["family"])))
    return out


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
def entry_label(sel: dict, *, kind_word: bool = True) -> str:
    a = providers.adapter(str(sel.get("route") or ""))
    out = f"{_model_name(str(sel.get('model') or ''))} · {a.name if a else sel.get('route')}"
    if kind_word and a is not None:
        out += f" ({KIND_WORD.get(a.route, a.route)})"
    return out


# The model's catalogue name, or its id.
def _model_name(ref: str) -> str:
    try:
        from harness.catalog.enforcement import model_info

        return str(model_info(ref).get("name") or ref.split("/", 1)[-1])
    except Exception:  # noqa: BLE001 - a label, not a dependency
        return ref.split("/", 1)[-1]


# A reason as a lower-case clause ("turned off", "not connected").
def _brief(reason: str, kind: str) -> str:
    if kind == "not_permitted":
        return "turned off"
    t = _here(reason).strip().rstrip(".")
    return (t[:1].lower() + t[1:]) if t and not t[:2].isupper() else t or "unavailable"


# Returns: english (as it has always been written) keeping ``said`` as its saying (a
#   harness.ui.words.SaidStr): for a sentence whose words in English are worked out from
#   another (a reason made a lower-case clause), what a model or a test reads stays that
#   English, and the page says ``said`` in the person's language (language.shown).
def _kept_as(english: str, said: dict) -> str:
    out = SaidStr(english)
    out.say = said
    return out


# Returns: The primary entry's note ("Primary: <label> is unavailable: <why>"), kept with its
#   saying: in the person's language the reason is said whole (its own saying when it has one).
def _primary_note(p: dict) -> str:
    english = f"Primary: {p['label']} is unavailable: {_brief(p['reason'], p['kind'])}"
    if p["kind"] == "not_permitted":
        return kept(saying("Primary: {label} is unavailable: turned off", label=p["label"]))
    why = _here(p["reason"])
    return _kept_as(english, saying("Primary: {label} is unavailable. {why}", label=p["label"],
                                    why=getattr(why, "say", None) or (
                                        str(why).strip() or saying("Unavailable."))))


# Returns: page form of value: each text in it kept with its saying (language.kept) in the
#   person's language (language.shown), in dicts, lists and tuples all the way down; anything
#   else as it is. For a route's answer to the page, never for what a model reads.
def page_form(value):
    if isinstance(value, dict):
        return {k: page_form(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [page_form(v) for v in value]
    if isinstance(getattr(value, "say", None), dict):
        return shown(value)
    return value


# A connection's short name in a sentence: "Claude", "ChatGPT", "GLM Coding Plan".
def _who(route: str) -> str:
    a = providers.adapter(route)
    name = a.name if a is not None else route
    for tail in (" subscription", " plan"):
        if name.endswith(tail):
            return name[: -len(tail)]
    return name


# Why a conversation runs on a backup and on which model, in one plain sentence for the
# composer: "Claude isn't connected, so this uses GPT-6.1 Sol." ``primary`` and ``used``
# are ``agent_status`` entries (the first, and the one chosen).
# Kept as its English with its saying (language.kept): the page says it in the person's
# language (language.shown).
def fallback_note(primary: dict, used: dict) -> str:
    who = _who(primary.get("route") or "")
    model = used.get("name") or saying("a backup model")
    kind = primary.get("kind")
    if kind in ("not_connected", "rejected", "other_method"):
        said = saying("{who} isn't connected, so this uses {model}.", who=who, model=model)
    elif kind == "expired":
        said = saying("{who}'s sign-in has ended, so this uses {model}.", who=who, model=model)
    elif kind == "not_installed":
        said = saying("{who} isn't installed, so this uses {model}.", who=who, model=model)
    elif kind == "not_permitted":
        said = saying("{who} is turned off, so this uses {model}.", who=who, model=model)
    elif kind == "limited":
        said = saying("{who} is at its usage limit, so this uses {model}.", who=who, model=model)
    else:
        said = saying("{who} can't be used now, so this uses {model}.",
                      who=primary.get("name") or who, model=model)
    return kept(said)


# Returns: An entry of an agent's list as a saying ("Builder’s backup 1", "this agent’s
#   primary"): its agent's label (or "this agent") and its slot (``index``: 0 the primary).
def _slot_of(agent_label: str, index: int) -> dict:
    if agent_label:
        return (saying("{agent}’s primary", agent=agent_label) if index == 0 else
                saying("{agent}’s backup {n}", agent=agent_label, n=index))
    return (saying("this agent’s primary") if index == 0 else
            saying("this agent’s backup {n}", n=index))


# A model family as the setup page names it.
_FAMILY_WORDS = {"anthropic": "Anthropic", "openai": "OpenAI", "zai": "Z.ai GLM", "moonshot": "Kimi",
                 "deepseek": "DeepSeek", "qwen": "Qwen"}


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
    from harness.runtime.agent_profiles import BY_ID

    ctx = context or Context()
    d = BY_ID.get(profile)
    needs = tuple(needs if needs is not None else (d.needs if d is not None else ("tool_calls",)))
    chain = [c for c in chain or [] if isinstance(c, dict) and c.get("model")]
    if rows is None or len(rows) != len(chain):
        if rts is None:
            from harness.providers import accounts

            rts = accounts.routes()
        rows = [of(sel, needs, profile=profile, rts=rts) for sel in chain]
    entries: list[dict] = []
    for i, (sel, a) in enumerate(zip(chain, rows, strict=True)):
        ad = providers.adapter(str(sel.get("route") or ""))
        r = entry_check(sel, i, profile=profile, needs=needs, rts=rts, ctx=ctx, row=a)
        entries.append({
            "slot": "primary" if i == 0 else f"backup {i}", "route": str(sel.get("route") or ""),
            "model": str(sel.get("model") or ""), "name": _model_name(str(sel.get("model") or "")),
            "route_name": ad.name if ad is not None else str(sel.get("route") or ""),
            "route_kind": r["billing"], "label": entry_label(sel), "available": r["ok"],
            "kind": r["kind"], "reason": r["reason"], "check": r["check"],
            "pending": r["pending"], **({"limit": r["limit"]} if r.get("limit") else {})})
    from harness.runtime.agent_profiles import reviewer_profile

    # A custom agent judges as the reviewer profile it runs as.
    reviewer = ctx.reviewer or reviewer_profile(profile)
    per: list[dict] = []
    if reviewer and ctx.candidates is not None:
        fams = [entry_family(e["route"], e["model"]) for e in entries]
        for name, wrote in ctx.candidates:
            k = next((i for i, e in enumerate(entries) if e["available"] and fams[i] not in wrote),
                     None)
            per.append({"candidate": name, "index": k})
        for i, e in enumerate(entries):
            if e["available"] and ctx.candidates and all(fams[i] in w for _, w in ctx.candidates):
                e.update(available=False, check="independence", kind="independence",
                         reason=kept(saying("A {family} model wrote the candidate, so this one "
                                            "cannot review it.",
                                            family=_FAMILY_WORDS.get(fams[i], fams[i]))))
        if ctx.where != "run":
            # Before anything is written the builders' families are planned, not
            # authors: said as independence from them, and who reviews instead.
            for i, e in enumerate(entries):
                if e["kind"] == "independence" and e["check"] == "independence":
                    fam = _FAMILY_WORDS.get(fams[i], fams[i])
                    # The agents that bring this family to a candidate (a
                    # helper as much as its lead), each named with it.
                    names: list[str] = []
                    for n, w in ctx.candidates:
                        if fams[i] in w:
                            for who in (ctx.authors.get(n) or {}).get(fams[i]) or [n]:
                                if who not in names:
                                    names.append(who)
                    who = (names[0] if len(names) == 1
                           else ", ".join(names[:-1]) + " and " + names[-1])
                    later = next((j for j in range(i + 1, len(entries))
                                  if entries[j]["available"]), None)
                    mine = _slot_of(ctx.agent_label, i)
                    v = {"who": who, "family": fam, "mine": mine}
                    one = len(names) == 1
                    e["reason"] = kept(
                        (saying("{who} ({family}) shares a model family with {mine}; backup "
                                "{n} will review.", n=later, **v) if one else
                         saying("{who} ({family}) share a model family with {mine}; backup {n} "
                                "will review.", n=later, **v)) if later else
                        (saying("{who} ({family}) shares a model family with {mine}; no other "
                                "model in its list can review.", **v) if one else
                         saying("{who} ({family}) share a model family with {mine}; no other "
                                "model in its list can review.", **v)))
        idx = per[0]["index"] if per and all(p["index"] is not None for p in per) else (
            None if per else next((i for i, e in enumerate(entries) if e["available"]), None))
    else:
        idx = next((i for i, e in enumerate(entries) if e["available"]), None)
    for e in entries:
        e["state"] = "Available" if e["available"] else "Unavailable"
    out: dict = {"available": idx is not None, "state": "Available" if idx is not None else
                 "Unavailable", "index": idx, "slot": None, "route": None, "model": None,
                 "entries": entries, "note": "", "primary_note": "", "fallback_note": "",
                 "caveat": "",
                 "independence": "", "reason": "", "per_candidate": per}
    # (Its sentences are kept as their English with their saying, language.kept: models, a
    # workflow's resolve and the tests read the English; the page says them in the person's
    # language, page_form.)
    if entries and not entries[0]["available"]:
        out["primary_note"] = _primary_note(entries[0])
    if reviewer and ctx.candidates is None and entries:
        out["independence"] = kept(saying("Independence from the models that build the change "
                                          "is checked at Start."))
    if idx is None:
        if not entries:
            out["reason"] = kept(saying("No model is chosen."))
        elif all(e["kind"] == "not_permitted" for e in entries):
            out["reason"] = kept(saying("Every connection in its list is turned off.")
                                 if len(entries) > 1 else
                                 saying("Its connection is turned off."))
        elif per and any(p["index"] is None for p in per):
            lost = [p["candidate"] for p in per if p["index"] is None]
            out["reason"] = kept(saying("No model in its list is outside the families that "
                                        "wrote {names}.", names=" and ".join(lost)))
        elif len(entries) == 1:
            out["reason"] = (_short(_here(entries[0]["reason"]))
                             or kept(saying("It cannot be used now.")))
        else:
            out["reason"] = kept(saying("None of its choices can be used now."))
        out["summary"] = kept(saying("Unavailable: {reason}", reason=getattr(
            out["reason"], "say", None) or out["reason"]))
        return out
    e = entries[idx]
    out.update(slot=e["slot"], route=e["route"], model=e["model"])
    if idx > 0:
        out["note"] = kept(saying("Using backup {n}: {label}", n=idx, label=e["label"]))
        out["fallback_note"] = fallback_note(entries[0], e)
    if per and len({p["index"] for p in per}) > 1:
        out["note"] = kept(_joined([
            saying("Reviews {candidate} on its primary", candidate=p["candidate"])
            if p["index"] == 0 else
            saying("Reviews {candidate} on backup {n}: {label}", candidate=p["candidate"],
                   n=p["index"], label=entries[p["index"]]["label"])
            for p in per]))
    if e["pending"] == "spending":
        out["caveat"] = kept(saying("Backup {n} is a paid API route: it needs the run’s API "
                                    "spending limit.", n=idx))
    out["summary"] = (kept(saying("Available (backup {n} is a paid API route: it needs the run’s "
                                  "API spending limit)", n=idx)) if e["pending"] else
                      kept(saying("Available")))
    return out


# The entry an agent's saved chain would use now (``agent_status``), as
# ``view_of`` gives it, or None when no entry is eligible. A connection turned off only
# makes its entry ineligible; turned on again, its entry is used again at its place.
def effective(chain: list[dict], needs=None, *, profile: str = "", rts=None,
              rows: list[dict] | None = None, context: Context | None = None) -> dict | None:
    if not chain:
        return None
    st = agent_status(profile, chain, context, rts=rts, rows=rows, needs=needs)
    return view_of(st)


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


# A connection as a person names it (``troubleshooting.connection_of``, else the
# adapter's name or the id).
def _route_name(route_id) -> str:
    rid = str(route_id or "")
    try:
        from harness.ui.troubleshooting import connection_of

        return connection_of(rid)
    except Exception:  # noqa: BLE001 - a label, not a dependency
        a = providers.adapter(rid)
        return a.name if a is not None else rid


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
def options(profile_id: str, rts=None) -> list[dict]:
    from harness.catalog import pinned

    # One catalogue read for the whole listing (harness.catalog.pinned): each of() below
    # would otherwise read the profile files and the custom-agent store again.
    with pinned():
        return _options(profile_id, rts)


# options() under the catalogue pin.
def _options(profile_id: str, rts=None) -> list[dict]:
    from harness.catalog.enforcement import model_info
    from harness.runtime.agent_profiles import BY_ID

    d = BY_ID[profile_id]
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    out = []
    for route in rts.values():
        if route.state in ("restricted", "unsupported"):
            # Not offered: the provider's rules do not let Haskap use it
            # (route_policy), or Haskap no longer supports it (none at present).
            # A saved entry on it stays saved, and says why.
            continue
        for ref in route_models(route.adapter.id):
            sel = {"route": route.adapter.id, "model": ref}
            a = of(sel, d.needs, profile=profile_id, rts=rts)
            out.append({**sel, "name": model_info(ref).get("name") or ref,
                        "route_name": route.adapter.name, "route_kind": route.adapter.route,
                        "kind_label": KIND_WORD.get(route.adapter.route, route.adapter.route),
                        "family": providers.family_of(ref), **a,
                        "incompatible": a["kind"] in INCOMPATIBLE})
    return pick_order(out)


# The connections of each billing kind in the order the Model providers page
# lists them; a connection not named here follows its kind's named ones.
PICK_ROUTES = ("claude-code", "chatgpt", "kimi-code", "glm-coding", "copilot",
               "anthropic", "openai", "kimi", "glm")


# A choice's sort key in every model picker: subscription before API, eligible before
# unavailable, never-workable last, then the connection's place in ``PICK_ROUTES`` (the
# catalogue's order kept by the stable sort).
def pick_rank(o: dict) -> tuple:
    rid = str(o.get("route") or "")
    kind = o.get("route_kind") or getattr(providers.adapter(rid), "route", providers.API)
    return (kind != providers.SUBSCRIPTION, not o.get("available"),
            bool(o.get("incompatible", o.get("kind") in INCOMPATIBLE)),
            PICK_ROUTES.index(rid) if rid in PICK_ROUTES else len(PICK_ROUTES))


# ``choices`` in picker order, as a new list.
def pick_order(choices: list[dict]) -> list[dict]:
    return sorted(choices, key=pick_rank)
