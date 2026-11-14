# tests/entries/test_entry_budget.py
# Purpose: Checks that a catalog entry's model requests are a call on the run's budget like
#   any agent's: admitted on the ledger before the entry starts (on the stage it works in,
#   for its builder), its grant minted under that call so the proxy reserves and charges
#   every request against it, settled when the entry ends (also when it fails); and an
#   admission the allowance cannot cover starts nothing and opens a quota blocker.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.entries import broker
from harness.entries import run as entry_run
from harness.entries import step as entry_step
from harness.entries.contract import Outcome
from harness.record.budget import BudgetExceeded
from harness.runtime import proxy as proxy_mod


class Ledger:
    def __init__(self, refuse: bool = False):
        self.refuse = refuse
        self.admitted: list[dict] = []
        self.settled: list[str] = []

    def admit(self, **kw):
        if self.refuse:
            raise BudgetExceeded("run", 1.0, 1.0, "USD", stage=kw["stage"],
                                 detail="nothing left")
        self.admitted.append(kw)

    def settle(self, call_id, **kw):
        self.settled.append(call_id)


def _run(tmp_path, monkeypatch, ledger, outcome=None, raises=None):
    seen = {}

    def run_entry(*a, **kw):
        seen.update(kw)
        if raises:
            raise raises
        return outcome or Outcome(status="completed")

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    monkeypatch.setattr(entry_step, "_risk_checker", lambda run_dir, config: object())
    monkeypatch.setenv(broker.SOCKET_ENV, "/tmp/x.sock")
    fake = SimpleNamespace(state=SimpleNamespace(ledger=ledger),
                           base_url="http://127.0.0.1:4321")
    token = proxy_mod._PROXY.set(fake)
    try:
        rec = entry_step.run_in(
            run_dir=tmp_path, folder=tmp_path / "f", entry="mini-swe-agent",
            entry_point="solve", workspace=tmp_path, task_text="t", route="openai",
            model="openai/gpt-x", config=None, ticket_id="T", state="s",
            record=lambda e: None, stage="build", builder_id="builder-a")
    finally:
        proxy_mod._PROXY.reset(token)
    return rec, seen


def test_the_entry_is_admitted_charged_on_its_call_and_settled(tmp_path, monkeypatch):
    ledger = Ledger()
    rec, seen = _run(tmp_path, monkeypatch, ledger)
    assert rec["status"] == "completed"
    [adm] = ledger.admitted
    assert adm["stage"] == "build" and adm["role"] == "builder"
    assert adm["builder_id"] == "builder-a" and adm["model"] == "openai/gpt-x"
    assert seen["call_id"] == adm["call_id"] and seen["call_id"].startswith("entry-")
    assert ledger.settled == [adm["call_id"]]


def test_a_failed_start_still_settles_its_call(tmp_path, monkeypatch):
    ledger = Ledger()
    rec, _ = _run(tmp_path, monkeypatch, ledger,
                  raises=entry_run.EntryRefused("not installed"))
    assert rec["blocker"] == "environment"
    assert ledger.settled == [ledger.admitted[0]["call_id"]]


def test_an_allowance_that_cannot_cover_it_starts_nothing(tmp_path, monkeypatch):
    rec, seen = _run(tmp_path, monkeypatch, Ledger(refuse=True))
    assert rec["status"] == "failed" and rec["blocker"] == "quota"
    assert seen == {}


# The post-run checks: an entry's proxy rows are claimed by its run on the audit (not
# reported as calls no span made, nor as unmetered spend), and an entry run that started
# without an end on the record is a violation.
def test_postrun_accounts_entry_requests_by_their_run():
    from harness.decide import postrun

    started = {"event": "adapter_started", "grant_id": "grant-e", "entry_id": "mini-swe-agent",
               "state": "build:builder-a:r1"}
    finished = {"event": "adapter_finished", "grant_id": "grant-e"}
    rows = [{"grant_id": "grant-e", "status": 200, "tokens": 5000, "role": "entry:mini"}]
    assert postrun.entry_grants([started, finished]) == {"grant-e"}
    assert postrun.check_entry_runs([started, finished]) == []
    [v] = postrun.check_entry_runs([started])
    assert v.invariant == "entry-run-unfinished"
    agent_rows = [c for c in rows if c["grant_id"] not in postrun.entry_grants([started])]
    assert postrun.check_unmetered_spend([{"grant_id": "g", "tokens_in": 1}], agent_rows) == []
