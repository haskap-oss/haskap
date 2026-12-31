# adapters/motherduck_adapter/runner.py
# Purpose: How Haskap starts MotherDuck: DuckDB's own pinned release build of v1.5.6 (the
#   newest DuckDB MotherDuck supports; it refuses v2.0.0 so far), unmodified, with MotherDuck's
#   DuckDB extension, run exactly as the DuckDB entry runs DuckDB (adapters/duckdb_adapter/
#   runner.py: the person's SQL in an in-memory database or a "database:" one kept in its
#   home, over their data folder read-only, its extensions only from its pinned installation,
#   nothing installed, the settings locked, the last statement's rows as result.csv; or its
#   local web UI). MotherDuck's extension is a small loader (motherduck) that, as it loads,
#   asks MotherDuck which build of its code (motherduck_impl) to load and downloads it; that
#   build is pinned beside it, and the loader is told it by its own setting,
#   motherduck_ext_version, so it loads the pinned build from the installation, offline, and
#   never downloads one. ATTACH 'md:' (or a database: line's SQL naming md:) then reaches
#   MotherDuck's service through the run's way out on the person's token (the motherduck
#   account, given as its motherduck_token variable); with no token, MotherDuck's own web
#   sign-in is what it offers, as without Haskap.
# Used by: harness.entries.run (loaded from this file as RUNNER),
#   tests/entries/test_duckdb_adapter.py.

from __future__ import annotations

from adapters.duckdb_adapter.runner import (  # noqa: F401
    OUTPUT,
    _Runner,
    home_forget,
    home_item_text,
    home_items,
    home_use,
    settings,
)

# The build of MotherDuck's code its loader loads (motherduck_impl.<this>.duckdb_extension,
# pinned in manifest install.extra), as MotherDuck's api.motherduck.com/extension_version
# named it for DuckDB v1.5.6 when it was pinned.
IMPL_VERSION = "v1.5.6-2026-11-616"


class _MotherDuck(_Runner):
    # DuckDB 1.5.6's command line has no agent mode to turn off.
    FLAGS = ()
    # MotherDuck's settings (SET motherduck_saas_mode, motherduck_attach_mode ...) exist only
    # once its extension is loaded, so when the task sets any leading setting its extension is
    # loaded in the preamble (offline, from the pinned build) before those settings run.
    PRELOAD = ("LOAD motherduck;",)

    def environment(self, ctx, **extra) -> dict[str, str]:
        return {**super().environment(ctx, **extra), "motherduck_ext_version": IMPL_VERSION}


RUNNER = _MotherDuck()
