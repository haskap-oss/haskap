# tests/subscriptions/test_limit_kimi_key_run.py
# Purpose: Checks that, with Kimi Code reached with its membership key, a call refused
#   at a usage limit is kept in the key's own record and read by every consumer, and how
#   Try again works on it.
# Used by: pytest (scripts/run_tests.py collects it).
# The research role runs as it does in a run (run_traced_role, litellm's client, the
# egress proxy forwarding by the grant's adapter) against the Kimi Code stand-in
# (tests/support/kimi_standin.py), which answers each documented limit. The run's
# sandbox cannot write records, so the call's outcome is told to the run's supervisor
# over the broker's socket (here a real Broker in this process), which keeps it in the
# key's record. A limit makes the Kimi Code connection Unavailable for every consumer,
# with one rule's count of tries. Try again lets exactly one call through; a completed
# call ends the record; three refusals in a row pause Try again, and Haskap asks Kimi
# nothing in between. A rejected key is recorded as rejected, never as a limit. The
# outcome of a call made with a key replaced since the run began is not kept for the new
# key. Nothing here reaches a provider.

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from harness.providers import accounts
from harness.runtime import credentials, provider_keys
from harness.runtime import proxy as proxy_mod
from harness.subscription import broker as broker_mod
from harness.subscription import classify, kimi_key, plan_role
from tests.subscriptions.test_kimi_roles import FINISH, _run
from tests.support import kimi_standin
from tests.support.limit_world import consumers

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401


# Function-scoped fixture: starts the Kimi Code stand-in and points the egress proxy and
# its key at it; yields the stand-in and shuts it down afterwards.
@pytest.fixture
def kimi(monkeypatch):
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_CODE_API_KEY", kimi_standin.CODE_KEY)
    yield srv
    srv.shutdown()


# Function-scoped fixture: saves the membership key and starts a real Broker with its
# socket and run key in this process's environment, as a supervisor does beside a run.
# Returns: The Broker (yielded); stopped and its folder removed afterwards.
@pytest.fixture
def supervisor(monkeypatch):
    provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
    d = Path(tempfile.mkdtemp(prefix="wlk-", dir="/tmp"))
    b = broker_mod.Broker(d / "p.sock", d, [], key="run-key", models=set(),
                          key_fingerprints={"kimi-code": kimi_key.fingerprint()})
    monkeypatch.setenv(broker_mod.SOCKET_ENV, str(d / "p.sock"))
    monkeypatch.setenv(broker_mod.KEY_ENV, "run-key")
    yield b
    b.stop()
    b.sock.close()
    shutil.rmtree(d, ignore_errors=True)


# Returns the kimi-code connection's current route state.
def state():
    return accounts.routes()["kimi-code"]


# Returns how many POST requests the stand-in has received.
def posts(srv) -> int:
    return len([s for s in srv.seen if s["method"] == "POST"])


# Runs the research role with the stand-in in a refusing mode.
# Returns: The PlanPaused exception the role raised.
# Errors: pytest.fail through pytest.raises when the role does not pause.
def refused(kimi, tmp_path, config, mode="5h", n=1):
    kimi.code_mode = mode
    with pytest.raises(plan_role.PlanPaused) as stop:
        _run(tmp_path / f"refused-{n}", config)
    return stop.value


# Checks that a limit marks the connection limited for every consumer with no invented
# reset, that Try again sends nothing itself, and that the one allowed call that
# completes clears the record.
def test_a_limit_under_the_membership_key_is_kept_and_try_again_lets_one_call_through(
        kimi, supervisor, tmp_path, config):
    assert state().state == "ready"
    stop = refused(kimi, tmp_path, config)
    assert stop.failure.kind == classify.EXHAUSTED
    # Kept in the key's own record, read by the one rule: unavailable everywhere, no time invented.
    r = state()
    assert r.state == "limited" and r.limit["unknown_reset"] and r.limit["attempts"] == 1
    assert "no reset time was given" in r.reason
    got = consumers("kimi-code:key")
    assert {k: v[0] for k, v in got.items()} == {k: False for k in got}
    # Nothing is asked of Kimi until a person says Try again, and the click sends nothing.
    sent = posts(kimi)
    assert accounts.grant_retry("kimi-code")["granted"] is True
    assert posts(kimi) == sent
    assert consumers("kimi-code:key") == {k: (True, "") for k in got}
    # The one attempt is the next call; Kimi answers this time; the completed call ends the record.
    kimi.code_mode, kimi.replies = "ok", [FINISH]
    (out, _conv), _ledger, _billing, _run_dir = _run(tmp_path / "answered", config)
    assert [a.id for a in out.approaches] == ["A1", "A2", "A3"]
    assert posts(kimi) > sent
    assert (state().state, state().limit) == ("ready", None)
    assert kimi_key.account()["limit"] is None
    assert consumers("kimi-code:key") == {k: (True, "") for k in got}


# Checks that three refused tries in a row put Try again on cooldown, each try being the
# same bounded call, and that Kimi saw exactly those three attempts.
def test_three_refused_tries_in_a_row_pause_try_again_and_nothing_is_asked_meanwhile(
        kimi, supervisor, tmp_path, config):
    refused(kimi, tmp_path, config, n=1)
    per_try = posts(kimi)
    assert per_try >= 1
    for n in (2, 3):
        assert accounts.grant_retry("kimi-code")["granted"] is True
        before = posts(kimi)
        refused(kimi, tmp_path, config, n=n)
        assert posts(kimi) - before == per_try, "each try is the same bounded call"
        assert state().limit["attempts"] == n
    r = state()
    assert r.limit["can_retry"] is False and r.limit["cooldown_until"] is not None
    assert "3 tries were refused" in r.reason
    sent = posts(kimi)
    denied = accounts.grant_retry("kimi-code")
    assert denied["ok"] is False and denied["error"] == r.reason
    assert posts(kimi) == sent == 3 * per_try, "Kimi saw exactly the three attempts"


# Checks that each failure classify treats as a plan limit is recorded under the key and
# that a failure of another kind is not.
@pytest.mark.parametrize("mode,kind,limit", [
    ("undocumented", classify.RATE_UNKNOWN, True), ("too_many", classify.LIMITED, True),
    ("weekly", classify.EXHAUSTED, True), ("membership", classify.AMBIGUOUS, False)])
def test_what_classify_records_as_a_limit_is_kept_the_same_way_and_nothing_else_is(
        kimi, supervisor, tmp_path, config, mode, kind, limit):
    stop = refused(kimi, tmp_path, config, mode)
    assert stop.failure.kind == kind
    r = state()
    if limit:
        assert r.state == "limited" and r.limit["unknown_reset"], (mode, kind)
    else:
        assert r.state == "ready" and r.limit is None, (mode, kind)


# Checks that a rejected key ends the limit record, marks the connection rejected
# without Try again, and that saving a new key makes it ready.
def test_a_rejected_membership_key_is_recorded_as_rejected_never_as_a_limit(
        kimi, supervisor, tmp_path, config):
    refused(kimi, tmp_path, config, "5h", n=1)
    assert state().limit["attempts"] == 1
    # A connection at a limit is sent nothing until Try again lets one call through.
    assert accounts.grant_retry("kimi-code")["granted"] is True
    stop = refused(kimi, tmp_path, config, "bad_key", n=2)
    assert stop.failure.kind == classify.AUTH
    r = state()
    assert (r.state, r.limit) == ("rejected", None), "no Try again for a key Kimi refused"
    assert accounts.grant_retry("kimi-code")["granted"] is False
    provider_keys.save("kimi-code", kimi_standin.CODE_KEY + "x")
    assert state().state == "ready", "replacing the key puts it right"


# Checks that a refusal for a key replaced during the call leaves the new key with no
# limit.
def test_the_outcome_of_a_call_made_with_a_key_replaced_since_is_not_the_new_keys_to_keep(
        kimi, supervisor, tmp_path, config):
    kimi.code_mode = "5h"
    original = provider_keys.effective_key("kimi-code")[0]
    kimi.code_mode = "5h"

    # Saves a different key while the stand-in handles the request; returns None.
    def replace_then_refuse(body):
        provider_keys.save("kimi-code", original + "-replaced")

    kimi.code_mode_for = lambda body: (replace_then_refuse(body) or "5h")
    with pytest.raises(plan_role.PlanPaused):
        _run(tmp_path, config)
    assert state().state == "ready" and state().limit is None, "the new key has no limit it did not earn"
    assert kimi_key.account()["limit"] is None


# Checks that the refusal is not recorded and report_key_outcome returns False both without
# a broker and with a real broker the run reaches with another run's key.
def test_nothing_is_kept_when_the_run_has_no_supervisor_or_the_wrong_run_key(monkeypatch, kimi, tmp_path, config):
    provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
    refused(kimi, tmp_path, config)
    assert state().state == "ready" and kimi_key.account()["limit"] is None
    assert broker_mod.report_key_outcome("kimi-code", "completed") is False
    # A supervisor is there, but the run holds another run's key.
    d = Path(tempfile.mkdtemp(prefix="wlk-", dir="/tmp"))
    b = broker_mod.Broker(d / "p.sock", d, [], key="run-key", models=set(),
                          key_fingerprints={"kimi-code": kimi_key.fingerprint()})
    try:
        monkeypatch.setenv(broker_mod.SOCKET_ENV, str(d / "p.sock"))
        monkeypatch.setenv(broker_mod.KEY_ENV, "another-runs-key")
        refused(kimi, tmp_path, config, n=2)
        assert state().state == "ready" and kimi_key.account()["limit"] is None
        assert broker_mod.report_key_outcome("kimi-code", "limited") is False
        assert state().state == "ready"
    finally:
        b.stop()
        b.sock.close()
        shutil.rmtree(d, ignore_errors=True)
