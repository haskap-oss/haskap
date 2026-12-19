# tests/providers/test_connection_switch.py
# Purpose: Checks "Use this connection": one switch per connection, and routing
#   that follows it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every connection on Model providers has its own switch (the Claude
# subscription and the Anthropic API, the ChatGPT plan and the OpenAI API, Kimi
# Code and Kimi Platform, and the GLM Coding Plan: never one for two). Turning
# one off keeps its key or sign-in and every saved profile that names it, and
# sends nothing anywhere; the connection is then Unavailable in the pickers,
# Haskap, run setup and execution, and each agent uses the next
# eligible entry of its own saved chain, which is never rewritten. Turned on
# again, its entry is used again at its own place. A run already using it stops
# sending requests through it at the next safe boundary and goes on with the
# next entry, or pauses with its work saved; turning it on again resumes and
# spends nothing by itself. Local records and stand-ins only: no request leaves
# this computer.

from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import ClassVar

import pytest

from harness.providers import accounts, api_limits, availability, connections
from harness.runtime import agent_profiles as ap
from harness.runtime import provider_keys as pk
from tests.support import chain_world as cw
from tests.support import kimi_standin, provider_standin
from tests.support import limit_world as lw

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
SONNET, OPUS = "anthropic/claude-sonnet-5", "anthropic/claude-opus-5"
GPT, KIMI = "openai/gpt-5.6-terra", "kimi/kimi-k2.6"
# Each connection with a model it serves.
MODEL = {"claude-code": SONNET, "anthropic": SONNET, "chatgpt": GPT, "openai": GPT,
         "kimi-code": "kimi-code/kimi-for-coding", "kimi": KIMI,
         "glm-coding": "glm-coding/glm-5.3"}
PAIRS = [("claude-code", "anthropic"), ("chatgpt", "openai"), ("kimi-code", "kimi")]
# The GLM card has one connection now (the GLM API is no longer supported).
ALL = [r for pair in PAIRS for r in pair] + ["glm-coding"]
KEYS = {"anthropic": provider_standin.GOOD["anthropic"], "openai": provider_standin.GOOD["openai"],
        "kimi": kimi_standin.PLATFORM_KEY}


# Provides tmp_path as the working directory with the provider key variables
# unset; function scope.
@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "KIMI_API_KEY", "KIMI_CODE_API_KEY",
                 "ZAI_API_KEY", "ZAI_CODING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


# Connects `route` the way a person does (a saved key, or what a sign-in
# writes, with its runtime present) and asserts it is usable.
def connect(monkeypatch, route: str) -> None:
    if route in KEYS:
        pk.save(route, KEYS[route])
    else:
        lw.connect(monkeypatch, "kimi-code:key" if route == "kimi-code" else route)
    assert accounts.routes()[route].usable, accounts.routes()[route].reason


# Connects every connection in ALL.
def connect_all(monkeypatch) -> None:
    for r in ALL:
        connect(monkeypatch, r)


# Returns a selection of `route` on `model` (by default the route's model).
def sel(route: str, model: str | None = None) -> dict:
    return {"route": route, "model": model or MODEL[route]}


# Returns the availability of the route's model for `needs`.
def avail(route: str, needs=("tool_calls",)) -> dict:
    return availability.of(sel(route), needs)


# Returns the sha256 of a file's bytes.
def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Returns the saved agent profiles file's path.
def profiles_file() -> Path:
    return ap._path()


# Refuses and records every outgoing network connection attempt in this
# process (Unix sockets still connect).
class NoNetwork:
    # Replaces socket connect, connect_ex and create_connection with refusing
    # recorders.
    def __init__(self, monkeypatch):
        self.attempts: list = []
        real = socket.socket.connect

        # Lets Unix sockets connect; records and refuses any other address.
        def refuse(sock, address, *a, **k):
            if sock.family == socket.AF_UNIX:
                return real(sock, address, *a, **k)
            self.attempts.append(address)
            raise OSError("no network in this test")

        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket.socket, "connect_ex", lambda s, a: (self.attempts.append(a), 111)[1])
        monkeypatch.setattr(socket, "create_connection",
                            lambda address, *a, **k: (self.attempts.append(address),
                                                      (_ for _ in ()).throw(OSError("no network")))[1])


# ------------------------------------------------------------------ one switch per connection

# Within each subscription and API pair, each switch turns off only its own
# connection (keeping it connected), the other stays usable, turning on makes
# it eligible again, and no other connection changes.
@pytest.mark.parametrize("sub,api", PAIRS, ids=[f"{s}+{a}" for s, a in PAIRS])
def test_a_subscription_and_the_api_of_the_same_provider_switch_independently(
        here, monkeypatch, sub, api):
    connect(monkeypatch, sub)
    connect(monkeypatch, api)
    others = [r for r in ALL if r not in (sub, api)]
    before = {r: accounts.routes()[r].state for r in others}

    accounts.set_permitted(sub, False)
    rts = accounts.routes()
    assert (rts[sub].state, rts[sub].on, rts[sub].connected) == ("not_permitted", False, True)
    assert rts[api].usable and rts[api].on, "the API of the same provider is untouched"
    assert avail(sub)["state"] == "Unavailable" and avail(sub)["reason"] == accounts.OFF_REASON
    assert avail(api)["available"]

    accounts.set_permitted(api, False)
    accounts.set_permitted(sub, True)
    rts = accounts.routes()
    assert rts[sub].usable and rts[sub].on, "turned on again: eligible again"
    assert (rts[api].state, rts[api].on) == ("not_permitted", False)
    assert avail(api)["kind"] == "not_permitted" and avail(sub)["available"]

    accounts.set_permitted(api, True)
    assert accounts.routes()[api].usable
    # Nothing else moved, and the credentials were kept throughout.
    assert {r: accounts.routes()[r].state for r in others} == before
    for r in (sub, api):
        assert accounts.routes()[r].connected, r


# Every card has its own switch: turned off, it shows Unavailable and Turned off
# with the key or sign-in kept and its models Unavailable, while
# every other switch stays on; an unconnected connection keeps its switch too.
def test_every_card_has_its_own_switch_and_turning_one_off_keeps_its_credential(here, monkeypatch):
    connect_all(monkeypatch)
    for r in ALL:
        accounts.set_permitted(r, False)
        cards = {e["id"]: e for c in connections.cards() for e in c["routes"]}
        assert set(ALL) <= set(cards)
        assert cards[r]["switch"] is False and cards[r]["connected"] is True
        assert (cards[r]["status"], cards[r]["status_reason"]) == ("Unavailable", "Turned off.")
        assert cards[r]["detail"] in ("Connected", "Signed in"), "connected: its switch, not connect again"
        assert {m["state"] for m in cards[r]["models"]} == {"Unavailable"}
        assert all(cards[o]["switch"] is True for o in cards if o != r)
        # Still connected: the key is still masked on its card, the sign-in still named.
        if r in KEYS:
            assert cards[r]["masked"], r
        accounts.set_permitted(r, True)
        assert accounts.routes()[r].usable, r
    # A connection that is not connected has its switch too, and it is kept.
    pk.delete("kimi")
    accounts.set_permitted("kimi", False)
    entry_ = {e["id"]: e for c in connections.cards() for e in c["routes"]}["kimi"]
    assert entry_["switch"] is False and entry_["connected"] is False


# The switches are kept in a private (0600) file holding no key, and a new
# process reads the same switches.
def test_the_switches_are_kept_in_a_private_file_and_survive_a_restart(here, monkeypatch):
    connect(monkeypatch, "claude-code")
    connect(monkeypatch, "anthropic")
    accounts.set_permitted("claude-code", False)
    path = accounts._permissions_path()
    mode = stat.S_IMODE(path.stat().st_mode)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert mode == 0o600, oct(mode)
    raw = path.read_text(encoding="utf-8")
    assert KEYS["anthropic"] not in raw and "token" not in raw.lower()
    # A new process (the server started again) reads the same switches.
    code = ("from harness.providers import accounts; import json; "
            "print(json.dumps({r: accounts.permissions().get(r, True) for r in "
            + json.dumps(ALL) + "}))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ}, timeout=120, check=True).stdout
    seen = json.loads(out.strip().splitlines()[-1])
    assert seen == {r: r != "claude-code" for r in ALL}


# A switch value other than on or off, or an unknown route, is refused with
# ValueError and nothing is written.
def test_a_switch_is_on_or_off_and_nothing_else_is_accepted(here):
    with pytest.raises(ValueError):
        accounts.set_permitted("anthropic", "yes")          # type: ignore[arg-type]
    with pytest.raises(ValueError):
        accounts.set_permitted("no-such-route", False)
    assert accounts.permissions() == {}


# Toggling every switch and reading the cards, pickers and profiles makes no
# network connection attempt.
def test_toggling_and_reading_every_switch_sends_nothing_anywhere(here, monkeypatch):
    connect_all(monkeypatch)
    ap.save("builder", sel("claude-code"), [sel("anthropic"), sel("kimi")])
    net = NoNetwork(monkeypatch)
    for r in ALL:
        accounts.set_permitted(r, False)
        connections.cards()
        availability.options("builder")
        ap.views()
        accounts.set_permitted(r, True)
    assert net.attempts == []


# ------------------------------------------------------------------ saved choices are never rewritten

# The effective entry follows the switches (primary, then backups, then none)
# with the primary said apart, while the saved chain and profiles file never
# change; on again, the primary is used at its own place.
def test_the_effective_entry_follows_the_switches_and_the_saved_chain_never_changes(
        here, monkeypatch):
    for r in ("claude-code", "anthropic", "kimi"):
        connect(monkeypatch, r)
    ap.save("builder", sel("claude-code"), [sel("anthropic"), sel("kimi")])
    saved = digest(profiles_file())

    v = ap.view("builder")
    assert {k: v["effective"][k] for k in ("index", "slot", "route", "model", "note")} == {
        "index": 0, "slot": "primary", "route": "claude-code", "model": SONNET, "note": ""}
    assert v["status"]["available"] and not v["status"]["primary_note"]
    accounts.set_permitted("claude-code", False)
    v = ap.view("builder")
    assert (v["effective"]["index"], v["effective"]["route"]) == (1, "anthropic")
    # The agent is Available on its backup; the primary is said apart, unavailable.
    assert v["status"]["available"] and v["status"]["state"] == "Available"
    assert v["effective"]["note"] == "Using backup 1: Claude Sonnet 5 · Anthropic (API)"
    assert v["effective"]["primary_note"] == ("Primary: Claude Sonnet 5 · Claude subscription "
                                              "(Subscription) is unavailable: turned off")
    assert [c["available"] for c in v["chain"]] == [False, True, True]
    assert v["chain"][0]["reason"] == accounts.OFF_REASON
    accounts.set_permitted("anthropic", False)
    assert ap.view("builder")["effective"]["index"] == 2
    accounts.set_permitted("kimi", False)
    assert ap.view("builder")["effective"] is None, "nothing eligible: nothing is invented"
    # On again: the primary is used again, at its own place.
    for r in ("claude-code", "anthropic", "kimi"):
        accounts.set_permitted(r, True)
    assert ap.view("builder")["effective"]["index"] == 0
    assert digest(profiles_file()) == saved, "the saved primary and backups were never written"
    assert ap.get("builder").chain() == [sel("claude-code"), sel("anthropic"), sel("kimi")]


# The pickers say Unavailable for every model of a connection that is off, with
# the turned-off reason where it could otherwise serve the role.
def test_the_pickers_say_unavailable_for_every_model_of_a_connection_that_is_off(here, monkeypatch):
    connect(monkeypatch, "claude-code")
    connect(monkeypatch, "anthropic")
    accounts.set_permitted("claude-code", False)
    opts = availability.options("builder")
    off = [o for o in opts if o["route"] == "claude-code"]
    on = [o for o in opts if o["route"] == "anthropic"]
    # Every model of it is Unavailable; the ones it could otherwise serve say it is off
    # (one billed to usage credits stays incompatible, as it always was).
    assert off and not any(o["available"] for o in off)
    could = [o for o in off if not o["incompatible"]]
    assert could and all(o["kind"] == "not_permitted" and o["reason"] == accounts.OFF_REASON
                         for o in could)
    assert any(o["available"] for o in on)
    # Turned off is something the person can change, never a model that cannot do the role.
    assert "not_permitted" in availability.NEEDS_CONNECTION


# ------------------------------------------------------------------ credentials and switches

# A new key or a new sign-in keeps a connection's switch off and every profile
# unchanged: profiles name the connection, not the credential.
def test_a_new_key_or_a_new_sign_in_keeps_the_switch_and_every_profile(here, monkeypatch):
    for r in ("anthropic", "claude-code", "kimi"):
        connect(monkeypatch, r)
    ap.save("builder", sel("anthropic"), [sel("kimi")])
    ap.save("spec", sel("claude-code"), [sel("anthropic")])
    saved = digest(profiles_file())
    accounts.set_permitted("anthropic", False)
    accounts.set_permitted("claude-code", False)
    pk.save("anthropic", "sk-ant-standin-rotated-key-000000002")      # a new key, same connection
    lw.connect(monkeypatch, "glm-coding")                             # (another route: untouched)
    from harness.subscription import claude_signin

    claude_signin._save_account({**claude_signin.account(), "connected_at": time.time()})
    rts = accounts.routes()
    assert rts["anthropic"].state == rts["claude-code"].state == "not_permitted", \
        "reauthenticating does not turn a connection back on"
    assert digest(profiles_file()) == saved, "profiles name the connection, not the credential"
    accounts.set_permitted("anthropic", True)
    accounts.set_permitted("claude-code", True)
    assert ap.view("builder")["effective"]["route"] == "anthropic"
    assert ap.view("spec")["effective"]["route"] == "claude-code"


# Disconnecting does not turn the switch off, turning off removes no key, and a
# connection off, then disconnected and connected again, is still off.
def test_disconnecting_is_separate_from_the_switch(here, monkeypatch):
    connect(monkeypatch, "openai")
    connect(monkeypatch, "anthropic")
    out = accounts.disconnect("openai")
    assert out["removed"]
    assert accounts.permissions().get("openai", True) is True, "disconnecting does not turn the switch off"
    assert accounts.routes()["openai"].state == "not_connected"
    accounts.set_permitted("anthropic", False)
    assert pk.status("anthropic")["state"] != "not_configured", "turning off removes no key"
    assert "anthropic" not in accounts.disconnected()
    # Off, then disconnected, then connected again: still off (the person's switch).
    accounts.disconnect("anthropic")
    pk.save("anthropic", KEYS["anthropic"])
    assert accounts.routes()["anthropic"].state == "not_permitted"
    pk.save("openai", KEYS["openai"])
    assert accounts.routes()["openai"].usable


# A kept API refusal (api_limits) and the switch are independent: turning off
# keeps the refusal, turning on does not clear it, a new key starts afresh
# while the switch stays off, and disconnecting forgets the refusal.
def test_a_kept_api_refusal_and_the_switch_are_independent_and_rotation_or_removal_end_it(
        here, monkeypatch):
    connect(monkeypatch, "openai")
    connect(monkeypatch, "chatgpt")
    accounts.record_api_refusal("openai", kind="allowance_exhausted", label="balance",
                                model=GPT, code="openai_insufficient_quota")
    assert accounts.routes()["openai"].state == "limited"
    fp = api_limits.fingerprint("openai")
    accounts.set_permitted("openai", False)
    assert accounts.routes()["openai"].state == "not_permitted"
    assert api_limits.record("openai") is not None, "turning off keeps the refusal"
    accounts.set_permitted("openai", True)
    assert accounts.routes()["openai"].state == "limited", "and turning on does not clear it"
    assert accounts.routes()["chatgpt"].usable, "the ChatGPT plan is another connection"
    # A new key while the connection is off: the switch stays off, the refusal is gone.
    accounts.set_permitted("openai", False)
    pk.save("openai", "sk-standin-rotated-openai-key-0000003")
    assert api_limits.fingerprint("openai") != fp
    assert accounts.routes()["openai"].state == "not_permitted"
    accounts.set_permitted("openai", True)
    assert accounts.routes()["openai"].usable
    # Refused again, then disconnected: forgotten, and connecting the same key again starts clean.
    accounts.record_api_refusal("openai", kind="allowance_exhausted", label="balance",
                                model=GPT, code="openai_insufficient_quota")
    assert accounts.routes()["openai"].state == "limited"
    accounts.disconnect("openai")
    assert api_limits.record("openai") is None
    pk.save("openai", "sk-standin-rotated-openai-key-0000003")
    assert accounts.routes()["openai"].usable and accounts.permissions().get("openai", True)


# ------------------------------------------------------------------ execution

# Provides the Anthropic and OpenAI API stand-ins; closes them afterwards.
# Function scope.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Provides the Kimi Platform stand-in as the egress proxy's `kimi` upstream with
# the key it accepts; shuts it down afterwards. Function scope.
@pytest.fixture
def kimi_api(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod

    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    yield srv
    srv.shutdown()
    srv.server_close()


# Saves the Kimi Platform, Anthropic and OpenAI stand-in keys; function scope.
@pytest.fixture
def keys(apis, kimi_api):
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("openai", provider_standin.GOOD["openai"])


# Stand-in plan runtime with a real process per turn, as Claude Code has: the
# process stands for the runtime's way out. `started` holds every process
# started.
class _Runtime:
    started: ClassVar[list] = []

    # Keeps the session and the runtime's state.
    def __init__(self, session):
        self.session, self.proc, self.boundary = session, None, {"runtime": "stand-in"}
        self._cut = False
        self.alive_when_acknowledged: bool | None = None

    # Starts nothing; returns {}.
    def start(self):
        return {}

    # Returns a stand-in thread.
    def start_thread(self, **kw):
        return {"id": "t-1"}

    # Returns the resumed thread.
    def resume_thread(self, thread_id, **kw):
        return {"id": thread_id}

    # Marks the runtime cut and kills its process tree.
    def cut(self):
        from harness.runtime import switchgate

        self._cut = True
        if self.proc is not None:
            switchgate.kill_tree(self.proc)

    # Runs a turn: starts a sleeping process, reports one item, and waits until the
    # process ends or the call is cancelled; a cut runtime returns failed at once.
    def run_turn(self, thread_id, inputs, *, output_schema=None, effort=None, timeout=60,
                 cancelled=lambda: False, max_requests=None, idle_seconds=None):
        from harness.subscription.codex_runtime import TurnResult

        if self._cut:
            return TurnResult(status="failed")
        self.proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     start_new_session=True)
        _Runtime.started.append(self.proc)
        self.session.on_item({"type": "agentMessage", "text": "started on it"})
        deadline = time.monotonic() + 30
        while self.proc.poll() is None and not cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        return TurnResult(turn_id="turn-1", status="interrupted" if cancelled() else "failed",
                          requests=1)

    # Kills the turn's process if it is still running.
    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


