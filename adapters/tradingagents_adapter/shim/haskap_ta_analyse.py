# adapters/tradingagents_adapter/shim/haskap_ta_analyse.py
# Purpose: Runs one TradingAgents analysis through its documented Python API
#   (``TradingAgentsGraph(selected_analysts, config=...).propagate(ticker, date)`` and
#   ``save_reports``, as its README and main.py show), then writes what it decided: its own
#   report tree (report/, unchanged, with complete_report.md), report.md (that report under a
#   short note saying which data it read and that it is not financial advice) and
#   decision.json (the rating, the Portfolio Manager's decision, the trader's plan, what
#   data it read). Nothing of TradingAgents is changed: every setting is a key of its
#   DEFAULT_CONFIG.
#   With --data offline it reads no network: before the run, its own data caches
#   (``data_cache_dir``) are filled from the adapter's pinned SEC EDGAR snapshot (and, when
#   given, the person's own daily price file), which its SEC EDGAR and Yahoo vendors read
#   as they read any cache they wrote that day; every other vendor finds no network and
#   reports its data as unavailable, which the analysts are told not to invent.
# Used by: adapters/tradingagents_adapter/runner.py (this folder is on PYTHONPATH inside
#   the jail; run as ``python -m haskap_ta_analyse``). Runs under the entry's own Python.
#
# TradingAgents places no orders: it has no broker or exchange connection of any kind (its
# "decision" is text and a rating), and this program calls nothing but the analysis.
#
# Exit status: 0 when it decided, 3 when its decision carries no readable rating (REVIEW),
# 1 when it failed.

from __future__ import annotations

import argparse
import csv
import gzip
import json
import shutil
import sys
from pathlib import Path

NOT_ADVICE = ("This is the output of an experimental multi-agent research framework run on "
              "language models. It is not financial advice, and nothing was traded: "
              "TradingAgents places no orders.")


# Returns: The arguments.
def parse(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="haskap_ta_analyse")
    ap.add_argument("--ticker", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--analysts", required=True, help="comma-separated: market,social,news,fundamentals")
    ap.add_argument("--data", choices=("live", "offline"), required=True)
    ap.add_argument("--snapshot", default="", help="the pinned snapshot folder (offline)")
    ap.add_argument("--prices", default="", help="the person's own daily price CSV (offline)")
    ap.add_argument("--provider", required=True, help="its llm_provider")
    ap.add_argument("--model", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--home", required=True, help="its results, cache and memory folder")
    ap.add_argument("--out", required=True)
    return ap.parse_args(argv)


# Returns: Its configuration: its defaults with the run's model at the base URL for both of
#   its model tiers, the shallowest research depth (one debate round each), its files
#   under ``home``, no checkpoints.
def config_for(args: argparse.Namespace) -> dict:
    from tradingagents.default_config import DEFAULT_CONFIG

    home = Path(args.home)
    config = DEFAULT_CONFIG.copy()
    config.update({
        "llm_provider": args.provider, "backend_url": args.base_url,
        "quick_think_llm": args.model, "deep_think_llm": args.model,
        "quick_think_provider": None, "deep_think_provider": None,
        "quick_think_backend_url": None, "deep_think_backend_url": None,
        "max_debate_rounds": 1, "max_risk_discuss_rounds": 1,
        "checkpoint_enabled": False,
        "results_dir": str(home / "results"), "data_cache_dir": str(home / "cache"),
        "memory_log_path": str(home / "memory" / "trading_memory.md"),
    })
    return config


# Fills its data caches from the pinned snapshot (SEC EDGAR's ticker map and company facts,
# in sec_edgar/) and the person's price file, written now so its vendors read them as the
# day's own downloads.
# Returns: What the run reads, for the decision record.
# Errors: ValueError when the price file is not a daily price table.
def seed_offline(args: argparse.Namespace, config: dict) -> dict:
    from tradingagents.dataflows.symbols import normalize_symbol, safe_ticker_component

    snap = Path(args.snapshot)
    record = json.loads((snap / "SNAPSHOT.json").read_text(encoding="utf-8"))
    cache = Path(config["data_cache_dir"])
    (cache / "sec_edgar").mkdir(parents=True, exist_ok=True)
    for gz in sorted((snap / "sec_edgar").glob("*.json.gz")):
        (cache / "sec_edgar" / gz.name[:-3]).write_bytes(gzip.decompress(gz.read_bytes()))
    used = {"mode": "offline",
            "fundamentals": {"source": "SEC EDGAR company facts (public domain), pinned snapshot",
                             "retrieved": record["retrieved"],
                             "company": record["companies"].get(args.ticker.upper())},
            "prices": None,
            "unavailable": "everything else (company profile, insider trades, news, social "
                           "posts, macro data, prediction markets): no network in this mode"}
    if args.prices:
        rows = check_prices(Path(args.prices))
        name = f"{safe_ticker_component(normalize_symbol(args.ticker))}-YFin-data.csv"
        shutil.copyfile(args.prices, cache / name)
        used["prices"] = {"source": "the person's own price file", "file": Path(args.prices).name,
                          "rows": rows}
    return used


# Returns: The number of rows of a daily price table (Date, Open, High, Low, Close, Volume).
# Errors: ValueError when it is not one.
def check_prices(path: Path) -> int:
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        need = {"Date", "Open", "High", "Low", "Close", "Volume"}
        missing = need - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"the price file lacks the columns {sorted(missing)} (it needs "
                             "Date, Open, High, Low, Close, Volume)")
        rows = sum(1 for _ in reader)
    if rows == 0:
        raise ValueError("the price file has no rows")
    return rows


# Returns: report.md: what the run read and that it is not advice, then its own report.
def report_of(complete: str, args: argparse.Namespace, used: dict) -> str:
    lines = ["> **Not financial advice.** " + NOT_ADVICE, ">"]
    if used["mode"] == "offline":
        f = used["fundamentals"]
        lines.append(f"> Data: offline. Financial statements from {f['source']} retrieved "
                     f"{f['retrieved']}, as filed by {args.date}.")
        if used["prices"]:
            lines.append(f"> Prices from {used['prices']['source']} "
                         f"({used['prices']['file']}, {used['prices']['rows']} rows).")
        lines.append(f"> Not available to it: {used['unavailable']}.")
    else:
        lines.append("> Data: live, from TradingAgents' default vendors (Yahoo Finance, SEC "
                     "EDGAR, StockTwits, Reddit, Polymarket), through Haskap's allow-list.")
    return "\n".join(lines) + "\n\n" + complete


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    config = config_for(args)
    used = seed_offline(args, config) if args.data == "offline" else {"mode": "live"}
    from tradingagents import __version__
    from tradingagents.agents.rating import is_review
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    analysts = [a for a in args.analysts.split(",") if a]
    graph = TradingAgentsGraph(analysts, config=config)
    state, rating = graph.propagate(args.ticker, args.date)
    complete = graph.save_reports(state, args.ticker, out / "report", html=False)
    (out / "report.md").write_text(report_of(complete.read_text(encoding="utf-8"), args, used),
                                   encoding="utf-8")
    decision = {
        "ticker": args.ticker, "analysis_date": args.date, "rating": rating,
        "decision": state.get("final_trade_decision") or "",
        "trader_plan": state.get("trader_investment_plan") or "",
        "research_plan": state.get("investment_plan") or "",
        "analysts": analysts, "data": used, "model": args.model,
        "tradingagents": __version__, "orders_placed": 0, "not_financial_advice": NOT_ADVICE,
    }
    (out / "decision.json").write_text(json.dumps(decision, indent=2) + "\n", encoding="utf-8")
    print(f"TradingAgents decided {rating} for {args.ticker} on {args.date}.")
    return 3 if is_review(rating) else 0


if __name__ == "__main__":
    sys.exit(main())
