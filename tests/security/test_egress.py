# tests/security/test_egress.py
# Purpose: Checks that every interface that reaches a model goes through the
#   egress proxy, and how a spec run is recorded from start to end.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Checked from both ends: structurally, no path to a model call exists that
# does not pass through roles.egress, and spec turns are taken only inside a
# metered run. (The UI no longer takes a spec turn, M13 S5; the Task Planner's turn holding
# only a proxy grant is tests/haskap_agents/test_gateway.py's.)

from __future__ import annotations

import ast
import asyncio
import threading
from pathlib import Path

import pytest

from harness.agents import roles, spec
from harness.config import ModelSpec, load_config
from harness.decide import spec_session
from harness.models import Role
from harness.record.audit import AuditLog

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


# Boundary: metered spec turns. The UI's turns were taken by `harness spec-turn` inside the
# `drive` handed to metered_run; since M13 S5 nothing outside the spec agent's own module
# takes a spec or Designer turn at all, so none can be taken outside a metered run: no module
# under harness/ but harness/agents/spec.py and designer.py imports or calls their advance,
# propose or metered_run.
def test_spec_turns_are_only_taken_inside_a_metered_run():
    own = {"harness/agents/spec.py", "harness/agents/designer.py"}
    turns = {"advance", "propose", "metered_run"}
    offenders = []
    for path in (ROOT / "harness").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel in own:
            continue
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom) and n.module in (
                    "harness.agents.spec", "harness.agents.designer") \
                    and any(a.name in turns for a in n.names):
                offenders.append(f"{rel}:{n.lineno}")
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                    and n.func.attr in turns and isinstance(n.func.value, ast.Name) \
                    and n.func.value.id in ("spec", "designer"):
                offenders.append(f"{rel}:{n.lineno}")
    assert not offenders, offenders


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


