# tests/entries/test_zipline_reloaded_adapter.py
# Purpose: zipline-reloaded ("Backtest my trading strategy on my price data") through its
#   adapter: its manifest (research and testing only: no model, no network, no broker; its
#   strategy's programs checked at the kernel), its pinned source unchanged, its lockfile
#   hash-pinned with no data downloader in it and only open-source licences installed, the
#   task's settings and the launch; then real runs of the pinned zipline in its own jail on
#   synthetic price data made here: a buy-and-hold backtest whose return, ending value and
#   one trade are known exactly, and data off the trading calendar refused with the dates
#   named. Then the measure path: a person's evaluator that backtests with zipline, run by
#   Haskap's measure check on zipline's pinned Python, and by ShinkaEvolve in its jail (its
#   model a scripted stand-in) to improve a toy strategy, whose claimed score Haskap's
#   measure re-measures.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   zipline-reloaded (or ShinkaEvolve) is not installed, or there is no sandbox or exec check.
#
# No market data is bundled, downloaded or used: every price here is made by the test.

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness.entries import broker, evaluators, install, registry, support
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
    python = Path(home) / evaluators.PYTHONS[ENTRY] if home is not None else None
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
    assert ENTRY in evaluators.PYTHONS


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


# A person's evaluator scoring a strategy by a zipline backtest (ShinkaEvolve's contract:
# --program_path, --results_dir, metrics.json and correct.json; its last line, the number,
# is what Haskap's measure reads). Its prices are prices/ in the folder it runs from: the
# task folder (ShinkaEvolve's copy of it) or the result's copy (Haskap's measure).
EVALUATE = '''import argparse, importlib.util, json, os
ap = argparse.ArgumentParser()
ap.add_argument("--program_path", default="initial.py")
ap.add_argument("--results_dir", default="results")
a = ap.parse_args()
os.makedirs(a.results_dir, exist_ok=True)
os.environ["ZIPLINE_ROOT"] = os.path.abspath(os.path.join(a.results_dir, "zipline"))
import pandas as pd
from zipline import run_algorithm
from zipline.data.bundles import ingest, register
from zipline.data.bundles.csvdir import csvdir_equities
register("prices", csvdir_equities(["daily"], os.path.abspath("prices")),
         calendar_name="XNYS")
ingest("prices", show_progress=False)
spec = importlib.util.spec_from_file_location("program", a.program_path)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
perf = run_algorithm(start=pd.Timestamp("2024-01-02"), end=pd.Timestamp("2024-03-28"),
                     initialize=m.initialize, handle_data=m.handle_data, capital_base=10000,
                     bundle="prices", data_frequency="daily")
score = round(float(perf["algorithm_period_return"].iloc[-1]), 9)
json.dump({"combined_score": score, "public": {"total_return": score}, "private": {}},
          open(os.path.join(a.results_dir, "metrics.json"), "w"))
json.dump({"correct": True, "error": None}, open(os.path.join(a.results_dir, "correct.json"), "w"))
print(score)
'''
INITIAL = BUY_AND_HOLD.replace('order(symbol("AAA"), 100)', '''# EVOLVE-BLOCK-START
        order(symbol("AAA"), 10)
        # EVOLVE-BLOCK-END''')
BETTER = INITIAL.replace('order(symbol("AAA"), 10)', 'order(symbol("AAA"), 50)')


def _strategy_task(folder: Path) -> list[float]:
    folder.mkdir(parents=True, exist_ok=True)
    prices = _prices(folder / "prices" / "daily", "AAA", _sessions("2024-01-02", "2024-03-28"))
    (folder / "evaluate.py").write_text(EVALUATE)
    (folder / "initial.py").write_text(INITIAL)
    return prices


@pytest.mark.skipif(_python() is None, reason="zipline-reloaded is not installed here")
def test_haskap_measures_a_zipline_score_on_ziplines_python(tmp_path):
    from harness.checks import remeasure
    from harness.runtime import confine_check

    try:
        confine_check.require_confined("check")
    except Exception as exc:  # noqa: BLE001 - no confinement here: the check cannot run
        pytest.skip(f"checks cannot be confined here: {exc}")
    cand = tmp_path / "candidate"
    prices = _strategy_task(cand)
    (cand / "evolved.py").write_text(BETTER)
    want = round(50 * (prices[-1] - prices[1]) / 10000, 9)
    _, python = evaluators.installation(ENTRY)
    ran = remeasure.run(cand, tmp_path / "measure", "evaluate.py",
                        EVALUATE.encode(), "python evaluate.py --program_path evolved.py",
                        timeout=600, python=python)
    assert ran["measured"] == pytest.approx(want, abs=1e-9)
    # The run's own Python has no zipline: the same command without it does not measure.
    with pytest.raises(remeasure.MeasureError):
        remeasure.run(cand, tmp_path / "measure2", "evaluate.py", EVALUATE.encode(),
                      "python evaluate.py --program_path evolved.py", timeout=600)


def test_a_measure_names_only_an_entry_that_offers_its_python():
    from harness.host import workflow

    base = {"of": "evolve", "evaluator": "evaluate.py", "sha256": "a" * 64,
            "command": "python evaluate.py", "claim": {"output": "best",
                                                       "key": "combined_score"}}
    assert workflow.measure_problems(workflow.Measure(**base, python=ENTRY)) == []
    assert workflow.measure_problems(workflow.Measure(**base, python="duckdb"))
    assert workflow.measure_problems(workflow.Measure(**{**base, "command": "sh x"},
                                                      python=ENTRY))


def test_shinkas_task_may_name_ziplines_python_for_its_evaluator(tmp_path):
    from adapters.shinka_evolve_adapter import runner as r

    desc, conf = r.parse_task("evaluator: zipline-reloaded\ngenerations: 2\nImprove it.")
    assert desc == "Improve it." and conf == {"generations": 2, "max_cost": 1.0,
                                              "evaluator": ENTRY}
    with pytest.raises(ValueError, match="offers no Python"):
        r.parse_task("evaluator: duckdb\nImprove it.")


# The scripted model for ShinkaEvolve: Chat Completions, every answer the bigger order.
class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    ANSWER = ("<NAME>\nbigger_order\n</NAME>\n<DESCRIPTION>\nBuy more shares.\n"
              "</DESCRIPTION>\n<DIFF>\n<<<<<<< SEARCH\n        order(symbol(\"AAA\"), 10)\n"
              "=======\n        order(symbol(\"AAA\"), 50)\n>>>>>>> REPLACE\n</DIFF>\n\n"
              "```python\n" + BETTER + "```\n")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        ScriptedModel.seen.append({"body": body, "auth": self.headers.get("Authorization", "")})
        out = {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
               "choices": [{"index": 0, "finish_reason": "stop",
                            "message": {"role": "assistant", "content": self.ANSWER}}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def _shinka_ready() -> bool:
    e = registry.get("shinka-evolve")
    return _ready() and e is not None and install.installed(e) is not None


@pytest.mark.skipif(not _shinka_ready(), reason="zipline-reloaded or ShinkaEvolve is not "
                                                "installed, or no sandbox or exec check")
def test_shinka_improves_a_strategy_by_its_backtest_and_haskap_measures_it_again(tmp_path):
    from harness.checks import remeasure
    from harness.runtime import proxy

    ws = tmp_path / "ws"
    prices = _strategy_task(ws)
    task = tmp_path / "task.md"
    task.write_text("evaluator: zipline-reloaded\ngenerations: 2\nmax_cost: 0.1\n"
                    "Improve the strategy's total return.\n")
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxzs-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "shinka-evolve", "evolve", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="openrouter",
            model="openrouter/qwen/qwen3-coder", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    best = json.loads((tmp_path / "out" / "best.json").read_text())
    want = round(50 * (prices[-1] - prices[1]) / 10000, 9)
    assert best["combined_score"] == pytest.approx(want, abs=1e-9)
    assert 'order(symbol("AAA"), 50)' in (ws / "evolved.py").read_text()
    assert ScriptedModel.seen
    # Haskap's measure check: the claim from best.json, the same evaluator re-run on a fresh
    # copy of the result, on zipline's pinned Python.
    claim = remeasure.claimed({"output": "best", "key": "combined_score"},
                              {"best": tmp_path / "out" / "best.json"}, "")
    ran = remeasure.run(ws, tmp_path / "measure", "evaluate.py", EVALUATE.encode(),
                        "python evaluate.py --program_path evolved.py", timeout=600,
                        python=evaluators.installation(ENTRY)[1])
    assert remeasure.within(ran["measured"], claim, 1e-9)[0]
