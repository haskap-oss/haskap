# tests/host/test_host_jail.py
# Purpose: Checks, for real (bubblewrap), that a host workflow's entry node runs a fixture
#   entry through the entry broker in its own jail: its model request goes out through the
#   run's relay, its risky command is refused by the run's risk checker, its report is
#   collected and checked by kind, the run's audit holds its strict adapter_* events beside
#   the host's own, and the host's check node passes the report.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import shutil
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import broker, install, registry, upstream
from harness.entries import step as entry_step
from harness.host import graph
from harness.host import workflow as hw
from harness.record import events
from harness.record.audit import AuditLog
from harness.runtime import socket_path
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.entries.test_run_entry import ECHO, RUNNER, _bwrap_works, _Model

pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")


# The stand-in entry's platforms: this one (a manifest that names none is not for Windows).
HERE = {"compute": {"platforms": [install.platform_key()]}}


# A risk checker that allows every command but one deleting everything.
class _Allow:
    # Returns: The decision on action: refused only for `rm -rf`.
    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        ok = "rm -rf" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "deletes everything")


def test_an_entry_node_runs_in_its_own_jail_under_the_runs_controls(tmp_path, monkeypatch):
    from harness.paths import harness_root
    from harness.runtime import proxy as proxy_mod

    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m(**HERE)), encoding="utf-8")
    (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "echo_agent.py").write_text(ECHO, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    real_get = registry.get
    monkeypatch.setattr(registry, "get", lambda i, base=None: real_get(i, base or co))
    monkeypatch.setattr(entry_step, "_risk_checker", lambda run_dir, *_: _Allow())

    root = Path(tempfile.mkdtemp(prefix="hxh-", dir=tmp_path))
    run_dir = root / "host-jail"
    audit = AuditLog(root, "host-jail")
    b = broker.Broker(Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp")) / broker.SOCKET_NAME,
                      private_tmp=Path(socket_path.SHORT_DIR), writable=[run_dir / graph.HOST_DIR],
                      base=co).start()
    monkeypatch.setenv(broker.SOCKET_ENV, str(b.path))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Model.seen = []
    proxy = SimpleNamespace(state=proxy_mod.ProxyState({}, generations={}),
                            base_url=f"http://127.0.0.1:{srv.server_address[1]}")
    wf = hw.parse({"format": hw.FORMAT, "name": "echo", "start": "echo",
                   "nodes": [{"id": "echo", "type": "entry", "entry": "echo-agent",
                              "entry_point": "run", "task": "Say hello."},
                             {"id": "check", "type": "check", "of": ["echo"],
                              "kinds": ["report"]},
                             {"id": "bad", "type": "end", "outcome": "external_blocker"}],
                   "edges": [{"from": "echo", "to": "check", "when": ["completed"]},
                             {"from": "echo", "to": "bad"},
                             {"from": "check", "to": "end", "when": ["passed"]},
                             {"from": "check", "to": "bad"}]})
    run = graph.HostRun(run_dir=run_dir, run_id="host-jail", workflow=wf, route="openai",
                        model="openai/gpt-x", record=audit.record, proxy=proxy)
    try:
        status = graph.Host(run).start()
    finally:
        b.stop()
        srv.shutdown()
    assert status["outcome"] == "completed", status
    assert _Model.seen and "Say hello." in str(_Model.seen[0]["body"])
    evs = events.parse_all(
        [events.RunStart(objective="o", ticket_path="", config="",
                         resumed_from="").to_record("host-jail"), *audit.entries()])
    kinds = [type(e).__name__ for e in evs]
    assert kinds.index("AdapterStarted") < kinds.index("AdapterFinished")
    started = next(e for e in evs if isinstance(e, events.AdapterStarted))
    assert started.state == "echo" and started.ticket_id == "host-jail"
    result = graph.Host(run).results()["echo"]
    report = (run_dir / result["outputs"][0]["path"]).read_text(encoding="utf-8")
    assert result["outputs"][0]["path"].startswith("host/nodes/echo-1/")
    assert "answer: hello from model" in report and "rm: False" in report
    assert "direct: blocked" in report
