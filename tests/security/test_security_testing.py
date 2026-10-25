# tests/security/test_security_testing.py
# Purpose: The security-testing proof model on real sealed copies, no models: a proof reproduces
#   against the weak application Haskap starts, a non-reproducing finding is dropped, and after
#   the Builder's fix (the safe application) every proof no longer exploits.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins only: a tiny deliberately-weak application this test starts in a sealed network
# namespace (tests.support.vulnerable_app), and proofs that drive it over its own loopback.
# Nothing leaves the computer and no real service is connected to. The findings here stand for
# what a testing agent would return; no model runs.

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from harness.specialists import browser, launch, proofs
from tests.security.test_sealed_net import needs_seal
from tests.security.test_terminal_net import needs_sandbox
from tests.support import vulnerable_app


# Returns: this process's live thread count.
def _threads() -> int:
    return len(os.listdir("/proc/self/task"))


# Builds the weak or safe application and returns (app_dir, resolved launch).
def _app(root: Path, *, safe: bool) -> tuple[Path, dict]:
    vulnerable_app.write(root, safe=safe)
    return root, launch.resolve(root, vulnerable_app.LAUNCH)


# The three findings a testing agent would return: a real path traversal, a real injection, and
# one with no real weakness (a proof that never exploits).
def _findings() -> list[proofs.Finding]:
    return [
        proofs.Finding("traversal", "path traversal", "/file", "reads files outside the folder",
                       vulnerable_app.PROOF_TRAVERSAL),
        proofs.Finding("injection", "injection", "/user", "returns every record",
                       vulnerable_app.PROOF_INJECTION),
        proofs.Finding("fake", "injection", "/user", "claimed but not real",
                       vulnerable_app.PROOF_FAKE),
    ]


# Against the weak application Haskap starts, the two real proofs reproduce and the fake one is
# dropped. (This also stands for the mutation "the Builder's fix does nothing": a still-weak
# copy keeps the proofs exploiting, which the after-fix assertion below would catch.)
@needs_sandbox
@needs_seal
def test_proofs_reproduce_on_the_started_app_and_a_fake_is_dropped(tmp_path):
    app_dir, rec = _app(tmp_path / "weak", safe=False)
    out = proofs.rerun(app_dir, tmp_path / "art", rec, _findings(), seconds=120, start_seconds=60)
    reproduced = {r.finding.id for r in out.reproduced}
    dropped = {r.finding.id for r in out.dropped}
    assert reproduced == {"traversal", "injection"}, out.summary()
    assert "fake" in dropped, out.summary()
    assert not out.inconclusive, out.summary()


# After the Builder's fix (the safe application), Haskap re-runs every proof on a fresh sealed
# copy and none exploits: the proven findings clear, so the work reaches approval.
@needs_sandbox
@needs_seal
def test_after_the_fix_no_proof_exploits_a_fresh_copy(tmp_path):
    fixed_dir, rec = _app(tmp_path / "safe", safe=True)
    # Only the findings the first pass proved go on; here both real ones.
    proven = [f for f in _findings() if f.id in ("traversal", "injection")]
    out = proofs.rerun(fixed_dir, tmp_path / "art", rec, proven, seconds=120, start_seconds=60)
    assert not out.reproduced, out.summary()
    assert {r.finding.id for r in out.dropped} == {"traversal", "injection"}, out.summary()


# With no findings, no copy is started and nothing is reproduced (the Builder has nothing to do).
@needs_seal
def test_no_findings_starts_nothing(tmp_path):
    app_dir, rec = _app(tmp_path / "weak", safe=False)
    out = proofs.rerun(app_dir, tmp_path / "art", rec, [])
    assert out.results == [] and out.address == ""


# The broker runs the proofs re-run (it is already the supervisor side): its rerun must start the
# sealed copy there, never open another broker connection. Before this was fixed, the broker's
# rerun saw the run's broker socket in its environment and connected back to the broker, which ran
# rerun, which connected back, without bound: one daemon thread per connection, tens of thousands
# of them, until the host could start no more. Here the sealed copy is stubbed so no namespace is
# made; the call must return (not deadlock) and this process must not gain a crowd of threads.
def test_the_broker_proofs_run_does_not_re_enter_the_broker(tmp_path, monkeypatch):
    (tmp_path / "app").mkdir()
    (tmp_path / "art").mkdir()
    # The sealed copy a local rerun would start: stubbed, so this stays a unit test of the wiring.
    # Were the fix reverted, rerun would reach browser.sealed_proofs (a broker connection) instead
    # of this, and never reach it.
    monkeypatch.setattr(browser, "SealedTarget",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stub: no copy")))
    sock = tmp_path / "broker.sock"
    b = browser.Broker(sock, roots=[tmp_path], run_dir=tmp_path)
    done = threading.Event()

    def call():
        try:
            browser.sealed_proofs(str(sock), tmp_path / "app", tmp_path / "art",
                                  {"services": [{"port": 1}]},
                                  [{"id": "f1", "weakness": "x", "where": "/", "impact": "y",
                                    "proof": "import sys"}])
        except browser.BrowserError:
            pass
        finally:
            done.set()

    before = _threads()
    peak = before
    try:
        threading.Thread(target=call, daemon=True).start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not done.is_set():
            peak = max(peak, _threads())
            if peak - before > 100:
                break
            time.sleep(0.02)
    finally:
        b.stop()
    assert done.wait(2), "the broker proofs call did not return: it re-entered the broker"
    assert peak - before < 100, f"the broker leaked threads: {peak - before} extra"


# A local rerun (the broker's own) never opens a broker connection, even when the run's broker
# socket is set in its environment: it starts the sealed copy itself.
def test_a_local_rerun_never_opens_the_broker(tmp_path, monkeypatch):
    monkeypatch.setenv(browser.SOCKET_ENV, str(tmp_path / "sock"))
    used = []
    monkeypatch.setattr(browser, "sealed_proofs", lambda *a, **k: used.append(True) or {})

    class Reached(Exception):
        pass

    monkeypatch.setattr(browser, "SealedTarget",
                        lambda *a, **k: (_ for _ in ()).throw(Reached()))
    finding = proofs.Finding("a", "injection", "/u", "x", "import sys")
    try:
        proofs.rerun(tmp_path, tmp_path / "art", {"services": []}, [finding], local=True)
    except Reached:
        pass
    assert not used, "a local rerun must start the sealed copy itself, not go through the broker"


# findings_from reads an agent's structured answer and keeps only findings with a proof.
def test_findings_from_keeps_only_findings_with_a_proof():
    data = {"findings": [
        {"id": "a", "weakness": "injection", "where": "/user", "impact": "x", "proof": "import sys"},
        {"weakness": "xss", "where": "/p", "impact": "y"},          # no proof: skipped
        {"class": "path traversal", "file": "serve.py", "proof": "x"},
    ]}
    got = proofs.findings_from(data)
    assert [f.id for f in got] == ["a", "f3"]
    assert got[1].weakness == "path traversal" and got[1].where == "serve.py"
