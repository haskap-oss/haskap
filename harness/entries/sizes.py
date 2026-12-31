# harness/entries/sizes.py
# Purpose: How much disk space each catalog entry takes once installed: the estimates kept in
#   config/entry-sizes.json (measured from installed copies, with the date they were measured),
#   in words ("about 2.1 GB"), measuring an installation on this computer, and whether this
#   computer has room for one before it is installed.
# Used by: harness.entries.install_queue (the room check), harness.setup_cli (`./setup.sh
#   install entry:<id>` and entries:all), harness.ui.entries_routes (the Catalog's cards),
#   harness.haskap_agents.catalog_view (what Haskap knows), scripts/entry_sizes.py (which writes
#   the estimates), tests/entries/test_install_queue.py.
#
# An entry takes: its installation (toolchains/entries/<id>/<pin>/, or the pinned binary's
# folder), its pinned source (catalog_upstream/<id>/, fetched when it is installed) and its
# pinned container images (toolchains/images/<digest>/). A file linked from two of them (a data
# file kept once in the shared data store) is counted once. An entry not installed where the
# estimates were measured is estimated from an earlier pin of it there when one is, else its
# size is unknown, and said so: its lockfile pins hashes, not sizes. An entry that makes
# embeddings (network.embeddings) installs Haskap's embedding model with it when it is not here
# yet: its estimate then counts the model too (embedding_bytes), so its install's progress moves
# through that download and its size is said truly.

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from harness.paths import harness_root
from harness.runtime import file_lock, once
from harness.runtime.language import kept
from harness.ui.words import saying

# The estimates, written by scripts/entry_sizes.py.
DATA = harness_root() / "config" / "entry-sizes.json"
# The space an installation needs beyond its size while it is made: its downloads and caches
# (removed afterwards), as a share of its size, and at least this much free besides.
WORKING_SHARE = 0.25
MARGIN = 1 << 30
# What an installation of unknown size is let start with: this much free.
UNKNOWN_NEEDS = 4 << 30

_cache: dict = {"mtime": None, "data": {}}


# Returns: The estimates file as data ({"measured", "entries": {id: {...}}}), read again when it
#   changed; {} when it is missing or cannot be read.
def data(path: Path | None = None) -> dict:
    p = Path(path or DATA)
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    if path is None and _cache["mtime"] == mtime:
        return _cache["data"]
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = {}
    got = got if isinstance(got, dict) else {}
    if path is None:
        _cache.update(mtime=mtime, data=got)
    return got


# Returns: ``n`` bytes in words, rounded as a person reads a size: "about 2.1 GB",
#   "about 340 MB", "under 1 MB"; its English, keeping its saying (language.kept), so a
#   sentence it is part of (room_problem) is said in the person's language on the page.
def words(n: int | None) -> str:
    if n is None:
        return ""
    if n < 1_000_000:
        return kept(saying("under 1 MB"))
    if n < 1_000_000_000:
        return kept(saying("about {n} MB", n=f"{round(n / 1_000_000):,}"))
    gb = n / 1_000_000_000
    return kept(saying("about {n} GB", n=f"{gb:.1f}" if gb < 100 else f"{round(gb)}"))


# Returns: ``n`` bytes exactly enough for a refusal: "1.24 GB", "512 MB".
def amount(n: int) -> str:
    return f"{n / 1_000_000_000:.2f} GB" if n >= 1_000_000_000 else f"{round(n / 1_000_000)} MB"


# Returns: Entry ``entry_id``'s size as the Catalog and Haskap say it: {"bytes" (None when not
#   known), "words" ("about 2.1 GB", or "" when not known), "known", "measured" (the date),
#   "basis" ("measured": an installed copy; "earlier-pin": an earlier pin of it; "unknown"),
#   "why" (when it is not known), "frees" (what uninstalling its installation frees, in
#   words: its installation's part when measured, else its whole size; "" when not known)};
#   its words and why are their English, keeping their saying (language.kept), which the page
#   shows in the person's language (shown()).
#   The vendor programs it needs (manifest pack.requires: Google's Android SDK) are counted in;
#   ``here``: without those installed on this computer already, which Install does not fetch.
# (model: whether Haskap's embedding model, when it comes with the entry, is counted: False for a
#   size that installs it as a part of its own, harness.setup_sizes.)
def estimate(entry_id: str, here: bool = False, model: bool = True) -> dict:
    d = data()
    rows = d.get("entries") or {}
    row = rows.get(entry_id) or {}
    needs = _requirements(entry_id)
    if needs:
        row = _with(row, [rows.get(e.id) or {} for e in needs
                          if not (here and _is_here(e))])

    def count(v):
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 \
            else None

    n, own = count(row.get("bytes")), count(row.get("install"))
    if n is not None and model:
        n += embedding_bytes(entry_id)
    out = {"bytes": n, "words": words(n), "known": n is not None,
           "measured": str(d.get("measured") or ""), "basis": str(row.get("basis") or "unknown"),
           "frees": words(own if own else n)}
    if n is None:
        out["why"] = str(row.get("why") or "") or kept(saying("Its size has not been measured "
                                                             "yet."))
    # Its GPU environments (install.environments with gpu: nvidia), installed only on a
    # computer with an NVIDIA GPU: their size beside the size above ("gpu_bytes", "gpu_words"),
    # and whether this computer would get them ("gpu_here", counted in by ``needed``).
    gpu = count(row.get("gpu"))
    if gpu:
        out.update(gpu_bytes=gpu, gpu_words=words(gpu), gpu_here=_nvidia_here())
    # Its appliance's images (sandbox.appliance: ARTEX), which the machine it runs on pulls into
    # its own Docker: beside the size above, never counted in it, as this computer gets none.
    machine = count(row.get("machine"))
    if machine:
        out.update(machine_bytes=machine, machine_words=words(machine))
    return out


# Returns: An estimate (estimate()) as the page shows it: its words, why, GPU and machine words in the
#   person's language (harness.runtime.language.shown); anything else (None) as it is.
def shown(est):
    from harness.runtime import language

    if not isinstance(est, dict):
        return est
    return {k: language.shown(v) if k in ("words", "frees", "why", "gpu_words",
                                              "machine_words") else v
            for k, v in est.items()}


# Returns: Whether this computer has an NVIDIA GPU (harness.entries.install.nvidia_here).
def _nvidia_here() -> bool:
    from harness.entries import install

    try:
        return once.of(install.nvidia_here)
    except OSError:
        return False


# Returns: The vendor programs entry ``entry_id`` needs (its manifest's pack.requires).
# Returns: The bytes Haskap's embedding model takes (its pinned files, and about 800 MB for its
#   PyTorch), when entry ``entry_id`` makes embeddings (network.embeddings) and the model is not
#   installed yet and can be here; else 0.
def embedding_bytes(entry_id: str) -> int:
    from harness.entries import registry

    try:
        e = registry.get(entry_id)
        if e is None or not getattr(e.manifest.network, "embeddings", False):
            return 0
        from harness.tool_search import install as ts_install
        from harness.tool_search import runtime as ts_runtime

        if ts_runtime.find() is not None or ts_runtime.preflight()["state"] == "unavailable":
            return 0
        decl = ts_runtime.declared()
        return sum(f[2] for f in ts_install.wanted(decl)) + ENGINE_BYTES if decl else 0
    except Exception:  # noqa: BLE001 - an estimate without it, as before
        return 0


# About how much the embedding model's runtime (PyTorch for the CPU and its packages) takes, as
# harness.tool_search.install says it.
ENGINE_BYTES = 800 << 20


def _requirements(entry_id: str) -> tuple:
    from harness.entries import install, registry

    try:
        e = registry.get(entry_id)
        return install.requirements(e) if e is not None else ()
    except ValueError:
        return ()


def _is_here(entry) -> bool:
    from harness.entries import install

    try:
        return once.about(install.own_installed, entry) is not None
    except Exception:  # noqa: BLE001 - an installation that cannot be read is not here
        return False


# Returns: Estimate ``row`` with the estimates ``more`` counted in, unknown when one of them is.
def _with(row: dict, more: list[dict]) -> dict:
    out = dict(row)
    for r in more:
        for k in ("bytes", "install"):
            a, b = out.get(k), r.get(k)
            out[k] = a + b if isinstance(a, int) and isinstance(b, int) else None
        if out["bytes"] is None:
            out["why"] = str(r.get("why") or out.get("why") or "")
    return out


# Returns: The disk space files under ``paths`` take (allocated blocks), each file counted once
#   however many of the paths, or links within them, reach it. Links are not followed.
def usage(paths) -> int:
    seen: set[tuple[int, int]] = set()
    total = 0
    stack = [Path(p) for p in paths]
    while stack:
        p = stack.pop()
        try:
            st = p.lstat()
        except OSError:
            continue
        key = (st.st_dev, st.st_ino)
        if key in seen:
            continue
        seen.add(key)
        total += file_lock.disk_bytes(st)
        if os.path.isdir(p) and not os.path.islink(p):
            try:
                with os.scandir(p) as it:
                    stack.extend(Path(e.path) for e in it)
            except OSError:
                continue
    return total


# Returns: The folders entry ``entry`` takes on this computer, by part: {"install": [...],
#   "source": [...], "images": [...], "gpu": [...] (its GPU environments, when installed)}, each only when it is there as pinned (an image not pulled,
#   an installation not made, are left out).
def parts(entry) -> dict[str, list[Path]]:
    from harness.entries import install, upstream
    from harness.runtime import container

    m = entry.manifest
    out: dict[str, list[Path]] = {"install": [], "source": [], "images": [], "gpu": []}
    try:
        here = install.own_installed(entry)
    except Exception:  # noqa: BLE001 - an installation that cannot be read is not counted
        here = None
    if here is not None and m.install.method != "none":
        # Its GPU environments (installed only with an NVIDIA GPU) apart, as "gpu", so its size
        # without them is the one every computer gets.
        gpu = [g for n in install.gpu_environments(entry)
               if (g := install.gpu_environment_ready(entry, Path(here), n)) is not None]
        if gpu:
            envs = Path(here) / install.ENVS
            out["install"] += [c for c in sorted(Path(here).iterdir()) if c != envs]
            out["install"] += [c for c in sorted(envs.iterdir()) if c not in gpu]
            out["gpu"] = gpu
        else:
            out["install"].append(Path(here))
    if entry.source_dir is not None and Path(entry.source_dir).is_dir() \
            and not upstream.missing_source(entry.source_dir):
        out["source"].append(Path(entry.source_dir))
    for img in images_of(m):
        pin = container.pin_of(img)
        if container.installed(pin) is not None:
            out["images"].append(container.image_dir(pin))
    if "container-daemon" in (*m.sandbox.needs, *getattr(m.sandbox, "optional_needs", ())):
        # The images it built or pulled on its container daemon, in its own image store
        # (harness.entries.broker._daemon_for: AI-Scientist-v3's agent image), once it has one.
        from harness import paths

        store = paths.data_dir() / "container-storage" / entry.id
        if store.is_dir():
            out["images"].append(store)
    return out


# Returns: The pinned container images manifest ``m`` names (its sandbox image, the images its
#   container engine starts, its service stack's).
def images_of(m) -> list:
    s = m.sandbox
    out = [s.image] if s.image is not None else []
    out += list(s.engine_images)
    if s.stack is not None:
        out += list(s.stack.images)
    return out


# Returns: What ``entry`` takes on this computer: {"bytes", "install", "source", "images"}, each
#   part on its own and the whole with a file shared between parts counted once.
def measure(entry) -> dict:
    p = parts(entry)
    return {"bytes": usage([x for v in p.values() for x in v]),
            **{k: usage(v) for k, v in p.items()}}


# Returns: This computer's free disk space where entries are installed (the toolchains' root,
#   or the nearest folder above it that exists), in bytes.
def free_space() -> int:
    from harness.runtime import toolchains

    p = Path(toolchains.install_root())
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


# Returns: The free space installing entries ``ids`` needs, all together: each one's size with
#   room for its downloads and caches (WORKING_SHARE), plus MARGIN; an entry of unknown size
#   counts as UNKNOWN_NEEDS.
def needed(ids) -> int:
    total = 0
    for i in ids:
        est = estimate(i, here=True)
        n = est["bytes"]
        if n is not None and est.get("gpu_here"):
            # Its GPU environments, which this computer's NVIDIA GPU gets installed too.
            n += est["gpu_bytes"]
        total += UNKNOWN_NEEDS if n is None else int(n * (1 + WORKING_SHARE))
    return total + MARGIN


# Returns: Why this computer has no room to install entries ``ids`` (``names``: their names, in
#   the same order, for the message), in plain words with the numbers; "" when it has room.
#   ``ahead``: entries waiting to be installed before them, whose space is counted first.
def room_problem(ids, names=None, ahead=()) -> str:
    ids = list(ids)
    names = list(names or ids)
    try:
        free = free_space()
    except OSError:
        return ""
    need = needed([*ahead, *ids])
    if free >= need:
        return ""
    sizes = [estimate(i, here=True) for i in ids]
    what = None
    for n, s in zip(names, sizes):
        one = saying("{name} ({size})", name=n, size=s["words"] or saying("size not known"))
        what = one if what is None else saying("{a}, {b}", a=what, b=one)
    v = {"what": what, "need": amount(need), "free": amount(free)}
    # (Its English, keeping its saying: the page says it in the person's language.)
    if not ahead:
        return kept(saying("Not enough free disk space to install {what}: it needs {need} free "
                           "(its size, room to unpack, and 1 GB to spare), and this computer has "
                           "{free} free. Free some space, then try again.", **v))
    if len(ahead) == 1:
        return kept(saying("Not enough free disk space to install {what}: it needs {need} free, "
                           "with the 1 entry waiting before it (its size, room to unpack, and 1 "
                           "GB to spare), and this computer has {free} free. Free some space, "
                           "then try again.", **v))
    return kept(saying("Not enough free disk space to install {what}: it needs {need} free, with "
                       "the {n} entries waiting before it (its size, room to unpack, and 1 GB to "
                       "spare), and this computer has {free} free. Free some space, then try "
                       "again.", n=len(ahead), **v))
