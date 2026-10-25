# tests/ui/test_ui_reader_robustness.py
# Purpose: Checks the UI's readers and routes on records and requests that are damaged
#   or unusual.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A forwarded stream the proxy recorded a fault for is the provider's failure, never a
# proxy refusal, and is counted with the relayed failures.
# A run's resolved_routes whose routes are not a list is read as no routes, never a
# crash.
# A loop workflow whose plan has no phase for it is a 422, never an uncaught
# StopIteration.
# A recovery submission when harness.access.owner.load finds no record is a 409, whether
# or not Python runs with -O.
# The resume words cache keeps one entry per run, however often its records change.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.ui import connections, reader, resume_words
from tests.planning.test_blueprints import CONFIG, world  # noqa: F401 - the fixed team
from tests.support import audit_fixture as F

ROOT = Path(__file__).resolve().parents[2]


# A 200 proxy row with a stream fault counts as a relayed failure, not a refusal, in
# reader._proxy_summary.
def test_a_stream_fault_is_the_providers_failure_not_a_proxy_refusal():
    fault = F.proxy_row(status=200, reason="the stream ended with an error: overloaded")
    refused = F.proxy_row(status=403, reason="no valid grant presented")
    relayed = F.proxy_row(status=503)
    ok = F.proxy_row(status=200)
    assert not reader.is_proxy_refusal(fault)
    assert reader.is_relayed_failure(fault)
    assert reader.is_proxy_refusal(refused) and not reader.is_relayed_failure(refused)
    assert reader.is_relayed_failure(relayed) and not reader.is_relayed_failure(ok)
    summary = reader._proxy_summary([fault, refused, relayed, ok])
    assert summary["refusals"] == 1
    assert summary["upstream_errors"] == 2
    assert [r["reason"] for r in summary["recent_refusals"]] == ["no valid grant presented"]


# connections.connections ignores resolved_routes whose routes is not a list and still
# lists the dispatched call's route.
def test_routes_that_are_not_a_list_are_read_as_none():
    raw = [{"event": "resolved_routes", "routes": 5},
           {"event": "call_dispatched", "role": "builder", "route": "openai-api",
            "model": "m", "agent_id": "a1"}]
    out = connections.connections(raw, {})
    assert [g["route"] for g in out["used"]] == ["openai-api"]


# plan_preview.plan_graph answers 422 naming the workflow when the canonical plan has no
# phase for it.
def test_a_loop_workflow_with_no_phase_of_its_own_is_refused_not_crashed(
        world, monkeypatch):  # noqa: F811
    from harness.ui import plan_preview
    from harness.workflow import v4

    real = v4.canonical

    # The real v4.canonical with the diagnose-repair phase removed from the plan.
    def without_phase(*a, **kw):
        d = real(*a, **kw)
        plan = d["stack"]["plan"]
        plan["phases"] = [ph for ph in plan["phases"] if ph["blueprint"] != "diagnose-repair"]
        return d

    monkeypatch.setattr(v4, "canonical", without_phase)
    code, body = plan_preview.plan_graph({"component": "diagnose-repair"}, world["cfg"], CONFIG)
    assert code == 422
    assert "diagnose-repair" in body["error"]


# setup_routes.submit in recovery mode answers 409 with reason "mode" when no account
# record is left, in this process and in one that runs with -O (assertions compiled out).
def test_recovery_with_no_owner_left_is_a_conflict(monkeypatch):
    from harness.access import owner
    from harness.access import setup as access_setup
    from harness.ui import setup_routes

    monkeypatch.setattr(owner, "load", lambda: None)
    code, body = setup_routes.submit(access_setup.RECOVER, "token", {"password": "x" * 20},
                                     client="127.0.0.1", origin="http://127.0.0.1")
    assert code == 409
    assert body["reason"] == "mode"
    script = ("from harness.access import owner, setup\n"
              "from harness.ui import setup_routes\n"
              "owner.load = lambda: None\n"
              "code, body = setup_routes.submit(setup.RECOVER, \"token\", {\"password\": \"x\" * 20},"
              " client=\"127.0.0.1\", origin=\"http://127.0.0.1\")\n"
              "print(code, body[\"reason\"])\n")
    out = subprocess.run([sys.executable, "-O", "-c", script], cwd=ROOT, capture_output=True,
                         text=True, timeout=120, check=False)
    assert out.stdout.split()[-2:] == ["409", "mode"], (out.stdout[-500:], out.stderr[-2000:])


# resume_words.summary asks resume_needs again only when the run's records change and
# keeps one cache entry for the run.
def test_the_resume_words_cache_keeps_one_entry_per_run(tmp_path, monkeypatch):
    from harness.record import resume_needs

    asked = []

    # Stand-in resume_needs.report that records each run it is asked about.
    def report(run_dir, config_path):
        asked.append(run_dir)
        return {}

    monkeypatch.setattr(resume_needs, "report", report)
    monkeypatch.setattr(resume_words, "_CACHE", {})
    run = tmp_path / "run"
    run.mkdir()
    audit = run / "audit.jsonl"
    for n in range(5):
        audit.write_text("\n".join(json.dumps({"n": i}) for i in range(n + 1)) + "\n")
        assert resume_words.summary(run, tmp_path / "pipeline.yaml")["starts"] is True
    # Unchanged records: answered from the cache.
    resume_words.summary(run, tmp_path / "pipeline.yaml")
    assert len(asked) == 5
    assert len(resume_words._CACHE) == 1


# connections.connections does not raise when resolved_routes' routes is a number or a
# boolean.
@pytest.mark.parametrize("bad", [5, 2.5, True])
def test_damaged_routes_never_raise(bad):
    connections.connections([{"event": "resolved_routes", "routes": bad}], None)
