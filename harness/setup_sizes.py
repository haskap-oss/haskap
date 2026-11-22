# harness/setup_sizes.py
# Purpose: The three install sizes the desktop app's first start offers (and ./setup.sh --size
#   installs): Light, Medium and Full; which parts and catalog entries each installs, and how
#   much disk space each takes, from Haskap's own size data (harness.entries.sizes) and the
#   popularity order setup already uses (harness.entries.stars).
# Used by: harness.setup_cli (`harness setup run --size`), scripts/install_sizes.py (which
#   writes config/install_sizes.json, read by ./setup.sh check and the desktop app before
#   Haskap's Python exists), tests/installation/test_setup_sizes.py.
#
#   light   Haskap and its sandbox, the model clients (Codex, Claude Code, the Kimi Code CLI, the
#           GitHub Copilot CLI and what they run on: Node, pnpm) and the TOP most popular catalog
#           entries (stars.order, first TOP). The document readers, CAD, the writing tools and
#           tool search are installed the first time a task needs them.
#   medium  Light, the popular entries (stars.defaults, what setup installs by default), the
#           document readers and tool search's model. The default.
#   full    Medium, every catalog entry, the CAD tools and the writing tools (offline LaTeX,
#           Graphviz, Mermaid).
#
# A size only adds: what is installed already is kept, whatever size is chosen.

from __future__ import annotations

from harness.paths import harness_root

SIZES = ("light", "medium", "full")
DEFAULT = "medium"
NAMES = {"light": "Light", "medium": "Medium", "full": "Full"}
# How many of the most popular entries Light installs.
TOP = 10
# The generated file ./setup.sh and the desktop app read (scripts/install_sizes.py).
DATA = harness_root() / "config" / "install_sizes.json"

# The parts of an installation, in the order setup installs them: (id, words, the components
# harness.install installs for it). "haskap" is ./setup.sh's own (uv, Python, .venv); "entries"
# is the catalog entries of the size.
PARTS = (
    ("haskap", "Haskap and its Python environment", ()),
    ("clients", "Model clients (Codex, Claude Code, Kimi Code CLI, Copilot CLI)",
     ("node", "codex", "kimi-code", "claude-code", "pnpm", "copilot")),
    ("documents", "Document readers", ("documents",)),
    ("tool-search", "Tool search model", ("tool-search",)),
    ("cad", "CAD tools", ("cad",)),
    ("writing", "Offline LaTeX, Graphviz and Mermaid", ("writing",)),
    ("entries", "Catalog entries", ()),
)
SIZE_PARTS = {
    "light": ("haskap", "clients", "entries"),
    "medium": ("haskap", "clients", "documents", "tool-search", "entries"),
    "full": ("haskap", "clients", "documents", "tool-search", "cad", "writing", "entries"),
}
# Google Chrome is a system package (apt, with sudo): installed with the model clients from a
# terminal (./setup.sh --size), never by the desktop app, which has no sudo; outside the data
# root, so it is not counted in a size.
SUDO_COMPONENTS = ("chrome",)

# Each part's disk space once installed, measured on 2026-11-22 from an installation made by
# ./setup.sh (du of each folder in the toolchains root; harness.entries.sizes measures only the
# catalog's entries): haskap: the pinned uv, uv's Python and .venv with the OpenHands SDK;
# clients: Node, Codex, Claude Code, the GitHub Copilot CLI, the Kimi Code CLI and pnpm.
COMPONENTS_MEASURED = "2026-11-22"
PART_BYTES = {
    "haskap": 48_340_992 + 113_602_560 + 761_339_904 + 6_062_080,
    "clients": 217_473_024 + 444_108_800 + 373_055_488 + 218_345_472 + 57_745_408 + 23_879_680,
    "documents": 3_428_352,
    "tool-search": 2_048_188_416,
    "cad": 930_971_648,
    "writing": 580_374_528,
}

NOTE = ("The install sizes the desktop app's first start offers and ./setup.sh --size installs: "
        "each size's parts and catalog entries and their disk space, from "
        "harness.entries.sizes (entries) and harness.setup_sizes.PART_BYTES (the rest). Written "
        "by scripts/install_sizes.py; read by ./setup.sh check and the desktop app before "
        "Haskap's Python environment exists.")


# Errors: ValueError when ``size`` is not one of SIZES.
def _check(size: str) -> str:
    if size not in SIZES:
        raise ValueError(f"{size!r} is not an install size: one of {', '.join(SIZES)}")
    return size


# Returns: The catalog entry ids size ``size`` installs, most popular first for Light, else in
#   the catalog's order. ``listed``: the catalog ({id: Entry}, default registry.entries()).
def entry_ids(size: str, listed: dict | None = None) -> list[str]:
    from harness.entries import registry, stars

    _check(size)
    listed = registry.entries() if listed is None else listed
    ids = list(listed)
    top = stars.order(ids)[:TOP]
    if size == "light":
        return top
    if size == "medium":
        keep = set(top) | set(stars.defaults(listed))
        return [i for i in ids if i in keep]
    return ids


# Returns: The harness.install component ids size ``size`` installs (Light's model clients, and
#   Medium's and Full's further parts), with SUDO_COMPONENTS unless ``sudo`` is False.
def components(size: str, *, sudo: bool = True) -> list[str]:
    _check(size)
    by_id = {p[0]: p[2] for p in PARTS}
    out = [c for part in SIZE_PARTS[size] for c in by_id[part]]
    return out + (list(SUDO_COMPONENTS) if sudo else [])


# Returns: The part id that installs component ``cid`` ("clients" for Google Chrome), or None.
def part_of(cid: str) -> str | None:
    if cid in SUDO_COMPONENTS:
        return "clients"
    return next((p[0] for p in PARTS if cid in p[2]), None)


# Returns: Size ``size``'s parts in install order: [{"id", "name", "bytes"}], the entries' part
#   named with how many ("Catalog entries (49)") and counting the entries' known sizes.
def parts(size: str, listed: dict | None = None) -> list[dict]:
    from harness.entries import sizes

    ids = entry_ids(size, listed)
    out = []
    for pid, name, _ in PARTS:
        if pid not in SIZE_PARTS[size]:
            continue
        if pid == "entries":
            out.append({"id": pid, "name": f"{name} ({len(ids)})",
                        "bytes": sum(sizes.estimate(i)["bytes"] or 0 for i in ids)})
        else:
            out.append({"id": pid, "name": name, "bytes": PART_BYTES[pid]})
    return out


# Returns: What size ``size`` takes and needs: {"bytes": its parts' sizes, "needs_bytes": the
#   free space installing it needs (its size, room to unpack the largest single item
#   (harness.entries.sizes.WORKING_SHARE: downloads and caches are removed after each one) and
#   harness.entries.sizes.MARGIN), "unknown_entries": how many of its entries have no size yet
#   (not counted)}.
def totals(size: str, listed: dict | None = None) -> dict:
    from harness.entries import sizes

    ids = entry_ids(size, listed)
    entry_bytes = [sizes.estimate(i)["bytes"] for i in ids]
    known = [n for n in entry_bytes if n is not None]
    rest = [PART_BYTES[p] for p in SIZE_PARTS[size] if p != "entries"]
    total = sum(known) + sum(rest)
    largest = max([*known, *rest], default=0)
    return {"bytes": total, "needs_bytes": int(total + largest * sizes.WORKING_SHARE) + sizes.MARGIN,
            "unknown_entries": len(entry_bytes) - len(known)}


# Returns: config/install_sizes.json's content as Haskap computes it now: for each size its
#   name, whether it is the default, its parts, its entries ({"id", "name", "area"}: "non-free"
#   entries are labelled where they are listed), its totals; and "min_needs_bytes", the space the
#   smallest size needs (./setup.sh check's free-space line).
def build(listed: dict | None = None) -> dict:
    from harness.entries import areas, registry
    from harness.entries import sizes as entry_sizes

    listed = registry.entries() if listed is None else listed
    out: dict = {"format": 1, "note": NOTE,
                 "measured": {"entries": str(entry_sizes.data().get("measured") or ""),
                              "parts": COMPONENTS_MEASURED},
                 "default": DEFAULT, "sizes": {}}
    for size in SIZES:
        ids = entry_ids(size, listed)
        out["sizes"][size] = {
            "name": NAMES[size], "default": size == DEFAULT, **totals(size, listed),
            "parts": parts(size, listed),
            "components": components(size, sudo=False),
            "entries": [{"id": i, "name": listed[i].manifest.name,
                         "area": areas.area(listed[i].manifest)} for i in ids],
        }
    out["min_needs_bytes"] = min(s["needs_bytes"] for s in out["sizes"].values())
    return out
