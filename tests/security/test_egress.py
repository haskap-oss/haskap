# tests/security/test_egress.py
# Purpose: Checks that every interface that reaches a model goes through the
#   egress proxy, and that a run's session holds it for its whole life.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Checked structurally: no path to a model call exists that does not pass through
# roles.egress. (Haskap's turn holding only a proxy grant is
# tests/haskap_agents/test_gateway.py's.)

from __future__ import annotations

import ast
import asyncio
import threading
from pathlib import Path

import pytest

from harness.agents import roles
from harness.config import ModelSpec
from harness.models import Role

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
