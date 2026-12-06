# tests/subscriptions/test_broker_keeps_told_outcomes.py
# Purpose: Checks that a key outcome a run tells its supervisor's broker is recorded
#   even when the run has stopped waiting and the broker is stopped.
# Used by: pytest (scripts/run_tests.py collects it).
# A sandboxed run cannot write records, so the outcome of a call made with Kimi Code's
# membership key is told to the run's supervisor (broker.report_key_outcome, which waits
# up to five seconds for the answer). Broker.stop waits, bounded by OUTCOME_GRACE, for
# the outcomes it was told, so the refusal is counted and a later Try again finds the
# limit.

from __future__ import annotations

import json
import shutil
import socket
import tempfile
import threading
from pathlib import Path

from harness.providers import accounts
from harness.runtime import provider_keys
from harness.subscription import broker as broker_mod
from harness.subscription import classify, kimi_key
from tests.support import kimi_standin

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_kimi_key  # noqa: F401


# Checks that a limit outcome still being recorded (slowed to 0.8 s) is on the account
# record once Broker.stop returns.
def test_an_outcome_told_as_the_run_ends_is_on_the_record_before_the_broker_stops(monkeypatch):
    provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
    d = Path(tempfile.mkdtemp(prefix="wbk-", dir="/tmp"))
    b = broker_mod.Broker(d / "p.sock", d, [], key="run-key", models=set(),
                          key_fingerprints={"kimi-code": kimi_key.fingerprint()})
    started = threading.Event()
    keep = broker_mod.Broker.key_outcome

    # Stand-in for Broker.key_outcome that signals its start, waits 0.8 s and then calls
    # the real method.
    def slow(self, *a, **kw):
        # A loaded machine: the record takes a while to write.
        started.set()
        threading.Event().wait(0.8)
        return keep(self, *a, **kw)

    monkeypatch.setattr(broker_mod.Broker, "key_outcome", slow)
    try:
        failure = classify.Failure(classify.EXHAUSTED, "Plan usage limit reached").view()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(str(d / "p.sock"))
            s.sendall((json.dumps({"op": "key_outcome", "key": "run-key", "route": "kimi-code",
                                   "outcome": "failed", "failure": failure,
                                   "model": "kimi-code/kimi-for-coding"}) + "\n").encode())
        # The run gave up waiting and ended; its supervisor stops the broker.
        assert started.wait(10)
        b.stop()
        state = accounts.limit_of("kimi-code")
        assert state["unknown_reset"] and state["attempts"] == 1, state
    finally:
        b.sock.close()
        shutil.rmtree(d, ignore_errors=True)
