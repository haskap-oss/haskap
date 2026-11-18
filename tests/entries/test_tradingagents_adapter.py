# tests/entries/test_tradingagents_adapter.py
# Purpose: Runs the real, pinned TradingAgents through its adapter in its own bubblewrap jail,
#   against a scripted model reached only through Haskap's relay with the run's grant token,
#   with no network: its offline entry point rates a stock of the pinned SEC EDGAR snapshot,
#   its fundamentals analyst calling its own SEC EDGAR tool (served from the snapshot) and,
#   given a price file, its market analyst its verified market snapshot tool (served from
#   that file), and writes its report and decision. Also checks its manifest, the snapshot's
#   pinned hashes, how a task names its ticker, what each entry point is given, that its
#   upstream copy is the pinned commit unchanged, and that nothing in it or its lockfile can
#   place an order.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import importlib.util
import json
import re
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support import unlisted
from tests.support.unlisted import list_for_test

ADAPTER = Path(registry.load_one("tradingagents").adapter_dir)
DATE = "2026-11-13"


# TradingAgents is not listed (finance is not Haskap's): its adapter is tested as it was,
# answered for by the registry in each test.
@pytest.fixture(autouse=True)
def _listed_here(monkeypatch):
    list_for_test(monkeypatch, "tradingagents")
DECISION = ("**Rating**: Overweight\n\nApple's filed statements show steady revenue and "
            "strong operating cash flow; the evidence supports a modest overweight.\n")


# Returns: The adapter's runner module.
def _runner():
    spec = importlib.util.spec_from_file_location("ta_runner", ADAPTER / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Returns: (a tool call {name, arguments} or None, text) the scripted model answers to a
#   Chat Completions or Messages request: the fundamentals analyst first calls its income
#   statement tool, the market analyst its verified snapshot tool; every other turn (and
#   an analyst once its tool answered) is text carrying a rating.
def answer_for(body: dict) -> tuple[dict | None, str]:
    tools = [t.get("function", t).get("name") for t in body.get("tools") or []]
    answered = any(m.get("role") == "tool" or (
        isinstance(m.get("content"), list)
        and any(c.get("type") == "tool_result" for c in m["content"]))
        for m in body.get("messages") or [])
    if not answered and "get_income_statement" in tools:
        return {"name": "get_income_statement",
                "arguments": {"freq": "annual", "curr_date": DATE}}, ""
    if not answered and "get_verified_market_snapshot" in tools:
        return {"name": "get_verified_market_snapshot",
                "arguments": {"curr_date": DATE, "look_back_days": 5}}, ""
    return None, DECISION


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "xkey": self.headers.get("x-api-key"), "body": body})
        call, text = answer_for(body)
        n = len(ScriptedModel.seen)
        if self.path.startswith("/v1/messages"):
            out, ctype = messages_reply(body, text, n)
        else:
            out, ctype = chat_reply(body, call, text, n)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


# Returns: (the body, its content type) of a Chat Completions answer: the tool call ``call``
#   or the text ``text``, whole or streamed as the request asks.
def chat_reply(body: dict, call: dict | None, text: str, n: int) -> tuple[bytes, str]:
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    model = body.get("model", "m")
    calls = [{"index": 0, "id": f"call_{n}", "type": "function",
              "function": {"name": call["name"], "arguments": json.dumps(call["arguments"])}}
             ] if call else None
    finish = "tool_calls" if call else "stop"
    if not body.get("stream"):
        message = {"role": "assistant", "content": None if call else text}
        if calls:
            message["tool_calls"] = [{k: v for k, v in c.items() if k != "index"} for c in calls]
        return json.dumps({"id": f"chatcmpl-{n}", "object": "chat.completion", "created": 0,
                           "model": model, "usage": usage,
                           "choices": [{"index": 0, "finish_reason": finish,
                                        "message": message}]}).encode(), "application/json"
    delta = {"role": "assistant", **({"tool_calls": calls} if calls else {"content": text})}
    chunks = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
              {"choices": [], "usage": usage}]
    out = b"".join(b"data: " + json.dumps({"id": f"c{n}", "object": "chat.completion.chunk",
                                           "created": 0, "model": model, **c}).encode()
                   + b"\n\n" for c in chunks)
    return out + b"data: [DONE]\n\n", "text/event-stream"


# Returns: (the body, its content type) of an Anthropic Messages answer of ``text``, whole
#   or streamed as the request asks.
def messages_reply(body: dict, text: str, n: int) -> tuple[bytes, str]:
    usage = {"input_tokens": 10, "output_tokens": 5}
    msg = {"id": f"msg_{n}", "type": "message", "role": "assistant",
           "model": body.get("model", "m"), "stop_reason": "end_turn", "stop_sequence": None}
    if not body.get("stream"):
        return json.dumps({**msg, "content": [{"type": "text", "text": text}],
                           "usage": usage}).encode(), "application/json"
    events = [
        ("message_start", {"type": "message_start",
                           "message": {**msg, "content": [], "stop_reason": None,
                                       "usage": {"input_tokens": 10, "output_tokens": 0}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta",
                           "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 5}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return b"".join(f"event: {e}\ndata: {json.dumps(d)}\n\n".encode()
                    for e, d in events), "text/event-stream"


class Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# Writes a made-up daily price table for the test (not market data) ending at DATE.
def write_prices(path: Path) -> None:
    end = dt.date.fromisoformat(DATE)
    rows, day, price = [], end - dt.timedelta(days=120), 200.0
    while day <= end:
        if day.weekday() < 5:
            price += 0.5
            rows.append(f"{day},{price:.2f},{price + 1:.2f},{price - 1:.2f},{price:.2f},1000000")
        day += dt.timedelta(days=1)
    path.write_text("Date,Open,High,Low,Close,Volume\n" + "\n".join(rows) + "\n")


# Runs ``entry_point`` for ``task`` with the scripted model, as ``model`` on an API key of
#   ``provider``; ``prices``, when given, is a price file for its documents input.
# Returns: (its Outcome, the requests the scripted model saw).
def scenario(run_dir: Path, task: str, *, entry_point: str = "analyse-offline",
             provider: str = "openai", model: str = "openai/gpt-4.1-mini",
             prices: Path | None = None) -> tuple[entry_run.Outcome, list[dict]]:
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    (run_dir / "task.md").write_text(task)
    inputs = {"task": run_dir / "task.md", **({"documents": prices} if prices else {})}
    try:
        outcome = entry_run.run_entry(
            "tradingagents", entry_point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider=provider,
            workspace=run_dir / "ws", outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs=inputs,
            connection="api_key", model=model, checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ScriptedModel.seen


# Returns: The text of every tool result the model was sent.
def tool_results(seen: list[dict]) -> str:
    return "\n".join(str(m.get("content")) for s in seen for m in s["body"].get("messages") or []
                     if m.get("role") == "tool")


def test_its_manifest_and_upstream_copy():
    e = registry.get("tradingagents")
    assert e.source_refusal() == ""
    m = e.manifest
    assert m.upstream.licence == "Apache-2.0" and m.upstream.tag == "v0.7.1"
    assert m.risk.tier == "R0"
    assert m.network.search == "none" and m.controls["search_cap"] == "blocked"
    assert m.controls["risky_commands"] == "no-commands"
    for ep in m.entry_points:
        assert [(o.name, o.kind) for o in ep.outputs] == [("report", "report"),
                                                          ("decision", "data")]
    # Data hosts only: never a model provider's, never a broker's.
    assert "query2.finance.yahoo.com" in m.network.hosts and "data.sec.gov" in m.network.hosts
    assert not any(re.search(r"alpaca|broker|trade|order|ibkr|exchange", h)
                   for h in m.network.hosts)
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection


def test_it_has_no_way_to_place_an_order():
    e = registry.get("tradingagents")
    code = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in Path(e.source_dir).rglob("*.py")
                     if "tests" not in p.relative_to(e.source_dir).parts)
    for sdk in ("alpaca", "ib_insync", "ibapi", "ccxt", "robin_stocks", "tradier", "oandapy",
                "submit_order", "place_order", "create_order"):
        assert sdk not in code, sdk
    lock = (ADAPTER / "requirements.lock").read_text()
    names = set(re.findall(r"^([a-z0-9_.-]+)==", lock, re.MULTILINE))
    assert not names & {"alpaca-py", "alpaca-trade-api", "ib-insync", "ibapi", "ccxt",
                        "robin-stocks", "python-binance"}
    shim = (ADAPTER / "shim" / "haskap_ta_analyse.py").read_text()
    assert '"orders_placed": 0' in shim and "propagate(" in shim
    # Its page says so, in the words every trading entry's page uses.
    assert ("Research and testing, not financial advice. Haskap never places trades; you "
            "place any trade yourself.") in " ".join(e.manifest.summary.split())


def test_its_snapshot_is_the_pinned_one():
    record = json.loads((ADAPTER / "snapshot" / "SNAPSHOT.json").read_text())
    assert set(record["companies"]) == {"AAPL", "MSFT", "NVDA"}
    assert "Public domain" in record["licence"]
    files = sorted(p.name for p in (ADAPTER / "snapshot" / "sec_edgar").iterdir())
    assert files == sorted(record["files"])
    for name, meta in record["files"].items():
        raw = gzip.decompress((ADAPTER / "snapshot" / "sec_edgar" / name).read_bytes())
        assert hashlib.sha256(raw).hexdigest() == meta["sha256"], name


def test_a_task_names_its_ticker_and_date():
    r = _runner()
    assert r.ticker_and_date("ticker: nvda\nas of 2026-10-01") == ("NVDA", "2026-10-01")
    assert r.ticker_and_date("# Analyse\n\nShould I look at $MSFT?") == ("MSFT", "")
    assert r.ticker_and_date("Analyse the US stock AAPL for the CEO") == ("AAPL", "")
    with pytest.raises(ValueError, match="names no ticker"):
        r.ticker_and_date("analyse something")


# A context enough for prepare, for ``entry_point`` with ``inputs``.
def _ctx(tmp_path: Path, entry_point: str, inputs: dict, model="openai/gpt-4.1-mini"):
    from harness.entries.contract import RunContext

    e = registry.get("tradingagents")
    ep = next(x for x in e.manifest.entry_points if x.id == entry_point)
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=ep, install_dir=tmp_path / "inst",
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
                      model=model, proxy_port=4321, proxy_token="hx-token")


def test_offline_is_given_no_proxy_and_live_its_hosts(tmp_path):
    r = _runner()
    task = tmp_path / "task.md"
    task.write_text("ticker: AAPL 2026-11-13")
    off = r.RUNNER.prepare(_ctx(tmp_path, "analyse-offline", {"task": task}))
    assert off.env["HTTPS_PROXY"] == "" and off.env["https_proxy"] == ""
    argv = list(off.argv)
    assert argv[argv.index("--analysts") + 1] == "fundamentals"
    assert argv[argv.index("--data") + 1] == "offline"
    assert argv[argv.index("--provider") + 1] == "openai_compatible"
    assert argv[argv.index("--base-url") + 1] == "http://127.0.0.1:4321"
    assert off.env["OPENAI_COMPATIBLE_API_KEY"] == "hx-token"
    live = r.RUNNER.prepare(_ctx(tmp_path, "analyse", {"task": task}))
    # The broker gives an entry with hosts its way out through the proxy variables.
    assert "HTTPS_PROXY" not in live.env
    argv = list(live.argv)
    assert argv[argv.index("--analysts") + 1] == "market,social,news,fundamentals"
    task.write_text("ticker: TSLA")
    with pytest.raises(ValueError, match="snapshot holds"):
        r.RUNNER.prepare(_ctx(tmp_path, "analyse-offline", {"task": task}))
    task.write_text("ticker: AAPL 2999-01-01")
    with pytest.raises(ValueError, match="future"):
        r.RUNNER.prepare(_ctx(tmp_path, "analyse", {"task": task}))
    task.write_text("ticker: AAPL")
    ant = r.RUNNER.prepare(_ctx(tmp_path, "analyse", {"task": task},
                                model="anthropic/claude-haiku-5-5"))
    argv = list(ant.argv)
    assert argv[argv.index("--provider") + 1] == "anthropic"
    assert ant.env["ANTHROPIC_API_KEY"] == "hx-token"


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = unlisted.entry("tradingagents")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="TradingAgents is not installed here, or no sandbox")
def test_offline_it_rates_from_the_sec_snapshot(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, f"ticker: AAPL\nas of {DATE}\n")
    assert outcome.status == "completed", outcome
    by = {o.name: o for o in outcome.outputs}
    assert by["report"].kind == "report" and by["decision"].kind == "data"
    decision = json.loads(by["decision"].path.read_text())
    assert decision["rating"] == "Overweight" and decision["orders_placed"] == 0
    assert decision["ticker"] == "AAPL" and decision["analysis_date"] == DATE
    assert decision["analysts"] == ["fundamentals"]
    assert decision["data"]["mode"] == "offline" and decision["data"]["prices"] is None
    report = by["report"].path.read_text()
    assert report.startswith("> **Not financial advice.**")
    assert "Fundamentals Analyst" in report and "SEC EDGAR" in report
    # Only its model, only through the relay, only with the grant token.
    assert seen and all(s["path"] == "/chat/completions" for s in seen)
    assert all(s["auth"] == seen[0]["auth"] and s["auth"].startswith("Bearer hx-")
               for s in seen)
    # Its SEC EDGAR tool read the pinned snapshot: Apple's filed revenue reached the model.
    results = tool_results(seen)
    assert "Revenue" in results and "SEC EDGAR" in results, results[:2000]
    assert re.search(r"\d{3},\d{3}", results), results[:2000]


@pytest.mark.skipif(not _ready(), reason="TradingAgents is not installed here, or no sandbox")
def test_offline_with_a_price_file_its_market_analyst_reads_it(tmp_path):
    (tmp_path / "ws").mkdir()
    docs = tmp_path / "docs"
    docs.mkdir()
    write_prices(docs / "AAPL.csv")
    outcome, seen = scenario(tmp_path, f"ticker: AAPL {DATE}", prices=docs)
    assert outcome.status == "completed", outcome
    decision = json.loads(next(o for o in outcome.outputs
                               if o.name == "decision").path.read_text())
    assert decision["analysts"] == ["market", "fundamentals"]
    assert decision["data"]["prices"]["file"] == "AAPL.csv"
    results = tool_results(seen)
    # The last made-up close the file holds, as its verified snapshot tool served it.
    last = (docs / "AAPL.csv").read_text().strip().splitlines()[-1].split(",")
    assert last[0] == DATE and last[4] in results, results[:3000]


@pytest.mark.skipif(not _ready(), reason="TradingAgents is not installed here, or no sandbox")
def test_on_an_anthropic_key_it_speaks_messages(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path, "ticker: MSFT", provider="anthropic",
                             model="anthropic/claude-haiku-5-5")
    assert outcome.status == "completed", outcome
    assert seen and all(s["path"].startswith("/v1/messages") for s in seen)
    assert all(s["body"]["model"] == "claude-haiku-5-5" for s in seen)
