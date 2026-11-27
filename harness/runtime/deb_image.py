# harness/runtime/deb_image.py
# Purpose: An image Haskap assembles itself where the project's own image has no build for this
#   computer's platform (MLT's mltframework/melt, published for Linux x86-64 only): a pinned
#   multi-arch Debian base image (its index by digest, this platform's manifest from it), with
#   Debian's own packages of the program for that platform unpacked over it as one more layer,
#   each package from snapshot.debian.org at one snapshot, its size and sha256 those of the
#   suite's package index there (whose own sha256 is the one the snapshot's signed InRelease
#   gives), checked before it is used. A package's data archive is unpacked as an image layer is
#   (harness.runtime.container.apply_layer: inside the root filesystem only, as this user, no
#   device nodes or setuid bits); its control files and maintainer scripts are never run. What
#   those scripts would set up that the program needs is in the lock as data: the links Debian's
#   update-alternatives would make (read from each package's postinst at lock time), and the
#   links that put the program where the project's image has it (so the entry's tool commands
#   are the same on every platform). The result is kept as the pinned image's own unpacked root
#   filesystem (harness.runtime.container.image_dir, under the pinned image's digest) with a
#   marker naming the lock and its sha256, so it is assembled again when the lock changes.
#   The lock (a JSON file in the entry's adapter: {"platform", "base": {"ref", "digest",
#   "tag"}, "snapshot", "suite", "index": {path: sha256}, "debs": [{"package", "version",
#   "url", "sha256", "size"}], "links": {path: target}, "licences": {package: licence}}) is
#   written by scripts/lock_debian_image.py.
# Used by: harness.entries.needs (install_for: an engine image with an ``assembled`` build for
#   this platform), harness.runtime.container (installed: the marker's lock still the same),
#   scripts/lock_debian_image.py, tests/entries/test_mlt_pack.py.

from __future__ import annotations

import hashlib
import json
import lzma
import os
import shutil
import tempfile
import urllib.request
from pathlib import Path

from harness.runtime import container

# Where a lock's packages may come from: Debian's snapshot archive, by its fixed URLs.
SNAPSHOT = "https://snapshot.debian.org/archive/debian/"
# The platforms a lock may be for, and their Linux machine names.
MACHINES = {"linux-arm64": "aarch64", "linux-x64": "x86_64"}
# The largest package downloaded.
MAX_DEB = 512 << 20


class LockError(ValueError):
    pass


# Returns: The lock at ``path`` (read and checked: every package from SNAPSHOT at its one
#   snapshot, each with a sha256 and size; every link inside the root filesystem).
# Errors: LockError naming what is wrong.
def load_lock(path: Path) -> dict:
    try:
        lock = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LockError(f"the image lock {path} could not be read: {exc}") from exc
    if not isinstance(lock, dict) or lock.get("platform") not in MACHINES:
        raise LockError(f"the image lock {path} names no platform Haskap knows")
    base = lock.get("base") or {}
    if not base.get("ref") or not str(base.get("digest", "")).startswith("sha256:"):
        raise LockError(f"the image lock {path} names no base image by digest")
    snap = str(lock.get("snapshot") or "")
    prefix = f"{SNAPSHOT}{snap}/"
    for d in lock.get("debs") or []:
        if not (snap and str(d.get("url", "")).startswith(prefix) and ".." not in d["url"]
                and len(str(d.get("sha256", ""))) == 64 and int(d.get("size") or 0) > 0):
            raise LockError(f"the image lock {path} has a package that is not pinned at "
                            f"{prefix}: {d.get('url')}")
    for link, target in (lock.get("links") or {}).items():
        if not isinstance(link, str) or not isinstance(target, str) or link.startswith("/") \
                or ".." in Path(link).parts or not target:
            raise LockError(f"the image lock {path} has a link Haskap cannot make: {link}")
    return lock


# Returns: The sha256 of the file at ``path``, or "" when it cannot be read.
def file_sha256(path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


# Returns: The members of Debian package ``data`` (its bytes: an ar archive) by name.
# Errors: LockError when it is not one.
def deb_members(data: bytes, name: str = "package") -> dict[str, bytes]:
    if not data.startswith(b"!<arch>\n"):
        raise LockError(f"refused: {name} is not a Debian package")
    out, pos = {}, 8
    while pos + 60 <= len(data):
        header = data[pos:pos + 60]
        member = header[:16].decode("ascii", "replace").strip().rstrip("/")
        try:
            size = int(header[48:58].decode("ascii").strip())
        except ValueError as exc:
            raise LockError(f"refused: {name} has a damaged member header") from exc
        out[member] = data[pos + 60:pos + 60 + size]
        pos += 60 + size + (size % 2)
    return out


# Returns: The plain tar of the archive member ``prefix`` (data.tar or control.tar, gzip, xz or
#   zstd, or none) of Debian package ``members``, or None when it has none.
def deb_tar(members: dict[str, bytes], prefix: str) -> bytes | None:
    import gzip

    for name, body in members.items():
        if name == f"{prefix}.tar":
            return body
        if name == f"{prefix}.tar.gz":
            return gzip.decompress(body)
        if name == f"{prefix}.tar.xz":
            return lzma.decompress(body)
        if name == f"{prefix}.tar.zst":
            import zstandard

            return zstandard.ZstdDecompressor().decompress(body, max_output_size=MAX_DEB)
    return None


# Returns: The checked bytes of package ``d`` of a lock ({"url", "sha256", "size"}), from
#   ``cache`` (a folder of packages by sha256) when it holds them, else downloaded (and kept
#   there).
# Errors: LockError when its size or sha256 is not the pinned one; OSError for the network.
def fetch_deb(d: dict, cache: Path | None = None) -> bytes:
    kept = Path(cache) / f"{d['sha256']}.deb" if cache is not None else None
    if kept is not None and kept.is_file() and file_sha256(kept) == d["sha256"]:
        return kept.read_bytes()
    req = urllib.request.Request(d["url"], headers={"User-Agent": "haskap"})
    with urllib.request.urlopen(req, timeout=300) as r:  # (https, pinned)
        data = r.read(int(d["size"]) + 1)
    if len(data) != int(d["size"]) or hashlib.sha256(data).hexdigest() != d["sha256"]:
        raise LockError(f"refused: {d['url']} is not the pinned package ({len(data)} bytes, "
                        f"sha256 {hashlib.sha256(data).hexdigest()})")
    if kept is not None:
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(data)
    return data


# Assembles the image ``pin`` (the project's own, pinned) from the lock at ``lock_path`` for its
#   platform, unless it is already assembled from this lock: the base image's manifest for the
#   lock's machine pulled by digest (container.pull, kept as an image of its own), copied, every
#   package's data archive applied over it, then the lock's links made. ``fetch`` is
#   container.pull's; ``cache`` a folder of packages by sha256 to read from and keep in.
# Returns: A line for the person.
# Errors: LockError or container.ImageError (nothing kept) when anything is refused; OSError.
def assemble(pin: container.Pin, lock_path: Path, *, fetch=None,
             cache: Path | None = None) -> str:
    lock = load_lock(lock_path)
    sha = file_sha256(lock_path)
    if container.installed(pin) is not None:
        return f"image {pin.ref}@{pin.digest} already assembled from its lock"
    machine = MACHINES[lock["platform"]]
    base = container.Pin(ref=lock["base"]["ref"], digest=lock["base"]["digest"])
    container.pull(base, fetch=fetch, machine=machine)
    got = container.installed(base)
    if got is None:
        raise container.ImageError(f"the base image {base.ref}@{base.digest} was not pulled")
    base_root, base_config = got
    dest = container.image_dir(pin)
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=dest.name[:12] + ".partial-", dir=dest.parent))
    try:
        rootfs = work / "rootfs"
        shutil.copytree(base_root, rootfs, symlinks=True)
        for d in lock.get("debs") or []:
            tar = deb_tar(deb_members(fetch_deb(d, cache), d["url"]), "data")
            if tar is None:
                raise LockError(f"refused: {d['url']} holds no data archive")
            layer = work / "layer.tar"
            layer.write_bytes(tar)
            container.apply_layer(rootfs, layer, "application/vnd.oci.image.layer.v1.tar")
            layer.unlink()
        for link, target in sorted((lock.get("links") or {}).items()):
            at = container._resolve(rootfs, container._parts(link)[:-1]) / Path(link).name
            at.parent.mkdir(parents=True, exist_ok=True)
            if at.is_symlink() or at.exists():
                container._clear(at)
            os.symlink(target, at)
        (work / container.MARKER).write_text(json.dumps({
            "ref": pin.ref, "digest": pin.digest,
            "assembled": {"lock": str(Path(lock_path).resolve()), "sha256": sha,
                          "platform": lock["platform"], "base": lock["base"],
                          "snapshot": lock.get("snapshot"),
                          "packages": len(lock.get("debs") or [])},
            "config": base_config,
        }, indent=1) + "\n", encoding="utf-8")
        if dest.exists():
            container._rmtree(dest)
        work.rename(dest)
    except BaseException:
        container._rmtree(work)
        raise
    return (f"image {pin.ref}@{pin.digest} assembled for {lock['platform']}: the base "
            f"{base.ref}@{base.digest} and {len(lock.get('debs') or [])} Debian packages of "
            f"snapshot {lock.get('snapshot')}, every sha256 checked")


# Returns: The platform of this computer as a manifest names it ("linux-arm64").
def this_platform() -> str:
    machine = os.uname().machine
    return {"aarch64": "linux-arm64", "arm64": "linux-arm64",
            "x86_64": "linux-x64"}.get(machine, f"linux-{machine}")


# Returns: Where the lock of manifest image ``image`` for ``platform`` is (its ``assembled``,
#   relative to Haskap's own folder), or None when it has none for it.
def lock_for(image, platform: str | None = None) -> Path | None:
    rel = (getattr(image, "assembled", None) or {}).get(platform or this_platform())
    if not rel:
        return None
    return Path(__file__).resolve().parents[2] / rel


# Pulls manifest image ``image`` (container.pull), or where it has a lock for this platform
#   assembles it from that (assemble).
# Returns: A line for the person.
# Errors: as container.pull or assemble.
def pull_for(image, *, fetch=None, cache: Path | None = None) -> str:
    lock = lock_for(image)
    pin = container.pin_of(image)
    if lock is None:
        return container.pull(pin, fetch=fetch)
    return assemble(pin, lock, fetch=fetch, cache=cache)
