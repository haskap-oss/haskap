# adapters/lean_adapter/shim/haskap_lean_backtest.py
# Purpose: Runs one LEAN backtest inside the entry's jail and writes what it found. It starts
#   LEAN's own launcher (QuantConnect.Lean.Launcher.dll, unmodified, on the pinned .NET
#   runtime) with LEAN's own configuration and its documented command-line overrides: the
#   environment "backtesting", the sample strategy and the assembly that holds it, the
#   pinned sample data folder, the results folder, close when done. Then it copies LEAN's
#   own summary of the run (<strategy>-summary.json) to backtest.json, and writes report.md
#   from it: the strategy, its period, LEAN's statistics, and what the run was (a simulation
#   on sample data; not financial advice).
# Used by: adapters/lean_adapter/runner.py, which runs it on the system's python3 (-I;
#   standard library only).
#
# Exit status: 0 when LEAN finished and wrote its summary, 1 otherwise.

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

NOT_ADVICE = ("A simulation of a sample strategy on LEAN's sample data: it is not financial "
              "advice, and no order was sent anywhere (no brokerage, no network).")
# The statistics the report shows first, in LEAN's own names.
HEADLINE = ("Net Profit", "Compounding Annual Return", "Drawdown", "Sharpe Ratio",
            "Sortino Ratio", "Total Orders", "Win Rate", "Loss Rate", "Total Fees",
            "Start Equity", "End Equity")


# Returns: The arguments.
def parse(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="haskap_lean_backtest")
    ap.add_argument("--dotnet", required=True)
    ap.add_argument("--lean", required=True, help="the folder of LEAN's assemblies")
    ap.add_argument("--config", required=True, help="LEAN's Launcher/config.json")
    ap.add_argument("--data", required=True)
    ap.add_argument("--algorithm", required=True)
    ap.add_argument("--work", required=True, help="its working and results folder")
    ap.add_argument("--out", required=True)
    return ap.parse_args(argv)


# Returns: LEAN's launcher command for ``args``.
def command(args: argparse.Namespace) -> list[str]:
    lean = Path(args.lean)
    return [args.dotnet, str(lean / "QuantConnect.Lean.Launcher.dll"),
            "--config", args.config, "--environment", "backtesting",
            "--algorithm-type-name", args.algorithm, "--algorithm-language", "CSharp",
            "--algorithm-location", str(lean / "QuantConnect.Algorithm.CSharp.dll"),
            "--data-folder", args.data.rstrip("/") + "/",
            "--results-destination-folder", args.work, "--close-automatically", "true"]


# Returns: report.md for the summary ``s`` of ``algorithm``.
def report_of(algorithm: str, s: dict) -> str:
    stats = s.get("statistics") or {}
    conf = s.get("algorithmConfiguration") or {}
    period = f"{str(conf.get('startDate', '?'))[:10]} to {str(conf.get('endDate', '?'))[:10]}"
    lines = [f"# Backtest: {algorithm}", "",
             f"> **Not financial advice.** {NOT_ADVICE}", "",
             f"- Engine: QuantConnect LEAN, sample strategy `{algorithm}`",
             f"- Period: {period}; data: LEAN's sample US equity data (SPY daily bars)",
             f"- Account currency: {conf.get('accountCurrency', '?')}", "",
             "## Statistics", "", "| Statistic | Value |", "|---|---:|"]
    lines += [f"| {k} | {stats[k]} |" for k in HEADLINE if k in stats]
    rest = [k for k in stats if k not in HEADLINE]
    if rest:
        lines += ["", "## All statistics", "", "| Statistic | Value |", "|---|---:|"]
        lines += [f"| {k} | {stats[k]} |" for k in rest]
    runtime = s.get("runtimeStatistics") or {}
    if runtime:
        lines += ["", "## At the end", "", "| | |", "|---|---:|"]
        lines += [f"| {k} | {v} |" for k, v in runtime.items()]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    work, out = Path(args.work), Path(args.out)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    with (work / "lean.log").open("wb") as log:
        code = subprocess.run(command(args), cwd=work, stdout=log, stderr=subprocess.STDOUT,
                              check=False).returncode
    summary = work / f"{args.algorithm}-summary.json"
    if code != 0 or not summary.is_file():
        tail = (work / "lean.log").read_text(errors="replace").strip().splitlines()[-15:]
        print(f"LEAN exited with status {code}" + ("" if summary.is_file() else
                                                   ", writing no summary"), file=sys.stderr)
        print("\n".join(tail), file=sys.stderr)
        return 1
    data = json.loads(summary.read_text(encoding="utf-8"))
    shutil.copyfile(summary, out / "backtest.json")
    (out / "report.md").write_text(report_of(args.algorithm, data), encoding="utf-8")
    stats = data.get("statistics") or {}
    print(f"LEAN backtested {args.algorithm}: net profit {stats.get('Net Profit')}, "
          f"{stats.get('Total Orders')} simulated orders.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
