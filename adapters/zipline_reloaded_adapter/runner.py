# adapters/zipline_reloaded_adapter/runner.py
# Purpose: How Haskap starts zipline-reloaded (stefan-jansen/zipline-reloaded, unmodified:
#   the project's own 3.2.1 wheels on its pinned installation) for a backtest, and reads how
#   it ended. A small program of the adapter's (shim/haskap_zipline_backtest.py, on the
#   installation's Python) runs zipline's own command line: the person's price data (the
#   ``data`` input, else data/ in the working copy) through zipline's csvdir bundle, their
#   strategy (the ``strategy`` input, else strategy.py in the working copy) through `zipline
#   run`, with the task's settings (period, capital, calendar, benchmark). Its jail has no
#   network, and it is given no broker and no account: it simulates and places no trade.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_zipline_backtest.py"
STRATEGY = "strategy.py"
DATA = "data"
REFUSED = 2


# Returns: The strategy file: the ``strategy`` input (a .py file, or a folder holding
#   strategy.py or exactly one .py file), else strategy.py in the working copy.
# Errors: ValueError when there is none.
def strategy_of(ctx) -> Path:
    given = ctx.inputs.get("strategy")
    if given is None:
        path = ctx.workspace / STRATEGY
    elif Path(given).is_dir():
        folder = Path(given)
        found = [p for p in sorted(folder.glob("*.py")) if p.is_file()]
        path = folder / STRATEGY if (folder / STRATEGY).is_file() else (
            found[0] if len(found) == 1 else folder / STRATEGY)
    else:
        path = Path(given)
    if path.suffix != ".py" or not path.is_file() or path.is_symlink():
        raise ValueError(f"no strategy to backtest at {path}: give a zipline algorithm file "
                         "(initialize and handle_data), strategy.py by default")
    return path


# Returns: The price data folder: the ``data`` input (a folder, or a file in it), else data/
#   in the working copy.
# Errors: ValueError when there is none.
def data_of(ctx) -> Path:
    given = ctx.inputs.get("data")
    folder = Path(given) if given is not None else ctx.workspace / DATA
    if folder.is_file():
        folder = folder.parent
    if not folder.is_dir():
        raise ValueError(f"no price data at {folder}: give a folder of <SYMBOL>.csv files "
                         "(date, open, high, low, close, volume), data/ by default")
    return folder


class _Runner:

    # Returns: The launch of the backtest over the person's strategy and data.
    # Errors: ValueError without a strategy or data.
    def prepare(self, ctx):
        strategy, data = strategy_of(ctx), data_of(ctx)
        python = ctx.install_dir / "venv" / "bin" / "python"
        task = ctx.inputs.get("task")
        argv = (str(python), "-I", str(SHIM), "--strategy", str(strategy),
                "--data", str(data), "--work", str(ctx.scratch / "zipline"),
                "--out", str(ctx.outputs_dir),
                *(("--task", str(task)) if task is not None else ()))
        env = {"HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "TERM": "dumb", "NO_COLOR": "1", "MPLBACKEND": "Agg",
               "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
               "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
               "ZIPLINE_ROOT": str(ctx.scratch / "zipline" / "zipline")}
        ro = [ctx.install_dir, HERE / "shim",
              *(p for p in {strategy.parent, data} if not p.is_relative_to(ctx.workspace))]
        if task is not None and not Path(task).is_relative_to(ctx.workspace):
            ro.append(Path(task))
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        if interpreter:
            ro.append(interpreter)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                          ro=(*ro, ctx.workspace), rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when the backtest ran and wrote its results (the detail names its
    #   return, Sharpe ratio and drawdown); failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            why = ("its data or settings were refused (see its log)" if returncode == REFUSED
                   else f"it exited with status {returncode}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"zipline's backtest did not finish: {why}.")
        import json

        doc = next((o for o in outputs if o.name == "performance"), None)
        m = json.loads(doc.path.read_text(encoding="utf-8"))["metrics"] if doc else {}

        def pct(v):
            return "n/a" if v is None else f"{100 * v:.2f}%"

        sharpe = m.get("sharpe")
        return Outcome(status="completed", outputs=outputs,
                       detail=(f"zipline backtested the strategy: total return "
                               f"{pct(m.get('total_return'))}, Sharpe "
                               f"{'n/a' if sharpe is None else f'{sharpe:.3f}'}, maximum "
                               f"drawdown {pct(m.get('max_drawdown'))}, {m.get('trades', 0)} "
                               "trades. A simulation; not financial advice."))


RUNNER = _Runner()
