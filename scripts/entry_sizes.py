# scripts/entry_sizes.py
# Purpose: Writes config/entry-sizes.json, each catalog entry's size once installed, measured from
#   the copies installed on this computer, with the day it was measured; the Catalog says it on an
#   entry's card ("Not installed · about 2.1 GB") and Haskap when it asks to install one.
# Used by: a person or a release step, by hand, on a computer with the entries installed:
#   `python scripts/entry_sizes.py` (`--keep` keeps an earlier estimate of an entry not installed
#   here; `--ids` measures only those named); scripts/join_catalog.py. Read by harness.entries.sizes.
#
# An installed entry is measured as harness.entries.sizes.measure counts it: its installation,
# its pinned source and its pinned container images, a file shared between them counted once. An
# entry not installed here is measured from an earlier pin of it here (the newest), when one is;
# else, with --keep, its earlier estimate is kept; else its size is unknown and the file says why
# (its lockfile pins hashes, not sizes, and its image's size is known only once it is pulled).
# A vendor program entries need (adapters/index.yaml requirements) has a row of its own, counted
# in with each entry that needs it (sizes.estimate).
# An entry whose appliance runs on a machine's own Docker (sandbox.appliance: ARTEX) also gets
# "machine", what its images take there, measured from this computer's Docker when it holds them all
# (else the earlier figure is kept); it is apart from its size, which is what this computer gets.
# Nothing is downloaded. The output is sorted, so a refresh's diff shows only what changed.

from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.entries import install, registry, sizes
from harness.runtime.run_env import subprocess_env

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


# Returns: The bytes the images of ``entry``'s appliance (sandbox.appliance.images, not the
#   optional ones) take in this computer's Docker, a layer several share counted once; None when
#   it has no appliance, or Docker or one of the images is not here.
def machine_bytes(entry) -> int | None:
    appliance = getattr(entry.manifest.sandbox, "appliance", None)
    docker = shutil.which("docker")
    if appliance is None or not appliance.images or docker is None:
        return None

    def ask(*args: str) -> str:
        return subprocess.run([docker, *args], capture_output=True, text=True, check=True,
                              env=subprocess_env(),
                              timeout=60).stdout

    total, seen = 0, set()
    for img in appliance.images:
        ref = f"{img.ref}@{img.digest}"
        try:
            got = json.loads(ask("image", "inspect", ref))[0]
            steps = ask("history", "--no-trunc", "--human=false", "--format", "{{.Size}}", ref)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return None
        layers = got["RootFS"]["Layers"]
        # Newest first, a step that made no layer 0: the rest are the layers' sizes, unpacked.
        made = [int(s) for s in reversed(steps.split()) if int(s)]
        total += int(got["Size"])
        if len(made) == len(layers):
            total -= sum(n for layer, n in zip(layers, made, strict=True) if layer in seen)
        seen.update(layers)
    return total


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
    ap.add_argument("--ids", nargs="+", default=None,
                    help="measure only these entries; every other row stays as it is")
    ap.add_argument("--out", type=Path, default=sizes.DATA)
    args = ap.parse_args(argv)
    before = (sizes.data(args.out).get("entries") or {}) if args.keep else {}
    today = dt.datetime.now(dt.UTC).date().isoformat()
    rows: dict[str, dict] = {}
    vendors = [registry.requirement(i) for i in registry.required()]
    for e in [*registry.entries().values(), *vendors]:
        old = (sizes.data(args.out).get("entries") or {}).get(e.id)
        if args.ids is not None and e.id not in args.ids and old:
            rows[e.id] = old
            continue
        r = row(e)
        if install.gpu_environments(e) and "gpu" not in r \
                and (sizes.data(args.out).get("entries") or {}).get(e.id, {}).get("gpu"):
            # Its GPU environments' size, measured on a computer with an NVIDIA GPU, is kept
            # where this one has none to measure.
            r["gpu"] = sizes.data(args.out)["entries"][e.id]["gpu"]
        machine = machine_bytes(e) or ((sizes.data(args.out).get("entries") or {})
                                       .get(e.id, {}).get("machine")
                                       if getattr(e.manifest.sandbox, "appliance", None) else None)
        if machine:
            r["machine"] = machine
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
