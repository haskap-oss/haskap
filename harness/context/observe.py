# harness/context/observe.py
# Purpose: What Haskap can observe of an agent's context window, per runtime.
# Used by: harness.agents.sdk_stages, harness.runtime.proxy, harness.subscription.claude_runtime,
#   harness.subscription.codex_runtime, harness.subscription.kimi_runtime, and 1 other module.

# Reads what each runtime already reported about an agent's context, and nothing it
# did not report (names checked against the pinned runtimes). Makes no requests.
# Compaction: Codex 0.160.0 a contextCompaction item; Claude Code (Claude and GLM) a
# stream-json system/compact_boundary with compact_metadata (trigger, pre_tokens,
# post_tokens); Kimi Code CLI 2.1.1 full_compaction.begin (source) and
# context.apply_compaction (tokensBefore, tokensAfter, the CLI's own estimate) in its
# wire.jsonl; the API route Haskap's own masking condenser. Each becomes a
# context_condensed event, with a figure only where the runtime gave one.
# Context size: the last request's whole input and the window as the runtime reported
# them (Codex tokenUsage.last.inputTokens and modelContextWindow; Claude Code the last
# request's input + cache_read + cache_creation and modelUsage[model].contextWindow;
# Kimi usage_update used/size). Without a runtime figure the record says "estimate"
# with the characters Haskap supplied (the UI shows characters / 4), or "unavailable".
# Request counts and subscription quota are never context.

from __future__ import annotations

from typing import Any

CHARS_PER_TOKEN = 4


# Returns one compaction as a dict: trigger ("auto" or "manual"; anything else becomes
# "auto"), pre_tokens and post_tokens as ints, or None when not a number.
def compaction(*, trigger: str, pre_tokens: Any = None, post_tokens: Any = None) -> dict:
    # Returns v as an int when it is a non-bool number, else None.
    def num(v):
        return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else None

    return {"trigger": trigger if trigger in ("auto", "manual") else "auto",
            "pre_tokens": num(pre_tokens), "post_tokens": num(post_tokens)}


# Returns the compaction a Claude Code stream-json system/compact_boundary event reports
# (format seen in 2.1.285 and 2.1.296), or None for any other event.
def claude_compaction(ev: dict) -> dict | None:
    if ev.get("type") != "system" or ev.get("subtype") != "compact_boundary":
        return None
    meta = ev.get("compact_metadata") or {}
    return compaction(trigger=str(meta.get("trigger") or "auto"), pre_tokens=meta.get("pre_tokens"),
                      post_tokens=meta.get("post_tokens"))


# Returns the compactions in a Kimi Code CLI wire.jsonl journal: one per
# context.apply_compaction, with the trigger from the full_compaction.begin before it.
def kimi_compactions(records: list[dict]) -> list[dict]:
    out: list[dict] = []
    trigger = "auto"
    for r in records:
        kind = r.get("type")
        if kind == "full_compaction.begin":
            trigger = str(r.get("source") or "auto")
        elif kind == "context.apply_compaction":
            out.append(compaction(trigger=trigger, pre_tokens=r.get("tokensBefore"),
                                  post_tokens=r.get("tokensAfter")))
            trigger = "auto"
    return out


# Returns the context window the capability registry records for a model on the
# connection it ran on, or None when none is recorded or the lookup fails.
# Inputs: route is an adapter id or a plan runtime's provider name; "" means the
#   model's own connection.
def catalogue_window(model_ref: str, route: str = "") -> int | None:
    try:
        from harness import providers
        from harness.catalog import capabilities

        rid = capabilities.route_of(route) if route else providers.split(model_ref)[0]
        ctx = capabilities.window(rid, model_ref)
    except Exception:  # noqa: BLE001 - a label
        return None
    return int(ctx) if isinstance(ctx, int | float) and ctx > 0 else None


# Builds the context_usage fields of one call.
# Inputs: reported is what the runtime said (last_input_tokens, context_window,
#   compactions); supplied_chars is the text Haskap gave the call.
# Returns: a dict with runtime, measured_by ("runtime", "estimate" when only
#   supplied_chars is known, or "unavailable"), last_input_tokens (runtime figure or
#   None), context_window and window_source ("runtime", "catalogue" or "none"),
#   supplied_chars and the number of compactions.
def usage(*, runtime: str, reported: dict | None, supplied_chars: int, model_ref: str = "") -> dict:
    reported = reported or {}
    last = reported.get("last_input_tokens")
    window = reported.get("context_window")
    window_source = "runtime" if window else "none"
    if not window:
        # On the connection it ran on: a plan runtime's provider name, or the
        # model's own connection on the API route.
        window = (catalogue_window(model_ref, "" if runtime == "api" else runtime)
                  if model_ref else None)
        window_source = "catalogue" if window else "none"
    if isinstance(last, int) and last > 0:
        measured_by, tokens = "runtime", last
    elif supplied_chars > 0:
        measured_by, tokens = "estimate", None
    else:
        measured_by, tokens = "unavailable", None
    return {"runtime": runtime, "measured_by": measured_by, "last_input_tokens": tokens,
            "context_window": int(window) if window else None, "window_source": window_source,
            "supplied_chars": int(supplied_chars),
            "compactions": len(reported.get("compactions") or [])}


# Adds one turn's report to a call's context record: compactions appended, and
# last_input_tokens / context_window replaced when the turn has them.
# Returns: into, mutated.
def merge(into: dict, turn: dict | None) -> dict:
    turn = turn or {}
    into.setdefault("compactions", [])
    into["compactions"] += list(turn.get("compactions") or [])
    for k in ("last_input_tokens", "context_window"):
        if turn.get(k):
            into[k] = turn[k]
    return into


# Returns what the SDK's metrics hold of an API call's context: last_input_tokens from
# the last token usage's prompt tokens and context_window from LiteLLM's window for the
# model, each only when positive; {} when the metrics cannot be read.
def sdk_reported(conversation) -> dict:
    out: dict = {}
    try:
        metrics = conversation.conversation_stats.get_combined_metrics()
        per = list(getattr(metrics, "token_usages", None) or [])
    except Exception:  # noqa: BLE001 - nothing reported
        return out
    if per:
        last = per[-1]
        prompt = int(getattr(last, "prompt_tokens", 0) or 0)
        if prompt > 0:
            out["last_input_tokens"] = prompt
        window = int(getattr(last, "context_window", 0) or 0)
        if window > 0:
            out["context_window"] = window
    return out


# Builds the audit events of one call's context: one ContextCondensed per compaction the
# runtime reported and per masking pass by Haskap (masked), then one ContextUsage whose
# compaction count includes the masking passes.
# Returns: the list of events (not recorded here).
def events(*, ticket_id: str, agent: str, role, conversation_id: str, runtime: str,
           reported: dict | None, supplied_chars: int, model_ref: str = "",
           masked: int = 0) -> list:
    from harness.record import events

    reported = dict(reported or {})
    out: list = []
    for c in reported.get("compactions") or []:
        out.append(events.ContextCondensed(ticket_id=ticket_id, agent=agent, role=role,
                                    conversation_id=conversation_id, runtime=runtime,
                                    trigger=c.get("trigger") or "auto",
                                    pre_tokens=c.get("pre_tokens"), observed_by="runtime_event"))
    for _ in range(masked):
        out.append(events.ContextCondensed(ticket_id=ticket_id, agent=agent, role=role,
                                    conversation_id=conversation_id, runtime=runtime,
                                    trigger="haskap_masking", observed_by="haskap"))
    if masked:
        reported["compactions"] = [*(reported.get("compactions") or []), *([{}] * masked)]
    out.append(events.ContextUsage(ticket_id=ticket_id, agent=agent, role=role,
                            conversation_id=conversation_id,
                            **usage(runtime=runtime, reported=reported,
                                    supplied_chars=supplied_chars, model_ref=model_ref)))
    return out
