# harness/record/theme.py
# Purpose: The colours of the theme the person uses in Haskap now, so that what a run draws for
#   them can be in their theme (a pack's MCP server given "{theme}": Homelab Diagram's pictures).
#   The theme itself is chosen and kept in the browser (harness/ui/page/appearance_studio.js),
#   which tells its colours here when they change; the last page to do so is the one kept.
# Used by: harness.ui.theme_maker (POST /api/appearance/theme), harness.ui.server (GET /api/meta),
#   harness.entries.packs (mcp_servers), tests/ui/test_theme_told.py.
#
# Kept in <config dir>/theme.json, private (0600): {"mode": "light" or "dark", and the six PARTS,
# each "#rrggbb"}.

from __future__ import annotations

import json
import re

NAME = "theme.json"
PARTS = ("background", "panel", "ink", "dim", "border", "accent")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


# Returns: ``raw`` as a theme's colours (lower case), or None when it is not one.
def checked(raw) -> dict | None:
    if not isinstance(raw, dict) or raw.get("mode") not in ("light", "dark"):
        return None
    if not all(isinstance(raw.get(p), str) and _HEX.fullmatch(raw[p]) for p in PARTS):
        return None
    return {"mode": raw["mode"], **{p: raw[p].lower() for p in PARTS}}


# Returns: The colours told last, or None when no page has told any.
def current() -> dict | None:
    from harness.runtime import private_json

    try:
        return checked(json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


# Keeps the colours ``raw``. Returns: them as kept, or None when they are not a theme's (then
#   nothing is written).
def keep(raw) -> dict | None:
    from harness.runtime import private_json

    theme = checked(raw)
    if theme is not None:
        private_json.write_json(private_json.config_dir() / NAME, theme)
    return theme
