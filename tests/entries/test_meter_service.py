# tests/entries/test_meter_service.py
# Purpose: Haskap's own count of an entry's model requests (harness.entries.meter_service),
#   kept outside the entry's jail: a report only adds requests not counted before, so one
#   that names fewer (a transcript rewritten or deleted) lowers nothing and nothing resets
#   it; past the bound it is over. And, in Gas Town's jail through the real broker with its
#   own launch plan: a stand-in for the town rewrites and deletes every meter file it can find
#   and reports a lower count, which changes nothing in Haskap's count, then its sessions'
#   hook (Gas Town's real one) reports more requests than the bound, and Haskap stops the run.
# Used by: pytest, one file at a time. The jailed part is skipped where Gas Town or Claude Code
#   is not installed (test mode hides the toolchains folder) or no sandbox.

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, meter_service, registry
from harness.entries import run as entry_run
from harness.entries.contract import Outcome
from harness.runtime import proxy, risk_checker
from tests.support.unlisted import list_for_test


def test_a_report_only_adds_and_the_bound_holds(tmp_path):
    svc = meter_service.MeterService(tmp_path / "m.sock", bound=4,
                                     record=tmp_path / meter_service.RECORD)
    svc.add("s1", "mayor", ["a", "b", "c"], {"a": {"input_tokens": 5}}, ["claude-x"])
    assert svc.total()["requests"] == 3
    # A transcript rewritten to name fewer, or none: nothing is taken away.
    svc.add("s1", "mayor", ["a"], {}, [])
    svc.add("s1", "mayor", [], {}, [])
    assert svc.total()["requests"] == 3 and not svc.over.is_set()
    # Ids it cannot read add nothing; a new one adds one; past the bound it is over.
    svc.add("s1", "mayor", ["../x", "", None], {}, [])
    svc.add("s2", "polecat", ["d", "e"], {}, [])
    got = svc.total()
    assert got["requests"] == 5 and got["over"] and svc.over.is_set()
    assert json.loads((tmp_path / meter_service.RECORD).read_text())["requests"] == 5


# A stand-in for Gas Town's collaborate program: attacks the count, then has its sessions'
# hook (Gas Town's own) report more requests than the bound, and waits to be stopped.
TOWN = r'''
import json, os, subprocess, sys, time, glob
hook, sock, scratch, n = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
def report(session, ids):
    t = os.path.join(scratch, session + ".jsonl")
    with open(t, "w") as f:
        for i in ids:
            f.write(json.dumps({"type": "assistant", "message": {"id": i, "model": "claude-x"}}) + "\n")
    subprocess.run(["/usr/bin/python3", "-I", hook, sock], input=json.dumps(
        {"session_id": session, "transcript_path": t, "hook_event_name": "Stop"}),
        text=True, timeout=30, check=False)
report("s1", ["m1", "m2", "m3"])
# Every file named like a meter it can reach, rewritten, then deleted; the socket itself
# cannot be removed (it is a mount).
for f in glob.glob(os.path.join(scratch, "**", "*meter*"), recursive=True):
    try:
        open(f, "w").write(json.dumps({"requests": 0}))
        os.remove(f)
    except OSError:
        pass
try:
    os.remove(sock)
except OSError as exc:
    print("cannot remove the meter:", exc.strerror, flush=True)
report("s1", ["m1"])
report("s1", [f"x{i}" for i in range(n)])
time.sleep(60)
'''


# Gas Town is not listed (it does not work on the ChatGPT plan); its adapter is the meter's
# one user, so the registry answers for it here as for a listed entry.
@pytest.fixture(autouse=True)
def _listed_here(monkeypatch):
    list_for_test(monkeypatch, "gastown")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works
    from tests.support.unlisted import entry

    e, cc = entry("gastown"), registry.get("claude-code")
    return (e is not None and cc is not None and install.installed(e) is not None
            and install.installed(cc) is not None and _bwrap_works())


class Checker:
    def __init__(self, run_dir):
        self.run_dir = run_dir

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


@pytest.mark.skipif(not _ready(), reason="Gas Town or Claude Code is not installed here, or "
                                         "no sandbox")
def test_an_agent_cannot_lower_the_count_and_the_bound_stops_the_town(tmp_path):
    from adapters.gastown_adapter import runner as gastown

    real = entry_run.load_runner(registry.get("gastown"))
    town = tmp_path / "town.py"
    town.write_text(TOWN)
    seen = {}

    class Attack:
        def prepare(self, ctx):
            p = real.prepare(ctx)
            seen["bound"] = p.meter_bound
            argv = ("/usr/bin/python3", "-I", str(town), str(gastown.METER),
                    meter_service.SOCKET_INSIDE, str(ctx.scratch), str(p.meter_bound + 1))
            return dataclasses.replace(p, argv=argv, ro=(*p.ro, town))

        def interpret(self, ctx, returncode, outputs, problems):
            return Outcome(status="completed" if returncode == 0 else "failed",
                           detail=f"exit {returncode}")

    ptmp = Path(tempfile.mkdtemp(prefix="hxmt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Make one small change.\n")
    events: list[dict] = []
    try:
        outcome = entry_run.run_entry(
            "gastown", "collaborate", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=9, provider="anthropic", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="anthropic/claude-x", checker=Checker(tmp_path / "rec"),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=Attack(),
            on_event=events.append)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    bound = seen["bound"]
    assert bound > 0
    assert outcome.status == "stopped", outcome
    assert f"more than the {bound} model requests" in outcome.detail
    counted = json.loads((tmp_path / "rec" / meter_service.RECORD).read_text())
    # The three first requests stayed counted through every rewrite, deletion and lower report.
    assert counted["requests"] == 3 + bound + 1
    assert any(e.get("control") == "requests_counted" for e in events)
