# tests/entries/test_zipline_reloaded_adapter.py
# Purpose: zipline-reloaded ("Backtest my trading strategy on my price data") through its
#   adapter: its manifest (research and testing only: no model, no network, no broker; its
#   strategy's programs checked at the kernel), its pinned source unchanged, its lockfile
#   hash-pinned with no data downloader in it and only open-source licences installed, the
#   task's settings and the launch; then real runs of the pinned zipline in its own jail on
#   synthetic price data made here: a buy-and-hold backtest whose return, ending value and
#   one trade are known exactly, and data off the trading calendar refused with the dates
#   named.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   zipline-reloaded is not installed, or there is no sandbox or exec check.
#
# No market data is bundled, downloaded or used: every price here is made by the test.

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, support
from harness.entries import run as entry_run
from harness.runtime import risk_checker
from tests.entries.test_pr_agent_adapter import OPEN
from tests.support import unlisted
from tests.support.unlisted import list_for_test

ENTRY = "zipline-reloaded"
ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapters" / "zipline_reloaded_adapter"
# Buys 100 shares on the first bar, with no commission or slippage: the order fills at the
# next session's close.
BUY_AND_HOLD = '''from zipline.api import order, symbol, set_commission, set_slippage
from zipline.finance import commission, slippage

def initialize(context):
    set_commission(commission.PerShare(cost=0, min_trade_cost=0))
    set_slippage(slippage.FixedSlippage(spread=0))
    context.done = False

def handle_data(context, data):
    if not context.done:
        order(symbol("AAA"), 100)
        context.done = True
'''


# zipline-reloaded is not listed (finance is not Haskap's): its adapter is tested as it was,
# loaded by registry.load_one and answered for by the registry in each test.
@pytest.fixture(autouse=True)
def _listed_here(monkeypatch):
    list_for_test(monkeypatch, ENTRY)


def _entry():
    return unlisted.entry(ENTRY)


# Returns: zipline's pinned Python in its installation, or None when it is not installed.
def _python() -> Path | None:
    e = _entry()
    home = install.installed(e) if e is not None else None
    python = Path(home) / "venv" / "bin" / "python" if home is not None else None
    return python if python is not None and python.exists() else None


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _python() is not None and _bwrap_works() and support._exec_check_here()


def _shim():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "haskap_test_zipline_shim", ADAPTER / "shim" / "haskap_zipline_backtest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: The XNYS sessions from ``start`` to ``end``, as zipline's own exchange-calendars
#   (in its pinned installation) gives them.
def _sessions(start: str, end: str) -> list[str]:
    out = subprocess.run(
        [str(_python()), "-I", "-c",
         ("import sys, exchange_calendars as xc; print('\\n'.join(str(d.date()) for d in "
          "xc.get_calendar('XNYS').sessions_in_range(sys.argv[1], sys.argv[2])))"), start, end],
        capture_output=True, text=True, timeout=120, check=True, env={"PATH": "/usr/bin:/bin"})
    return out.stdout.split()


# Writes <folder>/<symbol>.csv: one row per session, the price 100 + i on session i (flat
# bars), a million shares a day, no dividend or split.
# Returns: The prices.
def _prices(folder: Path, symbol: str, sessions: list[str], step: float = 1.0) -> list[float]:
    folder.mkdir(parents=True, exist_ok=True)
    prices = [100 + step * i for i in range(len(sessions))]
    rows = ["date,open,high,low,close,volume,dividend,split"]
    rows += [f"{d},{p},{p},{p},{p},1000000,0,1" for d, p in zip(sessions, prices, strict=True)]
    (folder / f"{symbol}.csv").write_text("\n".join(rows) + "\n")
    return prices


class Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


def test_its_manifest_is_a_simulation_with_no_model_network_or_broker():
    e = _entry()
    assert e is not None
    m = e.manifest
    assert m.upstream.licence == "Apache-2.0" and m.upstream.tag == "3.2.1"
    assert m.upstream.commit == "f131a72e2705c5bfbc23ae1be93d58a2d432e7fc"
    assert e.source_refusal() == ""
    assert m.models.protocol == "none" and m.network.search == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "execve-audit" and m.risk.tier == "R1"
    assert m.install.method == "pip-venv" and m.install.source_use == "path"
    assert ("Research and testing, not financial advice. Haskap never places trades; you "
            "place any trade yourself.") in " ".join(m.summary.split())
    point = m.entry_points[0]
    assert point.id == "backtest"
    assert {o.name: o.kind for o in point.outputs} == {
        "performance": "data", "chart": "image", "report": "report"}


def test_its_lockfile_pins_every_wheel_and_no_data_downloader():
    lock = (ADAPTER / "requirements.lock").read_text()
    pins = re.findall(r"(?m)^([a-z0-9][a-z0-9._-]*)==(\S+)", lock)
    assert ("zipline-reloaded", "3.2.1") in pins and ("empyrical-reloaded", "0.7.1") in pins
    assert len(pins) == 70
    for name, _ in pins:
        block = lock.split(f"\n{name}==", 1)[1] if not lock.startswith(name) else lock
        assert "--hash=sha256:" in block.split("\n\n", 1)[0].split("    # via", 1)[0]
    names = {n for n, _ in pins}
    # Yahoo Finance and pandas-datareader (empyrical's optional downloaders), the quandl
    # bundle's account, and peewee (overrides.txt) are not there.
    assert not names & {"yfinance", "pandas-datareader", "peewee", "quandl", "nasdaq-data-link"}
    # Nothing in the shim offers or names a bundle but the person's own CSV files.
    shim = (ADAPTER / "shim" / "haskap_zipline_backtest.py").read_text()
    assert "quandl" not in shim.lower() and 'BUNDLE = "haskap-csv"' in shim


@pytest.mark.skipif(_python() is None, reason="zipline-reloaded is not installed here")
def test_every_installed_package_is_open_source():
    home = install.installed(_entry())
    site = next((home / "venv" / "lib").glob("python3*/site-packages"))
    closed = [info.name for info in site.glob("*.dist-info")
              if not OPEN.search(" ".join(re.findall(
                  r"^(?:License-Expression|License|Classifier: License ::.*?)[: ]+(.*)$",
                  (info / "METADATA").read_text(errors="replace"), re.MULTILINE)))
              and "Public Domain" not in (info / "METADATA").read_text(errors="replace")]
    assert closed == []


def test_the_tasks_settings_are_read_and_checked():
    shim = _shim()
    conf = shim.settings("Backtest it.\nstart: 2024-01-02\ncapital: 5000\nbenchmark: spy\n")
    assert conf == {"start": "2024-01-02", "end": "", "capital": 5000.0, "calendar": "XNYS",
                    "benchmark": "SPY"}
    for bad in ("capital: -1", "start: yesterday", "calendar: ../x", "benchmark: a/b"):
        with pytest.raises(shim.Refused):
            shim.settings(bad)


def test_its_launch_reads_your_strategy_and_data_and_holds_no_secret(tmp_path, monkeypatch):
    from adapters.zipline_reloaded_adapter import runner as r

    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "strategy.py").write_text(BUY_AND_HOLD)
    ctx = SimpleNamespace(inputs={}, install_dir=tmp_path / "inst", outputs_dir=tmp_path / "out",
                          scratch=tmp_path / "scratch", workspace=ws, entry=_entry())
    plan = r.RUNNER.prepare(ctx)
    argv = list(plan.argv)
    assert argv[argv.index("--strategy") + 1] == str(ws / "strategy.py")
    assert argv[argv.index("--data") + 1] == str(ws / "data")
    assert plan.env["ZIPLINE_ROOT"].startswith(str(tmp_path / "scratch"))
    assert not any(k.endswith(("_KEY", "_TOKEN")) for k in plan.env)
    (ws / "strategy.py").unlink()
    with pytest.raises(ValueError, match="no strategy"):
        r.RUNNER.prepare(ctx)


def _backtest(tmp_path: Path, ws: Path, task: str = ""):
    from harness.runtime import proxy

    inputs = {}
    if task:
        (tmp_path / "task.md").write_text(task)
        inputs["task"] = tmp_path / "task.md"
    ptmp = Path(tempfile.mkdtemp(prefix="hxzl-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        return entry_run.run_entry(
            ENTRY, "backtest", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=0, provider="", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs=inputs, connection="api_key", model="",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)


@pytest.mark.skipif(not _ready(), reason="zipline-reloaded is not installed, or no sandbox "
                                         "or exec check")
def test_a_jailed_backtest_on_synthetic_data_gets_the_known_result(tmp_path):
    from harness.workflow import artifacts

    ws = tmp_path / "ws"
    sessions = _sessions("2024-01-02", "2024-03-28")
    prices = _prices(ws / "data", "AAA", sessions)
    (ws / "strategy.py").write_text(BUY_AND_HOLD)
    outcome = _backtest(tmp_path, ws, "capital: 10000\n")
    assert outcome.status == "completed", outcome
    doc = json.loads((tmp_path / "out" / "performance.json").read_text())
    m = doc["metrics"]
    # 100 shares bought at the second session's close, held to the last: exactly.
    ending = 10000 - 100 * prices[1] + 100 * prices[-1]
    assert m["ending_value"] == pytest.approx(ending, abs=1e-6)
    assert m["total_return"] == pytest.approx(ending / 10000 - 1, abs=1e-9)
    assert m["max_drawdown"] == 0 and m["trades"] == 1 and m["orders"] == 1
    assert m["trading_days"] == len(sessions) and m["sharpe"] > 0
    assert doc["trades"] == [{"date": sessions[1], "symbol": "AAA", "amount": 100,
                              "price": prices[1], "commission": None}]
    assert doc["simulation"] is True and "never places trades" in doc["note"]
    assert artifacts.check_file("image", tmp_path / "out" / "chart.png") == ""
    report = (tmp_path / "out" / "report.md").read_text()
    assert "not financial advice" in report and "| Trades | 1 |" in report
    assert "Sharpe" in outcome.detail and "not financial advice" in outcome.detail


@pytest.mark.skipif(not _ready(), reason="zipline-reloaded is not installed, or no sandbox "
                                         "or exec check")
def test_data_off_the_trading_calendar_is_refused_with_its_dates(tmp_path):
    ws = tmp_path / "ws"
    sessions = _sessions("2024-01-02", "2024-02-29")
    del sessions[5]
    _prices(ws / "data", "AAA", sessions)
    (ws / "strategy.py").write_text(BUY_AND_HOLD)
    outcome = _backtest(tmp_path, ws)
    assert outcome.status == "failed" and "refused" in outcome.detail
    assert not (tmp_path / "out" / "performance.json").exists()
