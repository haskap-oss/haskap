# harness/subscription/claude_signin.py
# Purpose: The Claude subscription's sign-in (Claude Code's own ``claude auth login``), its account record, status and sign-out.
# Used by: harness.host.cli, harness.install, harness.providers.accounts,
#   harness.providers.connections, harness.providers.plan_names, harness.providers.quota and 7 other
#   modules.
# Claude Code documents ``claude auth login`` (``--claudeai`` signs in with a Claude
# subscription) and, where the browser cannot return to Claude Code's callback, a code
# Anthropic's page shows that is pasted at Claude Code's prompt
# (code.claude.com/docs/en/authentication); run without a terminal, the pinned version
# always takes that path. This module can drive that path from Haskap's page
# (``start``, ``submit``: Haskap writes the pasted code to Claude Code's input and
# keeps nothing of it; Claude Code holds the PKCE verifier and makes the exchange),
# but that step is restricted by ``route_policy`` (``SIGNIN_RELAY``): while the
# restriction stands, ``start`` starts no process and answers with the reason and
# ``terminal_command``, and ``submit`` accepts no code. The sign-in Haskap offers is
# the same command run in a terminal on the execution computer; ``status`` then reads
# the result (``claude auth status --json``: who, how; no credential). Signing out is
# ``claude auth logout``. A sign-in Anthropic ends is kept as ``expired`` (marked by
# the runtime when a request is refused and renewal fails), so the page says Claude
# ended it.

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from harness.runtime import run_control
from harness.runtime.language import kept
from harness.runtime.run_env import subprocess_env
from harness.subscription import claude_code as cc
from harness.ui.words import saying

ROUTE = "claude-code"
ATTEMPT_SECONDS = 600
# Where the pinned version sends a person to sign in; anything else is not
# shown.
SIGNIN_HOSTS = ("claude.com", "claude.ai", "platform.claude.com")
STANDIN_PAGE_ENV = "HASKAP_CLAUDE_STANDIN_PAGE"
USAGE_URL = "https://claude.ai/settings/usage"
MESSAGES = {
    "starting": "Starting Claude Code’s sign-in.",
    "waiting": "Sign in on Anthropic’s page, then paste the code it shows.",
    "exchanging": "Claude Code is finishing the sign-in.",
    "signed_in": "Signed in.",
    "failed": "The sign-in did not finish.",
    "cancelled": "Sign-in cancelled.",
    "expired": "The sign-in took too long. Start again.",
    "not_a_code": ("Claude Code could not read that as a code. Paste the whole code "
                   "Anthropic’s page shows."),
}
# The address, once Claude Code has printed all of it (a chunk can end
# inside it).
_URL = re.compile(r"(https?://\S+/oauth/authorize\?\S+)\s")
# What the pinned version prints when what was pasted is not a code it can
# use; it then waits for another. 2.1.296 said "Invalid code"; 2.1.328 (and 2.1.332) says
# "That doesn't look like the full code. Copy all of it, including the # in the
# middle." Both are read (an apostrophe either way: ``_plain``).
_NOT_A_CODE = ("Invalid code", "doesn't look like the full code")
# What it prints, and exits on, when Anthropic refused a code: 2.1.296 "Invalid code" or
# a login failure with status code 400 or invalid_grant; 2.1.328 and 2.1.332 "Couldn't log in: That
# code wasn't accepted. It may be incomplete, expired, already used, or from an earlier
# sign-in attempt. ...".
_REFUSED_CODE = ("invalid code", "invalid_grant", "code wasn't accepted")


# ``text`` with typographic apostrophes as plain ones, for matching Claude Code's words.
def _plain(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'")

_lock = threading.Lock()
_attempt: dict = {}
# When the reading of Claude Code's sign-in that the account record holds
# began, as its place in the order readings begin (_begin_reading: a clock
# would not do, Windows' monotonic clock moves only every 15.6 ms or so).
# Readings overlap (each drawing of the card asks, and a sign-out asks), and a
# slow one begun before a change must not save what Claude Code said before it
# over what it says after.
_read_began = 0
_readings = itertools.count(1)


# Returns: The place of a reading begun now in the order readings begin (one more than the
#   last one's).
def _begin_reading() -> int:
    with _lock:
        return next(_readings)
_proc: subprocess.Popen | None = None
_out: list[str] = []


# The account record file beside Claude Code's home.
def _account_path() -> Path:
    return cc.home().parent / "claude-code-account.json"


# The account as Haskap last saw it (state ``connected``, ``expired`` or
# ``other_method``), or None. No secret.
def account() -> dict | None:
    try:
        rec = json.loads(_account_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("state") in (
        "connected", "expired", "other_method") else None


# Writes the account record as a private file, or removes it (None).
def _save_account(rec: dict | None) -> None:
    from harness.runtime.provider_keys import _write_private

    if rec is None:
        _account_path().unlink(missing_ok=True)
        return
    _write_private(_account_path(), rec)


# Merges ``fields`` into the saved account record under the module lock.
# Returns: The record, or None when there is none.
def update_account(**fields) -> dict | None:
    with _lock:
        rec = account()
        if rec is None:
            return None
        rec.update(fields)
        _save_account(rec)
        return rec


# A salted fingerprint of Claude's organisation id (the id is not kept).
def org_hash(org_id: str) -> str:
    from harness.runtime.provider_keys import salted_fingerprint

    return salted_fingerprint("claude-org", org_id)


# The desktop app's container (desktop/windows/backend/entrypoint.py, staged in
# the package at desktop/entrypoint.py), as its engine reaches it, and the
# command there that runs ``terminal_command``'s sign-in.
DESKTOP_CONTAINER = "haskap-desktop"
DESKTOP_SIGNIN = ("/opt/haskap/.venv/bin/python /opt/haskap/desktop/entrypoint.py "
                  "claude-signin")


# The sign-in command for a person at a terminal on the execution computer: the
# pinned Claude Code with a ``CLAUDE_CONFIG_DIR`` of Haskap's that only this sign-in uses
# (``cc.terminal_dir``: no run can have planted anything there), started in that folder too, so
# no project's settings count. On the Mac's native runtime
# (``native_claude``) it is the official CLI with no ``CLAUDE_CONFIG_DIR``, because
# that runtime reads the CLI's own default sign-in and Claude Code keeps the sign-in
# of another configuration directory apart. In the desktop app's container, which the
# person has no terminal in, it is the command on their own computer that attaches a
# terminal to the same sign-in in the container (``desktop_terminal_command``).
def terminal_command() -> str:
    from harness.subscription import native_claude

    if os.environ.get("HASKAP_DESKTOP_CONTAINER") == "1":
        return desktop_terminal_command()
    found = cc.installed()
    binary = str(found["binary"]) if found else "claude"
    if native_claude.enabled():
        return f"{shlex.quote(binary)} auth login --claudeai"
    if sys.platform == "win32":
        # Pasted into PowerShell, Windows' terminal: its variable form and call operator.
        def ps(s: str) -> str:
            return "'" + s.replace("'", "''") + "'"

        folder = ps(str(cc.terminal_dir()))
        return (f"Push-Location {folder}; $env:CLAUDE_CONFIG_DIR = {folder}; "
                f"& {ps(binary)} auth login --claudeai; Pop-Location")
    folder = shlex.quote(str(cc.terminal_dir()))
    return (f"env -C {folder} CLAUDE_CONFIG_DIR={folder} "
            f"{shlex.quote(binary)} auth login --claudeai")


# The command, run in a terminal on the person's computer, that opens Claude Code's own
# sign-in in the desktop app's container: through Docker (Windows, Docker Desktop)
# or the managed Windows VM, by the engine the launcher recorded
# (``HASKAP_DESKTOP_ENGINE``; Docker when it recorded none).
def desktop_terminal_command() -> str:
    inner = f"docker exec -it {DESKTOP_CONTAINER} {DESKTOP_SIGNIN}"
    engine = os.environ.get("HASKAP_DESKTOP_ENGINE", "")
    if engine == "windows-vm":
        return ('ssh -t -F "$env:LOCALAPPDATA\\Haskap\\vm\\ssh_config" '
                f"haskap-desktop sudo {inner}")
    return inner


# Where the page says to run ``terminal_command``, when that is not the execution
# computer it names: in the desktop app's container, the person's own computer (the
# container's host name means nothing to them). "" elsewhere.
def terminal_where() -> str:
    if os.environ.get("HASKAP_DESKTOP_CONTAINER") == "1":
        return "On this computer, outside the Haskap app"
    return ""


# The sign-in address to show: Anthropic's as Claude Code printed it, or in a
# local-only instance with a stand-in page, that page with the same query.
# Errors: cc.Unavailable for an address that is not https on ``SIGNIN_HOSTS``.
def _shown_url(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    page = os.environ.get(STANDIN_PAGE_ENV, "")
    if cc.standin() is not None and page:
        return page.rstrip("/") + "/oauth/authorize?" + u.query
    if u.scheme != "https" or (u.hostname or "") not in SIGNIN_HOSTS:
        raise cc.Unavailable("Claude Code named a sign-in page Haskap will not open: "
                             f"{u.scheme}://{u.hostname}")
    return url


# ------------------------------------------------------------------ the flow

# Reads Claude Code's sign-in output until it ends: takes the sign-in address, notices
# a refused paste (``_NOT_A_CODE``: the attempt goes back to waiting), and keeps its
# last lines (without the address). The pasted code is not echoed without a terminal.
# Then settles the attempt (``_finished``).
def _reader(proc: subprocess.Popen, attempt_id: str) -> None:
    assert proc.stdout is not None
    buf = ""
    while True:
        try:
            chunk = os.read(proc.stdout.fileno(), 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk.decode("utf-8", "replace")
        with _lock:
            if _attempt.get("id") != attempt_id:
                continue
            if not _attempt.get("url"):
                m = _URL.search(buf)
                if m:
                    try:
                        _attempt.update(url=_shown_url(m.group(1)), status="waiting",
                                        message=MESSAGES["waiting"])
                    except cc.Unavailable as exc:
                        _attempt.update(status="failed", message=str(exc))
            plain = _plain(buf)
            refused = sum(plain.count(m) for m in _NOT_A_CODE)
            if refused > _attempt.get("refused", 0):
                # Claude Code read the paste, could not use it, and waits for
                # another: the sign-in is still open.
                _attempt["refused"] = refused
                if _attempt.get("status") == "exchanging":
                    _attempt.update(status="waiting", message=MESSAGES["not_a_code"])
            lines = [ln.strip() for ln in buf.replace("\r", "\n").split("\n") if ln.strip()]
            _out[:] = [ln for ln in lines if "oauth/authorize" not in ln][-6:]
    code = proc.wait()
    _finished(attempt_id, code)


# Settles the attempt when Claude Code's sign-in process exits with ``code``: failed
# with Claude Code's last words, or signed in once ``claude auth status`` confirms a
# Claude sign-in (another method fails it). A cancelled, expired or replaced attempt
# is left as it is.
def _finished(attempt_id: str, code: int) -> None:
    with _lock:
        if _attempt.get("id") != attempt_id or _attempt.get("status") in ("cancelled", "expired"):
            return
        said = " ".join(_out[-3:])
        if code != 0:
            _attempt.update(status="failed", message=_failure(said))
            return
    try:
        rec = _record_status(signed_in=True)
    except cc.Unavailable as exc:
        with _lock:
            _attempt.update(status="failed", message=str(exc))
        return
    with _lock:
        if rec.get("state") == "connected":
            _attempt.update(status="signed_in", message=MESSAGES["signed_in"], account=public(rec))
        else:
            _attempt.update(status="failed", message=_other_method_message(rec))


# The person's message for a failed sign-in, from what Claude Code last printed.
def _failure(said: str) -> str:
    low = _plain(said).lower()
    if any(m in low for m in _REFUSED_CODE) or (
            "login failed" in low and "status code 400" in low):
        return ("Anthropic did not accept that code. Codes work once and only for the sign-in "
                "that showed them: start again.")
    if said:
        return "Claude Code: " + said.replace("Paste code here if prompted >", "").strip()[:300]
    return MESSAGES["failed"]


# Why the sign-in may not be driven from Haskap's page (``route_policy`` restriction
# on ``SIGNIN_RELAY``), as the bare reason, or "". The terminal sign-in is never
# refused here.
def relay_refusal() -> str:
    from harness.providers import route_policy

    r = route_policy.restriction(ROUTE, route_policy.SIGNIN_RELAY)
    # The route itself is available: only this step is not, so the reason is
    # said as it is, not as "Not available in Haskap".
    return r.reason if r is not None else ""


# Starts a sign-in from the page, or shows the one already waiting.
# Returns: While the relay is restricted, {"status": "terminal", "error", "message",
#   "terminal"} and nothing starts. Otherwise ``view()`` after up to 30 s waiting for
#   the sign-in address (the attempt fails if none appears).
# Errors: cc.Unavailable through ``jail_argv``.
# Side effects: Cancels an earlier attempt; starts ``claude auth login --claudeai`` in
#   Claude Code's sandbox on a thread of its own.
def start() -> dict:
    if why := relay_refusal():
        return {"status": "terminal", "error": why, "message": why,
                "terminal": terminal_command(), "terminal_where": terminal_where()}
    with _lock:
        joined = _attempt.get("status") in ("starting", "waiting", "exchanging") and \
            _proc is not None and _proc.poll() is None and \
            time.time() < _attempt.get("expires_at", 0)
    if joined:
        return {**view(), "joined": True}
    cancel()
    cc.prepare()
    argv = cc.jail_argv(["auth", "login", "--claudeai"])
    attempt_id = uuid.uuid4().hex[:16]
    with _lock:
        _out.clear()
        _attempt.clear()
        _attempt.update(id=attempt_id, status="starting", message=MESSAGES["starting"],
                        started_at=time.time(), expires_at=time.time() + ATTEMPT_SECONDS)
    threading.Thread(target=_run, args=(argv, attempt_id), daemon=True,
                     name="claude-signin").start()
    deadline = time.time() + 30
    while time.time() < deadline:
        with _lock:
            if _attempt.get("status") != "starting":
                break
        time.sleep(0.1)
    with _lock:
        if _attempt.get("id") == attempt_id and _attempt.get("status") == "starting":
            _stop_proc()
            _attempt.update(status="failed", message="Claude Code did not show a sign-in "
                                                      "address. " + " ".join(_out[-2:])[:200])
    return view()


# Returns: what asks Claude Code for its full sign-in link against the stand-in, {} elsewhere.
#   Since 2.1.330 it prints a short one (claude.ai's authorize page, with its scopes and
#   client and its code challenge, no state: the pinned 2.1.332's sign-in link code), unless
#   CLAUDE_CODE_FULL_SIGN_IN_LINK is set ("to print the full sign-in link, if the short one
#   shows an error or a script reads values from it", its 2.1.330 changelog). The stand-in's page
#   reads the state and challenge from the link (tests.support.claude_standin); a person is
#   shown the link Claude Code prints by itself, as without Haskap (on SIGNIN_HOSTS either way).
def _link_env() -> dict[str, str]:
    return {"CLAUDE_CODE_FULL_SIGN_IN_LINK": "1"} if cc.standin() is not None else {}


# Starts Claude Code's sign-in from this thread and reads it to its end. The sandbox's
# ``--die-with-parent`` fires when the starting thread ends, so the process is
# started here, on a thread that lasts as long as it does, not on a page request's.
# A process whose attempt was cancelled or replaced meanwhile is killed at once.
def _run(argv: list[str], attempt_id: str) -> None:
    global _proc
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                env=subprocess_env(cc.env(**_link_env()), harness_tools=False),
                                cwd=str(cc.work_dir()), start_new_session=True)
    except OSError as exc:
        with _lock:
            if _attempt.get("id") == attempt_id:
                _attempt.update(status="failed", message=f"Claude Code did not start: {exc}")
        return
    with _lock:
        current = _attempt.get("id") == attempt_id and _attempt.get("status") == "starting"
        if current:
            _proc = proc
    if not current:
        # Cancelled, or replaced, before it started.
        try:
            run_control.signal_popen_group(proc, run_control.KILL)
        except ProcessLookupError:
            pass
        proc.wait()
        for s in (proc.stdin, proc.stdout):
            if s is not None:
                s.close()
        return
    _reader(proc, attempt_id)


# Writes the code Anthropic's page showed to Claude Code's input; nothing of it is
# kept.
# Returns: ``view()`` with ``error`` when refused (relay restricted, no sign-in
#   waiting, expired, or text that cannot be a code); else ``wait(30)``.
def submit(code: str) -> dict:
    code = (code or "").strip()
    refused = relay_refusal()
    if refused:
        del code
        return {**view(), "error": refused}
    with _lock:
        # view() takes the lock itself: only decided here, answered below.
        if _attempt.get("status") != "waiting" or _proc is None or _proc.poll() is not None:
            refused = "No sign-in is waiting for a code. Start again."
        elif time.time() > _attempt.get("expires_at", 0):
            _stop_proc()
            _attempt.update(status="expired", message=MESSAGES["expired"])
            refused = MESSAGES["expired"]
        elif not code or len(code) > 4096 or any(c in code for c in "\r\n\0"):
            refused = "Paste the code exactly as Anthropic’s page shows it."
        else:
            _attempt.update(status="exchanging", message=MESSAGES["exchanging"])
            proc = _proc
    if refused:
        return {**view(), "error": refused}
    try:
        assert proc.stdin is not None
        proc.stdin.write(code.encode() + b"\n")
        proc.stdin.flush()
    except (OSError, AssertionError):
        with _lock:
            _attempt.update(status="failed", message="Claude Code stopped before it read the code.")
    del code
    return wait(30)


# Waits up to ``seconds`` while the attempt is starting or exchanging.
# Returns: ``view()``.
def wait(seconds: float) -> dict:
    end = time.time() + seconds
    while time.time() < end:
        with _lock:
            if _attempt.get("status") not in ("starting", "exchanging"):
                break
        time.sleep(0.1)
    return view()


# The current attempt as the page may show it (no code, no output); an attempt past
# its time is cancelled as expired here. {"status": "none"} when there is none.
def view() -> dict:
    with _lock:
        a = dict(_attempt)
    if not a:
        return {"status": "none"}
    if a.get("status") in ("waiting", "starting", "exchanging") and \
            time.time() > a.get("expires_at", 0):
        cancel(expired=True)
        with _lock:
            a = dict(_attempt)
    out = {k: a[k] for k in ("id", "status", "url", "expires_at", "message", "account")
           if k in a}
    return out


# Ends the sign-in process group (SIGTERM, then SIGKILL after 5 s) and closes its
# pipes. The caller holds ``_lock``.
def _stop_proc() -> None:
    global _proc
    p, _proc = _proc, None
    if p is None:
        return
    if p.poll() is None:
        try:
            run_control.signal_popen_group(p, signal.SIGTERM)
            p.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                run_control.signal_popen_group(p, run_control.KILL)
            except ProcessLookupError:
                pass
    for s in (p.stdin, p.stdout):
        try:
            if s is not None:
                s.close()
        except OSError:
            pass


# Stops the running attempt, marking a live one cancelled (or ``expired``).
# Returns: ``view()``.
def cancel(expired: bool = False) -> dict:
    with _lock:
        live = _attempt.get("status") in ("starting", "waiting", "exchanging")
        _stop_proc()
        if live:
            st = "expired" if expired else "cancelled"
            _attempt.update(status=st, message=MESSAGES[st])
    return view()


# ------------------------------------------------------------------ the account

# What Claude Code says now (``claude auth status``), kept as the account record. A
# reading begun before a later one already kept is discarded. Not signed in removes
# the record, except an ``expired`` one (Claude ended it). A kept ``expired`` state
# stays until a new sign-in (``signed_in``) or a completed call shows it works.
# Returns: The record, or {"state": "not_connected"}.
# Errors: cc.Unavailable through ``auth_status``.
# Side effects: Writes the record; after a new sign-in (signed_in) or the person's Check
#   sign-in (connect) clears the route's disconnection marker.
def _record_status(*, signed_in: bool = False, connect: bool = False) -> dict:
    global _read_began
    began = _begin_reading()
    st = cc.auth_status()
    with _lock:
        prior = account() or {}
        if began < _read_began:
            # A later reading is already kept: this one is older news.
            return prior or {"state": "not_connected"}
        _read_began = began
        if not st.get("loggedIn"):
            if prior.get("state") == "expired":
                # Claude ended the sign-in and Claude Code, failing to renew
                # it, let it go: still "Claude ended it", not "signed out
                # here". Sign out (disconnect) removes the record.
                return prior
            _save_account(None)
            return {"state": "not_connected"}
        method = str(st.get("authMethod") or "")
        org = org_hash(str(st.get("orgId") or "")) if st.get("orgId") else ""
        same = prior.get("email") == st.get("email") and prior.get("org") == org
        rec = {"version": 1,
               "state": "connected" if method == cc.SUBSCRIPTION_METHOD else "other_method",
               "auth_method": method, "email": str(st.get("email") or "")[:200], "org": org,
               "subscription": str(st.get("subscriptionType") or "")[:40],
               # The plan's rate-limit tier as Claude Code reports it beside the subscription
               # type ("max_5x", "max_20x"): its multiplier names the plan (Claude Max 5x).
               "plan_tier": str(st.get("planTier") or "")[:40],
               "api_key_source": str(st.get("apiKeySource") or "")[:40],
               "connected_at": prior.get("connected_at") if same else time.time(),
               "limit": prior.get("limit") if same else None,
               # What Claude reported with the last request (the runtime
               # writes it); another account's is not this one's.
               "extra_usage": prior.get("extra_usage") if same else None,
               "cli_version": cc.pinned_version(), "checked_at": time.time()}
        if same and prior.get("state") == "expired" and rec["state"] == "connected" and \
                not signed_in:
            # Claude Code still holds a sign-in that a request found ended;
            # only a completed call (or a new sign-in) shows it works again.
            rec["state"] = "expired"
        _save_account(rec)
    if signed_in or connect:
        # Signing in again (or Check sign-in after a sign-in in Claude Code itself) is
        # connecting the route again: a disconnection marker (harness.providers.accounts)
        # ends here.
        from harness.providers import accounts

        with contextlib.suppress(OSError):
            accounts.clear_disconnected("claude-code")
    return rec


# Claude Code's sign-in as it reports it now, with the account record brought in line.
# Reads no credential and sends no model request.
# Returns: ``public`` of the record.
# connect: the person chose Check sign-in after Sign in with Claude (Anthropic's rules keep
#   that sign-in in Claude Code itself, so this is how the route is connected again): a
#   signed-in Claude Code then also ends the route's disconnection marker, as a sign-in made
#   from the page does. The card's own background re-read leaves it False, so a Disconnect
#   is never undone without a click.
def status(*, connect: bool = False) -> dict:
    rec = _record_status(connect=connect)
    return public(rec if rec.get("state") != "not_connected" else None)


# Signs out with ``claude auth logout``, then reads ``claude auth status`` to see
# whether a sign-in remains. The account record is removed only when Claude Code
# reports none; a key or helper set up another way is named as what stays.
# Returns: {"removed", "error" ("" when removed), "account"}.
def disconnect() -> dict:
    cancel()
    from harness.subscription import native_claude
    if native_claude.enabled():
        # Disconnecting Haskap revokes its connection generation via accounts,
        # without signing the person's shared official CLI out of other apps.
        with _lock:
            _save_account(None)
            _attempt.clear()
        return {"removed": True, "error": "", "account": {"connected": False, "auth_state": "not_connected"}}
    error, removed = "", False
    try:
        proc = cc.run(["auth", "logout"], timeout=60)
        removed = proc.returncode == 0
        if not removed:
            error = (proc.stdout.strip() or proc.stderr.strip() or "Claude Code did not sign "
                     "out").splitlines()[-1][:300]
    except (cc.Unavailable, subprocess.TimeoutExpired) as exc:
        error = str(exc) or "Claude Code did not sign out in time"
    global _read_began
    began = _begin_reading()
    try:
        st = cc.auth_status()
    except cc.Unavailable:
        st = None
    still = None if st is None else bool(st.get("loggedIn"))
    with _lock:
        if st is not None:
            _read_began = max(_read_began, began)
        if still is False:
            _save_account(None)
            removed = True
            # (Claude Code forgets the sign-ins to tool servers stored beside its own.)
            from harness.subscription import tool_signins
            with contextlib.suppress(OSError):
                tool_signins.forget()
        elif still:
            # Claude Code's sign-out removes its own sign-in; a key or helper
            # set up another way stays, and Claude Code goes on using it.
            removed = False
            method = str(st.get("authMethod") or "")
            if method != cc.SUBSCRIPTION_METHOD:
                how = METHOD_WORDS.get(method, "another method")
                error = (f"Claude Code is still signed in with {how}, which its sign-out does not "
                         f"remove. Remove it from Claude Code's settings in {cc.config_dir()}.")
            else:
                error = error or "Claude Code is still signed in."
        _attempt.clear()
    return {"removed": removed, "error": "" if removed else error, "account": public()}


# ``claude auth status``'s ``authMethod`` values other than a Claude
# sign-in, in words (``claude_code.SUBSCRIPTION_METHOD``).
METHOD_WORDS = {"api_key": "an API key", "api_key_helper": "an API key helper",
                "oauth_token": "a long-lived token", "third_party": "a cloud provider's credentials"}
# The same words as sayings, so a sentence that names the method is said in the person's
# language (harness.ui.words.saying).
METHOD_SAID = {"api_key": saying("an API key"), "api_key_helper": saying("an API key helper"),
               "oauth_token": saying("a long-lived token"),
               "third_party": saying("a cloud provider's credentials")}


# Why a Claude Code sign-in that is not a Claude subscription cannot be used here, kept as
# its English with its saying (language.kept): the page says it in the person's language.
def _other_method_message(rec: dict) -> str:
    how = METHOD_SAID.get(str(rec.get("auth_method") or ""), saying("another method"))
    return kept(saying("Claude Code is signed in with {how}, not a Claude account. This route "
                       "uses only a Claude sign-in: sign out, then choose Sign in with Claude. "
                       "For API billing, use the Anthropic API route.", how=how))


# Why a run cannot use the Claude subscription now (not installed, not signed in,
# ended, another method), or "". Kept as its English with its saying (language.kept): what
# a run, a model or a chain's words read is the English; the page says it in the person's
# language (language.shown).
def run_refusal() -> str:
    rec = account()
    if cc.installed() is None:
        from harness.subscription import native_claude
        if native_claude.enabled():
            return kept(saying("The native Claude workflow adapter requires Claude Code "
                               "{version} installed and signed in on this Mac.",
                               version=cc.pinned_version()))
        return kept(saying("the Claude subscription needs Claude Code {version} on the "
                           "execution computer. Run ./setup.sh install claude-code there",
                           version=cc.pinned_version()))
    if rec is None:
        return kept(saying("no Claude account is signed in. Choose Sign in with Claude in "
                           "Settings, Models"))
    if rec.get("state") == "expired":
        return kept(saying("Claude ended the sign-in. Choose Sign in with Claude again in "
                           "Settings, Model providers"))
    if rec.get("state") == "other_method":
        return _other_method_message(rec)
    return ""


# What the page may show of the account (state and the non-empty email,
# subscription, auth method, connected_at, limit, checked_at, extra_usage); never a
# credential or token.
def public(rec: dict | None = None) -> dict:
    rec = account() if rec is None else rec
    if not rec:
        return {"connected": False, "auth_state": "not_connected"}
    out = {"connected": True, "auth_state": rec.get("state", "connected")}
    for k in ("email", "subscription", "auth_method", "connected_at", "limit",
              "checked_at", "extra_usage"):
        if rec.get(k) not in (None, "", [], {}):
            out[k] = rec[k]
    return out
