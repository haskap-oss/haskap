# tests/subscriptions/test_claude_signin.py
# Purpose: Checks Sign in with Claude: Claude Code's own sign-in, started and watched by
#   Haskap, the Claude subscription route it makes usable, and the page server's sign-in
#   endpoints.
# Used by: pytest (scripts/run_tests.py collects it).
# The pinned Claude Code runs unmodified in its own sandbox against the stand-in
# Anthropic (tests/support/claude_standin.py), whose only way in is the stand-in's
# proxy: it serves the sign-in page a person would use, gives tokens only to the holder
# of the PKCE verifier whose challenge was approved, and records every exchange, request
# and revocation, so a test can tell that Claude Code, not Haskap, made the exchange.
# Nothing here reaches Anthropic. The route's states, the shown address in production
# and the wording are unit-level; everything else runs the real binary and is skipped
# where it is not installed (HASKAP_CLAUDE_TESTS=required fails instead).

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.providers import accounts
from harness.subscription import claude_code as cc
from harness.subscription import claude_signin as si
from tests.support import claude_fixture
from tests.support.claude_fixture import code_from_page, needs_claude, running
from tests.support.claude_standin import CLIENT_ID

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

REAL = needs_claude()
INSTALLED = {"version": "2.1.285", "home": Path("/nonexistent"), "binary": Path("/nonexistent/claude")}


# Saves a Claude sign-in account record with defaults, fields overriding.
# Returns: The record.
def _record(**fields) -> dict:
    rec = {"version": 1, "state": "connected", "auth_method": "claude.ai",
           "email": "owner@example.org", "org": "0123456789abcdef", "subscription": "max",
           "connected_at": time.time() - 60, "verified": {}, "limit": None,
           "cli_version": "2.1.285", "checked_at": time.time(), **fields}
    si._save_account(rec)
    return rec


# Returns the current claude-code route.
def _route() -> accounts.Route:
    return accounts.routes()["claude-code"]


# Returns every file under the given roots that exist.
def _tree_files(*roots: Path) -> list[Path]:
    return [f for r in roots if r.exists() for f in r.rglob("*") if f.is_file()]


# Returns the files under roots whose bytes contain text.
def _holding(text: str, *roots: Path) -> list[str]:
    found = []
    for f in _tree_files(*roots):
        try:
            if text.encode() in f.read_bytes():
                found.append(str(f))
        except OSError:
            pass
    return found


# Returns the XDG state and config folders of this test.
def _state_dirs() -> list[Path]:
    return [Path(os.environ["XDG_STATE_HOME"]), Path(os.environ["XDG_CONFIG_HOME"])]


# --------------------------------------------------------------- the route

# Function-scoped fixture: declares the pinned Claude Code installed without running it.
@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(cc, "installed", lambda: INSTALLED)


# Checks that without an account the route is not connected and says to sign in.
def test_without_an_account_the_route_is_not_connected(installed):
    r = _route()
    assert (r.state, r.connected, r.usable) == ("not_connected", False, False)
    assert "Sign in with Claude" in r.reason, "it says what to do"


# Checks that a signed-in account makes the route ready with no model list.
def test_a_signed_in_account_is_ready_with_no_model_list(installed):
    _record()
    r = _route()
    assert (r.state, r.connected, r.permitted, r.usable) == ("ready", True, True, True)
    assert r.offered is None, "Claude Code documents no model list"
    assert "offered" not in r.view() and "verified" not in r.view()


# Checks that expired, other sign-in method and missing Claude Code each give the
# route's own state and a plain reason with what to do.
def test_each_state_of_the_account_is_a_state_of_the_route(installed, monkeypatch):
    _record(state="expired")
    r = _route()
    assert (r.state, r.usable, r.connected) == ("expired", False, True)
    assert "sign in again" in r.reason, "it says what to do"

    _record(state="other_method", auth_method="api_key", email="")
    r = _route()
    assert (r.state, r.usable) == ("other_method", False)
    assert r.reason == si._other_method_message({"auth_method": "api_key"})
    assert r.reason.startswith("Claude Code is signed in with an API key, not a Claude account.")
    assert "This route uses only a Claude sign-in" in r.reason

    _record()
    monkeypatch.setattr(cc, "installed", lambda: None)
    r = _route()
    assert (r.state, r.usable) == ("not_installed", False)
    assert "./setup.sh install claude-code" in r.reason, "the exact command"
    assert si.run_refusal().startswith(f"the Claude subscription needs Claude Code {cc.pinned_version()}")


# Checks that turning the route off makes it not permitted but keeps the sign-in.
def test_a_withdrawn_route_is_not_permitted_and_keeps_the_sign_in(installed):
    _record()
    accounts.set_permitted("claude-code", False)
    r = _route()
    assert (r.state, r.permitted, r.usable, r.connected) == ("not_permitted", False, False, True)
    assert r.reason == accounts.OFF_REASON
    accounts.set_permitted("claude-code", True)
    assert _route().usable


# Checks that a limit holds the route until its reset time, an unknown reset is said,
# and a passed reset holds nothing.
def test_a_limit_holds_the_route_until_claudes_reset_time(installed):
    reset = time.time() + 3600
    _record(limit={"kind": "exhausted", "at": time.time(), "reset_at": reset})
    r = _route()
    assert (r.state, r.usable) == ("limited", False)
    assert "usage limit" in r.reason and time.strftime("%H:%M", time.localtime(reset)) in r.reason
    _record(limit={"kind": "exhausted", "at": time.time(), "reset_at": None})
    r = _route()
    assert (r.state, r.limit["unknown_reset"], r.limit["reset_at"]) == ("limited", True, None), \
        "a reset time is never guessed"
    assert "no reset time was given" in r.reason
    _record(limit={"kind": "exhausted", "at": time.time() - 7200, "reset_at": time.time() - 60})
    assert _route().state == "ready", "a limit whose reset time has passed holds nothing"


# Checks that catalogue models are Available from what is known without a call, Fable
# included on Max (Anthropic includes Fable in Max) but not on Pro (billed to usage
# credits), and not on the separate API connection or when the route is off.
def test_a_model_on_the_route_is_available_from_what_is_known_not_from_a_call(installed):
    from harness.providers import availability

    _record()
    ref = next(m for m in availability.route_models("claude-code")
               if "fable" not in m and availability.catalogue_refusal("claude-code", m) is None)
    a = availability.of({"route": "claude-code", "model": ref})
    assert (a["available"], a["state"], a["reason"]) == (True, "Available", "")
    fable = availability.of({"route": "claude-code", "model": "anthropic/claude-fable-5-1"})
    assert fable["kind"] != "credit_billed", fable
    _record(subscription="pro")
    fable = availability.of({"route": "claude-code", "model": "anthropic/claude-fable-5-1"})
    assert fable["state"] == "Unavailable" and fable["kind"] == "credit_billed"
    assert "(Pro)" in fable["reason"] and "Max and Ultra include it" in fable["reason"]
    _record()
    # code.claude.com: "Use v2.1.293 or later with Haiku 5.5"; the pinned
    # Claude Code (2.1.296) is: Available on the subscription like the others.
    haiku = availability.of({"route": "claude-code", "model": "anthropic/claude-haiku-5-5"})
    assert (haiku["available"], haiku["state"], haiku["reason"]) == (True, "Available", "")
    assert availability.of({"route": "anthropic", "model": ref})["state"] == "Unavailable", \
        "the API is a separate connection, and none is connected"
    accounts.set_permitted("claude-code", False)
    assert availability.of({"route": "claude-code", "model": ref})["kind"] == "not_permitted"


# Checks that outside a stand-in the sign-in address is shown only on Anthropic's own
# HTTPS hosts, and that a named stand-in is ignored outside local-only mode.
def test_the_shown_address_is_anthropics_in_production(monkeypatch):
    for name in (cc.STANDIN_ENV, cc.STANDIN_CA_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(si.STANDIN_PAGE_ENV, "http://127.0.0.1:9/page")   # ignored without one
    assert cc.standin() is None
    q = "code=true&client_id=x&code_challenge=abc&code_challenge_method=S256&state=s"
    for host in ("claude.com/cai", "claude.ai", "platform.claude.com"):
        url = f"https://{host}/oauth/authorize?{q}"
        assert si._shown_url(url) == url
    for bad in (f"http://claude.com/cai/oauth/authorize?{q}",
                f"https://claude.com.example.org/oauth/authorize?{q}",
                f"https://127.0.0.1:9/oauth/authorize?{q}"):
        with pytest.raises(cc.Unavailable, match="will not open"):
            si._shown_url(bad)
    # Not a local-only instance: no stand-in is used even when one is named.
    monkeypatch.delenv("HASKAP_LOCAL_ONLY")
    monkeypatch.setenv(cc.STANDIN_ENV, "/nonexistent.sock")
    assert cc.standin() is None
    url = f"https://claude.com/cai/oauth/authorize?{q}"
    assert si._shown_url(url) == url


# Checks that the sign-in address is taken only once its whole line is printed.
def test_the_address_is_taken_only_once_claude_code_printed_all_of_it():
    whole = "https://claude.com/cai/oauth/authorize?code=true&state=abc\nPaste code here"
    assert si._URL.search(whole[:40]) is None
    assert si._URL.search(whole[:-20]) is None, "cut before its end"
    assert si._URL.search(whole).group(1) == whole.split("\n")[0]


# A stand-in `claude auth login --claudeai` for the tests below: prints what Claude Code prints
# before its prompt (the sign-in address on its own line), reads the pasted code from its input,
# and exits 0 when it is the one it expects, else 1 with a login failure.
_FAKE_LOGIN = """\
import sys
print("Opening browser to sign in...")
print("If the browser didn't open, visit:")
print(sys.argv[1], flush=True)
sys.stdout.write("Paste code here if prompted > ")
sys.stdout.flush()
code = sys.stdin.readline().strip()
sys.exit(0 if code == sys.argv[2] else 1)
"""

# The two forms of the sign-in address. The short one is what Claude Code prints since 2.1.330
# (claude.ai's authorize page, its scopes, client and challenge kept on Anthropic's side); the
# one here has that shape but its exact query was not read from a real run, so it is a stand-in
# for the form, not a copy of it. The full one is what it prints when
# CLAUDE_CODE_FULL_SIGN_IN_LINK is set.
_SIGN_IN_LINKS = [
    "https://claude.ai/oauth/authorize?z-qHjkuIetqu7v6IlQPVALTmVANvP9iRdt18wa5UrETQk",
    ("https://claude.com/cai/oauth/authorize?code=true&client_id=" + CLIENT_ID
     + "&response_type=code&redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback"
     "&scope=user%3Ainference+user%3Aprofile&code_challenge=abc&code_challenge_method=S256&state=s"),
]


# Points Claude Code's sign-in at a script that prints `link` as Claude Code does and accepts
# `code`; no stand-in is named, as in production.
def _fake_login(monkeypatch, tmp_path, link: str, code: str, given: dict) -> None:
    script = tmp_path / "login.py"
    script.write_text(_FAKE_LOGIN, encoding="utf-8")
    for name in (cc.STANDIN_ENV, cc.STANDIN_CA_ENV):
        monkeypatch.delenv(name, raising=False)

    def env(profile=None, net=None, **extra):
        given.update(extra)
        return {"PATH": os.environ["PATH"]}

    monkeypatch.setattr(cc, "installed", lambda: INSTALLED)
    monkeypatch.setattr(cc, "prepare", lambda: None)
    monkeypatch.setattr(cc, "env", env)
    monkeypatch.setattr(cc, "work_dir", lambda: tmp_path)
    monkeypatch.setattr(cc, "jail_argv",
                        lambda args: [sys.executable, "-I", str(script), link, code])
    monkeypatch.setattr(cc, "auth_status", lambda: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD, "email": "owner@example.org",
        "orgId": "org-1", "subscriptionType": "max"})
    claude_fixture.reset_state()


# Checks that Haskap handles the short sign-in link end to end as it does the full one, with a
# script for Claude Code that prints each form: the address is read from its output once whole,
# shown as printed (it is on Anthropic's own host), the sign-in waits for a code, the pasted code
# reaches the process unchanged and is kept nowhere, and the process's exit completes the
# sign-in. Outside a stand-in Haskap does not ask Claude Code for the full link.
@pytest.mark.parametrize("link", _SIGN_IN_LINKS, ids=["short", "full"])
def test_the_short_sign_in_link_is_handled_like_the_full_one(link, monkeypatch, tmp_path):
    code = "pasted-code#pasted-state"
    given: dict = {}
    _fake_login(monkeypatch, tmp_path, link, code, given)
    assert cc.standin() is None and si._link_env() == {}
    try:
        a = si.start()
        assert given == {}, "no full link is asked for outside the stand-in"
        assert (a["status"], a["url"]) == ("waiting", link), a
        assert a["message"] == si.MESSAGES["waiting"]
        out = si.submit(code)
        assert out["status"] == "signed_in" and out["message"] == "Signed in.", out
        assert out["account"]["email"] == "owner@example.org"
        assert code not in json.dumps(si.view()) and code not in " ".join(si._out)
    finally:
        claude_fixture.reset_state()


# Checks that a refused code ends a short-link sign-in as it ends a full-link one.
def test_a_refused_code_ends_a_short_link_sign_in(monkeypatch, tmp_path):
    _fake_login(monkeypatch, tmp_path, _SIGN_IN_LINKS[0], "the-code", {})
    try:
        a = si.start()
        assert (a["status"], a["url"]) == ("waiting", _SIGN_IN_LINKS[0]), a
        out = si.submit("another-code")
        assert out["status"] == "failed", out
    finally:
        claude_fixture.reset_state()


# --------------------------------------------------------------- the flow, with the real binary

# Checks that Claude Code makes the PKCE exchange, Haskap's record is 0600 and holds no
# token, the tokens are only in Claude Code's private folder, and the code is kept
# nowhere.
@REAL
@pytest.mark.toolchain
def test_sign_in_is_claude_codes_own_exchange_and_haskap_keeps_no_token_or_code(claude):
    world = claude.world
    a = si.start()
    assert a["status"] == "waiting" and a["message"] == si.MESSAGES["waiting"], a
    # The stand-in's sign-in page, with Claude Code's own query: its PKCE
    # challenge, its state, its client.
    assert a["url"].startswith(world.page + "/oauth/authorize?")
    for part in ("code_challenge=", "code_challenge_method=S256", "state=",
                 f"client_id={CLIENT_ID}"):
        assert part in a["url"]
    code = code_from_page(world, a["url"])
    out = si.submit(code)
    assert out["status"] == "signed_in" and out["message"] == "Signed in.", out
    assert out["account"]["email"] == "owner@example.org"
    # Claude Code made the exchange, with the verifier only it held.
    assert world.exchanges[-1] == {"ok": True, "pkce": True, "client_id": CLIENT_ID,
                                   "redirect_uri": "https://platform.claude.com/oauth/code/callback"}
    rec = si.account()
    assert (rec["state"], rec["auth_method"], rec["subscription"]) == ("connected", "claude.ai", "max")
    assert si.public()["auth_state"] == "connected"

    tokens = set(world.access) | set(world.refresh)
    assert tokens
    record = si._account_path()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(record.stat().st_mode) == 0o600
    text = record.read_text(encoding="utf-8")
    assert "sk-ant-" not in text and not any(t in text for t in tokens)
    # The tokens are in Claude Code's own directory, private, and nowhere
    # else Haskap writes.
    holders = {f for t in tokens for f in _holding(t, *_state_dirs())}
    assert holders and all(Path(f).is_relative_to(cc.signin_dir()) for f in holders), holders
    for f in holders:
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert stat.S_IMODE(Path(f).stat().st_mode) == 0o600, f
    # The code: in no file, not in what Claude Code printed, not in the
    # attempt.
    assert _holding(code, *_state_dirs()) == []
    assert code not in json.dumps(si.view()) and code not in " ".join(si._out)
    assert code.split("#")[0] not in json.dumps(si._attempt)


# Checks that a refused code signs nothing in and the attempt ends.
@REAL
@pytest.mark.toolchain
def test_a_code_anthropic_refuses_signs_nothing_in(claude):
    a = si.start()
    state = code_from_page(claude.world, a["url"]).split("#", 1)[1]
    out = si.submit("standin-not-approved#" + state)
    assert out["status"] == "failed", out
    assert out["message"] == ("Anthropic did not accept that code. Codes work once and only for "
                              "the sign-in that showed them: start again.")
    assert claude.world.exchanges[-1]["pkce"] is False
    assert si.account() is None and not cc.auth_status()["loggedIn"]
    assert si.submit("anything")["error"] == "No sign-in is waiting for a code. Start again."


# Checks that Claude Code's words for a refused code and for a paste that is not a code
# are read in both the pinned version's wording (2.1.328's, still 2.1.332's) and the earlier one (2.1.296),
# with either apostrophe; any other failure keeps Claude Code's own words.
@pytest.mark.parametrize("said", [
    ("Opening browser to sign in\u2026 Couldn't log in: That code wasn't accepted. It may be "
     "incomplete, expired, already used, or from an earlier sign-in attempt. Sign in again to "
     "get a new code."),
    "Couldn\u2019t log in: That code wasn\u2019t accepted.",
    "Paste code here if prompted > Invalid code",
    "Login failed: Request failed with status code 400",
    "OAuth error: invalid_grant",
])
def test_a_refused_code_is_read_in_the_old_and_the_new_wording(said):
    assert si._failure(said) == ("Anthropic did not accept that code. Codes work once and only "
                                 "for the sign-in that showed them: start again.")


def test_a_paste_that_is_not_a_code_is_read_in_the_old_and_the_new_wording():
    for said in (("Paste code here if prompted > That doesn't look like the full code. Copy "
                  "all of it, including the # in the middle."),
                 "That doesn\u2019t look like the full code.", "Invalid code"):
        plain = si._plain(said)
        assert sum(plain.count(m) for m in si._NOT_A_CODE) == 1, said
    assert si._failure("Couldn't log in: network unreachable") == \
        "Claude Code: Couldn't log in: network unreachable"


# Checks that a paste that is not a code leaves the sign-in waiting and the right code
# then finishes it.
@REAL
@pytest.mark.toolchain
def test_a_paste_that_is_not_a_code_leaves_the_sign_in_waiting(claude):
    a = si.start()
    out = si.submit("only-part-of-it")
    assert out["status"] == "waiting" and out["message"] == si.MESSAGES["not_a_code"], out
    assert si.submit("")["error"] == "Paste the code exactly as Anthropic’s page shows it."
    assert si.submit(code_from_page(claude.world, a["url"]))["status"] == "signed_in"


# Checks that Cancel ends Claude Code's sign-in process and leaves none running.
@REAL
@pytest.mark.toolchain
def test_cancel_ends_claude_codes_sign_in(claude):
    before = running()
    a = si.start()
    proc = si._proc
    assert proc is not None and proc.poll() is None and running() - before
    out = si.cancel()
    assert (out["id"], out["status"], out["message"]) == (a["id"], "cancelled", "Sign-in cancelled.")
    assert proc.poll() is not None and si._proc is None
    deadline = time.monotonic() + 10
    while running() - before and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not running() - before, "no Claude Code process is left"
    assert si.submit("x#y")["error"] == "No sign-in is waiting for a code. Start again."
    assert si.account() is None


# Checks that a sign-in left waiting past its time expires and accepts no code.
@REAL
@pytest.mark.toolchain
def test_a_sign_in_left_waiting_expires(claude, monkeypatch):
    a = si.start()
    proc = si._proc
    assert a["status"] == "waiting" and proc is not None
    # Its time runs out a second from now (started with ATTEMPT_SECONDS from its start, which
    # a loaded computer can spend on starting the sandbox alone).
    with si._lock:
        assert si._attempt["expires_at"] - si._attempt["started_at"] == pytest.approx(
            si.ATTEMPT_SECONDS, abs=0.01)
        si._attempt["expires_at"] = time.time() + 1
    time.sleep(1.3)
    v = si.view()
    assert (v["id"], v["status"], v["message"]) == (a["id"], "expired", si.MESSAGES["expired"])
    assert proc.poll() is not None
    assert si.submit(code_from_page(claude.world, a["url"]))["error"].startswith("No sign-in")
    assert claude.world.exchanges == [] and si.account() is None


# Checks that a second start joins the waiting sign-in, and a finished one is not
# joined.
@REAL
@pytest.mark.toolchain
def test_a_second_start_joins_the_sign_in_waiting(claude):
    a = si.start()
    proc = si._proc
    b = si.start()
    assert b["joined"] and (b["id"], b["url"]) == (a["id"], a["url"]) and si._proc is proc
    assert si.submit(code_from_page(claude.world, b["url"]))["status"] == "signed_in"
    c = si.start()
    assert "joined" not in c and c["id"] != a["id"], "a finished sign-in is not joined"
    si.cancel()


# Checks that sign-out revokes at Anthropic through Claude Code and removes the record.
@REAL
@pytest.mark.toolchain
def test_sign_out_asks_anthropic_to_end_the_sign_in_and_removes_the_record(claude):
    claude.sign_in()
    issued = set(claude.world.refresh) | set(claude.world.access)
    out = si.disconnect()
    assert out == {"removed": True, "error": "",
                   "account": {"connected": False, "auth_state": "not_connected"}}
    assert claude.world.revoked & issued, "Claude Code asked Anthropic to revoke it"
    assert si.account() is None and not cc.auth_status()["loggedIn"]
    assert _route().state == "not_connected"


# Checks that a sign-in Claude ended is recorded as expired, kept so on later status
# reads, and replaced by a new sign-in.
@REAL
@pytest.mark.toolchain
def test_claude_ending_the_sign_in_is_kept_apart_from_signing_out(claude):
    claude.sign_in()

    # Runs one model call through the real Claude Code.
    def ask():
        return cc.run(["-p", "Say hi", "--output-format", "json", "--model", "claude-sonnet-4-5"],
                      timeout=120)

    ok = ask()
    assert ok.returncode == 0 and json.loads(ok.stdout)["result"] == "Hello from the stand-in."
    assert claude.world.messages[-1]["auth"] == "bearer"
    claude.world.expire(refusable=True)
    refused = ask()
    assert refused.returncode != 0
    assert json.loads(refused.stdout).get("is_error") is True
    # What the runtime records when a call is refused for its sign-in.
    si.update_account(state="expired")
    r = _route()
    assert (r.state, r.usable) == ("expired", False) and r.reason.startswith("Claude ended")
    assert si.run_refusal().startswith("Claude ended the sign-in.")
    # Claude Code has let the refused sign-in go; the record still says
    # Claude ended it, not that it was signed out here.
    assert cc.auth_status()["loggedIn"] is False
    assert si.status()["auth_state"] == "expired"
    assert si.public()["auth_state"] == "expired"
    claude.world.refresh_refused = False
    claude.sign_in()
    assert si.account()["state"] == "connected", "a new sign-in is not the one Claude ended"
    assert si.disconnect()["removed"] and si.account() is None


# Checks that a sign-out done in a terminal is noticed by the next status read.
@REAL
@pytest.mark.toolchain
def test_a_sign_out_in_a_terminal_is_noticed_by_status(claude):
    claude.sign_in()
    proc = cc.run(["auth", "logout"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert si.account()["state"] == "connected", "nothing read Claude Code yet"
    assert si.status() == {"connected": False, "auth_state": "not_connected"}
    assert si.account() is None


# Checks that an API key helper is reported, refused by the route, and that sign-out
# says it cannot remove it, with no model request.
@REAL
@pytest.mark.toolchain
def test_claude_code_signed_in_another_way_is_not_the_subscription(claude):
    cc.prepare()
    settings = cc.config_dir() / "settings.json"
    settings.write_text(json.dumps({"apiKeyHelper": "echo sk-ant-api03-standin"}), encoding="utf-8")
    pub = si.status()
    assert (pub["auth_state"], pub["auth_method"]) == ("other_method", "api_key_helper")
    r = _route()
    assert (r.state, r.usable) == ("other_method", False)
    assert r.reason.startswith("Claude Code is signed in with an API key helper, not a Claude account.")
    out = si.disconnect()
    assert out["removed"] is False
    assert out["error"] == ("Claude Code is still signed in with an API key helper, which its "
                            f"sign-out does not remove. Remove it from Claude Code's settings in "
                            f"{cc.config_dir()}.")
    assert si.account()["state"] == "other_method"
    settings.unlink()
    assert si.status() == {"connected": False, "auth_state": "not_connected"}
    assert claude.world.messages == [], "no model request was made"


# Checks the terminal sign-in command and that a sign-in made there is shown by status.
@REAL
@pytest.mark.toolchain
def test_status_after_a_sign_in_from_a_terminal_shows_the_account(claude):
    cmd = si.terminal_command()
    binary = claude_fixture.real_claude()["binary"]
    if sys.platform == "win32":     # PowerShell's form
        assert cmd == (f"Push-Location '{cc.terminal_dir()}'; $env:CLAUDE_CONFIG_DIR = "
                       f"'{cc.terminal_dir()}'; & '{binary}' auth login --claudeai; Pop-Location")
    else:
        assert cmd == (f"env -C {cc.terminal_dir()} CLAUDE_CONFIG_DIR={cc.terminal_dir()} {binary} "
                       "auth login --claudeai")
    assert cc.terminal_dir().is_dir()
    claude.sign_in()
    si._save_account(None)                 # as if it had been signed in from a terminal
    assert si.status()["email"] == "owner@example.org" and si.account()["state"] == "connected"


# Checks that the public view holds only account fields, never the org id.
def test_a_reply_never_holds_more_than_the_account(installed):
    _record(extra_usage={"status": "rejected", "in_use": False, "at": 1.0},
            api_key_source="", org="feedfacefeedface")
    pub = si.public()
    assert set(pub) <= {"connected", "auth_state", "email", "subscription", "auth_method",
                        "connected_at", "verified", "limit", "checked_at", "extra_usage"}
    assert pub["extra_usage"]["status"] == "rejected" and "org" not in pub


# Checks that claude_code.run gives Claude Code either its input or no stdin, never the
# terminal.
def test_a_claude_code_command_is_never_given_the_terminal(monkeypatch):
    seen = {}

    # Stand-in subprocess.run that records its keyword arguments.
    def fake_run(argv, **kw):
        seen.clear()
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(cc, "jail_argv", lambda args, sockets=(): ["cat"])
    monkeypatch.setattr(subprocess, "run", fake_run)
    cc.run(["auth", "status", "--json"])
    assert seen["stdin"] is subprocess.DEVNULL and "input" not in seen
    # (What is asked of it comes back from this stand-in, which ends once its stdin does.)
    asked = '{"type": "control_response"}\n'
    done = cc.run(["--print"], input=asked)
    assert (done.returncode, done.stdout) == (0, asked)


# --------------------------------------------------------------- through the page's server

# Calls the page server's API with or without the session header, without proxies.
# Returns: The status code and the parsed JSON body.
def _call(journey, method, path, body=None, *, session=True, headers=None):
    req = urllib.request.Request(journey["base"] + path, method=method,
                                 data=json.dumps(body or {}).encode() if method == "POST" else None)
    if session:
        req.add_header("X-Haskap-Session", journey["session"])
    if method == "POST":
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=90) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


PATHS = [("POST", "/api/providers/claude-code/signin/start"),
         ("POST", "/api/providers/claude-code/signin/code"),
         ("POST", "/api/providers/claude-code/signin/cancel"),
         ("POST", "/api/providers/claude-code/signin/disconnect"),
         ("POST", "/api/providers/claude-code/signin/status"),
         ("GET", "/api/providers/claude-code/signin/attempt")]


# Checks that every Claude sign-in endpoint answers 401 without the session and starts
# nothing.
def test_every_claude_sign_in_endpoint_needs_the_owners_session(claude, journey):
    for method, path in PATHS:
        status, r = _call(journey, method, path, {"code": "x#y"}, session=False)
        assert (status, r) == (401, {"error": "Sign in to use Haskap.", "locked": True}), path
    assert si._attempt == {} and si._proc is None, "nothing was started"


# Checks that without Claude Code the start endpoint and the provider card say what to
# run.
def test_without_claude_code_the_page_says_what_to_run(claude, journey, monkeypatch, tmp_path):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "no-toolchains"))
    status, r = _call(journey, "POST", "/api/providers/claude-code/signin/start")
    assert status == 200 and r["ok"] is False
    assert r["error"] == f"Claude Code {cc.pinned_version()} is not installed: run ./setup.sh install claude-code"
    assert "runtime" not in r["signin"] and "terminal_command" not in r["signin"]
    status, listing = _call(journey, "GET", "/api/providers")
    route = next(x for c in listing["cards"] for x in c["routes"] if x["id"] == "claude-code")
    assert route["label"] == "Claude Code subscription" and route["state"] == "not_connected"
    assert route["runtime"] == {"installed": False, "install_hint": "./setup.sh install claude-code"}
    api = next(x for c in listing["cards"] for x in c["routes"] if x["id"] == "anthropic")
    assert api["label"] == "Anthropic API"


# Checks the sign-in endpoints as used from another device through a gateway, the models
# shown, sign-out, and that the code and tokens are in no answer, file or log.
@REAL
@pytest.mark.toolchain
def test_the_page_signs_in_from_another_device_and_the_code_lands_nowhere(
        claude, journey, caplog, capfd):
    import logging

    caplog.set_level(logging.DEBUG)
    remote = {"X-Forwarded-For": "192.168.1.20", "X-Forwarded-Proto": "https"}
    status, r = _call(journey, "POST", "/api/providers/claude-code/signin/start", headers=remote)
    assert status == 200 and r["ok"] and r["status"] == "waiting", r
    s = r["signin"]
    assert "runtime" not in s and "terminal_command" not in s, "no internals or machine paths"
    assert s["usage_url"] == "https://claude.ai/settings/usage"
    assert s["attempt"]["status"] == "waiting" and not s["connected"]
    status, again = _call(journey, "POST", "/api/providers/claude-code/signin/start", headers=remote)
    assert again.get("joined") and again["id"] == r["id"], (again, r)
    status, p = _call(journey, "GET", "/api/providers/claude-code/signin/attempt", headers=remote)
    assert p["status"] == "waiting" and p["url"] == r["url"]
    status, listing = _call(journey, "GET", "/api/providers")
    route = next(x for c in listing["cards"] for x in c["routes"] if x["id"] == "claude-code")
    assert route["signin"]["attempt"]["url"] == r["url"], "a reload sees the sign-in waiting"

    status, empty = _call(journey, "POST", "/api/providers/claude-code/signin/code", {"code": ""})
    assert empty["ok"] is False and empty["error"].startswith("Paste the code exactly")
    code = code_from_page(claude.world, r["url"])
    status, done = _call(journey, "POST", "/api/providers/claude-code/signin/code", {"code": code},
                         headers=remote)
    assert status == 200 and done["ok"] and done["status"] == "signed_in", done
    assert done["signin"]["connected"] and done["signin"]["email"] == "owner@example.org"
    assert claude.world.exchanges[-1]["pkce"] is True
    status, listing2 = _call(journey, "GET", "/api/providers")
    route = next(x for c in listing2["cards"] for x in c["routes"] if x["id"] == "claude-code")
    assert (route["state"], route["usable"], route["connected"]) == ("ready", True, True)
    # Available from what is known (nothing was called); Fable only where the plan pays
    # for it with usage credits (claude_runtime.credit_billed), and says so.
    from harness.providers import availability
    from harness.subscription.claude_runtime import credit_billed

    assert route["models"] and all(m["state"] == (
        "Unavailable" if credit_billed(m["ref"]) or availability.catalogue_refusal("claude-code", m["ref"])
        else "Available") for m in route["models"])
    assert all(m["reason"] for m in route["models"] if m["state"] == "Unavailable")
    status, st = _call(journey, "POST", "/api/providers/claude-code/signin/status")
    assert st["ok"] and st["auth_state"] == "connected"
    status, d = _call(journey, "POST", "/api/providers/claude-code/signin/disconnect", headers=remote)
    assert d["ok"] and d["removed"] and not d["signin"]["connected"]
    assert claude.world.revoked

    answers = json.dumps([r, again, p, listing, empty, done, listing2, st, d])
    tokens = set(claude.world.access) | set(claude.world.refresh)
    assert code not in answers and not any(t in answers for t in tokens)
    roots = [Path(journey["tmp"])] + _state_dirs()
    assert _holding(code, *roots) == [], "the code is in no file or log"
    assert _holding(code.split("#")[0], *roots) == []
    out, err = capfd.readouterr()
    assert code not in out + err and code not in caplog.text


# Checks that a refused sign-out is reported with its reason and an unknown endpoint is
# refused.
def test_signing_out_where_claude_code_will_not_says_why(claude, journey, monkeypatch):
    # Stand-in disconnect that reports Claude Code did not sign out.
    def refused():
        return {"removed": False, "error": "Claude Code did not sign out", "account": si.public()}

    monkeypatch.setattr(si, "disconnect", refused)
    status, r = _call(journey, "POST", "/api/providers/claude-code/signin/disconnect")
    assert (status, r["ok"], r["error"]) == (200, False, "Claude Code did not sign out")
    status, r = _call(journey, "POST", "/api/providers/claude-code/signin/nothing")
    assert status == 404 or r.get("ok") is False

