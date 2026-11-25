#!/usr/bin/env python3
# scripts/macos_vm_pin.py
# Purpose: Writes the pins of this Mac's Linux VM into config/toolchains.yaml (the block between
#   its "mac-vm pins" marker lines: vfkit: and mac_vm_image:), each only after the file was
#   downloaded here and checked against its publisher's own digest:
#   * vfkit: the release's "vfkit" file (a universal binary, so one pin for both Macs) from
#     github.com/crc-org/vfkit, its sha256 compared with the digest GitHub's release API gives
#     for that asset;
#   * the guest: Debian 13's dated "genericcloud" build for arm64 and amd64 (.tar.xz) from
#     cloud.debian.org, its sha512 compared with that build's SHA512SUMS; the sha256 pinned is
#     computed from the same bytes, and the sha512 is recorded beside it.
#   Nothing is written unless every file checked out. Run it on any computer with network
#   access (it needs no Mac), review the diff, and commit it.
# Used by: a maintainer, before the Mac app's Linux VM can be set up (harness.machines.local_vm
#   refuses while a block still says "unavailable").
# Usage: python3 scripts/macos_vm_pin.py [--vfkit vX.Y.Z] [--debian-build YYYYMMDD-NNNN]
#          [--only-arm64] [--dry-run]

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "config" / "toolchains.yaml"
BEGIN, END = "# >>> mac-vm pins (scripts/macos_vm_pin.py)\n", "# <<< mac-vm pins\n"
DEBIAN = "https://cloud.debian.org/images/cloud/trixie"
VFKIT_API = "https://api.github.com/repos/crc-org/vfkit/releases"
ARCHES = {"darwin-arm64": "arm64", "darwin-x64": "amd64"}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "haskap-pin",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


# Returns: (sha256, sha512, size) of ``url``, read once.
def _digests(url: str) -> tuple[str, str, int]:
    a, b, n = hashlib.sha256(), hashlib.sha512(), 0
    req = urllib.request.Request(url, headers={"User-Agent": "haskap-pin"})
    with urllib.request.urlopen(req, timeout=300) as r:
        for chunk in iter(lambda: r.read(1 << 20), b""):
            a.update(chunk)
            b.update(chunk)
            n += len(chunk)
    return a.hexdigest(), b.hexdigest(), n


# Returns: vfkit's pin {"version", "url", "sha256", "size", "checked"} for release ``tag``
#   ("" for the latest).
# Errors: SystemExit when the release has no "vfkit" asset, GitHub gives no digest for it, or
#   the download's sha256 is another.
def vfkit_pin(tag: str = "", get=_get, digests=_digests) -> dict:
    rel = json.loads(get(f"{VFKIT_API}/tags/{tag}" if tag else f"{VFKIT_API}/latest"))
    asset = next((a for a in rel.get("assets") or [] if a.get("name") == "vfkit"), None)
    if asset is None:
        raise SystemExit(f"vfkit {rel.get('tag_name')}: the release has no 'vfkit' file")
    want = str(asset.get("digest") or "")
    if not want.startswith("sha256:"):
        raise SystemExit(f"vfkit {rel.get('tag_name')}: GitHub gives no sha256 digest for the "
                         "file, so it cannot be checked against its publisher")
    sha, _sha512, size = digests(asset["browser_download_url"])
    if "sha256:" + sha != want or size != int(asset["size"]):
        raise SystemExit(f"vfkit {rel.get('tag_name')}: the download ({sha}, {size} bytes) is "
                         f"not what GitHub records ({want}, {asset['size']} bytes)")
    return {"version": str(rel["tag_name"]).lstrip("v"), "url": asset["browser_download_url"],
            "sha256": sha, "size": size,
            "checked": "against GitHub's asset digest for the release"}


# Returns: The newest dated build of Debian 13's cloud images.
def debian_latest(get=_get) -> str:
    builds = sorted(set(re.findall(r'href="(\d{8}-\d+)/"', get(DEBIAN + "/").decode())))
    if not builds:
        raise SystemExit("cloud.debian.org lists no dated build of Debian 13")
    return builds[-1]


# Returns: The guest image's pin for Debian's ``arch`` in dated build ``build``.
# Errors: SystemExit when SHA512SUMS does not name the file or the download's sha512 is another.
def image_pin(build: str, arch: str, get=_get, digests=_digests) -> dict:
    name = f"debian-13-genericcloud-{arch}-{build}.tar.xz"
    sums = dict(reversed(ln.split()) for ln in get(f"{DEBIAN}/{build}/SHA512SUMS").decode()
                .splitlines() if len(ln.split()) == 2)
    if name not in sums:
        raise SystemExit(f"Debian's SHA512SUMS for {build} does not name {name}")
    sha256, sha512, size = digests(f"{DEBIAN}/{build}/{name}")
    if sha512 != sums[name]:
        raise SystemExit(f"{name}: the download's sha512 is not the one in Debian's SHA512SUMS")
    return {"version": build, "url": f"{DEBIAN}/{build}/{name}", "sha256": sha256,
            "sha512": sha512, "size": size,
            "checked": f"sha512 against {DEBIAN}/{build}/SHA512SUMS"}


# Returns: The YAML block between the marker lines for ``vfkit`` and ``images`` (by platform;
#   a platform without one stays "unavailable").
def block(vfkit: dict, images: dict, today: str) -> str:
    none = ('    unavailable: "this Mac\'s Linux VM is not pinned for this Mac yet '
            '(scripts/macos_vm_pin.py)"\n')

    def pin(d: dict | None) -> str:
        if not d:
            return none
        out = f"    url: {d['url']}\n    sha256: {d['sha256']}\n"
        if d.get("sha512"):
            out += f"    sha512: {d['sha512']}\n"
        return out + f"    size: {d['size']}\n    checked: \"{today}\"        # {d['checked']}\n"

    out = BEGIN + f"vfkit:\n  version: \"{vfkit['version']}\"\n  licence: Apache-2.0\n" \
        "  binary: vfkit\n  unpack: file\n"
    for plat in ARCHES:
        out += f"  {plat}:\n" + pin(vfkit)
    version = next((d["version"] for d in images.values() if d), "")
    out += (f"mac_vm_image:\n  version: \"{version}\"\n"
            "  licence: \"Debian 13 (its packages' own licences; cloud-init Apache-2.0 / "
            "GPL-3.0)\"\n  member: disk.raw\n")
    for plat in ARCHES:
        out += f"  {plat}:\n" + pin(images.get(plat))
    return out + END


# Returns: ``text`` (config/toolchains.yaml) with the block between its markers replaced.
def replaced(text: str, new: str) -> str:
    a, b = text.index(BEGIN), text.index(END) + len(END)
    return text[:a] + new + text[b:]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vfkit", default="", help="the release tag (default: the latest)")
    ap.add_argument("--debian-build", default="", help="the dated build (default: the newest)")
    ap.add_argument("--only-arm64", action="store_true", help="pin no Intel image")
    ap.add_argument("--dry-run", action="store_true", help="print the block; write nothing")
    args = ap.parse_args(argv)
    vfkit = vfkit_pin(args.vfkit)
    print(f"vfkit {vfkit['version']}: {vfkit['sha256']} ({vfkit['size']} bytes)")
    build = args.debian_build or debian_latest()
    images = {}
    for plat, arch in ARCHES.items():
        if args.only_arm64 and arch != "arm64":
            continue
        images[plat] = image_pin(build, arch)
        print(f"Debian 13 {build} {arch}: {images[plat]['sha256']} ({images[plat]['size']} bytes)")
    new = block(vfkit, images, datetime.datetime.now(tz=datetime.UTC).date().isoformat())
    if args.dry_run:
        print(new)
        return 0
    FILE.write_text(replaced(FILE.read_text(encoding="utf-8"), new), encoding="utf-8")
    print(f"wrote the pins to {FILE}; review the diff and commit it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
