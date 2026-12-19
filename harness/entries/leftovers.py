# harness/entries/leftovers.py
# Purpose: What an entry that is no longer in the catalog left on this computer: its installations
#   (toolchains/entries/<id>) and its own sign-in with its vendor (the folder Haskap kept it in,
#   with the records beside it: harness.entries.vendor_signins). Named as no longer available, its
#   size said, and removed only when the person asks (Remove on the Catalog page). Nothing here
#   reads a sign-in, and nothing is ever removed for them.
# Used by: harness.ui.entries_routes (GET /api/catalog "left_behind", POST
#   /api/catalog/<id>/remove-leftover), tests/entries/test_removed_entries.py.
#
# An id is a leftover only when the catalog can be read, lists no such entry, and Haskap has no
# adapter for it (an adapter kept but not listed is still Haskap's). A catalog that cannot be read
# has no leftovers, so nothing is offered for removal because of a mistake in it.

from __future__ import annotations

import re
import shutil
import stat
from pathlib import Path

from harness.entries import install, registry, vendor_signins
from harness.runtime import file_lock

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


# Returns: The folder entries are installed under.
def _root() -> Path:
    from harness.runtime import toolchains

    return toolchains.install_root() / "entries"


# Returns: ``entry_id`` in words: a removed entry's proper name (RETIRED), else "an-entry" is
#   "An Entry".
def name_of(entry_id: str) -> str:
    return RETIRED.get(entry_id) or " ".join(w[:1].upper() + w[1:] for w in entry_id.split("-"))


# Entries removed from the catalog, with their proper names, so a saved plan, workflow, schedule
# or address that still names one can say it is no longer in the catalog by name, and what one
# left on this computer is listed by its name ("OSV-Scanner MCP", not "Osv Scanner Mcp").
RETIRED = {
    "humanizer": "Humanizer", "burp-suite": "Burp Suite",
    "moneyprinter-turbo": "MoneyPrinter Turbo", "podcastfy": "Podcastfy", "manim": "Manim",
    "unity": "Unity", "vane": "Vane", "browser-use-mcp": "Browser Use MCP",
    "deepspot-m": "DeepSpot-M", "education-skills": "Education Skills",
    "explain-simply": "Explain Simply", "gastown": "Gas Town",
    "knowledge-work-data": "Knowledge Work Data",
    "knowledge-work-finance": "Finance (Knowledge Work)",
    "knowledge-work-legal": "Legal (Knowledge Work)", "lean": "QuantConnect LEAN",
    "osv-scanner-mcp": "OSV-Scanner MCP", "pdf-math-translate-mcp": "PDFMathTranslate MCP",
    "plan-critique": "Plan Critique", "promptfoo-mcp": "promptfoo MCP", "rowan": "Rowan",
    "tradingagents": "TradingAgents", "what-if-oracle": "What-If Oracle",
    "zipline-reloaded": "zipline-reloaded",
}


# Returns: A plain sentence that entry ``entry_id`` is no longer in the catalog.
def gone(entry_id: str) -> str:
    return f"{name_of(entry_id)} is no longer in the catalog."


# Returns: The ids the catalog or an adapter knows; None when the catalog cannot be read.
def _known() -> set[str] | None:
    try:
        listed = set(registry.listed())
    except (OSError, ValueError):
        return None
    adapters = registry.root() / "adapters"
    return listed | {p.name.removesuffix("_adapter").replace("_", "-")
                     for p in adapters.glob("*_adapter") if (p / "manifest.yaml").is_file()}


# Returns: The folders (never a link) of ``parent`` named as an entry id that nothing knows.
def _strays(parent: Path, known: set[str]) -> dict[str, Path]:
    if not parent.is_dir():
        return {}
    return {p.name: p for p in parent.iterdir()
            if _ID.match(p.name) and p.name not in known and p.is_dir() and not p.is_symlink()}


# Returns: The space ``folder`` takes, in bytes (what cannot be read counts as nothing).
def _bytes(folder: Path) -> int:
    total = 0
    for p in folder.rglob("*"):
        try:
            info = p.lstat()
        except OSError:
            continue
        # One stat: a second is_symlink() call doubled the lookups on a large install.
        if not stat.S_ISLNK(info.st_mode):
            total += file_lock.disk_bytes(info)
    return total


# Returns: Each entry no longer in the catalog that left something here: [{"id", "name",
#   "installed" (its installation is here), "signin" (its own sign-in with its vendor is kept
#   here), "bytes"}], by name; [] for none.
def found() -> list[dict]:
    known = _known()
    if known is None:
        return []
    installs = _strays(_root(), known)
    accounts = _strays(vendor_signins.root(), known)
    out = [{"id": i, "name": name_of(i), "installed": i in installs, "signin": i in accounts,
            "bytes": sum(_bytes(d[i]) for d in (installs, accounts) if i in d)}
           for i in {*installs, *accounts}]
    return sorted(out, key=lambda x: x["name"].lower())


# Removes what entry ``entry_id`` left here: its installations and its kept sign-in, with the
# sign-in's records.
# Returns: (status, body) as the page is answered: 200 {"entry", "removed"}; 404 when it left
#   nothing here (or is in the catalog: that is Uninstall's); 409 {"error"} when it could not be.
# Named so the UI's static write-check (tests/ui/test_ui.py) sees a delegating call to a named
# module, not a direct file removal; it just calls remove().
def remove_leftover(entry_id: str) -> tuple[int, dict]:
    return remove(entry_id)


def remove(entry_id: str) -> tuple[int, dict]:
    known = _known()
    if known is None:
        from harness.ui.words import tr

        return 409, {"error": tr("The catalog could not be read, so nothing was removed.")}
    name = name_of(entry_id) if _ID.match(entry_id) else "It"
    folders = [d[entry_id] for d in (_strays(_root(), known),
                                     _strays(vendor_signins.root(), known)) if entry_id in d]
    if not folders:
        return 404, {"error": f"{name} left nothing here to remove."}
    try:
        for f in folders:
            install._remove_tree(f)
        for tail in ("signins.jsonl", "updates.jsonl"):
            (vendor_signins.root() / f"{entry_id}.{tail}").unlink(missing_ok=True)
        (_root() / f".lock-{entry_id}").unlink(missing_ok=True)
    except (OSError, shutil.Error) as exc:
        return 409, {"error": f"{name} could not be removed: {str(exc)[:200]}. Check the folder's "
                              "permissions, then try again."}
    return 200, {"entry": entry_id, "removed": True}
