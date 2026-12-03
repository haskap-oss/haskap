# tests/entries/test_engine_adapter_step.py
# Purpose: Checks the loop engine's adapter step: the loop specification accepts an
#   adapter state only with its entry and entry point, and machines without one hash as
#   before; the action runs the entry once per visit, journals it so a resumed run takes
#   up the finished record instead of running it again, sets step_done or step_failed for
#   the transitions, and opens a blocker when the entry could not be started. Then, for
#   real (bubblewrap), the step runs a fixture entry through the broker and records strict
#   adapter_started / adapter_finished events on the audit.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import asyncio
import shutil
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import broker, install, upstream
from harness.entries import step as entry_step
from harness.loop import journal as journal_mod
from harness.loop import spec as loopspec
from harness.loop.engine import Engine
from harness.record import events
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.entries.test_run_entry import ECHO, RUNNER, _bwrap_works, _Model


def _machine(**adapter) -> dict:
    return {"start": "run", "success": ["step_done"],
            "states": {"run": {"action": "adapter", "agent": "builder-a", **adapter,
                               "next": [{"if": "step_done", "to": "done"},
                                        {"else": "stuck"}]},
                       "done": {"action": "end", "outcome": "completed"},
                       "stuck": {"action": "end", "outcome": "external_blocker"}}}


def test_an_adapter_state_needs_its_entry_and_entry_point():
    loopspec.LoopSpec.model_validate(_machine(entry="echo-agent", entry_point="run"))
    with pytest.raises(ValueError, match="needs `entry`"):
        loopspec.LoopSpec.model_validate(_machine(entry_point="run"))


def test_states_without_an_entry_dump_and_hash_as_before():
    st = loopspec.State(action="judge")
    assert "entry" not in st.model_dump() and "entry_point" not in st.model_dump()


def _engine(run_dir: Path):
    eng = SimpleNamespace(run_dir=run_dir, facts={}, blockers=[], root_run_id="root",
                          phase=SimpleNamespace(index=0), iteration=1,
                          _visit=lambda _n: 1)
    eng.journal = journal_mod.Journal(run_dir)
    eng._op = lambda name, kind, inputs: Engine._op(eng, name, kind, inputs)
    eng._blocker = lambda cause, detail, *a, **k: eng.blockers.append((cause, detail))
    return eng


def test_the_action_runs_once_journals_and_sets_the_step_guards(tmp_path, monkeypatch):
    calls = []

    def fake(engine, name, st, oid):
        calls.append(oid)
        return {"status": "completed", "detail": "", "outputs": [], "problems": [],
                "grant_id": "g"}

    monkeypatch.setattr(entry_step, "run_state", fake)
    eng = _engine(tmp_path)
    st = loopspec.State(action="adapter", agent="builder-a", entry="echo-agent",
                        entry_point="run")
    asyncio.run(Engine._a_adapter(eng, "run", st))
    assert eng.facts["step_done"] is True and eng.facts["step_failed"] is False
    # A resumed run takes the finished record up instead of running the entry again.
    eng2 = _engine(tmp_path)
    asyncio.run(Engine._a_adapter(eng2, "run", st))
    assert len(calls) == 1
    assert eng2.facts["step_done"] is True


def test_a_failed_or_unstartable_entry_sets_step_failed_and_a_blocker(tmp_path, monkeypatch):
    monkeypatch.setattr(entry_step, "run_state", lambda *a: {
        "status": "failed", "detail": "the entry broker is not running for this run",
        "outputs": [], "problems": [], "grant_id": "", "blocker": "tool_defect"})
    eng = _engine(tmp_path)
    st = loopspec.State(action="adapter", agent="builder-a", entry="echo-agent",
                        entry_point="run")
    asyncio.run(Engine._a_adapter(eng, "run", st))
    assert eng.facts["step_failed"] is True and eng.facts["step_done"] is False
    assert eng.blockers == [("tool_defect", "the entry broker is not running for this run")]


@pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")
def test_the_step_runs_an_entry_for_real_and_records_strict_events(tmp_path, monkeypatch):
    from harness.paths import harness_root
    from harness.runtime import proxy as proxy_mod

    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}))
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m()))
    (ad / "runner.py").write_text(RUNNER)
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "echo_agent.py").write_text(ECHO)
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    from harness.entries import registry

    real_get = registry.get
    monkeypatch.setattr(registry, "get", lambda i, base=None: real_get(i, base or co))
    monkeypatch.setattr(entry_step, "_route_and_model", lambda run_dir, slot: ("openai", "gpt-x"))
    monkeypatch.setattr(entry_step, "_risk_checker", lambda run_dir, config: _Allow())

    run_dir = Path(tempfile.mkdtemp(prefix="hxr-", dir=tmp_path))
    b = broker.Broker(Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp")) / broker.SOCKET_NAME,
                      private_tmp=Path("/tmp"), writable=[run_dir], base=co).start()
    monkeypatch.setenv(broker.SOCKET_ENV, str(b.path))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Model.seen = []
    fake_proxy = SimpleNamespace(state=proxy_mod.ProxyState({}, generations={}),
                                 base_url=f"http://127.0.0.1:{srv.server_address[1]}")
    token = proxy_mod._PROXY.set(fake_proxy)
    recorded: list = []
    eng = SimpleNamespace(run_dir=run_dir, tid="T-1", config=None,
                          task=SimpleNamespace(problem="Say hello."),
                          _record=recorded.append)
    monkeypatch.setattr("harness.decide.ticket_doc.render", lambda t: "Say hello.")
    try:
        rec = entry_step.run_state(eng, "run", loopspec.State(
            action="adapter", agent="builder-a", entry="echo-agent", entry_point="run"),
            "op-123456789abcdef0")
    finally:
        proxy_mod._PROXY.reset(token)
        b.stop()
        srv.shutdown()
    assert rec["status"] == "completed", rec
    assert rec["outputs"][0]["path"].startswith("loop/entries/")
    kinds = [type(e) for e in recorded]
    assert kinds[0] is events.AdapterStarted and kinds[-1] is events.AdapterFinished
    for e in recorded:
        events.parse(e.to_record("run-x"))
    assert recorded[-1].outputs[0]["kind"] == "report"
    assert (run_dir / rec["outputs"][0]["path"]).read_text().startswith("# Echo")


class _Allow:
    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        ok = "rm -rf" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "deletes everything")


# Every control an entry's run notes (an adapter_control event, from harness.entries or an
# adapter) is one the strict AdapterControl event takes, with or without a grant: a step of a
# host workflow records each one (harness.entries.step), and one it did not take ended the step
# there. OWASP ZAP's exposed proxy port ended its run on a real Incus machine (2026-12-02): it
# was neither among them nor had a grant.
def test_every_control_a_run_notes_is_one_the_step_records():
    import re
    import typing

    root = Path(__file__).resolve().parents[2]
    emitted = set()
    for folder in ("harness", "adapters"):
        for f in (root / folder).rglob("*.py"):
            emitted |= set(re.findall(r'"control": "([a-z_]+)"', f.read_text(encoding="utf-8")))
    taken = set(typing.get_args(events.AdapterControl.model_fields["control"].annotation))
    assert emitted and not emitted - taken, sorted(emitted - taken)
    recorded = []
    on_event = entry_step.recorder(recorded.append, ticket_id="t", state="s",
                                   entry="zaproxy", run_dir=Path("/nowhere"))
    on_event({"event": "adapter_control", "control": "exposed_port", "host": "127.0.0.1",
              "port": 8090, "inside": 8090, "reason": "ZAP's proxy listens here"})
    (e,) = recorded
    assert e.control == "exposed_port" and e.grant_id == ""

