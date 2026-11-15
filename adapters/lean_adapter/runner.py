# adapters/lean_adapter/runner.py
# Purpose: How Haskap starts QuantConnect LEAN for a backtest (its own pinned NuGet build of
#   the pinned commit, unmodified, on the pinned .NET runtime, no Docker) and reads how it
#   ended. A small program of the adapter's (shim/haskap_lean_backtest.py, on the system's
#   python3) runs LEAN's launcher with its own configuration (upstream/lean/Launcher/config.json)
#   and documented command-line overrides, then writes the report from LEAN's own summary.
#   The strategy is one of LEAN's sample strategies whose data the installation holds
#   (SAMPLES), named by the task; it is never code the task supplies.
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# No order can be placed: the environment is always "backtesting", the jail has no
# network, and LEAN is given no brokerage account or key.

from __future__ import annotations

import json
import re
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_lean_backtest.py"
PYTHON = "/usr/bin/python3"
# The sample strategies offered, each read only the pinned SPY daily data (checked live by
# tests/entries/test_lean_adapter.py), and what LEAN's own regression values say they make.
SAMPLES = {"MACDTrendAlgorithm": "MACD trend following on SPY, 2004 to 2015",
           "BasicTemplateDailyAlgorithm": "buy and hold SPY, October 2013"}
DEFAULT = "MACDTrendAlgorithm"


# Returns: The sample strategy the task names (DEFAULT when it names none).
# Errors: ValueError when it names a strategy that is not offered.
def algorithm_of(text: str) -> str:
    named = [s for s in SAMPLES if re.search(rf"\b{s}\b", text)]
    if named:
        return named[0]
    other = re.search(r"\b([A-Z][A-Za-z0-9]*Algorithm)\b", text)
    if other:
        raise ValueError(f"{other.group(1)} is not one of the sample strategies offered "
                         f"({', '.join(SAMPLES)}): their data is the only data installed")
    return DEFAULT


class _Runner:

    # Returns: The launch of the backtest program for the task's sample strategy.
    # Errors: ValueError for a strategy that is not offered.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        text = Path(task).read_text(encoding="utf-8") if task is not None else ""
        algorithm = algorithm_of(text)
        inst = ctx.install_dir
        source = ctx.entry.source_dir
        argv = (PYTHON, "-I", str(SHIM), "--dotnet", str(inst / "dotnet" / "dotnet"),
                "--lean", str(inst / "lean"), "--config", str(source / "Launcher" / "config.json"),
                "--data", str(inst / "data"), "--algorithm", algorithm,
                "--work", str(ctx.scratch / "lean"), "--out", str(ctx.outputs_dir))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PATH": "/usr/bin:/bin",
            "DOTNET_ROOT": str(inst / "dotnet"), "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "DOTNET_NOLOGO": "1", "DOTNET_EnableDiagnostics": "0",
            # Its culture-invariant mode: no ICU needed, and numbers read the same anywhere.
            "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
        }
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(inst, source, HERE / "shim", ctx.workspace),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when LEAN finished and its summary holds its statistics; failed
    #   otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"LEAN's backtest exited with status {returncode}.")
        found = next((o for o in outputs if o.name == "backtest"), None)
        try:
            stats = json.loads(found.path.read_text(encoding="utf-8")).get("statistics") \
                if found else None
        except ValueError:
            stats = None
        if not stats or "Net Profit" not in stats:
            return Outcome(status="failed", outputs=outputs,
                           problems=("backtest: LEAN's summary holds no statistics",),
                           detail="LEAN finished without its statistics.")
        return Outcome(status="completed", outputs=outputs,
                       detail=f"LEAN backtested a sample strategy: net profit "
                              f"{stats['Net Profit']}, {stats.get('Total Orders')} simulated "
                              "orders (not financial advice; nothing was traded).")


RUNNER = _Runner()
