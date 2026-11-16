# adapters/zipline_reloaded_adapter/shim/haskap_zipline_backtest.py
# Purpose: Runs one zipline backtest inside the entry's jail and writes what it found. It
#   copies the person's price data (one <SYMBOL>.csv per symbol) into the layout zipline's own
#   csvdir bundle reads, checks each file's dates against the trading calendar's sessions
#   (zipline needs one row per session), registers the bundle in an extension file of the
#   run's own zipline root (as zipline documents), then runs zipline's own command line in
#   this process: `zipline ingest`, then `zipline run -f <strategy>` with the period, the
#   capital and the calendar. From zipline's own results (its performance frame) it writes
#   OUT/performance.json (its metrics, every trade, the daily values), OUT/chart.png (the
#   portfolio's value and its drawdown) and OUT/report.md.
# Used by: adapters/zipline_reloaded_adapter/runner.py (run in the installation's Python:
#   python -I haskap_zipline_backtest.py ...).
#
# A simulation only: no network, no broker, no account; nothing is traded. Exit status: 0
# when the backtest ran and its results were written, 2 when the data or the settings are
# refused (the reason printed), 1 otherwise.

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
from pathlib import Path

NOT_ADVICE = ("Research and testing, not financial advice. Haskap never places trades; you "
              "place any trade yourself.")
BUNDLE = "haskap-csv"
_SETTING = re.compile(r"^\s*(start|end|capital|calendar|benchmark)\s*:\s*(\S+)\s*$",
                      re.IGNORECASE)
_SYMBOL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
COLUMNS = ("open", "high", "low", "close", "volume")


class Refused(ValueError):
    pass


# Returns: The task's settings ({"start", "end", "capital", "calendar", "benchmark"}), from
#   its lines of the form "name: value"; other lines are its description, ignored here.
# Errors: Refused for a value that is not one.
def settings(text: str) -> dict:
    out = {"start": "", "end": "", "capital": 100000.0, "calendar": "XNYS", "benchmark": ""}
    for line in (text or "").splitlines():
        m = _SETTING.match(line)
        if not m:
            continue
        name, value = m.group(1).lower(), m.group(2)
        if name in ("start", "end"):
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise Refused(f"{name}: must be a date, YYYY-MM-DD")
            out[name] = value
        elif name == "capital":
            try:
                out["capital"] = float(value)
            except ValueError:
                raise Refused("capital: must be a number") from None
            if not 0 < out["capital"] <= 1e12:
                raise Refused("capital: must be above 0")
        elif name == "benchmark":
            if not _SYMBOL.match(value):
                raise Refused("benchmark: must be one of your symbols")
            out["benchmark"] = value.upper()
        else:
            if not re.fullmatch(r"[A-Za-z0-9/_-]{2,16}", value):
                raise Refused("calendar: must be an exchange-calendars name, such as XNYS")
            out["calendar"] = value
    return out


# Returns: The person's CSV files, by symbol: <dir>/<SYMBOL>.csv, or <dir>/daily/<SYMBOL>.csv
#   (the csvdir layout itself).
# Errors: Refused when there are none, or a name is not a symbol.
def csv_files(folder: Path) -> dict[str, Path]:
    base = folder / "daily" if (folder / "daily").is_dir() else folder
    files = {}
    for p in sorted(base.glob("*.csv")):
        if p.is_symlink() or not p.is_file():
            continue
        if not _SYMBOL.match(p.stem):
            raise Refused(f"{p.name}: a file's name is its symbol (letters, digits, . _ -)")
        files[p.stem.upper()] = p
    if not files:
        raise Refused(f"{folder} holds no <SYMBOL>.csv price files")
    return files


# Checks every file against the calendar's sessions and writes it into ``daily`` (zipline's
# csvdir layout) as it was given.
# Returns: (the first, the last) session any file covers.
# Errors: Refused naming the first file whose columns or dates do not do.
def stage(files: dict[str, Path], daily: Path, calendar) -> tuple:
    import pandas as pd

    daily.mkdir(parents=True, exist_ok=True)
    first = last = None
    for symbol, path in files.items():
        try:
            frame = pd.read_csv(path, parse_dates=[0], index_col=0).sort_index()
        except (ValueError, OSError) as exc:
            raise Refused(f"{path.name} could not be read as CSV: {exc}") from None
        cols = [str(c).strip().lower() for c in frame.columns]
        missing = [c for c in COLUMNS if c not in cols]
        if missing:
            raise Refused(f"{path.name} lacks the column(s) {', '.join(missing)} (it needs "
                          "date, open, high, low, close, volume)")
        if frame.empty:
            raise Refused(f"{path.name} holds no rows")
        dates = pd.DatetimeIndex(frame.index).tz_localize(None).normalize()
        if dates.has_duplicates:
            raise Refused(f"{path.name} has the same date twice")
        sessions = calendar.sessions_in_range(dates[0], dates[-1])
        sessions = pd.DatetimeIndex(sessions).tz_localize(None)
        extra = dates.difference(sessions)
        lacking = sessions.difference(dates)
        if len(extra) or len(lacking):
            what = []
            if len(lacking):
                what.append("no row for the session(s) " + ", ".join(
                    str(d.date()) for d in lacking[:5]) + (" ..." if len(lacking) > 5 else ""))
            if len(extra):
                what.append("rows for day(s) the market was closed: " + ", ".join(
                    str(d.date()) for d in extra[:5]) + (" ..." if len(extra) > 5 else ""))
            raise Refused(f"{path.name} does not follow the {calendar.name} calendar: "
                          + "; ".join(what) + ". zipline needs one row per trading session "
                          "(another calendar: a 'calendar:' line in the task)")
        shutil.copyfile(path, daily / f"{symbol}.csv")
        first = dates[0] if first is None or dates[0] < first else first
        last = dates[-1] if last is None or dates[-1] > last else last
    return first, last


def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# Returns: performance.json's document from zipline's performance frame ``perf``.
def performance(perf, conf: dict) -> dict:
    import empyrical

    returns = perf["returns"].astype(float)
    last = perf.iloc[-1]
    trades = []
    for day in perf["transactions"]:
        for t in day or ():
            trades.append({"date": str(t["dt"].date()), "symbol": str(t["sid"].symbol),
                           "amount": int(t["amount"]), "price": _num(t["price"]),
                           "commission": _num(t.get("commission"))})
    value = perf["portfolio_value"].astype(float)
    drawdown = value / value.cummax() - 1.0
    metrics = {
        "total_return": _num(last["algorithm_period_return"]),
        "annual_return": _num(empyrical.annual_return(returns)),
        "annual_volatility": _num(empyrical.annual_volatility(returns)),
        "sharpe": _num(last["sharpe"]),
        "sortino": _num(last["sortino"]),
        "max_drawdown": _num(last["max_drawdown"]),
        "starting_value": _num(conf["capital"]),
        "ending_value": _num(last["portfolio_value"]),
        "trades": len(trades),
        "orders": len({o["id"] for day in perf["orders"] for o in day or ()}),
        "trading_days": len(perf),
    }
    if conf["benchmark"]:
        metrics["benchmark_return"] = _num(last["benchmark_period_return"])
        metrics["alpha"] = _num(last["alpha"])
        metrics["beta"] = _num(last["beta"])
    daily = [{"date": str(ix.date()), "portfolio_value": _num(v), "returns": _num(r),
              "drawdown": _num(d)}
             for ix, v, r, d in zip(perf.index, value, returns, drawdown, strict=True)]
    return {"engine": "zipline-reloaded", "simulation": True, "note": NOT_ADVICE,
            "period": {"start": daily[0]["date"], "end": daily[-1]["date"]},
            "settings": {"capital": conf["capital"], "calendar": conf["calendar"],
                         "benchmark": conf["benchmark"] or None},
            "metrics": metrics, "trades": trades, "daily": daily}


# Writes the chart of the portfolio's value and drawdown to ``path``.
def chart(doc: dict, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd

    days = pd.to_datetime([d["date"] for d in doc["daily"]])
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(9, 5.5), sharex=True,
                                      gridspec_kw={"height_ratios": [3, 1]})
    top.plot(days, [d["portfolio_value"] for d in doc["daily"]], color="#1f6feb")
    top.set_ylabel("Portfolio value")
    top.set_title("Backtest (a simulation; not financial advice)")
    top.grid(alpha=0.3)
    bottom.fill_between(days, [100 * (d["drawdown"] or 0) for d in doc["daily"]], 0,
                        color="#d1242f", alpha=0.5)
    bottom.set_ylabel("Drawdown %")
    bottom.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _pct(v) -> str:
    return "n/a" if v is None else f"{100 * v:.2f}%"


def _ratio(v) -> str:
    return "n/a" if v is None else f"{v:.3f}"


# Returns: report.md's text for ``doc``.
def report(doc: dict, strategy: str, symbols: list[str]) -> str:
    m = doc["metrics"]
    lines = [
        "# Backtest", "", f"> {NOT_ADVICE}", "",
        f"- Engine: zipline-reloaded 3.2.1, a simulation of `{strategy}`",
        (f"- Period: {doc['period']['start']} to {doc['period']['end']} "
         f"({m['trading_days']} sessions, {doc['settings']['calendar']} calendar)"),
        f"- Data: your files for {', '.join(symbols)}",
        (f"- Capital: {doc['settings']['capital']:,.2f}; ending value "
         f"{(m['ending_value'] or 0):,.2f}"), "",
        "| Metric | Value |", "| --- | --- |",
        f"| Total return | {_pct(m['total_return'])} |",
        f"| Annual return | {_pct(m['annual_return'])} |",
        f"| Annual volatility | {_pct(m['annual_volatility'])} |",
        f"| Sharpe ratio | {_ratio(m['sharpe'])} |",
        f"| Sortino ratio | {_ratio(m['sortino'])} |",
        f"| Maximum drawdown | {_pct(m['max_drawdown'])} |",
        f"| Trades | {m['trades']} |",
    ]
    if "benchmark_return" in m:
        lines.append(f"| Benchmark ({doc['settings']['benchmark']}) return | "
                     f"{_pct(m['benchmark_return'])} |")
    lines += ["", "## Trades", ""]
    if doc["trades"]:
        lines += ["| Date | Symbol | Amount | Price |", "| --- | --- | --- | --- |"]
        for t in doc["trades"][:200]:
            lines.append(f"| {t['date']} | {t['symbol']} | {t['amount']} | {t['price']} |")
        if len(doc["trades"]) > 200:
            lines.append(f"\n{len(doc['trades']) - 200} more in performance.json.")
    else:
        lines.append("None: the strategy placed no order that filled.")
    lines += ["", ("The chart (chart.png) shows the portfolio's value and its drawdown; every "
                   "number is in performance.json."), ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategy", required=True, type=Path)
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("--task", type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    work = args.work
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    # zipline keeps its bundles under its root: the run's own, never the person's home.
    os.environ["ZIPLINE_ROOT"] = str(work / "zipline")
    try:
        conf = settings(args.task.read_text(encoding="utf-8") if args.task else "")
        files = csv_files(args.data)
        if conf["benchmark"] and conf["benchmark"] not in files:
            raise Refused(f"benchmark: {conf['benchmark']} is not one of your symbols "
                          f"({', '.join(files)})")
        from zipline.utils.calendar_utils import get_calendar

        try:
            calendar = get_calendar(conf["calendar"])
        except Exception as exc:  # noqa: BLE001 - exchange-calendars' own error for a name
            raise Refused(f"calendar: {conf['calendar']} is not a known calendar ({exc})") \
                from None
        first, last = stage(files, work / "csv" / "daily", calendar)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    start = conf["start"] or str(first.date())
    end = conf["end"] or str(last.date())
    if start >= end:
        print(f"refused: the period {start} to {end} is empty", file=sys.stderr)
        return 2
    extension = work / "extension.py"
    extension.write_text(
        "from zipline.data.bundles import register\n"
        "from zipline.data.bundles.csvdir import csvdir_equities\n"
        f"register({BUNDLE!r}, csvdir_equities(['daily'], {str(work / 'csv')!r}), "
        f"calendar_name={conf['calendar']!r})\n", encoding="utf-8")
    import pandas as pd
    from zipline.__main__ import main as zipline

    head = ["--no-default-extension", "-e", str(extension)]
    perf_file = work / "perf.pickle"
    try:
        zipline([*head, "ingest", "-b", BUNDLE, "--no-show-progress"], standalone_mode=False)
        # (Its default bundle timestamp is taken when zipline is imported, before this
        # ingest: the ingest just made is named by now.)
        stamp = str(pd.Timestamp.now(tz="UTC").tz_localize(None))
        zipline([*head, "run", "-f", str(args.strategy), "-b", BUNDLE,
                 "--bundle-timestamp", stamp, "-s", start, "-e", end,
                 "--capital-base", f"{conf['capital']:g}", "--trading-calendar",
                 conf["calendar"], "--data-frequency", "daily", "--no-print-algo",
                 *(["--benchmark-symbol", conf["benchmark"]] if conf["benchmark"]
                   else ["--no-benchmark"]),
                 "-o", str(perf_file)], standalone_mode=False)
    except SystemExit as exc:
        if exc.code:
            print(f"zipline exited with status {exc.code}", file=sys.stderr)
            return 1
    if not perf_file.is_file():
        print("zipline wrote no results", file=sys.stderr)
        return 1
    # zipline's own results, written just now by this process.
    perf = pd.read_pickle(perf_file)
    if perf.empty:
        print("zipline simulated no session", file=sys.stderr)
        return 1
    doc = performance(perf, conf)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "performance.json").write_text(json.dumps(doc, indent=1) + "\n",
                                               encoding="utf-8")
    chart(doc, args.out / "chart.png")
    (args.out / "report.md").write_text(report(doc, args.strategy.name, list(files)),
                                        encoding="utf-8")
    m = doc["metrics"]
    print(f"backtested {args.strategy.name}: total return {_pct(m['total_return'])}, Sharpe "
          f"{_ratio(m['sharpe'])}, maximum drawdown {_pct(m['max_drawdown'])}, "
          f"{m['trades']} trades")
    return 0


if __name__ == "__main__":
    sys.exit(main())
