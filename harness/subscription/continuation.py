# harness/subscription/continuation.py
# Purpose: A run paused at a plan limit or on a connection: its pause panel, recovery actions and the automatic resume scheduler.
# Used by: harness.ui (server, reader, context_view, run_graph, story, troubleshooting), harness.cli, harness.agents
#   (chain, sdk_stages), harness.record.resume_preview.
# The pause is a checkpoint (``harness.record.checkpoints``, kind ``plan_limit``)
# written beside the run with the failure as the provider described it, the reset time
# if given, the role, model and runtime thread, and the run's choice for what happens
# next; the run's work stays in its record, candidates, conversations and plan threads.
# How it continues is decided once (``checkpoints.continue_plan``) and applied by one
# resumed run, under the same lock and compare-and-set as a budget approval:
# automatically when the run was set to resume by itself and the provider said when
# the limit resets (``Scheduler``, in the UI server, with the intent in
# ``continuation.json`` so it survives a restart), or when a person chooses (Retry
# now, Try again, Wait for the reset, Approve more paid work, End and keep the work;
# ``recovery`` derives each from the paused agent's own chain, as it is now and as the
# run found it). A pause is a limit that will pass, or a connection that needs the
# person; never an application failure. Nothing here sends a request to find out
# whether a limit passed or a key works. Waiting uses none of the run's working-time
# allowance. A pause that needed the person (a refused key, an ended sign-in, a
# Disconnect) goes on only through an explicit Resume: the scheduler never resumes it
# (``due``). The resumed run is a new process that reads credentials and their
# connection generation as they are then; nothing of the paused run's own (its proxy,
# its keys, a plan thread opened before a Disconnect) is used again.

from __future__ import annotations

import contextlib
import fcntl
import json
import threading
import time
from pathlib import Path

from harness.record import checkpoints
from harness.record.jsonl import read_jsonl

INTENT = "continuation.json"
MARGIN_SECONDS = 60          # after the provider's reset time, before resuming
SCAN_SECONDS = 30


# The run's last recorded ``ticket_outcome`` status, or "".
def _latest_outcome(run_dir: Path) -> str:
    out = [e.get("status") for e in read_jsonl(Path(run_dir) / "audit.jsonl")
           if e.get("event") == "ticket_outcome"]
    return out[-1] if out else ""


# The run's latest checkpoint when it is a ``plan_limit`` pause, else None.
def checkpoint(run_dir: Path) -> dict | None:
    cp = checkpoints.latest(Path(run_dir))
    if cp is None or (cp.get("content") or {}).get("kind") != "plan_limit":
        return None
    return cp


# What happens next by itself: ``continuation.json`` when it was set for this
# checkpoint, else the run's own choice at setup.
# Returns: {"mode": "automatic" | "manual", "set_by", "at"}.
def intent(run_dir: Path, cp: dict | None = None) -> dict:
    cp = cp or checkpoint(run_dir) or {}
    c = cp.get("content") or {}
    try:
        saved = json.loads((Path(run_dir) / INTENT).read_text())
    except (OSError, ValueError):
        saved = {}
    if saved.get("checkpoint_id") == cp.get("checkpoint_id") and saved.get("mode") in (
            "automatic", "manual"):
        return {"mode": saved["mode"], "set_by": str(saved.get("by") or "you"), "at": saved.get("at")}
    return {"mode": "automatic" if c.get("on_limit") == "resume_automatically" else "manual",
            "set_by": "setup", "at": None}


# Records whether the paused run resumes by itself (``automatic``) or waits for a
# person (``manual``), in ``continuation.json`` (written through a temporary file).
# Returns: The new ``intent``.
# Errors: checkpoints.AuthorisationError for another mode, or a run not paused at a
#   plan limit.
def set_mode(run_dir: Path, mode: str, by: str = "you") -> dict:
    if mode not in ("automatic", "manual"):
        raise checkpoints.AuthorisationError("choose automatic or manual")
    cp = checkpoint(run_dir)
    if cp is None:
        raise checkpoints.AuthorisationError("this run is not paused at a plan limit")
    p = Path(run_dir) / INTENT
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"checkpoint_id": cp["checkpoint_id"], "mode": mode,
                               "at": time.time(), **({"by": by} if by != "you" else {})}))
    tmp.replace(p)
    return intent(run_dir, cp)


# The run's working time left in seconds, or None without a time allowance.
def _deadline_left(c: dict) -> float | None:
    d = c.get("deadline") or {}
    if not d.get("seconds"):
        return None
    return float(d["seconds"]) - float(d.get("used") or 0.0)


# The sign-in state of the subscription a run paused on, from local records: the
# ChatGPT sign-in, the GLM Coding Plan record, the Kimi sign-in, or for another route
# its connection state (``expired`` for a rejected key).
def account_state_of(provider: str) -> str:
    if provider in ("openai", "chatgpt"):
        from harness.subscription import store

        return store.public("openai")["auth_state"]
    if provider == "glm-coding":
        from harness.subscription import glm_coding

        return glm_coding.public()["auth_state"]
    if provider == "kimi-code-signin":
        from harness.subscription import kimi_signin

        return kimi_signin.public()["auth_state"]
    from harness.providers import accounts

    route = accounts.routes().get(provider)
    if route is None or not route.connected:
        return "not_connected"
    return "expired" if route.state == "rejected" else "connected"


# The failure kinds of a pause that is a connection's, not a limit's.
CONNECTION_KINDS = frozenset({"connection_ambiguous", "provider_outage"})


# Whether a run's last move to a pause (its last ``billing_transition`` to ``paused``)
# was a dropped connection or a failing service; audit records may be dicts or events.
def paused_on_connection(audit) -> bool:
    # A field of an audit record given as a dict or an event object.
    def get(e, k):
        return e.get(k) if isinstance(e, dict) else getattr(e, k, None)

    moves = [e for e in audit if (get(e, "event") or getattr(e, "EVENT", "")) == "billing_transition"
             and get(e, "billed_to") == "paused"]
    return bool(moves) and get(moves[-1], "reason") in CONNECTION_KINDS


# Whether a pause's checkpoint is a connection's, not a limit's: its ``reason`` says
# so, or (with no reason recorded) a single route's failure was a dropped connection
# or a failing service. Such a pause keeps the ``paused_limit`` status and the
# ``plan_limit`` kind every resume path reads.
def is_connection_pause(content: dict) -> bool:
    if content.get("reason"):
        return content.get("reason") == "connection"
    failure = content.get("failure") or {}
    return not content.get("chain") and failure.get("kind") in CONNECTION_KINDS


# Whether the scheduler should resume this run now, and why not.
# Returns: (True, "") only for a ``paused_limit`` run with an undecided plan-limit
#   checkpoint set to ``automatic``, not paused on search, credentials, an expired
#   sign-in or a connection, with a reset time (recorded, or from the chain's limit
#   records) passed by ``MARGIN_SECONDS``, working time left, and no start problem.
# Side effects: A start problem caused by a connection turned off switches the run to
#   ``manual`` (``set_mode``), so turning it on again resumes nothing by itself.
def due(run_dir: Path, now: float | None = None, account_state: str = "connected") -> tuple[bool, str]:
    now = now or time.time()
    at, why, c = _waits(run_dir, account_state)
    if at is None:
        return False, why
    left = _deadline_left(c)
    if left is not None and left <= 0:
        return False, "the run's time allowance is used up"
    if now < at:
        return False, "before the reset time"
    # What the run itself would refuse at its start is not started: a resume that
    # the team's connections cannot take would only leave a refused run behind.
    problems = resume_problems(run_dir)
    if problems:
        if _turned_off(run_dir):
            # Held up by a connection the person turned off: from now on the
            # run waits for an explicit Resume, so turning the connection on
            # again restores its eligibility without resuming any work.
            with contextlib.suppress(checkpoints.AuthorisationError, OSError):
                set_mode(Path(run_dir), "manual", by="turned_off")
            return False, "a connection in its team is turned off: resume it yourself"
        return False, "the team cannot start yet: " + problems[0]
    return True, ""


# When a paused_limit run resumes by itself: (its reset time plus MARGIN_SECONDS, "", the
# checkpoint's content) for an undecided plan-limit checkpoint set to automatic, not paused on
# search, credentials, an expired sign-in or a connection, with a reset time (recorded, or
# from the chain's limit records); else (None, why not, the content or {}).
def _waits(run_dir: Path, account_state: str = "connected") -> tuple[float | None, str, dict]:
    if _latest_outcome(run_dir) != "paused_limit":
        return None, "not paused at a plan limit", {}
    cp = checkpoint(run_dir)
    if cp is None:
        return None, "no plan-limit checkpoint", {}
    c = cp["content"]
    if checkpoints.state_of(Path(run_dir), cp["checkpoint_id"]) is not None:
        return None, "already decided", c
    if intent(run_dir, cp)["mode"] != "automatic":
        return None, "waiting for you", c
    failure = c.get("failure") or {}
    if c.get("reason") == "search":
        # Search the task needs was refused for the sign-in
        # (``plan_role.SearchPaused``): the person decides, never a timer.
        return None, "web search was refused: resume it yourself once a search route works", c
    if failure.get("kind") == "auth_expired":
        return None, "the sign-in must be renewed first", c
    if c.get("reason") == "credentials":
        # A connection that needed the person (refused, signed out, disconnected)
        # is never resumed by itself, even once it is connected again: only an
        # explicit Resume continues the run (``refusal_for``).
        return None, "a connection needed you: resume it yourself once it works", c
    if account_state in ("expired", "not_connected"):
        return None, "the account is not signed in", c
    if is_connection_pause(c):
        # A dropped connection (or a provider that stopped responding, or a
        # failing service) has no reset: nothing is waited for, and nothing
        # resumes by itself after the retries the call already made.
        return None, ("the connection dropped: this is not a usage limit, so there is no reset "
                      "to wait for; resume it yourself"), c
    reset = c.get("reset_at") or _route_reset(run_dir, cp, account_state)
    if not reset:
        return None, "the provider did not say when the limit resets", c
    return float(reset) + MARGIN_SECONDS, "", c


# When a run paused at a plan limit resumes by itself (_waits), as epoch seconds: a wait, not a
# decision of the person's; None when it waits for the person or cannot say.
def waits_until(run_dir: Path) -> float | None:
    try:
        return _waits(run_dir)[0]
    except Exception:  # noqa: BLE001 - unknown is said as waiting for you
        return None


# The reset a paused agent's chain waits for where the refusal named none: the
# earliest reset kept in the limit records of the connections its chain stopped on at
# a limit or rate limit (passed or not, so a reset that has come is due).
def _route_reset(run_dir: Path, cp: dict, account_state: str) -> float | None:
    from harness.providers import accounts

    found = []
    with contextlib.suppress(Exception):
        audit = list(read_jsonl(Path(run_dir) / "audit.jsonl"))
        chain = pause_chain(run_dir, cp["content"].get("chain"), audit) or {}
        for row in chain.get("entries") or []:
            if row.get("outcome") != "failed" or row.get("kind") not in ("limit", "rate"):
                continue
            rec = accounts.limit_record(str(row.get("route") or "")) or {}
            reset = accounts._epoch(rec.get("reset_at"))
            if reset is not None and not rec.get("problem"):
                found.append(reset)
    return min(found) if found else None


# Whether a connection in the paused run's team is turned off now (False when the
# record cannot say).
def _turned_off(run_dir: Path) -> bool:
    params = _saved_params(run_dir)
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    try:
        from harness.providers import accounts
        from harness.workflow import agents as wa

        rts = accounts.routes()
        routes = {str(e.get("route") or "") for a in agents.values() for e in wa.chain_of(a)}
    except Exception:  # noqa: BLE001 - a record that cannot say holds nothing up here
        return False
    return any(r in rts and rts[r].state == "not_permitted" for r in routes)


# The run's saved definition parameters, or {}.
def _saved_params(run_dir: Path) -> dict:
    from harness.workflow import definition as wf

    saved = wf.load_saved(Path(run_dir))
    params = (saved or {}).get("parameters") if isinstance(saved, dict) else None
    return params if isinstance(params, dict) else {}


PROBLEM_WORDS = {
    "key_rejected": "key rejected", "signed_out": "signed out", "plan_expired": "plan expired",
    "not_connected": "not connected", "not_permitted": "turned off in Model providers",
    "not_installed": "its runtime is not installed", "other_method": "signed in another way",
    "refused": "the provider refused this account",
    "restricted": "its provider's rules do not allow this use", "limit": "usage limit",
    "balance": "balance used up", "rate": "rate limited",
    "outage": "the provider's service failed", "unsupported": "model not available here"}
# The connections a pause for a connection that needs the person was about, when each of them
# was turned off in Model providers: the chain's recorded entries (ChainExhausted entries) that
# a connection problem left are all "not_permitted". Their names as Model providers shows them
# (harness.ui.troubleshooting.connection_of); [] for any other cause.
def turned_off_of(entries: list | None) -> list[str]:
    from harness.agents import chain as chain_mod
    from harness.ui import troubleshooting as ts

    left = [e for e in entries or [] if isinstance(e, dict)
            and e.get("problem") in chain_mod.CONNECTION_PROBLEMS]
    if not left or any(e.get("problem") != "not_permitted" for e in left):
        return []
    return list(dict.fromkeys(ts.connection_of(str(e.get("route") or "")) for e in left))


# Returns: "Anthropic API is turned off in Model providers" for names (turned_off_of), "A and B
#   are ..." for two or more.
def turned_off_words(names: list[str]) -> str:
    said = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"{said} {'is' if len(names) == 1 else 'are'} turned off in Model providers"


# What a person does on the connection's own card for each way it can be unusable.
FIX_WORDS = {"key_rejected": "Update {name} credentials", "signed_out": "Update {name} credentials",
             "plan_expired": "Update {name} credentials", "not_connected": "Update {name} credentials",
             "other_method": "Update {name} credentials", "refused": "Update {name} credentials",
             "not_permitted": "Turn {name} back on", "not_installed": "Open {name}"}
COMPANY = {"zai": "Z.ai", "anthropic": "Anthropic", "openai": "OpenAI", "moonshot": "Kimi"}


# ``(kind, words)``: what ended a route, in a person's words ("usage limit", "balance
# used up", "key rejected"), from the failure kind and provider code the run recorded
# for it, never its wording. ``route`` tells a refused key from a sign-in.
def what_stopped(cause: dict, subscription: bool, route: str = "") -> tuple[str, str]:
    from harness.agents import chain as chain_mod
    from harness.subscription import classify

    kind, code = str(cause.get("kind") or ""), str(cause.get("code") or "")
    if code in ("zai_no_balance_api", "openai_insufficient_quota", "anthropic_credit_balance"):
        return "balance", "balance used up"
    if kind == classify.EXHAUSTED:
        return ("limit", "usage limit") if subscription else ("balance", "balance used up")
    if kind in (classify.LIMITED, classify.RATE_UNKNOWN):
        return "rate", "rate limited"
    if kind == classify.AUTH:
        problem = chain_mod.problem_of(route, chain_mod.Cause(
            chain_mod.UNAVAILABLE, kind, code, str(cause.get("label") or "")))
        return "auth", PROBLEM_WORDS.get(problem, "key rejected" if not subscription
                                         else "sign-in expired")
    if kind == classify.OUTAGE:
        return "outage", "the provider's service failed"
    if kind == classify.AMBIGUOUS:
        return "outage", "the connection was interrupted"
    if kind == classify.UNSUPPORTED:
        return "unavailable", "model not available here"
    if kind == classify.REFUSED:
        return "refused", "the provider refused the request"
    return "failed", str(cause.get("label") or "stopped")


# What each entry of the agent's chain did before the run paused, in order, from the
# run's own records: the last ``chain_exhausted`` event for the agent, else the chain
# the checkpoint kept. Nothing is taken from today's connections or settings.
# Returns: {agent, agent_label, role, entries, stopped_on, all_used, reset_at}, or None
#   when no chain was recorded (a limit on a single route).
def pause_chain(run_dir: Path, recorded: dict | None, audit: list[dict] | None = None) -> dict | None:
    from harness import providers
    from harness.ui import troubleshooting as ts

    audit = audit if audit is not None else list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    recorded = recorded or {}
    wanted = str(recorded.get("agent") or "")
    events = [e for e in audit if e.get("event") == "chain_exhausted"
              and (not wanted or e.get("agent_id") == wanted)]
    src = events[-1] if events else None
    entries = (src or {}).get("entries") or recorded.get("entries") or []
    if not entries:
        return None
    agent = str((src or {}).get("agent_id") or wanted)
    params = _saved_params(run_dir)
    label = agent
    if agent and isinstance(params.get("agents"), dict):
        try:
            from harness.workflow import agents as wa

            label = wa.label_of(params, agent)
        except Exception:  # noqa: BLE001 - a name, not a dependency
            label = agent
    from harness.agents import chain as chain_mod

    rows = []
    for e in entries:
        route = str(e.get("route") or "")
        a = providers.adapter(route)
        sub = bool(a is not None and a.route == providers.SUBSCRIPTION)
        cause = e.get("cause") if isinstance(e.get("cause"), dict) else {}
        failed = e.get("outcome") == "failed"
        kind, words = what_stopped(cause, sub, route) if failed and cause else (
            ("failed", str(e.get("reason") or "stopped")) if failed else ("not_used", "not used"))
        problem = str(e.get("problem") or "") or (
            chain_mod.problem_of(route, chain_mod.Cause(
                str(cause.get("class") or chain_mod.UNAVAILABLE), str(cause.get("kind") or ""),
                str(cause.get("code") or ""), str(cause.get("label") or ""),
                route_state=str(cause.get("route_state") or ""))) if cause else "")
        if not failed and problem in chain_mod.CONNECTION_PROBLEMS:
            # Ruled out before it ran because its connection needs the person:
            # that is what it is, not "not used".
            kind, words = "auth", PROBLEM_WORDS.get(problem, "not usable")
        rows.append({"index": e.get("index"), "route": route, "connection": ts.connection_of(route),
                     "model": e.get("model"), "outcome": e.get("outcome"), "kind": kind,
                     "what": words, "reset_at": cause.get("reset_at") if failed else None,
                     "why": "" if failed else str(e.get("reason") or ""),
                     "problem": problem,
                     "failed_checks": list(e.get("failed_checks") or [])})
    ran = [r for r in rows if r["outcome"] == "failed"]
    stopped = (ran or rows)[-1]
    return {"agent": agent, "agent_label": label, "role": (src or {}).get("role") or recorded.get("role"),
            "entries": rows, "stopped_on": {k: stopped[k] for k in ("index", "route", "connection",
                                                                      "model", "what", "kind")},
            "all_used": all(r["outcome"] == "failed" for r in rows),
            "reset_at": (src or {}).get("reset_at") or recorded.get("reset_at")}


# ---------------------------------------------------------------- recovery, from the chain

# The agent whose chain the pause is about, from the checkpoint or the last
# ``chain_exhausted`` event; "" when neither names one.
def _pause_agent(content: dict, audit: list[dict]) -> str:
    chain = content.get("chain") if isinstance(content.get("chain"), dict) else {}
    agent = str(chain.get("agent") or content.get("agent") or "")
    if agent:
        return agent
    ev = [e for e in audit if e.get("event") == "chain_exhausted"]
    return str(ev[-1].get("agent_id") or "") if ev else ""


# ``x`` (at least 0) rounded up to a multiple of ``step``.
def _round_up(x: float, step: float) -> float:
    import math

    return round(math.ceil(max(x, 0.0) / step - 1e-9) * step, 2)


# The allowance's figures, each said once wherever the page shows them:
# ``approved_usd`` (approved for the run, approvals included), ``spent_usd`` (cost so
# far, calculated; ``unreported_usd`` is the part of it counted at a worst case because a
# request's usage was not reported, or a call has no recorded charge), ``left_usd`` (the
# working allowance less what is spent),
# ``reserve_usd`` (the part of the approval kept back for requests already running)
# and ``needed_usd`` per paid entry (what must be left to admit one call).
def _figures(content: dict, chain_rec: dict) -> dict:
    spend = content.get("spend") if isinstance(content.get("spend"), dict) else {}
    seen = chain_rec.get("allowance") if isinstance(chain_rec.get("allowance"), dict) else {}
    approved = float(content.get("envelope_usd") or seen.get("approved_usd") or 0.0)
    working = float(content.get("working_usd") or seen.get("working_usd") or approved)
    spent = float(spend.get("usd") or 0.0) + float(spend.get("unresolved_usd") or 0.0) \
        if spend else float(seen.get("spent_usd") or 0.0)
    left = max(working - spent, 0.0) if (working or spend) else float(seen.get("left_usd") or 0.0)
    unreported = (float(spend.get("unreported_usd") or 0.0) + float(spend.get("unresolved_usd") or 0.0)
                  if spend else float(seen.get("unreported_usd") or 0.0))
    return {"approved_usd": round(approved, 4), "spent_usd": round(spent, 4),
            "unreported_usd": round(min(unreported, spent), 4),
            "left_usd": round(left, 4), "reserve_usd": round(max(approved - working, 0.0), 4),
            "needed_usd": dict(seen.get("needed_usd") or {})}


# What would stop the run being resumed now, as sentences: the run's own start checks
# (``workflow.agents.availability``) of its frozen team against today's connections,
# without agents whose every call a resume takes up from the records.
# Returns: [] for a run without per-agent chains or when the checks cannot be asked.
def resume_problems(run_dir: Path, params: dict | None = None, rts=None) -> list[str]:
    params = params if params is not None else _saved_params(run_dir)
    if not isinstance(params.get("agents"), dict) or not params["agents"]:
        return []
    try:
        from harness.record import resume_needs
        from harness.workflow import agents as wa

        # An agent whose every call a resume takes up from the records makes
        # no request: its connection is not needed (``resume_needs``).
        try:
            settled = resume_needs.settled(run_dir)
        except Exception:  # noqa: BLE001 - not known: every agent is checked
            settled = {}
        problems = resume_needs.without_settled(wa.availability(params, rts)["problems"], settled)
        return [str(p.message) for p in problems]
    except Exception:  # noqa: BLE001 - not asked of a record that cannot say
        return []


# What a person may do about a route at a limit with no reset time, from
# ``accounts.limit_state``: {"route", "can", "attempts", "cooldown_until"}; None for a
# route not at such a limit.
def try_again_of(route: str, state: str, lim: dict) -> dict | None:
    if state != "limited" or not lim.get("unknown_reset"):
        return None
    return {"route": route, "can": bool(lim.get("can_retry")),
            "attempts": int(lim.get("attempts") or 0),
            "cooldown_until": lim.get("cooldown_until")}


# What a person can do about a paused agent, from its own configured chain: each route
# in order as it is now and as the run found it, the allowance's figures, the start
# problems, and the actions (``retry``, ``try_again``, ``wait``, ``approve``, ``end``),
# each with the connections it concerns and, when it cannot be done, why. Local
# records only; nothing is sent.
# Returns: The panel dict, or None for a run whose definition has no chain for the
#   paused agent.
def recovery(run_dir: Path, cp: dict, chain_rec: dict | None, audit: list[dict], *,
             now: float | None = None, rts=None, intent_mode: str = "manual") -> dict | None:
    from harness import providers
    from harness.agents import chain as chain_mod
    from harness.providers import accounts, availability
    from harness.ui import troubleshooting as ts
    from harness.workflow import agents as wa
    from harness.workflow import resolve

    now = time.time() if now is None else now
    content = cp.get("content") or {}
    params = _saved_params(run_dir)
    agent = _pause_agent(content, audit)
    chains = chain_mod.chains_of(params)
    c = chains.get(agent)
    if c is None:
        return None
    rts = rts if rts is not None else accounts.routes()
    recorded = {r.get("index"): r for r in ((chain_rec or {}).get("entries") or [])}
    fig = _figures(content, content.get("chain") if isinstance(content.get("chain"), dict) else {})
    approved_total = chain_mod.approved_allowance(params, chains)
    base = float(params.get("run_usd") or 0.0)
    has_paid = any(chain_mod.kind_of(e.route) == "api" for e in c.entries)
    rows: list[dict] = []
    for i, e in enumerate(c.entries):
        a = availability.of({"route": e.route, "model": e.model}, c.needs, profile=c.profile,
                            rts=rts)
        was = recorded.get(i) or {}
        paid = chain_mod.kind_of(e.route) == "api"
        adapter = providers.adapter(e.route)
        company = COMPANY.get(adapter.family if adapter is not None else "", "the provider")
        state, reset = "available", None
        # The usage limit as the one rule reads it (``accounts.limit_state``,
        # carried by the availability answer): the provider's reset time, or
        # none, and whether a person's Try again can be offered.
        lim = a.get("limit") or {}
        if a["kind"] == "limited":
            state, reset = "limited", lim.get("reset_at")
        elif not a["available"]:
            if a["kind"] in availability.INCOMPATIBLE:
                state = "incompatible"
            else:
                problem = chain_mod.problem_of(e.route, chain_mod.Cause(
                    chain_mod.UNAVAILABLE, "route_unavailable", "availability", a["reason"],
                    route_state=a["kind"]))
                state = problem if problem in chain_mod.CONNECTION_PROBLEMS else "incompatible"
        needed = fig["needed_usd"].get(f"{e.route}|{e.model}")
        what = (PROBLEM_WORDS.get(state, "available") if state != "incompatible"
                else a["reason"].rstrip("."))
        if state == "limited":
            # An API key's kept refusal (a balance used up, a rate limit, a model
            # not given: ``api_limits``) says what it is in the one rule's words.
            what = (a["reason"].rstrip(".") if lim.get("problem") else "usage limit")
        elif state == "available" and was.get("outcome") == "failed" and was.get("kind") in (
                "balance", "rate", "outage", "limit"):
            # Nothing here can tell whether what stopped it has passed without a
            # request, which Haskap does not send: said as what it was.
            what = {"balance": "balance used up when the run last used it",
                    "rate": "rate limited when the run last used it",
                    "outage": "the provider's service failed when the run last used it",
                    "limit": "usage limit when the run last used it"}[was["kind"]]
        # A paid route, the first entry included (dispatch_gate refuses any paid entry of a
        # run without an approved allowance): usable only within what the person approved.
        if state == "available" and paid:
            if approved_total <= 0:
                state, what = "needs_allowance", "no allowance was approved for paid use"
            elif needed is not None and fig["left_usd"] + 1e-9 < needed:
                state, what = "needs_more_allowance", "the allowance left cannot take a call"
        fix = None
        if state in chain_mod.CONNECTION_PROBLEMS:
            name = ts.connection_of(e.route)
            fix = {"route": e.route, "label": FIX_WORDS.get(state, "Open {name}").format(name=name)}
        # Disconnected (or never connected) when the run paused, and connected
        # again since: what a Resume uses is the connection as it is now, read by
        # the resumed run itself (a new process), never what this run held.
        reconnected = bool(state == "available" and was.get("problem") == "not_connected")
        rows.append({
            "index": i, "route": e.route, "connection": ts.connection_of(e.route),
            "model": e.model, "model_name": resolve.model_name(e.model), "paid": paid,
            "company": company, "state": state, "what": what, "reconnected": reconnected,
            "usable": state in ("available",), "reset_at": reset if state == "limited" else None,
            "unknown_reset": bool(state == "limited" and lim.get("unknown_reset")),
            "try_again": try_again_of(e.route, state, lim),
            "problem": str(lim.get("problem") or "") if state == "limited" else "",
            "needed_usd": needed, "fix": fix,
            "was": ({"outcome": was.get("outcome"), "kind": was.get("kind"),
                     "what": was.get("what"), "problem": was.get("problem"),
                     "reset_at": was.get("reset_at")} if was else None)})
    # Where the resumed run starts: the last entry the run made a call on, then the
    # rest in order, then the earlier ones (harness.agents.sdk_stages._chained_call).
    ran = [r["index"] for r in (chain_rec or {}).get("entries", []) if r.get("outcome") == "failed"]
    first = max(ran) if ran else 0
    order = [*range(first, len(rows)), *range(first)]
    usable = [rows[i] for i in order if rows[i]["usable"]]
    problems = resume_problems(run_dir, params, rts)
    name = wa.label_of(params, agent)
    kinds = {r["state"] for r in rows}
    reason = str(content.get("reason") or "") or ("connection" if is_connection_pause(content)
                                                  else "limit" if (chain_rec or {}).get("limit")
                                                  else "")
    # Retry now.
    if not usable:
        parts = [f"{r['connection']}: {r['what']}" for r in rows]
        retry = {"enabled": False, "uses": [],
                 "reason": f"No connection in {name}'s chain can be used now ({'; '.join(parts)})."}
    elif problems:
        retry = {"enabled": False, "uses": [r["connection"] for r in usable],
                 "reason": problems[0].rstrip(".") + "."}
    else:
        retry = {"enabled": True, "reason": "", "uses": [r["connection"] for r in usable],
                 "starts_on": {"connection": usable[0]["connection"],
                               "model_name": usable[0]["model_name"], "index": usable[0]["index"]},
                 "spends": any(r["paid"] for r in usable),
                 # Connections it uses that were connected again since the pause.
                 "reconnected": [r["connection"] for r in usable if r["reconnected"]]}
    # Try again: a person's deliberate one-attempt retry of a route of this chain at a
    # limit that came with no reset time. It sends nothing itself: it lets the route
    # take one real call (the resumed run's), which completes (ending the limit
    # everywhere) or is refused again (counted; after ``accounts.MAX_REFUSALS`` the
    # route pauses for ``COOLDOWN_SECONDS``). Only routes of this agent's chain are
    # offered; the run's order, its other entries' checks and its allowance stay.
    tries = [r for r in rows if r["try_again"]]
    can = [r for r in tries if r["try_again"]["can"]]
    paused = [r for r in tries if not r["try_again"]["can"]]
    if not tries:
        try_again = {"shown": False, "enabled": False, "routes": [], "cooldown": [], "reason": ""}
    else:
        after = (resume_problems(run_dir, params, accounts.with_retry(rts, [r["route"] for r in can]))
                 if can else [])
        try_again = {
            "shown": True, "enabled": bool(can) and not after,
            "routes": [{"route": r["route"], "connection": r["connection"],
                        "model_name": r["model_name"], "attempts": r["try_again"]["attempts"],
                        "paid": r["paid"]} for r in can],
            "cooldown": [{"route": r["route"], "connection": r["connection"],
                          "until": r["try_again"]["cooldown_until"],
                          "attempts": r["try_again"]["attempts"]} for r in paused],
            "reason": (after[0].rstrip(".") + "." if can and after else
                       "" if can else
                       " ".join(f"{r['connection']}: {r['try_again']['attempts']} tries in a row were "
                                f"refused; Try again returns at "
                                f"{accounts.clock_text(r['try_again']['cooldown_until'])}."
                                for r in paused))}
    # Wait for the reset: of a limit only. A model the account is not given (a kept
    # refusal, api_limits.MODEL) has no reset to wait for.
    from harness.providers import api_limits

    limited = [r for r in rows if r["state"] == "limited" and r["problem"] != api_limits.MODEL]
    recorded_resets = [r["was"]["reset_at"] for r in rows if r["was"] and r["was"].get("reset_at")
                       and r["was"].get("outcome") == "failed" and r["state"] != "available"
                       and r["was"]["reset_at"] > now]
    resets = [(r["reset_at"], r) for r in limited if r["reset_at"] and r["reset_at"] > now]
    if limited or recorded_resets:
        if resets:
            at, who = min(resets, key=lambda x: x[0])
            wait = {"shown": True, "enabled": True, "at": at, "connection": who["connection"],
                    "mode": intent_mode,
                    "resume_at": at + MARGIN_SECONDS, "reason": ""}
        else:
            names = ", ".join(r["connection"] for r in limited) or "the connection"
            wait = {"shown": True, "enabled": False, "at": None, "connection": names,
                    "mode": intent_mode,
                    "reason": f"{company_of(limited, rows)} did not say when the limit on {names} "
                              "resets, so Haskap cannot wait for it."}
    else:
        wait = {"shown": False, "enabled": False, "at": None, "mode": intent_mode, "reason": ""}
    # Approve more paid work: offered only where the allowance is what keeps a paid
    # connection of this chain from being used (more money does nothing for a key, a
    # limit or a provider's balance), and where the run was started with an allowance
    # to raise and may still be raised.
    short = [r for r in rows if r["paid"] and r["state"] in (
        "needs_more_allowance", "needs_allowance")]
    max_add = round(base * checkpoints.MAX_ADDITION_FACTOR, 2) if base else 0.0
    room = round(max(base * checkpoints.MAX_ENVELOPE_FACTOR - fig["approved_usd"], 0.0), 2) \
        if base else 0.0
    ceiling = min(max_add, room) if base else 0.0
    if not short:
        approve = {"shown": False, "enabled": False, "connections": [], "reason": ""}
    elif approved_total <= 0:
        approve = {"shown": True, "enabled": False, "connections": [r["connection"] for r in short],
                   "reason": "This run started without an allowance for paid use, so none can "
                             "be added to it; start a new run to approve one."}
    elif ceiling <= 0:
        approve = {"shown": True, "enabled": False, "connections": [r["connection"] for r in short],
                   "reason": "This run has reached the most it may be approved for "
                             f"(${base * checkpoints.MAX_ENVELOPE_FACTOR:.2f})."}
    else:
        needed_any = [r["needed_usd"] for r in short if r["needed_usd"] is not None]
        shortfall = (min(needed_any) - fig["left_usd"]) if needed_any else 0.0
        more = _round_up(shortfall, 0.01) if shortfall > 0 else None
        step = 0.05 if base < 1 else 0.5
        names = " and ".join(r["connection"] for r in short)
        if more is not None and more > room + 1e-9:
            # No approval this run may still get lets the step's call be admitted: more
            # money is not offered as if it would.
            approve = {"shown": True, "enabled": False, "connections": [r["connection"] for r in short],
                       "needed_more_usd": more,
                       "reason": f"The paused step needs about ${min(needed_any):.2f} on {names} and "
                                 f"${fig['left_usd']:.2f} of the API spending limit is left; this run "
                                 f"may be approved for at most ${base * checkpoints.MAX_ENVELOPE_FACTOR:.2f} "
                                 "in total, so raising it cannot let the step run. Start a new run "
                                 "with a higher API spending limit."}
        else:
            approve = {"shown": True, "enabled": True,
                       "connections": [{"connection": r["connection"], "model_name": r["model_name"],
                                        "company": r["company"], "route": r["route"]} for r in short],
                       "suggested_usd": min(ceiling, max(step, _round_up(shortfall * 1.5, step))),
                       "needed_more_usd": more,
                       "min_usd": 0.01, "max_usd": ceiling, "reason": ""}
    return {"agent": agent, "agent_name": name, "reason": reason or "limit",
            "routes": rows, "order": [rows[i]["connection"] for i in order],
            "figures": fig, "has_paid": has_paid,
            "problems": problems,
            "actions": {"retry": retry, "try_again": try_again, "wait": wait, "approve": approve,
                        "end": {"enabled": True}},
            "all_credentials": bool(kinds) and all(
                r["state"] in chain_mod.CONNECTION_PROBLEMS for r in rows)}


# The company of the first limited row, else of the first row.
def company_of(limited: list[dict], rows: list[dict]) -> str:
    return (limited or rows)[0]["company"] if (limited or rows) else "The provider"


# One ``chain_transition`` record in a person's words: connections by their card
# names, models by name, why the earlier entry was left (from its recorded kind and
# code, never the provider's wording), and ``outcome`` ``switched`` or ``skipped``.
def transition_words(e: dict) -> dict:
    from harness.agents import chain as chain_mod
    from harness.ui import troubleshooting as ts
    from harness.workflow import resolve

    cause = e.get("cause") if isinstance(e.get("cause"), dict) else {}
    frm, to = str(e.get("from_route") or ""), str(e.get("to_route") or "")
    problem = chain_mod.problem_of(frm, chain_mod.Cause(
        str(cause.get("class") or chain_mod.UNAVAILABLE), str(cause.get("kind") or ""),
        str(cause.get("code") or ""), str(cause.get("label") or ""),
        route_state=str(cause.get("route_state") or "")))
    ruled_out = [str(c.get("reason") or "") for c in (e.get("constraints") or {}).values()
                 if isinstance(c, dict) and c.get("ok") is False and c.get("reason")]
    named = chain_mod.AgentChain(str(e.get("agent_id") or ""), str(e.get("profile") or ""), "",
                                 ()).name
    return {"at": e.get("ts"), "agent_id": e.get("agent_id"), "profile": e.get("profile"),
            "agent_name": named, "outcome": e.get("outcome"), "from": ts.connection_of(frm), "to": ts.connection_of(to),
            "from_model": resolve.model_name(str(e.get("from_model") or "")),
            "to_model": resolve.model_name(str(e.get("to_model") or "")),
            "what": PROBLEM_WORDS.get(problem) or str(cause.get("label") or "it could not take the work"),
            "reset_at": cause.get("reset_at"), "why": ruled_out[0] if ruled_out else "",
            "paid": chain_mod.kind_of(to) == "api",
            "allowance_admitted": e.get("allowance_admitted")}


# Every move along an agent's chain a run recorded, in order, each with the agent by
# its name (``label_of``, as Builder A where a team has two).
def transitions_view(raw: list[dict], params: dict | None = None) -> list[dict]:
    out = []
    for e in raw:
        if e.get("event") != "chain_transition":
            continue
        row = transition_words(e)
        name = ""
        if params and isinstance(params.get("agents"), dict) and row["agent_id"] in params["agents"]:
            try:
                from harness.workflow import agents as wa

                name = wa.label_of(params, str(row["agent_id"]))
            except Exception:  # noqa: BLE001 - a name, not a dependency
                name = ""
        out.append({**row, "agent": name or row["agent_name"]})
    return out


_LIMITS_CACHE: dict[str, tuple[tuple, dict]] = {}


# What a recorded conversation is, from its files alone (no SDK, nothing restored):
# ``answered``, ``underway`` (no answer, every tool call has its result), ``cut`` (a
# tool call with no result; its tools named) or ``unreadable``.
def _conversation_state(store: Path) -> tuple[str, list[str]]:
    from harness.subscription.plan_role import RECORD

    plan = store / RECORD
    if plan.is_file():
        try:
            rec = json.loads(plan.read_bytes())
        except (OSError, ValueError):
            return "unreadable", []
        return ("answered" if rec.get("status") == "completed" and rec.get("answer") is not None
                else "underway"), []
    events = []
    try:
        for p in sorted((store / "events").glob("*.json")):
            events.append(json.loads(p.read_bytes()))
    except (OSError, ValueError):
        return "unreadable", []
    if not events:
        return "unreadable", []
    actions = {e.get("id"): e for e in events if e.get("kind") == "ActionEvent"}
    if any(a.get("tool_name") == "finish" for a in actions.values()):
        return "answered", []
    # A tool call's result: an observation, an error or a refusal for it (a
    # hook's record names the action too, but before it ran).
    results = [e for e in events if e.get("kind") in (
        "ObservationEvent", "AgentErrorEvent", "UserRejectObservation")]
    done = {e.get("action_id") for e in results if e.get("action_id")}
    done |= {e.get("tool_call_id") for e in results if e.get("tool_call_id")}
    open_ = [a for i, a in actions.items() if i not in done and a.get("tool_call_id") not in done]
    if open_:
        return "cut", sorted({str(a.get("tool_name") or "a tool") for a in open_})
    return "underway", []


# What a resume of this run can use from its records and where they fall short, per
# call, in words for the run page: answered calls are reused, a call stopped in a tool
# is made again from its start. Read-only; cached until the conversations folder
# changes.
def resume_limits(run_dir: Path) -> dict:
    store = Path(run_dir) / "conversations"
    try:
        st = store.stat()
        stamp = (st.st_mtime_ns, len(list(store.iterdir())))
    except OSError:
        return {"answered": 0, "underway": 0, "cut": 0, "unreadable": 0, "lines": []}
    cached = _LIMITS_CACHE.get(str(store))
    if cached and cached[0] == stamp:
        return cached[1]
    counts = {"answered": 0, "underway": 0, "cut": 0, "unreadable": 0}
    cut_tools: set[str] = set()
    for conv in sorted(p for p in store.iterdir() if p.is_dir()):
        state, tools = _conversation_state(conv)
        counts[state] += 1
        cut_tools |= set(tools)
    lines = []
    if counts["answered"]:
        lines.append(f"{counts['answered']} finished call(s) are answered from this run's "
                     "records: not asked or paid for again.")
    if counts["underway"]:
        lines.append(f"{counts['underway']} call(s) were under way when it stopped: each is made "
                     "again (a builder's goes on from its saved work and recorded tool results), "
                     "and costs again.")
    if counts["cut"]:
        lines.append(f"{counts['cut']} call(s) stopped while a tool was running "
                     f"({', '.join(sorted(cut_tools))}). Whether it finished is not on record, "
                     "so each is made again from its start and its command may run again.")
    if counts["unreadable"]:
        lines.append(f"{counts['unreadable']} recorded call(s) cannot be read by this build; "
                     "they are kept as they are and made again.")
    out = {**counts, "lines": lines}
    _LIMITS_CACHE[str(store)] = (stamp, out)
    return out


# {"run_id", "detail", "approval_id"} when the applied decision was used by a resumed
# run that refused to start (``run_failed`` with outcome ``refused`` before any role),
# else None. The resumed run is looked for beside this one and in its archive.
def refused_resume(run_dir: Path, decided: dict | None) -> dict | None:
    from harness.record import lineage

    if not decided or decided.get("state") != "applied" or not decided.get("new_run_id"):
        return None
    rid = str(decided["new_run_id"])
    found = lineage.find(rid, Path(run_dir).parent)
    if found is None:
        return None
    rows = list(read_jsonl(found / "audit.jsonl"))
    if not lineage.refused_to_start(rows):
        return None
    failed = [e for e in rows if e.get("event") == "run_failed"]
    return {"run_id": rid, "detail": str(failed[-1].get("detail") or "")[:1200],
            "approval_id": decided.get("approval_id", "")}


# The runs started as a resume of ``run_dir`` (``lineage.successors``, which leaves out
# runs that refused to start), except ``exclude``.
def resumed_by(run_dir: Path, exclude: str = "") -> list[str]:
    from harness.record import lineage

    return [r for r in lineage.successors(Path(run_dir)) if r != exclude]


# Why this run is not resumed again, or None. For a plan-limit pause whose decision was
# applied: refused unless ``approval_id`` is that decision's (a decision used by a
# resume that refused to start must be decided again first). For any pause or stop: a
# later run started as its resume (``this_run``, the resume asking, excepted).
def already_resumed(run_dir: Path, approval_id: str = "", this_run: str = "") -> str | None:
    cp = checkpoint(run_dir)
    decided = checkpoints.state_of(Path(run_dir), cp["checkpoint_id"]) if cp else None
    if decided and decided.get("state") == "applied" and decided.get("new_run_id"):
        if approval_id and decided.get("approval_id") == approval_id:
            return None
        rid = decided["new_run_id"]
        if refused_resume(Path(run_dir), decided) is not None:
            return (f"its pause's decision was used by {rid}, which refused to start; decide "
                    "again on this run's page first")
        return f"it was already resumed as {rid}; continue from that run"
    later = resumed_by(Path(run_dir), exclude=this_run)
    if later:
        return f"it was already resumed as {later[-1]}; continue from that run"
    return None


# The paused-run panel: why it paused, what is saved, when it may continue, whether
# that is automatic, what a person can do (``recovery``; its errors give None), what
# a resume reuses, and the run's billing rows.
# Returns: The panel, or None when the run is not paused at a plan limit.
def view(run_dir: Path, account_state: str | None = None) -> dict | None:
    cp = checkpoint(run_dir)
    if cp is None or _latest_outcome(run_dir) != "paused_limit":
        return None
    c = cp["content"]
    failure = c.get("failure") or {}
    decided = checkpoints.state_of(Path(run_dir), cp["checkpoint_id"])
    it = intent(run_dir, cp)
    reset = c.get("reset_at")
    if account_state is None:
        account_state = account_state_of(c.get("provider") or "openai")
    audit = list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    builds = [e for e in audit if e.get("event") == "build"]
    saved = {"candidates": len(builds),
             "checkpoint_candidates": sum(1 for e in builds if e.get("snapshot") == "checkpoint"),
             "conversations": len({e.get("call_id") for e in audit
                                   if e.get("event") in ("plan_call", "call_charged")}),
             "thread": bool(c.get("thread_id"))}
    left = _deadline_left(c)
    # A connection's pause has no reset to resume at (``due``).
    automatic = it["mode"] == "automatic" and not is_connection_pause(c)
    refused = refused_resume(Path(run_dir), decided)
    if refused is not None:
        # Applied by a resume that refused to start: the approval was used by
        # it and nothing ran. Said so; a new decision once the cause is fixed.
        nxt = "refused"
    elif decided is not None:
        nxt = {"approved": "resuming", "applied": "resumed", "ended": "ended"}.get(
            decided.get("state"), decided.get("state"))
    elif failure.get("kind") == "auth_expired" and account_state not in ("connected",
                                                                          "refresh_due"):
        nxt = "sign_in"
    elif left is not None and left <= 0:
        nxt = "needs_time"
    elif automatic and reset:
        nxt = "automatic"
    else:
        nxt = "your_choice"
    chain = pause_chain(run_dir, c.get("chain"), audit)
    try:
        rec = recovery(run_dir, cp, chain, audit, intent_mode=it["mode"])
    except Exception:  # noqa: BLE001 - a panel, never a reason the page fails
        rec = None
    return {"checkpoint_id": cp["checkpoint_id"], "sha256": cp["sha256"],
            # The paused agent's own chain, each route as it is now, the allowance's
            # figures and the actions that can do what they say (``recovery``);
            # None for a run without per-agent chains.
            "recovery": rec,
            "reason": c.get("reason") or ("connection" if is_connection_pause(c) else ""),
            # Each route of the agent's chain and what it did (None for a limit
            # on one route), and whether the run carries per-agent chains at
            # all (an older definition has none, and says what it used).
            "chain": chain, "agents": bool(_saved_params(run_dir).get("agents")),
            "failure": failure, "provider": c.get("provider"), "model": c.get("model"),
            "role": c.get("role"), "reset_at": reset, "note": c.get("note") or "",
            "resume_at": (float(reset) + MARGIN_SECONDS) if reset and automatic else None,
            "intent": it,
            "account": account_state, "saved": saved, "deadline_left": left,
            "decision": decided, "next": nxt, "refused_resume": refused,
            # What a resume reuses from the records and where they fall short.
            "resume": resume_limits(run_dir),
            "billing": [r for r in read_jsonl(Path(run_dir) / "billing.jsonl")]}


# Why ``action`` cannot be done now, or None when it can, asked again at the moment of
# the request: ``retry``/``resume``, ``try_again`` (the named ``routes`` of this
# agent's chain, else every one that can), ``wait``, ``approve_paid`` (with
# ``amount_usd``). No run moves to API keys at a limit by itself; a chain's paid entry
# takes over within the allowance the person approves.
def refusal_for(run_dir: Path, action: str, amount_usd=None, routes=None) -> str | None:
    v = view(run_dir)
    if v is None:
        return "this run is not paused at a limit or a connection"
    rec = v.get("recovery")
    if rec is None:
        return "this run has no per-agent chain to continue" if action in (
            "approve_paid", "wait", "try_again") else None
    acts = rec["actions"]
    if action in ("retry", "resume"):
        return None if acts["retry"]["enabled"] else acts["retry"]["reason"]
    if action == "try_again":
        t = acts["try_again"]
        offered = [r["route"] for r in t["routes"]]
        if not t["shown"]:
            return "no connection in this agent's chain is at a limit that came with no reset time"
        if not offered:
            return t["reason"] or "Try again is not available now"
        wanted = [str(x) for x in (routes or [])] or offered
        if any(w not in offered for w in wanted):
            return ("that connection is not in this agent's chain, or cannot be tried again now")
        from harness.providers import accounts

        after = resume_problems(run_dir, None, accounts.with_retry(accounts.routes(), wanted))
        return after[0].rstrip(".") + "." if after else None
    if action == "wait":
        w = acts["wait"]
        return None if w["shown"] and w["enabled"] else (
            w["reason"] or "no connection in this chain is waiting for a limit to reset")
    if action == "approve_paid":
        a = acts["approve"]
        if not (a["shown"] and a["enabled"]):
            return a["reason"] or "there is no paid connection in this chain to approve"
        try:
            amount = float(amount_usd)
        except (TypeError, ValueError):
            return "give the amount to add"
        if not 0 < amount <= a["max_usd"] + 1e-9:
            return f"the amount must be above $0 and at most ${a['max_usd']:.2f}"
        # After it, the team must be able to start (money does not change that).
        return rec["problems"][0].rstrip(".") + "." if rec["problems"] else None
    return f"no action {action!r}"


# A person's Try again on a paused run: allows one attempt on each named connection of
# the paused agent's chain (else every one that can be tried now), and nothing else;
# if one grant fails, the ones already made are ended. Sends nothing: the resumed
# run's own call is the attempt.
# Returns: (routes allowed, why not).
def grant_try_again(run_dir: Path, routes=None) -> tuple[list[str], str]:
    why = refusal_for(run_dir, "try_again", routes=routes)
    if why:
        return [], why
    from harness.providers import accounts

    rec = (view(run_dir) or {}).get("recovery") or {}
    offered = [r["route"] for r in rec["actions"]["try_again"]["routes"]]
    wanted = [str(x) for x in (routes or [])] or offered
    done: list[str] = []
    for route in wanted:
        got = accounts.grant_retry(route)
        if not got["ok"]:
            for r in done:
                accounts.end_attempt(r)
            return [], got["error"] or "that connection cannot be tried again now"
        if got["granted"]:
            done.append(route)
    return wanted, ""


# The subscription or connection a run paused on: the checkpoint's ``provider``, else
# the route its chain stopped on; "" when it names none.
def paused_route(run_dir: Path, cp: dict | None = None) -> str:
    cp = cp if cp is not None else checkpoint(run_dir)
    c = (cp or {}).get("content") or {}
    if c.get("provider"):
        return str(c["provider"])
    chain = c.get("chain") if isinstance(c.get("chain"), dict) else {}
    stopped = chain.get("stopped_on") if isinstance(chain.get("stopped_on"), dict) else {}
    return str(stopped.get("route") or "")


# Resumes runs set to continue by themselves, once, at the time the provider gave.
# ``resume(run_id, approval_id)`` starts the resumed run. Each run is judged by the
# account it paused on, and at most one run per account is resumed per scan, so runs
# paused on one subscription do not all start on it at once.
class Scheduler:
    # Inputs: ``resume(run_id, approval_id)`` starts a resumed run; ``account_state``
    #   (optional, with or without a route parameter) reports an account's sign-in
    #   state; ``interval`` is the seconds between scans; ``busy(run_id)`` (optional) is
    #   true while the run's own process may still be running: nothing is decided for it
    #   then, and a later scan tries again.
    def __init__(self, runs_root: Path, resume, *, account_state=None, clock=time.time,
                 interval: float = SCAN_SECONDS, busy=None):
        self.runs_root, self.resume, self.clock = Path(runs_root), resume, clock
        self.busy = busy or (lambda _run_id: False)
        self.account_state = account_state or self._account_state
        self.interval = interval
        self._stop = threading.Event()
        self.acted: list[str] = []

    # The default account state: a pause that names no route is ChatGPT's.
    @staticmethod
    def _account_state(route: str = "") -> str:
        # A pause that names no route is of the first plan path, ChatGPT's (as
        # the paused-run panel reads it, ``view``).
        return account_state_of(route or "openai")

    # The account state for ``route`` from ``account_state``, called with the route when
    # it takes a parameter.
    def _state_of(self, route: str) -> str:
        import inspect

        fn = self.account_state
        try:
            takes_route = bool(inspect.signature(fn).parameters)
        except (TypeError, ValueError):
            takes_route = True
        return fn(route) if takes_route else fn()

    # Starts scanning every ``interval`` seconds on a daemon thread.
    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="plan-continuation").start()

    # Stops scanning after the current wait.
    def stop(self) -> None:
        self._stop.set()

    # The scan loop; a scan's errors are ignored.
    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            with contextlib.suppress(Exception):
                self.tick()

    # One scan: for each run ``due`` now and not ``busy`` (``due`` checked again under the
    # run's non-blocking ``.continuation.lock``), decides ``plan`` by ``automatic`` and starts
    # its resume; at most one per account per scan.
    # Returns: The run ids started.
    def tick(self) -> list[str]:
        from harness.subscription.account_slots import account_of

        started = []
        if not self.runs_root.is_dir():
            return started
        states: dict[str, str] = {}
        resumed_on: set[str] = set()
        for run_dir in sorted(p for p in self.runs_root.iterdir() if p.is_dir()):
            if not (run_dir / "checkpoints").is_dir():
                continue
            route = paused_route(run_dir)
            account = account_of(route)
            if account in resumed_on:
                continue            # one resume per account per scan
            if route not in states:
                states[route] = self._state_of(route)
            state = states[route]
            ok, _ = due(run_dir, self.clock(), state)
            if not ok or self.busy(run_dir.name):
                continue            # busy: its process is still ending; the next scan
            lock = run_dir / ".continuation.lock"
            with open(lock, "a") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue
                try:
                    ok, _ = due(run_dir, self.clock(), state)
                    if not ok:
                        continue
                    cp = checkpoint(run_dir)
                    rec = checkpoints.continue_plan(
                        run_dir, checkpoint_id=cp["checkpoint_id"], checkpoint_sha=cp["sha256"],
                        key=f"auto-{cp['checkpoint_id']}", by="automatic")
                    if rec.get("state") == "approved" and not rec.get("already"):
                        self.resume(run_dir.name, rec["approval_id"])
                        started.append(run_dir.name)
                        self.acted.append(run_dir.name)
                        resumed_on.add(account)
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return started
