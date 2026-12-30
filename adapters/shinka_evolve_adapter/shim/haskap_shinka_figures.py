# adapters/shinka_evolve_adapter/shim/haskap_shinka_figures.py
# Purpose: ShinkaEvolve's own figures of an evolution (shinka.plots, unmodified, which its command
#   line never draws): its family tree, its score by program, cost and time, what it spent, its
#   model calls and how busy its workers were, each a picture. One that cannot be drawn (a run of
#   one program has no tree to speak of) is left out and said.
# Used by: shim/haskap_shinka_run.py (the installation's Python, with ShinkaEvolve's source on its
#   path): haskap_shinka_figures.py RESULTS OUT.

from __future__ import annotations

import contextlib
import io
import sys
import warnings
from pathlib import Path

# {the picture: the function of shinka.plots that draws it}.
FIGURES = {"family-tree": "plot_lineage_tree", "score": "plot_evals_performance",
           "score-by-cost": "plot_cost_performance", "score-by-time": "plot_time_performance",
           "costs": "plot_costs", "model-calls": "plot_cumulative_llm_calls",
           "timeline": "plot_generation_runtime_timeline",
           "workers": "plot_normalized_occupancy_over_time"}


def main(argv: list[str]) -> int:
    results, out = Path(argv[0]), Path(argv[1])
    import matplotlib.cm
    import matplotlib.pyplot as plt

    # (Its family tree asks matplotlib.cm for a colour map, which matplotlib 3.9 moved to pyplot.)
    if not hasattr(matplotlib.cm, "get_cmap"):
        matplotlib.cm.get_cmap = plt.get_cmap
    warnings.simplefilter("ignore")
    from shinka import plots
    from shinka.utils import load_programs_to_df

    with contextlib.redirect_stdout(io.StringIO()):
        df = load_programs_to_df(str(results), verbose=False)
    if df is None or df.empty:
        print("No figures: its database holds no program", file=sys.stderr)
        return 0
    out.mkdir(parents=True, exist_ok=True)
    for name, draw in FIGURES.items():
        try:
            # (Each draws into the current figure; some return it with its axes.)
            with contextlib.redirect_stdout(io.StringIO()):
                getattr(plots, draw)(df.copy())
            plt.gcf().savefig(out / f"{name}.png", dpi=120, bbox_inches="tight")
        except Exception as exc:  # noqa: BLE001 - whatever a figure of its library raises
            print(f"No {name} figure: {type(exc).__name__}: {exc}", file=sys.stderr)
        plt.close("all")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
