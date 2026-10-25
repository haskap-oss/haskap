# tests/execution/test_resume_reconnect.py
# Purpose: Checks that connecting a provider again after a Disconnect makes it usable for new
#   processes while every proxy, key copy, sandboxed run and subscription session from before
#   the Disconnect stays refused.
# Used by: pytest (scripts/run_tests.py collects it).
# A Disconnect starts the connection's next generation and revokes the fingerprints of the
# credentials it removed (harness.providers.accounts). Connecting again (a new key saved, a
# sign-in completed) admits new processes, such as the next run or a resumed paused run,
# while anything from before stays refused where a request is dispatched
# (harness.runtime.switchgate): an uninformed proxy and its queued retry, a key exported in
# an old shell, a sandboxed run handed keys read before, and an old subscription session,
# whose thread is never reattached. The same key saved again is a new generation. Measured on
# the providers' stand-ins (tests/support/race_world.py records each request's credential as
# a fingerprint); nothing leaves 127.0.0.1.

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import ClassVar

import pytest

from harness.agents import chain
from harness.providers import accounts
from harness.runtime import provider_keys as pk
from harness.runtime import proxy as proxy_mod
from harness.runtime import sandbox, switchgate
from tests.providers import test_switch_race as _race
from tests.providers.test_switch_race import SCRIPT, _lines
from tests.support import race_world

standin = _race.standin           # the stand-in fixture
CAN, WHY = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")

OLD = "sk-ant-standin-key-before-disconnect-01"
NEW = "sk-ant-standin-key-saved-afterwards-002"
NAME = "ANTHROPIC_API_KEY"


# Returns the key tag of each request in a stand-in's log, in order.
def _tags(log: Path) -> list[str]:
    return [r["key"] for r in _lines(log)]


# ------------------------------------------------------------------ the records


# A Disconnect bumps the generation and revokes the removed key's fingerprint; after a new key
# is saved only the new generation with the new key is admitted, other connections keep their
# generation, and the permissions file holds no secret.
def test_a_disconnect_starts_a_new_generation_and_revokes_what_it_removed():
    pk.save("anthropic", OLD)
    assert accounts.generation("anthropic") == 0 and accounts.revoked("anthropic") == frozenset()
    with switchgate.lease("anthropic", generation=0, fingerprint=pk.fingerprint(OLD)):
        pass
    out = accounts.disconnect("anthropic")
    assert (out["applied"]["generation"], out["applied"]["revoked"]) == (0, 1)
    assert accounts.generation("anthropic") == 1
    assert accounts.revoked("anthropic") == {pk.fingerprint(OLD)}
    # Connected again with a new key: only the new generation and key are admitted.
    pk.save("anthropic", NEW)
    assert accounts.routes()["anthropic"].usable
    with switchgate.lease("anthropic", generation=1, fingerprint=pk.fingerprint(NEW)):
        pass
    for gen, key in ((0, NEW), (1, OLD), (0, OLD), (None, OLD)):
        with pytest.raises(switchgate.Disconnected), switchgate.lease(
                "anthropic", generation=gen, fingerprint=pk.fingerprint(key)):
            pytest.fail("a credential from before the Disconnect was admitted")
    with switchgate.lease("anthropic"):     # a check that carries no credential
        pass
    # Another connection, even of the same provider, keeps its generation.
    assert accounts.generation("claude-code") == 0 and accounts.revoked("claude-code") == frozenset()
    # No secret in the file that records any of it.
    text = accounts._permissions_path().read_text()
    assert OLD not in text and NEW not in text


# Saving the disconnected key again is a deliberate reconnect: it leaves the revoked list and
# is admitted under the new generation, while a holder under the old generation stays refused.
def test_the_same_key_saved_again_is_a_new_generation_and_what_held_it_before_stays_refused():
    pk.save("anthropic", OLD)
    accounts.disconnect("anthropic")
    pk.save("anthropic", OLD)
    assert accounts.generation("anthropic") == 1 and accounts.revoked("anthropic") == frozenset()
    with switchgate.lease("anthropic", generation=1, fingerprint=pk.fingerprint(OLD)):
        pass
    with pytest.raises(switchgate.Disconnected), switchgate.lease(
            "anthropic", generation=0, fingerprint=pk.fingerprint(OLD)):
        pass


# A sign-out that did not remove the sign-in leaves the generation unchanged, the connection
# not disconnected, and generation 0 admitted.
def test_a_sign_out_that_did_not_complete_leaves_the_generation_as_it_was(monkeypatch):
    from harness.subscription import claude_signin

    monkeypatch.setattr(claude_signin, "disconnect",
                        lambda: {"removed": False, "error": "Claude Code is still signed in."})
    out = accounts.disconnect("claude-code")
    assert out["removed"] is False
    assert accounts.generation("claude-code") == 0 and "claude-code" not in accounts.disconnected()
    with switchgate.lease("claude-code", generation=0):
        pass


# ------------------------------------------------------------------ a proxy from before


# An egress proxy that missed the Disconnect still holds the old key after a new one is saved;
# its queued retry goes through the lease and is refused unsent (old generation, revoked key)
# and drops the key, while a proxy started afterwards sends only the new key.
def test_a_queued_retry_from_before_the_disconnect_is_refused_after_reconnecting(
        standin, tmp_path, monkeypatch):
    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", standin["base"])
    pk.save("anthropic", OLD)
    old = proxy_mod.Proxy({NAME: OLD}, log_path=tmp_path / "old.jsonl").start()
    try:
        assert old.state.generations == {"anthropic": 0}
        old._unwatch()           # a process the Disconnect could not reach
        token, _ = old.state.mint(role="builder", adapter="anthropic", call_id="c1")
        retry = race_world._client(old.base_url, token, "retry")
        first = race_world._client(old.base_url, token, "retry", race_world.FAIL_BODY)()
        assert first["status"] == 529, "refused as overloaded before: queued"
        accounts.disconnect("anthropic")
        assert old.state.dropped == {}, "it was not told"
        pk.save("anthropic", NEW)
        assert accounts.routes()["anthropic"].usable
        before = len(_lines(standin["log"]))
        again = retry()
        assert again["status"] == 403, "the queued retry was refused"
        assert len(_lines(standin["log"])) == before, "and not sent"
        assert old.state.ended_failure("c1").code == chain.DISCONNECTED
        assert "anthropic" in old.state.dropped and not old.state.has_key(NAME), \
            "the refusal dropped the stale key"
    finally:
        old.stop()
    fresh = proxy_mod.Proxy({NAME: NEW}).start()
    try:
        assert fresh.state.generations == {"anthropic": 1}
        token, _ = fresh.state.mint(role="builder", adapter="anthropic", call_id="c2")
        assert race_world._client(fresh.base_url, token, "resumed")()["status"] == 200
    finally:
        fresh.stop()
    tags = _tags(standin["log"])
    assert tags == [race_world.key_tag(OLD), race_world.key_tag(NEW)], \
        "the old key once (before the Disconnect), then only the new one"


# A new process (cli.load_credentials, then environment hardening, as a resumed run starts)
# ignores a revoked key exported in its shell and loads the key saved since under the current
# generation, leaving none in os.environ.
def test_a_process_reads_the_credentials_and_their_generation_as_they_are_when_it_starts(
        tmp_path, monkeypatch):
    pk.save("anthropic", OLD)
    accounts.disconnect("anthropic")
    pk.save("anthropic", NEW)
    code = ("import json; from harness import cli; from harness.runtime import credentials as c; "
            "cli.load_credentials(); c.harden_environment(['ANTHROPIC_API_KEY']); "
            "v = c.secret_for('ANTHROPIC_API_KEY'); "
            f"print(json.dumps({{'new': v == {NEW!r}, 'old': v == {OLD!r}, "
            "'gens': c.generations_for(['ANTHROPIC_API_KEY']), "
            "'environ': 'ANTHROPIC_API_KEY' in __import__('os').environ}))")
    env = {**os.environ, NAME: OLD}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                          check=True, cwd=str(race_world.ROOT))
    got = json.loads(done.stdout.strip().splitlines()[-1])
    assert got == {"new": True, "old": False, "gens": {"anthropic": 1}, "environ": False}


# A supervisor handed the key and generation read before the Disconnect, started after the
# reconnect, finds nothing disconnected yet sends nothing, since every request carries the
# handed generation and key; handed the current key and generation it is admitted.
@needs_sandbox
@pytest.mark.parametrize("standin", [0.0], indirect=True, ids=["answered-at-once"])
def test_a_sandboxed_run_handed_keys_read_before_the_disconnect_sends_nothing_after_reconnecting(
        standin, tmp_path):
    pk.save("anthropic", OLD)
    snapshot = json.dumps({"anthropic": accounts.generation("anthropic")})
    accounts.disconnect("anthropic")
    pk.save("anthropic", NEW)
    for name, key, gens, ok in (("stale", OLD, snapshot, False),
                                ("current", NEW, json.dumps({"anthropic": 1}), True)):
        out = tmp_path / name
        out.mkdir()
        (out / "burst").write_text("1")     # nothing to wait for
        sup = subprocess.Popen([sys.executable, SCRIPT, "supervise", str(tmp_path), str(out),
                                standin["base"], "2", "8", key, gens])
        try:
            assert sup.wait(120) == 0
        finally:
            if sup.poll() is None:
                sup.kill()
                sup.wait(10)
        res = json.loads((out / "results.json").read_text())
        statuses = {r["status"] for r in res["burst"] + res["hammer"]}
        if not ok:
            assert json.loads((out / "held-at-start.json").read_text())["dropped"] == [], \
                "nothing was disconnected any more when it started"
            assert statuses <= {403} and {r["status"] for r in res["retry"]} == {403}
            assert _lines(standin["log"]) == [], "nothing it was handed reached the provider"
            rows = _lines(out / "proxy.jsonl")
            assert rows and all(r["sent_mono"] is None and "disconnected" in r["reason"]
                                for r in rows)
        else:
            assert 200 in statuses
    assert set(_tags(standin["log"])) == {race_world.key_tag(NEW)}


# ------------------------------------------------------------------ a session from before


# Stand-in for a subscription runtime. The class-level log records what sessions asked of it:
# ("start_thread", ""), ("resume_thread", id) and ("turn", id).
class _Runtime:

    log: ClassVar[list[tuple[str, str]]] = []

    # Keeps the session and a stand-in boundary description.
    def __init__(self, session):
        self.session = session
        self.boundary = {"runtime": "stand-in"}

    # Starts nothing and returns an empty dict.
    def start(self):
        return {}

    # Records a new thread and returns its id, thread-<log length>.
    def start_thread(self, **kw):
        _Runtime.log.append(("start_thread", ""))
        return {"id": f"thread-{len(_Runtime.log)}"}

    # Records a reattach and returns the same thread id.
    def resume_thread(self, thread_id, **kw):
        _Runtime.log.append(("resume_thread", thread_id))
        return {"id": thread_id}

    # Records a turn and returns a completed TurnResult.
    def run_turn(self, thread_id, inputs, **kw):
        from harness.subscription.codex_runtime import TurnResult

        _Runtime.log.append(("turn", thread_id))
        return TurnResult(turn_id="t", status="completed", text="{}", requests=1)

    # No-op cut.
    def cut(self):
        pass

    # No-op purge.
    def purge(self):
        pass

    # No-op close.
    def close(self):
        pass


# For each subscription route, a session that missed the Disconnect takes no turn after the
# reconnect; a new session asked to resume its thread starts a new thread instead, and a
# thread from the current generation is still resumed.
@pytest.mark.parametrize("route", ["glm-coding", "claude-code", "kimi-code", "chatgpt"])
def test_a_session_from_before_the_disconnect_takes_no_turn_and_its_thread_is_never_reattached(
        route, monkeypatch):
    from harness.subscription import broker

    monkeypatch.setattr(broker.Session, "_start", lambda self: self._adopt(_Runtime(self)))
    monkeypatch.setattr(_Runtime, "log", [])
    for name in ("claude_signin", "openai_signin", "kimi_signin"):
        from importlib import import_module

        monkeypatch.setattr(import_module(f"harness.subscription.{name}"), "disconnect",
                            lambda: {"removed": True, "error": ""})
    provider = {v: k for k, v in broker.ROUTE_OF.items()}[route]
    old = broker.Session(provider=provider, model="m", instructions="x", tools_socket=None)
    opened = old.open()
    assert opened["generation"] == 0 and not opened["stale_thread"]
    thread = opened["thread_id"]
    # A session that missed the Disconnect (its runtime was not registered).
    switchgate.local().unregister(old._cut_token)
    old._cut_token = "missed"
    if route in pk.PROVIDERS:
        pk.save(route, "sk-standin-membership-key-before-000")
    accounts.disconnect(route)
    accounts.clear_disconnected(route)          # signed in again / a new key saved
    assert accounts.generation(route) == 1
    turned = old.turn(text="go on", images=[], output_schema=None)
    assert turned["failure"]["code"] == chain.DISCONNECTED
    assert [x for x in _Runtime.log if x[0] == "turn"] == [], "nothing was sent"
    # The resumed run's session: a new thread, never the one from before.
    new = broker.Session(provider=provider, model="m", instructions="x", tools_socket=None)
    try:
        again = new.open(thread, resume_generation=0)
        assert (again["generation"], again["stale_thread"], again["resumed"]) == (1, True, False)
        assert again["thread_id"] != thread
        assert ("resume_thread", thread) not in _Runtime.log
        assert new.turn(text="go", images=[], output_schema=None)["status"] == "completed"
        # A thread opened under the current generation is continued as ever.
        same = broker.Session(provider=provider, model="m", instructions="x", tools_socket=None)
        assert same.open(again["thread_id"], resume_generation=1)["resumed"] is True
        same.close()
    finally:
        new.close()
        old.close()


# A pause caused by credentials is never due for automatic resumption, even with
# resume_automatically and a reset long past; the same pause for a limit is due.
def test_reconnecting_alone_never_resumes_a_paused_run_by_itself(tmp_path, monkeypatch):
    from harness.subscription import continuation

    run = tmp_path / "run"
    (run / "checkpoints").mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps(
        {"event": "ticket_outcome", "status": "paused_limit"}) + "\n")
    content = {"kind": "plan_limit", "reason": "credentials", "on_limit": "resume_automatically",
               "reset_at": time.time() - 3600, "failure": {"kind": "refused"}}
    cp = {"checkpoint_id": "cp-1", "sha256": "x", "content": content}
    monkeypatch.setattr(continuation, "checkpoint", lambda run_dir: cp)
    assert continuation.due(run, time.time() + 86400, "connected")[0] is False
    content["reason"] = "limit"
    assert continuation.due(run, time.time() + 86400, "connected")[0] is True
