# tests/providers/test_connection_switch.py
# Purpose: Checks "Use this connection": one switch per connection, and routing
#   that follows it.
# Used by: pytest (scripts/run_tests.py collects it); its fixtures and helpers
#   (apis, kimi_api, keys, world, _worktree, kimi_posts, kimi_finish, KEYS and
#   the model names) are imported by tests/providers/test_connection_switch_plan.py,
#   test_disconnect_in_run.py, test_disconnect_runtimes.py and
#   tests/execution/test_resume_reconnect_runtimes.py.
#
# Every connection on Model providers has its own switch (the Claude
# subscription and the Anthropic API, the ChatGPT plan and the OpenAI API, Kimi
# Code and Kimi Platform, and the GLM Coding Plan: never one for two). Turning
# one off keeps its key or sign-in and every saved profile that names it, and
# sends nothing anywhere; the connection is then Unavailable in the pickers,
# the Task Planner, run setup and execution, and each agent uses the next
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

from harness.agents import chain
from harness.providers import accounts, api_limits, availability, connections
from harness.runtime import agent_profiles as ap
from harness.runtime import provider_keys as pk
from harness.subscription import plan_role
from tests.support import chain_world as cw
from tests.support import kimi_standin, provider_standin
from tests.support import limit_world as lw
from tests.support.chain_world import agent, definition, entry

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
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
    assert mode == 0o600, oct(mode)
    raw = path.read_text()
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


# The Task Planner's next_entry passes over a connection that is off, saying
# why, finds none when all are off, and is back at its own place when on.
def test_the_task_planner_passes_over_a_connection_that_is_off_and_says_why(here, monkeypatch):
    from harness.agents import spec

    connect(monkeypatch, "anthropic")
    connect(monkeypatch, "kimi")
    chain_ = [sel("anthropic"), sel("kimi")]

    from types import SimpleNamespace

    # Returns a stand-in turn gate with an allowance and no blocks.
    def gate():
        return SimpleNamespace(blocks={}, allowance_usd=1.0, chains={})

    tried: list = []
    assert spec.next_entry(chain_, 0, tried, gate()) == 0
    accounts.set_permitted("anthropic", False)
    tried = []
    assert spec.next_entry(chain_, 0, tried, gate()) == 1
    assert tried[0]["route"] == "anthropic" and tried[0]["connection"] == "not_permitted"
    accounts.set_permitted("kimi", False)
    assert spec.next_entry(chain_, 0, [], gate()) is None
    accounts.set_permitted("anthropic", True)
    assert spec.next_entry(chain_, 0, [], gate()) == 0, "back at its own place"


# Team setup shows the backup in use as each connection goes off, keeps the
# chain's order, says what to do when nothing is left (with links to each
# connection and the profile), and is back on the primary when all are on;
# profiles are never rewritten.
def test_team_setup_shows_the_backup_in_use_and_what_to_do_when_nothing_is_left(here, monkeypatch):
    from harness.workflow import v4
    from tests.support import team_world as tw

    for r in ("chatgpt", "openai", "kimi", "anthropic"):
        connect(monkeypatch, r)
    tw.save_team(builder=(sel("chatgpt"), sel("openai"), sel("kimi")), research=(sel("anthropic"),))
    saved = digest(profiles_file())
    p = v4.build_parameters(tw.config())

    # Returns the setup tree's team payload.
    def team() -> dict:
        t = v4.team_payload(p, tw.config(), tw.CONFIG)
        return t.get("team", t)

    # Returns the Builder agent from the team payload.
    def builder() -> dict:
        return next(a for a in team()["agents"] if a["profile"] == "builder")

    b = builder()
    assert b["effective"]["index"] == 0 and b["blocked"] is None
    accounts.set_permitted("chatgpt", False)
    b = builder()
    assert b["effective"]["index"] == 1
    assert b["effective"]["note"].startswith("Using backup 1: ") and "OpenAI (API)" in b["effective"]["note"]
    assert b["effective"]["primary_note"].endswith("unavailable: turned off")
    assert [e["route"] for e in b["chain"]] == ["chatgpt", "openai", "kimi"], "order kept"
    accounts.set_permitted("openai", False)
    b = builder()
    assert b["effective"]["note"] == "Using backup 2: Kimi K2.6 · Kimi Platform (API)"
    accounts.set_permitted("kimi", False)
    b = builder()
    assert b["effective"] is None and b["blocked"]["message"].startswith("Cannot start")
    anchors = [link["anchor"] for link in b["blocked"]["links"]]
    assert anchors == ["#settings/models/chatgpt", "#settings/models/openai",
                       "#settings/models/kimi", "#agent-profiles/builder"]
    said = [x["message"] for x in team()["problems"]]
    assert any(m.startswith("Builder cannot start") for m in said), said
    for r in ("chatgpt", "openai", "kimi"):
        accounts.set_permitted(r, True)
    assert builder()["effective"]["index"] == 0
    assert not any(m.startswith("Builder cannot start") for m in
                   (x["message"] for x in team()["problems"]))
    assert digest(profiles_file()) == saved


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


# Returns the chat completion requests the Kimi Platform stand-in received.
def kimi_posts(srv) -> list[dict]:
    return [s for s in srv.seen if s["method"] == "POST" and s["path"] == "/v1/chat/completions"]


# Returns a Kimi Platform stand-in answer calling the SDK's finish tool with
# `args`.
def kimi_finish(args: dict) -> dict:
    return {"tool_call": ("finish", args)}


# Saves the Kimi Platform, Anthropic and OpenAI stand-in keys; function scope.
@pytest.fixture
def keys(apis, kimi_api):
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("openai", provider_standin.GOOD["openai"])


# Returns a ChainWorld for the agents' definition; allowance, run_usd and
# on_exhausted go to the definition, other keywords to ChainWorld.
def world(tmp_path, config, monkeypatch, agents, **kw):
    opts = {k: kw.pop(k) for k in ("allowance", "run_usd", "on_exhausted") if k in kw}
    return cw.ChainWorld(tmp_path, config, definition(agents, **opts), monkeypatch, **kw)


# Creates a git repository with one commit and returns a harness worktree of
# it.
def _worktree(tmp_path):
    from harness.runtime import git_ops

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "README.md").write_text("x\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "b"],
                   cwd=repo, check=True)
    return git_ops.create_worktree(repo=repo, root=tmp_path / "wts", branch="harness/t/aaaa",
                                   base_ref="HEAD")


# An entry whose connection is off is passed over without a request (one
# chain transition, not_permitted); turned on, the next call is on the primary,
# and the run's chain is as recorded.
def test_an_entry_whose_connection_is_off_is_passed_over_without_a_request(
        tmp_path, config, monkeypatch, kimi_api, apis, keys):
    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("anthropic", SONNET), entry("kimi", KIMI))})
    frozen = json.dumps(w.definition, sort_keys=True)
    accounts.set_permitted("anthropic", False)
    kimi_api.replies = [kimi_finish(cw.FINISH_RESEARCH)]
    out, _ = w.call("research")
    assert out is not None and apis.posts("anthropic") == [] and len(kimi_posts(kimi_api)) == 1
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == ("anthropic", "kimi", "switched")
    assert hop["cause"]["route_state"] == "not_permitted"
    # On again: the next call is on the primary, at its own place.
    accounts.set_permitted("anthropic", True)
    out, _ = w.call("research")
    assert out is not None and len(apis.posts("anthropic")) == 1 and len(kimi_posts(kimi_api)) == 1
    assert json.dumps(w.definition, sort_keys=True) == frozen, "the run's chain is as recorded"


# Turned off while a builder's call runs, no further request goes through it:
# the call continues on OpenAI told what was done, the command ran once, the
# proxy records the refusal as unsent, and nothing is kept against the key.
def test_turned_off_while_a_call_runs_no_new_request_goes_through_it_and_done_work_stays_once(
        tmp_path, config, monkeypatch, apis, keys):
    from harness.agents.schemas import BuilderOut
    from harness.models import Role

    wt = _worktree(tmp_path)
    w = world(tmp_path, config, monkeypatch, {"builder-a": agent(
        "builder", entry("anthropic", SONNET), entry("openai", GPT))})
    seen: list[int] = []

    # Scripted answer: on the Anthropic request turns the API off and asks for one
    # terminal command; otherwise finishes.
    def anthropic(provider, body, n):
        if provider == "anthropic":
            seen.append(n)
            # The person turns the connection off while this request is answered.
            accounts.set_permitted("anthropic", False)
            return {"tool": "terminal", "args": {"command": "echo once >> effects.txt"}}
        return {"tool": "finish", "args": {"message": "done", "implemented": True,
                                           "what_changed": "finished it"}}

    apis.srv.script = anthropic
    out, _ = w.call("builder-a", role=Role.BUILDER, schema=BuilderOut, stage="build",
                    message="Add notes.", workspace=wt.path)

    assert out is not None and out.implemented
    assert len(apis.posts("anthropic")) == 1, "no request after the switch went off"
    assert (wt.path / "effects.txt").read_text().splitlines() == ["once"], "done once, kept"
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("anthropic", "openai")
    assert hop["cause"]["code"] == chain.TURNED_OFF and hop["cause"]["class"] == chain.UNAVAILABLE
    # The next entry was told what the one before did, and redid nothing.
    first = apis.posts("openai")[0]["body"]
    text = json.dumps(first)
    assert "earlier attempt" in text and "Add notes." in text
    # What the proxy refused is on the record as not sent.
    rows = [json.loads(x) for x in (w.run_dir / "proxy.jsonl").read_text().splitlines()]
    refused = [r for r in rows if r.get("status") == 403]
    assert refused and "turned off" in refused[-1].get("reason", "")
    # Nothing was kept against the key: turning it off is not a refusal by Anthropic.
    kept = api_limits.record("anthropic") or {}
    assert kept.get("limit") is None and not kept.get("models")


# With every connection of the chain off, the call pauses for credentials with
# its work saved and nothing to wait for, nothing is sent; turning them on
# resumes and spends nothing by itself, the pause panel offers "Turn ... back
# on", and the next call runs on the primary.
def test_every_connection_off_pauses_with_work_saved_and_turning_on_starts_nothing(
        tmp_path, config, monkeypatch, kimi_api, apis, keys):
    from harness.subscription import continuation

    w = world(tmp_path, config, monkeypatch, {"research": agent(
        "research", entry("anthropic", SONNET), entry("kimi", KIMI))})
    for r in ("anthropic", "kimi"):
        accounts.set_permitted(r, False)
    with pytest.raises(plan_role.PlanPaused) as paused:
        w.call("research")
    stop = paused.value
    assert stop.reason == "credentials" and stop.chain["connection"] is True
    assert [e["problem"] for e in stop.chain["entries"]] == ["not_permitted", "not_permitted"]
    assert stop.chain["reset_at"] is None, "nothing to wait for: the person decides"
    assert apis.posts() == [] and kimi_posts(kimi_api) == []
    [event] = w.events("chain_exhausted")
    assert event["action"] == "paused"
    spent, billing = w.ledger.usd, w.billing_rows()
    # The person turns the connections back on. Nothing resumes and nothing is spent.
    for r in ("anthropic", "kimi"):
        accounts.set_permitted(r, True)
    time.sleep(1.0)
    assert apis.posts() == [] and kimi_posts(kimi_api) == []
    assert w.ledger.usd == spent and w.billing_rows() == billing
    # What the pause panel offers for such a connection: turning it back on.
    assert continuation.FIX_WORDS["not_permitted"].format(name="Anthropic API") == \
        "Turn Anthropic API back on"
    # The person resumes: the primary, at its own place.
    out, _ = w.call("research")
    assert out is not None and len(apis.posts("anthropic")) == 1


# Boundary: switches inside a sandbox. Every read asks the supervisor's lease
# service, which reads the switch file at that moment (never the copy handed
# at start); a guessed key is refused, and with no supervisor to ask the lease
# is refused.
def test_a_sandboxed_run_reads_the_switch_from_its_supervisor_never_a_copy(here, monkeypatch):
    import tempfile

    from harness.runtime import sandbox, switchgate

    snap = {r: {"connected": True, "permitted": True, "state": "ready", "reason": "",
                "switch": True, "offered": None} for r in ("anthropic", "kimi")}
    monkeypatch.setenv(chain.CHAIN_ROUTES_ENV, json.dumps(snap))
    monkeypatch.setattr("harness.providers.chain._live", None)
    d = Path(tempfile.mkdtemp(prefix="sw-"))
    svc = switchgate.Service(d / "s.sock", "key-of-this-run")
    monkeypatch.setenv(sandbox.MARKER, "1")
    monkeypatch.setenv(switchgate.SOCKET_ENV, str(d / "s.sock"))
    monkeypatch.setenv(switchgate.KEY_ENV, "key-of-this-run")
    try:
        assert chain.switched_off("anthropic") is False
        accounts.set_permitted("anthropic", False)
        assert chain.switched_off("anthropic") is True, "the copy still says on"
        assert chain.routes_now()["anthropic"].on is False
        assert chain.switched_off("kimi") is False
        with pytest.raises(switchgate.TurnedOff), switchgate.lease("anthropic"):
            pass
        with switchgate.lease("kimi"):
            pass
        monkeypatch.setenv(switchgate.KEY_ENV, "an-agent-guessing")
        with pytest.raises(switchgate.Unknown):
            switchgate.is_on("kimi")
    finally:
        svc.stop()
        d.rmdir()
    monkeypatch.delenv(switchgate.SOCKET_ENV)
    with pytest.raises(switchgate.Unknown), switchgate.lease("kimi"):
        pass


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


# A plan turn turned off while it runs: the runtime's process is gone before
# the switch returns, the call ends on the turned-off refusal, no new turn
# starts, and the record keeps what the turn did for the next entry.
def test_a_plan_turn_is_ended_before_the_switch_is_acknowledged(
        tmp_path, here, monkeypatch, config):
    import asyncio
    import threading

    from harness.agents.schemas import CompareOut
    from harness.models import Role
    from harness.subscription import broker

    connect(monkeypatch, "glm-coding")
    _Runtime.started = []
    rt: list[_Runtime] = []
    monkeypatch.setattr(broker.Session, "_start",
                        lambda self: (rt.append(_Runtime(self)), self._adopt(rt[-1])))

    # Opens a broker session on the GLM Coding Plan.
    def opened(**kw):
        s = broker.Session(provider=broker.GLM, model="glm-5.3", instructions="x",
                           tools_socket=None)
        return s, s.open()

    monkeypatch.setattr(plan_role, "session", opened)
    acked = threading.Event()

    # Waits for the turn's process, turns the plan off, and records whether the
    # process was still alive when the switch returned.
    def turn_off_when_running():
        while not _Runtime.started:
            time.sleep(0.01)
        accounts.set_permitted("glm-coding", False)
        rt[0].alive_when_acknowledged = _Runtime.started[0].poll() is None
        acked.set()

    threading.Thread(target=turn_off_when_running, daemon=True).start()
    c = chain.AgentChain("research", "research", "rnd_compare",
                         (chain.Entry("glm-coding", "glm-coding/glm-5.3"),
                          chain.Entry("kimi", KIMI)))
    tok = chain.ACTIVE.set(chain.Active("research", 0, c.entries[0]))
    try:
        with pytest.raises(plan_role.PlanRefused) as refused:
            asyncio.run(plan_role.run_role_on_plan(
                role=Role.RND_COMPARE, spec=_spec("glm-coding/glm-5.3"), message="Compare.",
                response_schema=CompareOut, config=config.model_copy(
                    update={"repo_path": tmp_path, "runs_root": tmp_path / "runs"}),
                config_path=cw.CONFIG, provider="glm-coding", resume_dir=tmp_path / "rec"))
    finally:
        chain.ACTIVE.reset(tok)
    assert acked.wait(10)
    assert rt[0].alive_when_acknowledged is False, "the runtime ended before the switch returned"
    f = refused.value.failure
    assert f.code == chain.TURNED_OFF and chain.cause_of(f).klass == chain.UNAVAILABLE
    assert len(_Runtime.started) == 1, "no new turn on a connection that is off"
    rec = next((tmp_path / "rec").rglob("*.json"))
    kept = json.loads(rec.read_text())
    assert kept["status"] == "failed" and kept["items"], "what the turn did is kept for the handoff"
    assert kept["turned_off"] == {"route": "glm-coding", "runtime_ended": True,
                                  "requests_sent_before": 1, "recalled": False}


# Returns a ModelSpec for a GLM Coding Plan model.
def _spec(model: str):
    from harness.config import ModelSpec

    return ModelSpec(model=model, api_key_env="ZAI_CODING_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)


# Inside a sandbox the plan's turn runs in the supervisor's broker: the switch
# reaches the broker's session at once, its runtime is killed before the switch
# returns, the run gets the turned-off refusal with the requests sent before
# it, and a new turn starts nothing.
def test_a_turn_served_by_the_runs_broker_ends_before_the_switch_returns(here, monkeypatch):
    import tempfile
    import threading

    from harness.subscription import broker

    connect(monkeypatch, "glm-coding")
    _Runtime.started = []
    rt: list[_Runtime] = []
    monkeypatch.setattr(broker.Session, "_start",
                        lambda self: (rt.append(_Runtime(self)), self._adopt(rt[-1])))
    d = Path(tempfile.mkdtemp(prefix="br-"))
    b = broker.Broker(d / "plan.sock", d, [d], key="k", models={"glm-5.3"},
                      provider=broker.GLM, allowed={(broker.GLM, "glm-5.3")})
    try:
        rs = broker.RemoteSession(str(d / "plan.sock"))
        rs.open_remote(key="k", provider=broker.GLM, model="glm-5.3", instructions="x",
                       tools_socket="", resume_thread="")
        out: dict = {}
        t = threading.Thread(target=lambda: out.update(rs.turn(
            text="go", images=[], output_schema=None)), daemon=True)
        t.start()
        while not _Runtime.started:
            time.sleep(0.01)
        accounts.set_permitted("glm-coding", False)
        assert _Runtime.started[0].poll() is not None, "ended before the switch returned"
        t.join(10)
        assert out["failure"]["code"] == chain.TURNED_OFF
        assert out["turned_off"] == {"route": "glm-coding", "runtime_ended": True,
                                     "requests_sent_before": 1, "recalled": False}
        again = rs.turn(text="go on", images=[], output_schema=None)
        assert again["failure"]["code"] == chain.TURNED_OFF
        assert len(_Runtime.started) == 1, "nothing started after the switch went off"
        rs.close()
    finally:
        b.stop()
        for p in d.iterdir():
            p.unlink()
        d.rmdir()
