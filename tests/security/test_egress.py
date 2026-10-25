# tests/security/test_egress.py
# Purpose: Checks that every interface that reaches a model goes through the
#   egress proxy, and how a spec run is recorded from start to end.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Checked from both ends: structurally, no path to a model call exists that
# does not pass through roles.egress, and spec turns are taken only inside a
# metered run; behaviourally, a UI turn driven over HTTP holds only a proxy
# grant and produces a proxied, metered, joined run with its audit, span and
# proxy records.

from __future__ import annotations

import ast
import asyncio
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.agents import roles, sdk_stages, spec
from harness.config import ModelSpec, load_config
from harness.decide import spec_session
from harness.models import Role
from harness.record import events
from harness.record.audit import AuditLog
from tests.support import audit_fixture as F

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------- the context

# Outside roles.egress no proxy is set; inside it the yielded proxy is the
# context's.
def test_outside_egress_there_is_no_proxy_and_inside_there_is(tmp_path):
    assert roles._PROXY.get() is None
    with roles.egress(runs_root=tmp_path, run_id="run-e") as proxy:
        assert roles._PROXY.get() is proxy
    assert roles._PROXY.get() is None


# The UI server is threaded: two runs inside egress at once in one process each
# build their LLM on their own proxy.
def test_two_runs_in_one_process_each_keep_their_own_proxy(tmp_path):
    seen: dict[str, object] = {}
    inside = threading.Barrier(2)

    # Enters egress for `run_id`, waits until both runs are inside, and records the
    # proxy and the LLM's base URL.
    def turn(run_id: str) -> None:
        with roles.egress(runs_root=tmp_path, run_id=run_id) as proxy:
            inside.wait(timeout=5)            # both are inside at once
            llm = roles.build_llm(ModelSpec(model="anthropic/claude-sonnet-4-6"),
                                  usage_id="u", role=Role.SPEC)
            seen[run_id] = (proxy, llm.base_url)

    threads = [threading.Thread(target=turn, args=(r,)) for r in ("run-1", "run-2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for run_id, (proxy, base_url) in seen.items():
        assert base_url == proxy.base_url, f"{run_id} was handed another run's proxy"
    assert seen["run-1"][0] is not seen["run-2"][0]


# A proxy installed before a run reaches its parallel tasks: asyncio.gather
# copies the context.
def test_a_proxy_installed_before_a_run_reaches_its_parallel_tasks(tmp_path):
    # Returns the context's proxy.
    async def one():
        return roles._PROXY.get()

    # Runs three one() tasks in parallel and returns their proxies.
    async def run():
        return await asyncio.gather(one(), one(), one())

    with roles.egress(runs_root=tmp_path, run_id="run-g") as proxy:
        assert asyncio.run(run()) == [proxy, proxy, proxy]


# ----------------------------------------------------------- the structure

# Returns every call node in `tree` whose function name or attribute is `name`.
def _calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and (getattr(n.func, "id", None) == name or getattr(n.func, "attr", None) == name)]


# Boundary: proxy construction. No module under harness/ calls Proxy(...)
# except roles.egress (proxy.py itself excluded), found by walking each
# module's AST.
def test_nothing_but_egress_starts_a_proxy():
    offenders = []
    for path in (ROOT / "harness").rglob("*.py"):
        if path.name in ("proxy.py",):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in _calls(tree, "Proxy"):
            fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                      and n.lineno <= call.lineno <= n.end_lineno)
            if not (path.name == "roles.py" and fn.name == "egress"):
                offenders.append(f"{path.name}:{call.lineno}")
    assert not offenders, offenders


# Boundary: metered spec turns. Every advance and propose call in cli.py (where
# `harness spec-turn` takes the UI's turns) sits inside the `drive` handed to
# metered_run, and every metered_run call passes a drive.
@pytest.mark.parametrize("path,turn_calls", [
    # The UI's turns are taken by `harness spec-turn` (in cli.py), in a
    # sandboxed child; server.py takes none (tests/security/test_boundaries.py).
    ("harness/cli.py", "advance"),
    ("harness/cli.py", "propose"),
])
def test_spec_turns_are_only_taken_inside_a_metered_run(path, turn_calls):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    drives = [n for n in ast.walk(tree)
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "drive"]
    assert drives, f"{path} has no drive function"
    for call in _calls(tree, turn_calls):
        assert any(d.lineno <= call.lineno <= d.end_lineno for d in drives), (
            f"{path}:{call.lineno} takes a spec turn outside a metered run")
    metered = _calls(tree, "metered_run")
    assert metered and all(any(k.arg == "drive" for k in c.keywords) for c in metered)


# Metered.session installs the proxy for its whole body and removes it after;
# run_end is written exactly once, after everything else, even when the body
# raises.
def test_a_run_session_holds_egress_for_its_whole_life_and_ends_once(tmp_path):
    import asyncio

    from harness.agents import roles
    from harness.lifecycle import Metered
    from harness.record import events
    from harness.record.budget import Ledger

    seen = {}

    # Runs a failing session body, records the proxy inside and after, and ends the
    # run a second time.
    async def go():
        m = Metered(runs_root=tmp_path, run_id="run-e",
                    ledger=Ledger(run_usd_ceiling=1.0))
        with pytest.raises(RuntimeError):
            async with m.session(events.RunInterrupted()) as s:
                seen["inside"] = roles._PROXY.get() is s.proxy and s.proxy is not None
                raise RuntimeError("the body failed")
        seen["after"] = roles._PROXY.get(None)
        m.end()                                   # a second end writes nothing
        return m

    m = asyncio.run(go())
    assert seen == {"inside": True, "after": None}
    names = [e["event"] for e in m.audit.entries()]
    assert names == ["run_interrupted", "run_end"]


# --------------------------------------------------- a UI turn, over HTTP

# The owner's session header for the UI the fixture below started.
SIGNED: dict = {}


# Posts JSON to `url` with the owner session headers and returns the answer.
def _post_now(url, body):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Host": "127.0.0.1", **SIGNED})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# Gets `url` with the owner session headers and returns the JSON answer.
def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Host": "127.0.0.1",
                                                                     **SIGNED}),
                                timeout=30) as r:
        return json.loads(r.read())


# Posts, then waits for any agent turn it started, as the page does.
def _post(url, body):
    from tests.support.ui_helpers import settle
    return settle(_post_now, _get, url, body)


# Provides the real UI server on config/pipeline.yaml with no provider keys
# (the proxy refuses upstream, enough to prove the call reached it), spec turns
# in process and a signed-in owner session; yields the base URL and tmp_path.
# Function scope.
@pytest.fixture
def ui(tmp_path, monkeypatch, planner_ready):
    from harness.runtime import credentials
    from harness.ui import server

    # No real keys in reach: the proxy refuses upstream, which is enough to
    # prove the call went to it and was logged.
    monkeypatch.setattr(credentials, "_SECRETS", {})
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    from tests.support import signin
    from tests.support.ui_helpers import spec_turns_in_process
    spec_turns_in_process(srv.RequestHandlerClass.state)
    srv.RequestHandlerClass.state.target_override = ROOT
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    SIGNED.update(signin.headers(signin.owner_session(base)))
    yield base, tmp_path
    SIGNED.clear()
    srv.shutdown()
    srv.server_close()


# Boundary: a UI spec turn over HTTP. Through the real handler, metered_run,
# advance and run_traced_role (only the agent loop replaced, making a real HTTP
# call with the credential it was given), the agent holds an "hx-" grant, not a
# key, and the run's audit, one span and its proxy record share the grant and
# read as a finished paused spec run.
def test_a_ui_spec_turn_is_proxied_metered_and_joined(ui, monkeypatch):
    from harness.agents.schemas import SpecOut
    from harness.ui import reader

    url, tmp = ui
    handed: list[str] = []

    # Agent loop stand-in: builds the LLM, posts to its base URL with the key it
    # was handed (refused upstream) and answers a question.
    async def agent_loop(*, spec, role, grant_sink=None, **_kw):
        llm = roles.build_llm(spec, usage_id="spec", role=role, grant_sink=grant_sink)
        key = llm.api_key.get_secret_value()
        handed.append(key)
        req = urllib.request.Request(
            f"{llm.base_url}/v1/messages", data=b"{}", method="POST",
            headers={"x-api-key": key, "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError):
            # Blocking on purpose: this stands in for the SDK's own client.
            urllib.request.urlopen(req, timeout=10)  # noqa: ASYNC210
        return SpecOut(ready=False, reply="Which file is it in?", ticket=None), None

    monkeypatch.setattr(sdk_stages, "run_role", agent_loop)
    out = _post(url + "/api/session", {"objective": "fix the median bug"})

    assert handed and handed[0].startswith("hx-"), "the spec agent held a real key"
    assert out["awaiting_human"] is True
    assert out["repo_path"], "a UI session does not say which repository it is about"
    [run_id] = out["run_ids"]
    run_dir = tmp / "runs" / run_id

    audit = AuditLog(tmp / "runs", run_id).entries()
    assert [e["event"] for e in audit] == ["spec_start", "spec_paused", "run_end"]
    assert audit[0]["session_id"] == out["session_id"]

    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    proxy = [json.loads(x) for x in (run_dir / "proxy.jsonl").read_text().splitlines()]
    [span] = spans
    assert span["role"] == "spec" and span["grant_id"]
    assert [p["grant_id"] for p in proxy] == [span["grant_id"]]
    assert proxy[0]["run_id"] == run_id

    view = reader.build_view(run_dir)
    assert (view.decision.status, view.liveness) == ("spec_paused", "finished")


# A second turn on the same session is a second run, listed after the first.
def test_a_second_turn_is_a_second_run_on_the_same_session(ui, monkeypatch):
    from harness.agents.schemas import SpecOut

    url, _ = ui

    # Agent loop stand-in that answers a question.
    async def agent_loop(**_kw):
        return SpecOut(ready=False, reply="and?", ticket=None), None

    monkeypatch.setattr(sdk_stages, "run_role", agent_loop)
    first = _post(url + "/api/session", {"objective": "o"})
    second = _post(url + f"/api/session/{first['session_id']}/turn", {"text": "src/a.py"})
    assert len(second["run_ids"]) == 2 and second["run_ids"][0] == first["run_ids"][0]


# --------------------------------------------------- how a spec run ends

# Returns a spec session with one human message.
def _session(tmp_path, **kw):
    s = spec_session.Session(session_id="spec-end", objective="o", **kw)
    spec_session.append(s, "human", "o")
    return s


# Runs spec.metered_run with `drive` and returns the run's audit records.
def _run(tmp_path, config, session, drive):
    cfg = config.model_copy(update={"runs_root": tmp_path / "runs"})
    asyncio.run(spec.metered_run(session=session, run_id="run-end", config=cfg,
                                 config_path=tmp_path / "c.yaml",
                                 tickets_root=tmp_path, drive=drive))
    return AuditLog(tmp_path / "runs", "run-end").entries()


# Runs a spec run whose drive charges $0.02 and applies `mutate` to the
# session; returns the audit records.
def _ends(tmp_path, config, mutate):
    session = _session(tmp_path)

    # Charges the ledger, applies `mutate` and returns the session.
    async def drive(tracer, ledger):
        ledger.charge(stage="spec", role="spec", cost_usd=0.02)
        mutate(session)
        return session

    return _run(tmp_path, config, session, drive)


# Each way a spec run stops (waiting for the person or the agent, exhausted,
# refused) records its ending event with its detail, then run_end with the
# spend.
@pytest.mark.parametrize("mutate,event,field,value", [
    (lambda s: spec_session.append(s, "spec", "which file?"),
     "spec_paused", "waiting_for", "human"),
    (lambda s: setattr(s, "problems", ["files_exist: nope.py"]),
     "spec_paused", "waiting_for", "agent"),
    (lambda s: setattr(s, "status", "exhausted"), "spec_no_ticket", "reason", "exhausted"),
    (lambda s: (setattr(s, "status", "refused"),
                setattr(s, "refusals", [{"reason": "scope_denylisted", "detail": "ci"}])),
     "spec_refused", "refusals", [{"reason": "scope_denylisted", "detail": "ci"}]),
])
def test_each_way_a_spec_run_stops_has_its_ending(tmp_path, config, mutate, event,
                                                  field, value):
    entries = _ends(tmp_path, config, mutate)
    assert [e["event"] for e in entries] == ["spec_start", event, "run_end"]
    assert entries[1][field] == value
    assert entries[2]["spend"]["usd"] == pytest.approx(0.02)


# A written ticket ends the run with spec_ticket and its ticket id.
def test_a_written_ticket_ends_the_run_with_its_id(tmp_path, config):
    from harness.decide import ticket_doc
    from harness.models import Ticket

    # Writes ticket T-9 and marks the session ready on it.
    def mutate(s):
        path = ticket_doc.write(Ticket(id="T-9", problem="p",
                                       definition_of_done="d"), tmp_path)
        s.status, s.ticket_path = "ready", str(path)

    entries = _ends(tmp_path, config, mutate)
    assert entries[1]["event"] == "spec_ticket"
    assert entries[1]["ticket_id"] == "T-9"


# A drive that raises still ends on the record: spec_no_ticket with reason
# "error" and the message, then run_end.
def test_a_run_that_fails_still_ends_on_the_record(tmp_path, config):
    session = _session(tmp_path)

    # Raises RuntimeError("provider down").
    async def drive(tracer, ledger):
        raise RuntimeError("provider down")

    with pytest.raises(RuntimeError):
        _run(tmp_path, config, session, drive)
    entries = AuditLog(tmp_path / "runs", "run-end").entries()
    assert [e["event"] for e in entries] == ["spec_start", "spec_no_ticket", "run_end"]
    assert entries[1]["reason"] == "error"
    assert "provider down" in entries[1]["detail"]


# A session already over its spec budget ends with spec_no_ticket for "budget"
# and BudgetExceeded.
def test_a_session_out_of_budget_ends_its_run_on_budget(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml")
    session = _session(tmp_path, spend_usd=config.budget.stage_usd["spec"] + 1)

    # Asks the ledger for the spec allowance and returns the session.
    async def drive(tracer, ledger):
        ledger.allowance(stage="spec")
        return session

    from harness.record.budget import BudgetExceeded

    with pytest.raises(BudgetExceeded):
        _run(tmp_path, config, session, drive)
    entries = AuditLog(tmp_path / "runs", "run-end").entries()
    assert entries[1]["event"] == "spec_no_ticket" and entries[1]["reason"] == "budget"


# Each finished spec run (paused, ticket written, refused, no ticket) reads as
# finished with its status and a meaning, not as live or stalled.
@pytest.mark.parametrize("record,status", [
    (lambda: events.SpecPaused(waiting_for="human", detail="?"), "spec_paused"),
    (lambda: events.SpecTicket(ticket_id="T-1", ticket_path="t.md"),
     "spec_ticket_written"),
    (lambda: events.SpecRefused(refusals=[{"reason": "r", "detail": "d"}]),
     "spec_refused"),
    (lambda: events.SpecNoTicket(reason="exhausted", detail="d"), "spec_no_ticket"),
])
def test_a_finished_spec_run_reads_as_finished_not_stalled(tmp_path, record, status):
    from harness.ui import reader

    d = tmp_path / "run-s"
    F.write(d, events.SpecStart(objective="o", config="c", session_id="spec-x"),
            record(), F.run_end())
    view = reader.build_view(d)
    assert (view.decision.status, view.liveness) == (status, "finished")
    assert view.decision.meaning
