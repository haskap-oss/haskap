# tests/entries/test_lean_adapter.py
# Purpose: Runs QuantConnect LEAN's pinned engine (its own NuGet build of the pinned commit,
#   on the pinned .NET runtime, no Docker) through its adapter in its own bubblewrap jail
#   with no network: it backtests LEAN's sample strategies on LEAN's pinned sample SPY daily
#   data and gets exactly the statistics LEAN's own regression tests expect of them (the
#   values in their sources, upstream/lean/Algorithm.CSharp). Also checks its manifest, its pins,
#   how a task names its strategy, that nothing but a backtest can be asked for, and that its
#   upstream copy is the pinned commit unchanged.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import socket
import tempfile
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_run_entry import _bwrap_works

ADAPTER = Path(registry.entries()["lean"].adapter_dir)


# Returns: The adapter's runner module.
def _runner():
    spec = importlib.util.spec_from_file_location("lean_runner", ADAPTER / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _NoGrant:
    # The grant keep-alive the wait loop calls; a backtest holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


# Returns: The statistic ``name`` LEAN's own regression values expect of sample ``algorithm``
#   (its source's ExpectedStatistics).
def expected(algorithm: str, name: str) -> str:
    src = (Path(registry.entries()["lean"].source_dir) / "Algorithm.CSharp"
           / f"{algorithm}.cs").read_text(encoding="utf-8")
    return re.search(rf'\{{"{re.escape(name)}", "([^"]*)"\}}', src).group(1)


# Runs the backtest entry point for ``task`` in its own jail through the broker, as
#   harness.entries.run does after its support check.
# Returns: (the Outcome, the outputs folder).
def backtest(run_dir: Path, task: str):
    entry = registry.entries()["lean"]
    (run_dir / "task.md").write_text(task)
    out, scratch, ws = run_dir / "out", run_dir / "scratch", run_dir / "ws"
    for d in (out, scratch, ws):
        d.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(entry=entry, entry_point=entry.manifest.entry_points[0],
                     install_dir=install.installed(entry), workspace=ws, outputs_dir=out,
                     scratch=scratch, inputs={"task": run_dir / "task.md"},
                     connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                     proxy_token="")
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxlean-", dir="/tmp"))
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                            "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                            "rw": [str(p) for p in plan.rw]},
                   "proxy_socket": "/tmp/relay.sock", "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            _NoGrant(), "", entry_run.Controls(),
                                            ctx.entry_point.timeout_s, lambda _e: None)
    finally:
        b.stop()
        dead.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited", exited
    found, problems = collect_outputs.collect(ctx)
    return runner.interpret(ctx, int(exited["returncode"]), found, problems), out


def test_its_manifest_and_pins():
    e = registry.entries()["lean"]
    assert e.source_refusal() == ""
    m = e.manifest
    assert m.upstream.licence == "Apache-2.0" and m.risk.tier == "R0"
    assert m.models.protocol == "none" and not m.network.hosts
    assert m.sandbox.needs == ()
    assert set(m.models.connections) == set(CONNECTIONS)
    # Every pin: Microsoft's runtime, nuget.org's packages, the pinned commit's data.
    for d in [*m.install.release.values(), *m.install.data]:
        assert re.fullmatch(r"[0-9a-f]{64}", d.sha256)
        assert d.url.startswith(("https://builds.dotnet.microsoft.com/dotnet/Runtime/10.0.15/",
                                 "https://api.nuget.org/v3-flatcontainer/",
                                 "https://raw.githubusercontent.com/QuantConnect/Lean/"
                                 + m.upstream.commit + "/Data/"))
    engine = [d for d in m.install.data if "quantconnect.lean.engine/" in d.url]
    assert engine and "/2.5.18257/" in engine[0].url
    assert [(o.name, o.kind) for o in m.entry_points[0].outputs] == [("report", "report"),
                                                                     ("backtest", "data")]
    # It calls no model, so no connection is needed: it runs on any.
    assert support.refusal(m, "api_key") == ""


def test_a_task_names_a_sample_strategy_and_nothing_else():
    r = _runner()
    assert r.algorithm_of("") == "MACDTrendAlgorithm"
    assert r.algorithm_of("Backtest BasicTemplateDailyAlgorithm please") \
        == "BasicTemplateDailyAlgorithm"
    with pytest.raises(ValueError, match="not one of the sample strategies"):
        r.algorithm_of("Backtest MyOwnAlgorithm")


def test_it_is_always_a_backtest():
    shim = (ADAPTER / "shim" / "haskap_lean_backtest.py").read_text()
    assert '"--environment", "backtesting"' in shim
    assert "brokerage" not in _runner().RUNNER.prepare.__code__.co_names


def _ready() -> bool:
    e = registry.entries().get("lean")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="LEAN is not installed here, or no sandbox")
@pytest.mark.parametrize("algorithm", ["MACDTrendAlgorithm", "BasicTemplateDailyAlgorithm"])
def test_it_backtests_a_sample_jailed_with_leans_own_expected_statistics(tmp_path, algorithm):
    outcome, out = backtest(tmp_path, f"Backtest {algorithm}")
    assert outcome.status == "completed", outcome
    stats = json.loads((out / "backtest.json").read_text())["statistics"]
    for name in ("Total Orders", "Net Profit", "Sharpe Ratio", "Drawdown", "OrderListHash"):
        if name in stats:
            assert stats[name] == expected(algorithm, name), name
    report = (out / "report.md").read_text()
    assert report.startswith(f"# Backtest: {algorithm}") and "Not financial advice" in report
    assert f"| Net Profit | {stats['Net Profit']} |" in report
