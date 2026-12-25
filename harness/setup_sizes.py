# harness/setup_sizes.py
# Purpose: The three install sizes the desktop app's first start offers (and ./setup.sh --size
#   installs): Light, Medium and Full; which parts and catalog entries each installs, and how
#   much disk space each takes, from Haskap's own size data (harness.entries.sizes) and the
#   hand-picked tiers in config/install-tiers.yaml.
# Used by: harness.setup_cli (`harness setup run --size`), scripts/install_sizes.py (which
#   writes config/install_sizes.json, read by ./setup.sh check and the desktop app before
#   Haskap's Python exists), tests/installation/test_setup_sizes.py.
#
#   light   Haskap and its sandbox, the model clients (Codex, Claude Code, the Kimi Code CLI, the
#           GitHub Copilot CLI, Antigravity CLI and what they run on: Node), the catalog entries hand-picked
#           for Light in config/install-tiers.yaml (a first taste across the catalog's shelves,
#           each running on a model connection alone), and voice input: the speech engine with
#           the lightest pinned model, and the map of the person's machines. The document
#           readers are installed the first time a task needs them.
#   medium  Light, the entries hand-picked for Medium (the everyday workhorses across every
#           shelf), the document readers and tool search's model. The default.
#   full    Medium and every catalog entry.
#
# The tiers are curated, not ranked by stars: a new catalog entry ships in Full only until it is
# added to config/install-tiers.yaml by hand (stars now only order a shelf for display). Every
# size still installs each catalog entry Haskap's own agents need, as those agents declare them
# (harness.haskap_agents.agent_entries): the entries they run or are hosted by, and the pinned
# source of a pack whose skill one of them is given when its whole installation is not needed
# (``sources``). The default installation, without --size (``popular``), installs Medium's.
#
# A size only adds: what is installed already is kept, whatever size is chosen.

from __future__ import annotations

from functools import cache

from harness.paths import harness_root

SIZES = ("light", "medium", "full")
DEFAULT = "medium"
NAMES = {"light": "Light", "medium": "Medium", "full": "Full"}
# The hand-picked tiers (config/install-tiers.yaml): `light` in full, `medium` what it adds.
TIERS = harness_root() / "config" / "install-tiers.yaml"
# The generated file ./setup.sh and the desktop app read (scripts/install_sizes.py).
DATA = harness_root() / "config" / "install_sizes.json"

# The parts of an installation, in the order setup installs them: (id, words, the components
# harness.install installs for it). "haskap" is ./setup.sh's own (uv, Python, .venv); "entries"
# is the catalog entries of the size.
PARTS = (
    ("haskap", "Haskap and its Python environment", ()),
    ("clients", "Model clients (Codex, Claude Code, Kimi Code CLI, Copilot CLI, Antigravity CLI)",
     ("node", "codex", "kimi-code", "claude-code", "copilot", "antigravity")),
    ("documents", "Document readers", ("documents",)),
    ("tool-search", "Tool search model", ("tool-search",)),
    ("machine-map", "Map of your machines", ("machine-map",)),
    ("voice", "Voice input", ("voice",)),
    ("entries", "Catalog entries", ()),
)
# (Light installs the tool search model too: its GPT Researcher makes embeddings with it, so it
# is installed, counted and shown as a part of its own rather than in the middle of an entry.)
SIZE_PARTS = {
    "light": ("haskap", "clients", "tool-search", "machine-map", "voice", "entries"),
    "medium": ("haskap", "clients", "documents", "tool-search", "machine-map", "voice",
               "entries"),
    "full": ("haskap", "clients", "documents", "tool-search", "machine-map", "voice", "entries"),
}
# Google Chrome is a system package (apt, with sudo): installed with the model clients from a
# terminal (./setup.sh --size), never by the desktop app, which has no sudo; outside the data
# root, so it is not counted in a size.
SUDO_COMPONENTS = ("chrome",)

# Each part's disk space once installed, measured on 2026-11-22 from an installation made by
# ./setup.sh (du of each folder in the toolchains root; harness.entries.sizes measures only the
# catalog's entries): haskap: the pinned uv, uv's Python and .venv (measured again 2026-12-10,
# fresh from requirements.lock as ./setup.sh installs it, once the OpenHands SDK and the
# packages only it needed had left it; then 169,757,719 bytes less, measured 2026-12-11 as the
# difference of two fresh environments made from the lock before and after Playwright (the
# Python package and its bundled Node, 161 MB, nothing in harness/ imports it) and greenlet left it;
# then 47,255,552 bytes less, measured 2026-12-13 as du of the development packages
# (ruff, grpcio, google-auth, pyasn1 and pyasn1-modules) that left requirements.lock for
# requirements-dev.lock, which only developing Haskap installs);
# clients: Node, Codex, Claude Code (its pin 2.1.332, measured 2026-12-02), the GitHub Copilot
# CLI (its pin 1.0.119, measured 2026-12-02), the Kimi Code CLI and the Antigravity CLI (its pin
# 1.6.1, measured 2026-12-21: du of its unpacked folder, the one program).
COMPONENTS_MEASURED = "2026-11-22"
# The computer whose voice wheels config/install_sizes.json counts in the Experiments' size
# (harness.voice.speech.here()), so that the file is the same wherever it is written.
REFERENCE = "linux-x86_64"
PART_BYTES = {
    "haskap": 48_340_992 + 113_602_560 + (571_211_776 - 169_757_719 - 47_255_552) + 6_062_080,
    "clients": 240_373_760 + 444_108_800 + 402_358_272 + 236_023_808 + 57_745_408 + 369_967_104,
    "documents": 3_428_352,
    "tool-search": 2_048_188_416,
    # (Measured 2026-12-24: du of the installed folder, harness.machines.map_app.)
    "machine-map": 13_709_312,
}

# Returns: The disk space part ``pid`` takes: PART_BYTES, and for voice input its engine and check
#   clip as measured (harness.voice.runtime.ENGINE_BYTES) with the lightest pinned model's files
#   (what a fresh computer gets, whatever is installed here).
def part_bytes(pid: str) -> int:
    if pid != "voice":
        return PART_BYTES[pid]
    from harness.voice import runtime

    raw = runtime.section()
    light = runtime.with_default(raw, runtime.lightest(raw))
    return runtime.ENGINE_BYTES + sum(int(f["size"]) for f in light["model"]["files"].values())


NOTE = ("The install sizes the desktop app's first start offers and ./setup.sh --size installs: "
        "each size's parts and catalog entries and their disk space, from "
        "harness.entries.sizes (entries) and harness.setup_sizes.part_bytes (the rest). Written "
        "by scripts/install_sizes.py; read by ./setup.sh check and the desktop app before "
        "Haskap's Python environment exists.")


# Errors: ValueError when ``size`` is not one of SIZES.
def _check(size: str) -> str:
    if size not in SIZES:
        raise ValueError(f"{size!r} is not an install size: one of {', '.join(SIZES)}")
    return size


# Returns: The hand-picked tier lists from config/install-tiers.yaml as {"light": [...],
#   "medium": [...]}: `light` is Light in full, `medium` is what Medium adds on top of Light.
#   Unknown or missing keys read as empty; read once.
@cache
def _tiers() -> dict:
    import yaml

    data = yaml.safe_load(TIERS.read_text(encoding="utf-8")) or {}
    return {"light": list(data.get("light") or []), "medium": list(data.get("medium") or [])}


# Returns: The ids hand-picked for ``size`` (config/install-tiers.yaml), that of a smaller size
#   included: Light its own list, Medium Light's and its additions, in the file's order; [] for
#   Full (every entry, chosen by nothing). Not every id need be a real entry; entry_ids filters.
def chosen(size: str) -> list[str]:
    tiers = _tiers()
    if size == "light":
        return list(tiers["light"])
    if size == "medium":
        return list(dict.fromkeys([*tiers["light"], *tiers["medium"]]))
    return []


# Returns: The catalog entry ids the default installation and `entries:popular` install: the
#   entries of the default size (Medium) and those Haskap's own agents need, in the catalog's
#   order.
def popular(listed: dict) -> list[str]:
    return entry_ids(DEFAULT, listed)


# Returns: The catalog entry ids size ``size`` installs: for Light and Medium the ones hand-picked
#   for it (config/install-tiers.yaml) together with those Haskap's own agents need, in the
#   catalog's order; for Full every entry. ``listed``: the catalog ({id: Entry}, default
#   registry.entries()). An id picked for a tier but no longer in the catalog is skipped.
def entry_ids(size: str, listed: dict | None = None) -> list[str]:
    from harness.entries import registry
    from harness.haskap_agents import agent_entries

    _check(size)
    listed = registry.entries() if listed is None else listed
    if size == "full":
        return list(listed)
    keep = {*chosen(size), *agent_entries.entries(listed)}
    return [i for i in listed if i in keep]


# Returns: The ids among size ``size``'s entries that it installs only because one of Haskap's own
#   agents needs them (not hand-picked for the tier), in its order; [] for Full, which installs
#   every entry.
def for_agents(size: str, listed: dict | None = None) -> list[str]:
    from harness.entries import registry

    listed = registry.entries() if listed is None else listed
    if size == "full":
        return []
    picked = set(chosen(size))
    return [i for i in entry_ids(size, listed) if i not in picked]


# Returns: The ids of the packs whose pinned source alone is fetched where entries ``ids`` are
#   installed: those Haskap's own agents are given a skill of and that are not among ``ids``
#   (an installed entry has its source).
def sources(ids, listed: dict) -> list[str]:
    from harness.haskap_agents import agent_entries

    return [i for i in agent_entries.sources(listed) if i not in set(ids)]


# Returns: The bytes pack ``entry_id``'s pinned source takes (config/entry-sizes.json), or None
#   when not measured.
def source_bytes(entry_id: str) -> int | None:
    from harness.entries import sizes

    n = ((sizes.data().get("entries") or {}).get(entry_id) or {}).get("source")
    return int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0 else None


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
#   named with how many ("Catalog entries (49)") and counting the entries' known sizes and those
#   of the sources fetched alone (``sources``).
def parts(size: str, listed: dict | None = None, *, experiments: bool = False) -> list[dict]:
    from harness.entries import registry, sizes

    listed = registry.entries() if listed is None else listed
    ids = entry_ids(size, listed)
    out = []
    for pid, name, _ in PARTS:
        if pid not in SIZE_PARTS[size]:
            continue
        if pid == "entries":
            out.append({"id": pid, "name": f"{name} ({len(ids)})",
                        # (The embedding model is its own part here: not counted again.)
                        "bytes": sum(sizes.estimate(i, model=False)["bytes"] or 0 for i in ids)
                        + sum(source_bytes(i) or 0 for i in sources(ids, listed))})
        else:
            out.append({"id": pid, "name": name, "bytes": part_bytes(pid)})
    if experiments:
        # The Experiments the person chose too (harness.experiments): installed last.
        out.append(experiments_part())
    return out


# Returns: The Experiments' part ({"id", "name", "bytes"}: what they download in all), which no
#   size installs; the person adds it (harness.experiments). ``where``: the computer whose voice
#   wheels are counted (this one, default).
def experiments_part(where: str | None = None) -> dict:
    from harness import experiments

    return {"id": experiments.ID, "name": experiments.NAME,
            "bytes": experiments.total_bytes(where)}


# Returns: What size ``size`` takes and needs: {"bytes": its parts' sizes, "needs_bytes": the
#   free space installing it needs (its size, room to unpack the largest single item
#   (harness.entries.sizes.WORKING_SHARE: downloads and caches are removed after each one) and
#   harness.entries.sizes.MARGIN), "unknown_entries": how many of its entries have no size yet
#   (not counted)}.
def totals(size: str, listed: dict | None = None) -> dict:
    from harness.entries import registry, sizes

    listed = registry.entries() if listed is None else listed
    ids = entry_ids(size, listed)
    entry_bytes = [sizes.estimate(i, model=False)["bytes"] for i in ids] + [
        source_bytes(i) for i in sources(ids, listed)]
    known = [n for n in entry_bytes if n is not None]
    rest = [part_bytes(p) for p in SIZE_PARTS[size] if p != "entries"]
    total = sum(known) + sum(rest)
    largest = max([*known, *rest], default=0)
    return {"bytes": total, "needs_bytes": int(total + largest * sizes.WORKING_SHARE) + sizes.MARGIN,
            "unknown_entries": len(entry_bytes) - len(known)}


# Returns: config/install_sizes.json's content as Haskap computes it now: for each size its
#   name, whether it is the default, its parts, its entries ({"id", "name", "area"}: "non-free"
#   entries are labelled where they are listed), those of them it has only for Haskap's own agents
#   ("for_agents", their ids), the packs whose source alone it fetches for one ("sources"), its
#   totals; and "min_needs_bytes", the space the smallest size needs (./setup.sh check's
#   free-space line).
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
            "for_agents": for_agents(size, listed),
            "sources": [{"id": i, "name": listed[i].manifest.name}
                        for i in sources(ids, listed)],
        }
    out["min_needs_bytes"] = min(s["needs_bytes"] for s in out["sizes"].values())
    # The Experiments, which the install-size step offers beside any size, counted with
    # REFERENCE's voice wheels whichever computer writes the file (each computer's differ a
    # little in size).
    out["experiments"] = experiments_part(REFERENCE)
    return out
