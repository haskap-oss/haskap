# adapters/tradingagents_adapter/runner.py
# Purpose: How Haskap starts TradingAgents (unmodified: its pinned source run from the
#   read-only upstream folder on its pinned installation, through its documented Python API
#   by shim/haskap_ta_analyse.py) and reads how it ended. Its two model tiers are the run's
#   model at Haskap's proxy with the run's grant token: its generic OpenAI-compatible
#   provider ("openai_compatible", Chat Completions) for every connection, or its Anthropic
#   provider for an Anthropic key (the proxy answers Messages there). Two ways to read
#   market data:
#   * analyse: live, from its default vendors (Yahoo Finance, SEC EDGAR, StockTwits, Reddit,
#     Polymarket), reached only through Haskap's allow-list of the manifest's network.hosts;
#   * analyse-offline: no network: its fundamentals analyst reads the adapter's pinned SEC
#     EDGAR snapshot (and its market analyst the person's own daily price file, when one is
#     given), served from its own data cache; it is given no proxy, so no data host is
#     reached.
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# No order can be placed: TradingAgents has no broker or exchange connection (its decision
# is a rating and text), and the hosts it may reach serve data only.

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SNAPSHOT = HERE / "snapshot"
LIVE_ANALYSTS = ("market", "social", "news", "fundamentals")
_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_NAMED = re.compile(r"\b(?:ticker|symbol)\s*[:=]\s*\$?([A-Za-z0-9][A-Za-z0-9.\-=^]{0,14})",
                    re.IGNORECASE)
_DOLLAR = re.compile(r"\$([A-Z][A-Z0-9.\-]{0,9})\b")
_CAPS = re.compile(r"(?<![\w$])([A-Z]{1,5}(?:\.[A-Z]{1,2})?)(?![\w])")
# Capitalised words a task may hold that are not tickers.
_NOT_TICKERS = frozenset({"A", "I", "AI", "US", "USA", "UK", "EU", "USD", "CEO", "CFO",
                          "ETF", "IPO", "OK", "AND", "OR", "THE", "FOR", "NOT", "TODO",
                          "PR", "API", "SEC", "EPS", "PE", "R0", "R1", "R2", "R3"})


# Returns: The wire protocol of the provider ``model`` is on (harness.providers).
def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Returns: (ticker, analysis date or "") the task names: "ticker: X" or "$X", else its first
#   capitalised word that is not a common abbreviation; its first YYYY-MM-DD.
# Errors: ValueError when it names no ticker.
def ticker_and_date(text: str) -> tuple[str, str]:
    m = _NAMED.search(text) or _DOLLAR.search(text)
    ticker = m.group(1).upper() if m else next(
        (t for t in _CAPS.findall(text) if t not in _NOT_TICKERS), "")
    if not ticker:
        raise ValueError("the task names no ticker (write e.g. \"ticker: AAPL\")")
    d = _DATE.search(text)
    return ticker, d.group(1) if d else ""


# Returns: The snapshot's record (SNAPSHOT.json).
def snapshot_record() -> dict:
    return json.loads((SNAPSHOT / "SNAPSHOT.json").read_text(encoding="utf-8"))


# Returns: The person's daily price file in the ``documents`` input (a CSV file, or a folder
#   holding exactly one, or one named after the ticker), or None without that input.
# Errors: ValueError when the input holds no single price file.
def prices_file(ctx, ticker: str) -> Path | None:
    given = ctx.inputs.get("documents")
    if given is None:
        return None
    given = Path(given)
    if given.is_file():
        found = [given] if given.suffix.lower() == ".csv" else []
    else:
        csvs = sorted(p for p in given.rglob("*.csv") if p.is_file())
        named = [p for p in csvs if p.stem.upper() == ticker]
        found = named or csvs
    if len(found) != 1:
        raise ValueError(f"{given} must hold one daily price file (CSV: Date, Open, High, "
                         f"Low, Close, Volume), for {ticker}")
    return found[0]


# Returns: (its llm_provider, extra environment) for ``ctx``: its Anthropic provider for a
#   key whose provider speaks Messages (not re-hosted: re-hosting answers Chat Completions
#   on every plan), else its generic OpenAI-compatible provider; each holds the grant token.
def _client(ctx) -> tuple[str, dict[str, str]]:
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    if not rehosted and _protocol(ctx.model) == "anthropic_messages":
        return "anthropic", {"ANTHROPIC_API_KEY": ctx.proxy_token}
    return "openai_compatible", {"OPENAI_COMPATIBLE_API_KEY": ctx.proxy_token}


class _Runner:

    # Returns: The launch of the analysis program for the task's ticker and date.
    # Errors: ValueError without a task or a ticker, for a date in the future, or (offline)
    #   for a ticker the snapshot does not hold or a price input that is not one file.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("TradingAgents needs a ticker to analyse (the task)")
        ticker, date = ticker_and_date(Path(task).read_text(encoding="utf-8"))
        offline = ctx.entry_point.id == "analyse-offline"
        # The local date, as TradingAgents checks it (it refuses a date in the future).
        today = dt.datetime.now(dt.UTC).astimezone().date().isoformat()
        prices = None
        if offline:
            record = snapshot_record()
            if ticker not in record["companies"]:
                raise ValueError(f"the offline snapshot holds {', '.join(sorted(record['companies']))}"
                                 f", not {ticker}")
            date = date or min(record["retrieved"], today)
            prices = prices_file(ctx, ticker)
        date = date or today
        if date > today:
            raise ValueError(f"the analysis date {date} is in the future")
        analysts = ("market,fundamentals" if prices else "fundamentals") if offline \
            else ",".join(LIVE_ANALYSTS)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        provider, client_env = _client(ctx)
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = [str(python), "-m", "haskap_ta_analyse", "--ticker", ticker, "--date", date,
                "--analysts", analysts, "--data", "offline" if offline else "live",
                "--provider", provider, "--model", bare,
                "--base-url", model_env.base_url(ctx),
                "--home", str(ctx.scratch / "tradingagents"), "--out", str(ctx.outputs_dir)]
        if offline:
            argv += ["--snapshot", str(SNAPSHOT)]
        if prices is not None:
            argv += ["--prices", str(prices)]
        source = ctx.entry.source_dir
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            # Its program first, then its own source.
            "PYTHONPATH": f"{HERE / 'shim'}:{source}",
            # No update check, tracing or telemetry.
            "TRADINGAGENTS_NO_UPDATE_CHECK": "1", "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false", "DO_NOT_TRACK": "1",
            **client_env,
        }
        if offline:
            # No proxy: its data clients reach no host (the jail has no network of its own).
            for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
                         "ALL_PROXY", "all_proxy"):
                env[name] = ""
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, source, HERE / "shim", SNAPSHOT, ctx.workspace,
              *((interpreter,) if interpreter else ())]
        if prices is not None:
            ro.append(prices)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it decided with a readable rating and wrote its report and
    #   decision; failed when its decision carries no rating (exit 3, REVIEW) or otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 3 and not problems:
            return Outcome(status="failed", outputs=outputs,
                           problems=("decision: no rating could be read from it",),
                           detail="TradingAgents decided, but no rating could be read from "
                                  "its decision; it is for review.")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"TradingAgents exited with status {returncode}.")
        decision = next((o for o in outputs if o.name == "decision"), None)
        try:
            d = json.loads(decision.path.read_text(encoding="utf-8")) if decision else {}
        except ValueError:
            d = {}
        if not d.get("rating") or d.get("orders_placed") != 0:
            return Outcome(status="failed", outputs=outputs,
                           problems=("decision: its record is incomplete",),
                           detail="TradingAgents wrote no complete decision record.")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"TradingAgents rated {d.get('ticker')} {d['rating']} as of "
                              f"{d.get('analysis_date')} (not financial advice; no order "
                              "was placed).")


RUNNER = _Runner()
