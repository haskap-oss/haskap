# scripts/lock_debian_image.py
# Purpose: Writes the lock of an image Haskap assembles for a platform its project publishes no
#   image for (harness.runtime.deb_image): a pinned multi-arch Debian base image plus Debian's
#   own packages at ONE snapshot of snapshot.debian.org. It reads the snapshot's InRelease (its
#   OpenPGP signature checked by gpgv against Debian's archive keyring from the same snapshot's
#   debian-archive-keyring package, when gpgv is here), the suite's package indexes for the
#   platform and for "all" (each checked against the sha256 InRelease gives), pulls the base
#   image's manifest for the platform by digest and reads what its dpkg database holds, then
#   resolves every package the ROOTS need (Pre-Depends and Depends, the first alternative the
#   base already has, else the first the suite has; a virtual package by a provider the base has,
#   else the first) that the base does not hold at the same version, and downloads each (its
#   size and sha256 checked against the index) to read: the links its postinst's
#   update-alternatives --install would make (the highest priority of each name wins), and its
#   licences (the License fields of its machine-readable /usr/share/doc/<package>/copyright).
#   The lock is JSON, written to --out. Run as `.venv/bin/python scripts/lock_debian_image.py
#   --platform linux-arm64 --suite sid --snapshot 20261122T203011Z --base REF@sha256:...
#   --base-tag TAG --link usr/local/bin/melt=/usr/bin/melt ... --cache DIR --out FILE ROOT...`.
# Used by: maintainers, by hand, to (re)pin adapters/mlt_adapter/debian-arm64.json.

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.runtime import container, deb_image

ARCH = {"linux-arm64": "arm64", "linux-x64": "amd64"}
_ALT = re.compile(r"update-alternatives\s+(?:--quiet\s+)?--install\s+(\S+)\s+(\S+)\s+(\S+)\s+"
                  r"(\d+)((?:\s+--slave\s+\S+\s+\S+\s+\S+)*)")
_SLAVE = re.compile(r"--slave\s+(\S+)\s+(\S+)\s+(\S+)")


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "haskap-lock"})
    with urllib.request.urlopen(req, timeout=300) as r:  # (https, by hand)
        return r.read()


# Returns: {name: stanza} of a Packages text (the first stanza of each name).
def parse_packages(text: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for block in text.split("\n\n"):
        cur: dict[str, str] = {}
        key = None
        for line in block.splitlines():
            if line[:1] in (" ", "\t") and key:
                cur[key] += "\n" + line
                continue
            k, _, v = line.partition(":")
            key = k
            cur[k] = v.strip()
        if cur.get("Package"):
            out.setdefault(cur["Package"], cur)
    return out


# Returns: {package: version} of what dpkg's status file at ``path`` says is installed.
def installed(path: Path) -> dict[str, str]:
    out = {}
    for name, st in parse_packages(path.read_text(encoding="utf-8")).items():
        if st.get("Status", "").endswith(" installed"):
            out[name] = st.get("Version", "")
    return out


# Returns: The InRelease sha256 of each index file (its SHA256 section).
def release_hashes(text: str) -> dict[str, tuple[str, int]]:
    out, on = {}, False
    for line in text.splitlines():
        if line.startswith("SHA256:"):
            on = True
            continue
        if on and line.startswith(" "):
            sha, size, name = line.split()
            out[name] = (sha, int(size))
        elif on:
            on = False
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", required=True, choices=sorted(ARCH))
    ap.add_argument("--suite", required=True)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--base", required=True, help="ref@sha256:... of a multi-arch index")
    ap.add_argument("--base-tag", default="")
    ap.add_argument("--link", action="append", default=[], help="PATH=TARGET (PATH in the root)")
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("roots", nargs="+")
    a = ap.parse_args()
    arch = ARCH[a.platform]
    top = f"{deb_image.SNAPSHOT}{a.snapshot}/"
    a.cache.mkdir(parents=True, exist_ok=True)
    inrelease = get(f"{top}dists/{a.suite}/InRelease")
    hashes = release_hashes(inrelease.decode())
    index, pk = {}, {}
    for part in (f"main/binary-{arch}/Packages.xz", "main/binary-all/Packages.xz"):
        data = get(f"{top}dists/{a.suite}/{part}")
        sha = hashlib.sha256(data).hexdigest()
        if hashes.get(part, ("",))[0] != sha:
            raise SystemExit(f"{part} is not the one InRelease signs ({sha})")
        index[part] = sha
        for k, v in parse_packages(lzma.decompress(data).decode("utf-8", "replace")).items():
            pk.setdefault(k, v)
    signed = "not checked (no gpgv here)"
    if shutil.which("gpgv") and "debian-archive-keyring" in pk:
        kr = pk["debian-archive-keyring"]
        deb = deb_image.fetch_deb({"url": top + kr["Filename"], "sha256": kr["SHA256"],
                                   "size": kr["Size"]}, a.cache)
        tar = deb_image.deb_tar(deb_image.deb_members(deb), "data")
        with tempfile.TemporaryDirectory() as t, tarfile.open(fileobj=__import__("io").BytesIO(
                tar)) as tf:
            keys = [m for m in tf.getmembers() if m.name.endswith(".pgp") or m.name.endswith(
                ".gpg")]
            ring = Path(t) / "ring.gpg"
            with ring.open("wb") as out:
                for m in keys:
                    if "usr/share/keyrings/debian-archive-keyring" in m.name:
                        out.write(tf.extractfile(m).read())
            (Path(t) / "InRelease").write_bytes(inrelease)
            r = subprocess.run(["gpgv", "--keyring", str(ring), str(Path(t) / "InRelease")],
                               capture_output=True, text=True, check=False,
                               env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": t})
            if r.returncode != 0:
                raise SystemExit(f"InRelease's signature did not verify: {r.stderr}")
            signed = (f"gpgv against debian-archive-keyring {kr['Version']}: "
                      + " ".join(ln.split("Good signature from ")[-1] for ln in
                                 r.stderr.splitlines() if "Good signature" in ln))
    ref, _, digest = a.base.partition("@")
    base = container.Pin(ref=ref, digest=digest)
    with tempfile.TemporaryDirectory(dir=a.cache) as images:
        container.IMAGES_ROOT = Path(images)
        container.pull(base, machine=deb_image.MACHINES[a.platform])
        root, _cfg = container.installed(base)
        have = installed(root / "var" / "lib" / "dpkg" / "status")
    # (The base is of the same day as the snapshot: what it holds at another version is said.)
    for n, v in sorted(have.items()):
        if n in pk and pk[n].get("Version") != v:
            print(f"the base holds {n} {v}, the snapshot {pk[n].get('Version')}")
    provides: dict[str, list[str]] = {}
    for n, st in pk.items():
        for x in st.get("Provides", "").split(","):
            x = x.strip().split(" ")[0]
            if x:
                provides.setdefault(x, []).append(n)

    def pick(group: str) -> str | None:
        names = [alt.strip().split(" ")[0].split(":")[0] for alt in group.split("|")]
        for n in names:
            if n in have or any(p in have for p in provides.get(n, [])):
                return None
        for n in names:
            if n in pk:
                return n
            if provides.get(n):
                return min(provides[n])
        raise SystemExit(f"nothing in {a.suite} satisfies {group!r}")

    want: list[str] = []
    todo = list(a.roots)
    while todo:
        n = todo.pop(0)
        if n is None or n in want:
            continue
        if n not in pk:
            got = pick(n)
            if got is None:
                continue
            n = got
        if n in want or have.get(n) == pk[n].get("Version"):
            continue
        want.append(n)
        for field in ("Pre-Depends", "Depends"):
            for group in pk[n].get(field, "").split(","):
                if group.strip():
                    todo.append(pick(group.strip()))
    debs, alts, licences = [], {}, {}
    for n in sorted(want):
        st = pk[n]
        d = {"package": n, "version": st["Version"], "url": top + st["Filename"],
             "sha256": st["SHA256"], "size": int(st["Size"])}
        data = deb_image.fetch_deb(d, a.cache)
        members = deb_image.deb_members(data, n)
        ctl = deb_image.deb_tar(members, "control")
        if ctl:
            with tarfile.open(fileobj=__import__("io").BytesIO(ctl)) as tf:
                for m in tf.getmembers():
                    if m.name.lstrip("./") == "postinst" and m.isfile():
                        text = tf.extractfile(m).read().decode("utf-8", "replace")
                        text = re.sub(r"\\\n\s*", " ", text)
                        for g in _ALT.finditer(text):
                            link, name, path, prio = g.group(1, 2, 3, 4)
                            pairs = [(link.strip("\"'"), path.strip("\"'"))] + [
                                (s[0].strip("\"'"), s[2].strip("\"'"))
                                for s in _SLAVE.findall(g.group(5) or "")]
                            if name not in alts or int(prio) > alts[name][0]:
                                alts[name] = (int(prio), pairs)
        tar = deb_image.deb_tar(members, "data")
        found = set()
        with tarfile.open(fileobj=__import__("io").BytesIO(tar)) as tf:
            for m in tf.getmembers():
                if m.isfile() and m.name.lstrip("./") == f"usr/share/doc/{n}/copyright":
                    text = tf.extractfile(m).read().decode("utf-8", "replace")
                    found = {ln.split(":", 1)[1].strip() for ln in text.splitlines()
                             if ln.startswith("License:") and ln.split(":", 1)[1].strip()}
                    if not found:
                        found = {"(see its copyright file)"}
        licences[n] = sorted(found) or ["(its copyright file is another package's)"]
        debs.append(d)
    links = {}
    for _prio, pairs in alts.values():
        for link, path in pairs:
            links[link.lstrip("/")] = path
    for spec in a.link:
        p, _, t = spec.partition("=")
        links[p.lstrip("/")] = t
    lock = {"platform": a.platform, "suite": a.suite, "snapshot": a.snapshot,
            "base": {"ref": ref, "digest": digest, "tag": a.base_tag},
            "inrelease": {"sha256": hashlib.sha256(inrelease).hexdigest(), "signed": signed},
            "index": index, "roots": a.roots, "debs": debs,
            "links": dict(sorted(links.items())), "licences": licences}
    a.out.write_text(json.dumps(lock, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    total = sum(d["size"] for d in debs)
    print(f"{len(debs)} packages, {total / 1e6:.0f} MB, {len(links)} links -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
