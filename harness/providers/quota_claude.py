# harness/providers/quota_claude.py
# Purpose: The Claude subscription's tier, usage windows and usage credits, read through the pinned Claude Code's own reads.
# Used by: harness.providers.quota (``_reader`` for route claude-code).
# Two reads, both Claude Code's own and neither a model request; Haskap never reads
# Claude Code's credential or its files. Tier: ``claude auth status --json``
# (``subscriptionType``, through ``claude_signin.status``). Windows and usage credits:
# the stream-json control request ``get_usage``, the structured form of ``/usage``,
# which the pinned Claude Code marks experimental ("the response shape may change").
# Its answer is read as the Agent SDK documents ``SDKUsageReport``
# (code.claude.com/docs/en/agent-sdk/typescript, read 2026-10-11): each window
# ``{utilization (0-100 used), resets_at}``; ``extra_usage`` ``{is_enabled,
# monthly_limit, used_credits, utilization, currency}`` in minor currency units,
# ``monthly_limit`` null without a cap of its own. The process runs like every Claude
# Code process Haskap starts (its own sandbox, no settings, tools or MCP servers),
# except that ``CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`` is left out (Claude Code
# makes the usage request only when non-essential traffic is allowed) and telemetry
# and error reporting are turned off by their own switches instead. No user message
# is written to it.

from __future__ import annotations

import json
import os
import select
import subprocess
import time
from datetime import datetime
from pathlib import Path

from harness.providers.quota import QuotaError
from harness.runtime.language import kept
from harness.ui.words import saying

ENDPOINTS = (
    "claude auth status --json (the pinned Claude Code, in its sandbox): subscriptionType",
    ("claude -p --input-format stream-json --output-format stream-json, control request "
     "get_usage (Claude Code's own /usage read: it calls Anthropic's account usage endpoint "
     "with its own sign-in); no user message is sent"),
)
# (Its text kept as its English with its saying, language.kept: the card says it in the
# person's language, quota.page_view.)
LIMITATION = {
    "text": kept(saying("Claude reports usage windows only for a Claude account sign-in.")),
    "url": "https://claude.ai/settings/usage",
}
ARGS = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--setting-sources", "", "--tools", "", "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands", "--no-chrome"]
REQUEST_ID = "haskap-usage-1"
# Claude Code's window names (``/usage``: "Current session", "Current week
# (all models)", "Current week (Sonnet only)").
WINDOWS = (("five_hour", "5-hour window"), ("seven_day", "Weekly window"),
           ("seven_day_opus", "Weekly window (Opus)"),
           ("seven_day_sonnet", "Weekly window (Sonnet)"),
           ("seven_day_oauth_apps", "Weekly window (apps)"))


# Claude Code's environment for this one read, before ``subprocess_env`` strips
# credentials at the spawn: without the non-essential-traffic switch, with
# ``DISABLE_TELEMETRY`` and ``DISABLE_ERROR_REPORTING`` set.
def _env() -> dict:
    from harness.subscription import claude_code as cc

    env = dict(cc.env())
    env.pop("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", None)
    env.update(DISABLE_TELEMETRY="1", DISABLE_ERROR_REPORTING="1")
    return env


# The longest output line read (4 MiB); a longer one ends the read.
LINE_MAX = 4 << 20


# Yields each line process p writes to its stdout pipe (decoded, without its newline) until
# deadline (time.monotonic), its end of output, or its exit with nothing more to read. Read
# from the pipe itself with poll: a buffered reader can hold lines that the pipe no longer
# shows as readable, and select cannot take a descriptor numbered 1024 or higher.
# Side effects: Reads p's stdout descriptor directly (never through p.stdout).
def _lines(p: subprocess.Popen, deadline: float):
    if not hasattr(select, "poll"):
        yield from _lines_threaded(p, deadline)
        return
    fd = p.stdout.fileno()
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    buf = b""
    while True:
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield line.decode("utf-8", "replace")
        if len(buf) > LINE_MAX:
            return                  # a line longer than any answer: not one
        left = deadline - time.monotonic()
        if left <= 0:
            return
        if not poller.poll(min(left, 0.5) * 1000):
            if p.poll() is not None:
                return
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            if buf:
                yield buf.decode("utf-8", "replace")
            return
        buf += chunk


# _lines on Windows, where a pipe can be neither polled nor selected: a reader thread hands
# its chunks over, read as they come until the deadline, the end of output, or the exit.
def _lines_threaded(p: subprocess.Popen, deadline: float):
    import queue
    import threading

    fd, chunks = p.stdout.fileno(), queue.Queue()

    def read() -> None:
        try:
            while chunk := os.read(fd, 65536):
                chunks.put(chunk)
        except OSError:
            pass
        chunks.put(b"")

    threading.Thread(target=read, daemon=True, name="quota-claude-lines").start()
    buf = b""
    while True:
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield line.decode("utf-8", "replace")
        if len(buf) > LINE_MAX:
            return
        left = deadline - time.monotonic()
        if left <= 0:
            return
        try:
            chunk = chunks.get(timeout=min(left, 0.5))
        except queue.Empty:
            continue
        if not chunk:
            if buf:
                yield buf.decode("utf-8", "replace")
            return
        buf += chunk


# Starts a short Claude Code process in its sandbox and sends the ``get_usage``
# control request (no user message).
# Returns: The answer's ``response`` object.
# Errors: QuotaError ``unavailable`` (Claude Code cannot be prepared), ``no_answer``
#   (no matching answer within ``timeout`` or the process ended), ``refused``
#   (non-success), ``malformed`` (no response object).
# Side effects: Starts and ends the process (its tree is killed when it does not exit
#   within 10 s of stdin closing).
def get_usage(timeout: float = 45.0) -> dict:
    from harness.subscription import claude_code as cc

    try:
        cc.prepare()
        argv = cc.jail_argv(list(ARGS))
    except cc.Unavailable as exc:
        raise QuotaError("unavailable", str(exc)) from None
    from harness.runtime.run_env import subprocess_env

    # The read may renew the sign-in (its usage request needs it): the account's sign-in is
    # this process's until it answers (claude_code.SignInHold).
    hold = cc.SignInHold()
    try:
        p = subprocess.Popen(argv, env=subprocess_env(_env(), harness_tools=False),
                             cwd=str(cc.work_dir()), stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                             bufsize=1, start_new_session=True)
    except BaseException:
        hold.release()
        raise
    answer = None
    try:
        p.stdin.write(json.dumps({"type": "control_request", "request_id": REQUEST_ID,
                                  "request": {"subtype": "get_usage", "skip_behaviors": True}})
                      + "\n")
        p.stdin.flush()
        deadline = time.monotonic() + timeout
        for line in _lines(p, deadline):
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue            # a JSON line that is not an object (an array, a number)
            resp = msg.get("response")
            if msg.get("type") == "control_response" and isinstance(resp, dict) \
                    and resp.get("request_id") == REQUEST_ID:
                answer = resp
                break
    finally:
        cc.renewal_ended(p)
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            from harness.runtime import switchgate

            switchgate.kill_tree(p)
        hold.release()
    if answer is None:
        raise QuotaError("no_answer", saying("Claude Code did not report the plan's usage in "
                                             "time."))
    if answer.get("subtype") != "success":
        raise QuotaError("refused", saying(
            "Claude Code did not report the plan's usage: {why}",
            why=str(answer.get("error"))[:200]) if answer.get("error") else saying(
            "Claude Code did not report the plan's usage: no reason given"))
    body = answer.get("response")
    if not isinstance(body, dict):
        raise QuotaError("malformed", saying("Claude Code's usage answer is not in the shape it "
                                             "documents."))
    return body


# An ISO 8601 time with a zone as a Unix time; None without a zone or when invalid.
def _epoch(iso) -> float | None:
    if not isinstance(iso, str) or not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return dt.timestamp() if dt.tzinfo else None


# A number from 0 to 100 rounded to 0.1; None for anything else.
def _pct(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float) or not 0 <= float(v) <= 100:
        return None
    return round(float(v), 1)


# ``get_usage``'s answer as the snapshot's reading: the windows in ``WINDOWS``, usage
# credits as a balance and (when ``is_enabled`` is a boolean) a verified setting, the
# subscription type as the tier, and a note plus ``earlier`` when the answer has windows
# but no ``limits`` list (Claude Code's own saved reading, up to an hour old).
# Errors: QuotaError ``no_reading`` without ``rate_limits``.
def parse(body: dict) -> dict:
    rl = body.get("rate_limits")
    if not isinstance(rl, dict):
        raise QuotaError("no_reading", saying("Claude Code reported no plan usage for this "
                                              "sign-in."))
    windows = []
    for key, name in WINDOWS:
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        used = _pct(w.get("utilization"))
        windows.append({"id": key, "name": name, "used_percent": used,
                        "remaining_percent": round(100 - used, 1) if used is not None else None,
                        "resets_at": _epoch(w.get("resets_at"))})
    balances, settings = [], []
    ex = rl.get("extra_usage")
    if isinstance(ex, dict):
        # A number as given, or None (booleans included).
        def cents(v):
            return v if isinstance(v, int | float) and not isinstance(v, bool) else None

        balances.append({"id": "usage_credits", "kind": "credits", "name": "Usage credits",
                         "used_cents": cents(ex.get("used_credits")),
                         "monthly_limit_cents": cents(ex.get("monthly_limit")),
                         "no_cap_of_its_own": ex.get("monthly_limit") is None,
                         "used_percent": _pct(ex.get("utilization")),
                         "currency": str(ex.get("currency") or "") or None})
        if isinstance(ex.get("is_enabled"), bool):
            settings.append({"id": "usage_credits", "name": "Usage credits can pay for requests",
                             "state": "on" if ex["is_enabled"] else "off", "verified": True,
                             "url": LIMITATION["url"]})
    sub = str(body.get("subscription_type") or "")
    notes = []
    if windows and not isinstance(rl.get("limits"), list):
        # Claude Code answers from its own saved reading (up to an hour old)
        # when Anthropic's usage read fails, and that copy has no ``limits``
        # (seen in Claude Code 2.1.285, @203922243): said, since it carries no date.
        notes.append("Claude Code may have answered from its own earlier reading (up to an "
                     "hour old).")
    return {"tier": {"name": sub, "raw": sub} if sub else None, "windows": windows,
            "balances": balances, "settings": settings, "notes": notes,
            # The card marks such a reading as possibly out of date (quota.view).
            "earlier": bool(notes)}


# The reading: ``claude auth status`` (tier, and that a Claude account is signed in),
# then ``get_usage``; the status's subscription is the tier when the answer has none.
# Errors: QuotaError ``unavailable``, ``not_connected``, or through ``get_usage`` and
#   ``parse``.
# Side effects: Starts Claude Code processes (no model request).
def read(*, cwd: Path | None = None, timeout: float = 45.0) -> dict:
    from harness.subscription import claude_code as cc
    from harness.subscription import claude_signin

    try:
        acc = claude_signin.status()      # claude auth status --json: the tier, and who
    except cc.Unavailable as exc:
        raise QuotaError("unavailable", str(exc)) from None
    if not acc.get("connected") or acc.get("auth_state") != "connected":
        raise QuotaError("not_connected", saying("Claude Code is not signed in with a Claude "
                                                 "account."))
    reading = parse(get_usage(timeout))
    if reading["tier"] is None and acc.get("subscription"):
        reading["tier"] = {"name": acc["subscription"], "raw": acc["subscription"]}
    return {**reading, "via": "Claude Code: auth status and its /usage read (get_usage)"}
