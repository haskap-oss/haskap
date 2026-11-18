# harness/entries/evaluators.py
# Purpose: The catalog entries whose installed Python a person's evaluator may run on, so a
#   score that needs one of them (a zipline backtest's Sharpe ratio or return) can be both
#   what ShinkaEvolve evolves against and what Haskap's measure check re-measures: the same
#   evaluator, unchanged, on the same pinned installation, in the run's sandbox.
# Used by: adapters/shinka_evolve_adapter/runner.py (a task's "evaluator: <entry>" line),
#   harness.entries.broker (what such an entry may read), harness.host.workflow (a
#   measure's "python"), harness.host.graph (_remeasure),
#   tests/entries/test_zipline_reloaded_adapter.py.
#
# Only an entry listed here can be named: its installation is a pinned, hash-checked
# environment run read-only, and the evaluator is the person's own file, run as it is.

from __future__ import annotations

from pathlib import Path

# Each entry's Python, in its installation.
PYTHONS = {"zipline-reloaded": "venv/bin/python"}
# The entries that run a person's evaluator, and so may read those installations
# (harness.entries.broker), read-only.
HOSTS = ("shinka-evolve",)


# Returns: The installation of entry ``entry_id`` whose Python an evaluator runs on, and
#   that Python.
# Errors: ValueError when the entry offers none, is not listed (zipline-reloaded is kept but
#   not listed: finance is not Haskap's), or is not installed as pinned.
def installation(entry_id: str, base: Path | None = None) -> tuple[Path, Path]:
    from harness.entries import install, registry

    if entry_id not in PYTHONS:
        raise ValueError(f"{entry_id!r} offers no Python for an evaluator (one of: "
                         f"{', '.join(sorted(PYTHONS))})")
    entry = registry.get(entry_id, base)
    if entry is None:
        raise ValueError(f"{entry_id} is not in the catalog (adapters/index.yaml)")
    home = install.installed(entry)
    if home is None:
        raise ValueError(f"{entry_id} is not installed (harness entries install {entry_id})")
    python = Path(home) / PYTHONS[entry_id]
    if not python.exists():
        raise ValueError(f"{entry_id}'s installation holds no {PYTHONS[entry_id]}")
    return Path(home), python
