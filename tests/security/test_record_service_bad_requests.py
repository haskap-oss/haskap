# tests/security/test_record_service_bad_requests.py
# Purpose: Checks that the supervisor's record service answers a request that is JSON but
#   not an object with a refusal, records no refusal for it, and goes on answering the
#   next connections (a wrong key is still refused and recorded).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The service runs in this process on a socket under a short /tmp folder (a socket path has
# a length limit); the view is a stand-in with a scope and a release operation.

from __future__ import annotations

import json
import shutil
import socket
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.runtime import record_scope


# The service, its key, the refusal log's path, and the exceptions its threads raised.
@pytest.fixture
def service(tmp_path, monkeypatch):
    raised = []
    real = threading.excepthook
    monkeypatch.setattr(threading, "excepthook", lambda a: raised.append(repr(a.exc_value)) or real(a))
    d = Path(tempfile.mkdtemp(prefix="hrs", dir="/tmp"))
    log = tmp_path / "record_refusals.jsonl"
    view = SimpleNamespace(scope=record_scope.Scope(tickets_root=str(tmp_path), command="probe",
                                                    log=str(log)),
                           release=lambda ticket_id, identity: None)
    svc = record_scope.Service(d / "records.sock", "the-key", view)
    yield svc, log, raised
    svc.stop()
    shutil.rmtree(d, ignore_errors=True)


# Sends one line to the service and returns its answer (None when it closed without one).
def _ask(svc, line: str):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(str(svc.path))
        f = s.makefile("rw", encoding="utf-8")
        f.write(line + "\n")
        f.flush()
        got = f.readline()
    return json.loads(got) if got else None


# Checks each kind of JSON that is not an object, then a valid request and a wrong key.
@pytest.mark.parametrize("line", ["[]", '["release"]', "7", '"release"', "null", "true"])
def test_a_request_that_is_not_an_object_is_refused_and_recorded_nowhere(service, line):
    svc, log, raised = service
    assert _ask(svc, line) == {"error": "refused: the request is not a JSON object"}
    assert not log.exists(), log.read_text()
    assert _ask(svc, json.dumps({"key": "the-key", "op": "release", "ticket_id": "T-1"})) == {
        "released": True}
    assert _ask(svc, json.dumps({"key": "another", "op": "release"})) == {
        "error": "refused: not this command's orchestrator"}
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    assert [(r["kind"], r["why"]) for r in rows] == [("service", "refused: not this command's orchestrator")]
    assert raised == []
