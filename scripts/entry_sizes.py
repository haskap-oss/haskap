# scripts/entry_sizes.py
# Purpose: Writes config/entry-sizes.json, each catalog entry's size once installed, measured from
#   the copies installed on this computer, with the day it was measured; the Catalog says it on an
#   entry's card ("Not installed · about 2.1 GB") and Haskap when it asks to install one.
# Used by: a person or a release step, by hand, on a computer with the entries installed:
#   `python scripts/entry_sizes.py` (`--keep` keeps an earlier estimate of an entry not installed
#   here). Read by harness.entries.sizes.
#
# An installed entry is measured as harness.entries.sizes.measure counts it: its installation,
# its pinned source and its pinned container images, a file shared between them counted once. An
# entry not installed here is measured from an earlier pin of it here (the newest), when one is;
# else, with --keep, its earlier estimate is kept; else its size is unknown and the file says why
# (its lockfile pins hashes, not sizes, and its image's size is known only once it is pulled).
# A vendor program entries need (adapters/index.yaml requirements) has a row of its own, counted
# in with each entry that needs it (sizes.estimate).
# Nothing is downloaded. The output is sorted, so a refresh's diff shows only what changed.

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.entries import install, registry, sizes

NOTE = ("Each catalog entry's disk space once installed (its installation, its pinned source and "
        "its pinned container images, a shared file counted once), measured from the copies "
        "installed on the computer this was made on, on the day it says. Written by "
        "scripts/entry_sizes.py; read by harness.entries.sizes.")


# Returns: The newest earlier installation of ``entry`` on this computer (a folder of
#   toolchains/entries/<id>/ with an installation's marker), or None.
def earlier_pin(entry) -> Path | None:
    folder = install.install_dir(entry).parent
    try:
        found = [p for p in folder.iterdir()
                 if p.is_dir() and not p.name.startswith("tmp") and (p / install.MARKER).is_file()]
    except OSError:
        return None
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


# Returns: Entry ``entry``'s row of the estimates, as measured on this computer now.
def row(entry) -> dict:
    m = entry.manifest
    here = install.own_installed(entry)
    if here is not None:
        got = sizes.measure(entry)
        images = sizes.images_of(m)
        out = {"bytes": got["bytes"] - got["gpu"], "basis": "measured",
               "install": got["install"], "source": got["source"], "images": got["images"],
               "pin": Path(here).name if m.install.method != "none" else m.upstream.commit[:12]}
        if got["gpu"]:
            # Its GPU environments (installed only with an NVIDIA GPU), apart.
            out["gpu"] = got["gpu"]
        if images and not got["images"]:
            out["note"] = "its container images were not pulled here, so they are not counted"
        return out
    older = earlier_pin(entry)
    if older is not None:
        p = sizes.parts(entry)
        whole = sizes.usage([older, *p["source"], *p["images"]])
        return {"bytes": whole, "basis": "earlier-pin", "install": sizes.usage([older]),
                "source": sizes.usage(p["source"]), "images": sizes.usage(p["images"]),
                "pin": older.name,
                "note": f"measured from an earlier pin of it ({older.name}); this pin is "
                        f"{install.install_dir(entry).name}"}
    how = {"pip-venv": "its lockfile pins each package's hash, not its size",
           "npm-ci": "its lockfile pins each package's hash, not its size",
           "release": "its pinned downloads give no unpacked size",
           "binary": "its pinned program is not installed here",
           "none": "its pinned source is not fetched here"}.get(m.install.method, "")
    if sizes.images_of(m):
        how += ", and its container image's size is known only once it is pulled"
    return {"bytes": None, "basis": "unknown",
            "why": f"It is not installed on the computer its size was measured on, and {how}."}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--keep", action="store_true",
                    help="keep the earlier estimate of an entry not installed here")
    ap.add_argument("--out", type=Path, default=sizes.DATA)
    args = ap.parse_args(argv)
    before = (sizes.data(args.out).get("entries") or {}) if args.keep else {}
    today = dt.datetime.now(dt.UTC).date().isoformat()
    rows: dict[str, dict] = {}
    vendors = [registry.requirement(i) for i in registry.required()]
    for e in [*registry.entries().values(), *vendors]:
        r = row(e)
        if install.gpu_environments(e) and "gpu" not in r \
                and (sizes.data(args.out).get("entries") or {}).get(e.id, {}).get("gpu"):
            # Its GPU environments' size, measured on a computer with an NVIDIA GPU, is kept
            # where this one has none to measure.
            r["gpu"] = sizes.data(args.out)["entries"][e.id]["gpu"]
        if r["basis"] == "unknown" and before.get(e.id, {}).get("bytes") is not None:
            r = {**before[e.id], "note": "kept from an earlier measurement"}
        else:
            r["measured"] = today
        rows[e.id] = r
        print(f"{e.id}: {sizes.words(r['bytes']) or 'unknown'} ({r['basis']})")
    doc = {"format": 1, "measured": today, "note": NOTE,
           "total_bytes": sum(r["bytes"] or 0 for r in rows.values()),
           "entries": dict(sorted(rows.items()))}
    args.out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    known = sum(1 for r in rows.values() if r["bytes"] is not None)
    print(f"Wrote {args.out}: {known} of {len(rows)} entries measured, "
          f"{sizes.words(doc['total_bytes'])} in all.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
