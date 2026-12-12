# harness/runtime/container.py
# Purpose: The container sandbox of a catalog entry that needs one (manifest sandbox.needs
#   "container"), rootless: its pinned OCI image is pulled anonymously from its registry
#   by digest, every manifest and blob checked against its sha256 before use, unpacked
#   into a root filesystem by this user (no daemon, no root, no setuid helper), and made
#   the root of the entry's own bubblewrap jail (harness.runtime.jail.Root): an overlay
#   whose writable layer is a tmpfs, so the image is never changed and nothing written
#   outside the entry's bound places outlives the run. Everything else about the jail is
#   the same as every entry's: the same mounts, no network but Haskap's one way out, the
#   same check before every command.
# Used by: harness.entries.broker (the jail's root and the image's environment),
#   harness.entries.needs (whether containers work here; installing an entry's image),
#   tests/entries.
#
# Why bubblewrap and not podman or runc: an entry's jail is bubblewrap for every entry, so
# a container entry gets exactly the same controls by the same code; a nested runtime
# cannot start inside it on Ubuntu (AppArmor's unpriv_bwrap profile denies a sandboxed
# process the capabilities a nested user namespace needs), and podman needs newuidmap.
# What a container entry cannot have here: an engine API (Docker's or podman's socket) to
# start containers of its own.

from __future__ import annotations

import contextlib
import functools
import gzip
import hashlib
import json
import os
import posixpath
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from harness.runtime import file_lock
from harness.runtime.jail import Root

# The largest manifest or config read, and the largest image (all layers, compressed).
MAX_JSON = 4 * 1024 * 1024
MAX_IMAGE = 64 * 1024 ** 3
MARKER = "pinned.json"
# Docker Hub's registry API is not at the host its references name.
_API_HOST = {"docker.io": "registry-1.docker.io"}
_INDEX_TYPES = ("application/vnd.oci.image.index.v1+json",
                "application/vnd.docker.distribution.manifest.list.v2+json")
_MANIFEST_TYPES = ("application/vnd.oci.image.manifest.v1+json",
                   "application/vnd.docker.distribution.manifest.v2+json")
_ACCEPT = ", ".join(_INDEX_TYPES + _MANIFEST_TYPES)
# Layer media types by compression.
_GZIP = ("application/vnd.oci.image.layer.v1.tar+gzip",
         "application/vnd.docker.image.rootfs.diff.tar.gzip")
_PLAIN = ("application/vnd.oci.image.layer.v1.tar",
          "application/vnd.docker.image.rootfs.diff.tar")
_ZSTD = ("application/vnd.oci.image.layer.v1.tar+zstd",)
_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}
_WHITEOUT = ".wh."
_OPAQUE = ".wh..wh..opq"


class ImageError(RuntimeError):
    pass


# One pinned image: registry/repository and the sha256 digest pulled (an image index's or
# a Linux manifest's).
@dataclass(frozen=True)
class Pin:
    ref: str
    digest: str

    # Returns: (registry API host, repository).
    def where(self) -> tuple[str, str]:
        registry, _, repo = self.ref.partition("/")
        if registry == "docker.io" and "/" not in repo:
            repo = "library/" + repo
        return _API_HOST.get(registry, registry), repo


# Returns: The pin of manifest image ``image`` (manifest.Image).
def pin_of(image) -> Pin:
    return Pin(ref=image.ref, digest=image.digest)


# The folder pulled images are kept in when it is not this computer's: on a machine, the
# entry's own image store there (harness.entries.remote_agent sets it), else None.
IMAGES_ROOT: Path | None = None


# Returns: The folder pulled images are kept in (under the toolchains' install root, or
#   IMAGES_ROOT when it is set).
def images_root() -> Path:
    if IMAGES_ROOT is not None:
        return Path(IMAGES_ROOT)
    from harness.runtime import toolchains

    return toolchains.install_root() / "images"


# Returns: The folder of image ``pin`` (its rootfs/ and marker).
def image_dir(pin: Pin) -> Path:
    return images_root() / pin.digest.removeprefix("sha256:")


# Returns: The unpacked root filesystem of ``pin`` and the image's configuration (its
#   ``Env`` and so on), or None when it is not pulled as pinned.
def installed(pin: Pin) -> tuple[Path, dict] | None:
    d = image_dir(pin)
    try:
        marker = json.loads((d / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if marker.get("ref") != pin.ref or marker.get("digest") != pin.digest:
        return None
    # An image Haskap assembled for a platform its project publishes none for
    # (harness.runtime.deb_image): only while its lock is the one it was assembled from.
    made = marker.get("assembled")
    if made is not None:
        try:
            same = hashlib.sha256(Path(made["lock"]).read_bytes()).hexdigest() == made["sha256"]
        except (OSError, KeyError, TypeError):
            same = False
        if not same:
            return None
    rootfs = d / "rootfs"
    return (rootfs, marker.get("config") or {}) if rootfs.is_dir() else None


# Returns: The image's environment as a mapping (its config's ``Env``), for the entry's
#   environment to start from.
def image_env(image_config: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in (image_config.get("config") or {}).get("Env") or []:
        k, sep, v = str(item).partition("=")
        if sep and k:
            out[k] = v
    return out


# ---------------------------------------------------------------------------------------
# Pulling: the registry's HTTP API, anonymously, by digest only
# ---------------------------------------------------------------------------------------

# A response: (status, lower-cased headers, body stream).
Fetch = Callable[[str, dict[str, str]], tuple[int, dict[str, str], BinaryIO]]


# Returns: The response to GET ``url`` with ``headers`` (never raising for an HTTP status;
#   Authorization is not sent on to a redirect's host, a CDN with its own signature).
# Errors: ImageError for a URL that is not https; OSError for the network.
def _urlopen(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], BinaryIO]:
    if not url.startswith("https://"):
        raise ImageError(f"refused: {url} is not https")
    req = urllib.request.Request(url, headers={k: v for k, v in headers.items()
                                               if k != "Authorization"})
    if "Authorization" in headers:
        req.add_unredirected_header("Authorization", headers["Authorization"])
    try:
        resp = urllib.request.urlopen(req, timeout=120)
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc
    return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp


# Returns: The Bearer challenge's parameters (realm, service, scope) from a
#   WWW-Authenticate header, or {} when it is not one.
def _challenge(header: str) -> dict[str, str]:
    scheme, _, rest = header.strip().partition(" ")
    if scheme.lower() != "bearer":
        return {}
    return dict(re.findall(r'(\w+)="([^"]*)"', rest))


# One repository of one registry, read anonymously: a token is asked for only when the
# registry answers 401 with a Bearer challenge (no credential is ever sent).
class _Registry:

    def __init__(self, pin: Pin, fetch: Fetch) -> None:
        self.host, self.repo = pin.where()
        self.fetch = fetch
        self.token = ""

    # Returns: The response to GET /v2/<repo>/<path>, after one anonymous token when asked.
    # Errors: ImageError for a status other than 200, or a challenge that is not https.
    def get(self, path: str, accept: str = "") -> tuple[dict[str, str], BinaryIO]:
        url = f"https://{self.host}/v2/{self.repo}/{path}"
        for _attempt in range(2):
            headers = {"Accept": accept} if accept else {}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            status, h, body = self.fetch(url, headers)
            if status == 200:
                return h, body
            with contextlib.suppress(Exception):
                body.close()
            if status == 401 and not self.token:
                self.token = self._anonymous_token(h.get("www-authenticate", ""))
                continue
            raise ImageError(f"{url} answered {status}")
        raise ImageError(f"{url} refused an anonymous pull")

    # Returns: An anonymous pull token for this repository from the challenge's realm.
    # Errors: ImageError when there is no Bearer challenge, its realm is not https, or no
    #   token comes back.
    def _anonymous_token(self, header: str) -> str:
        c = _challenge(header)
        realm = c.get("realm", "")
        if not realm.startswith("https://"):
            raise ImageError(f"{self.host} asks for a sign-in Haskap does not do; only "
                             "public images can be pulled")
        query = {"scope": c.get("scope") or f"repository:{self.repo}:pull"}
        if c.get("service"):
            query["service"] = c["service"]
        status, _h, body = self.fetch(realm + "?" + urllib.parse.urlencode(query), {})
        with body:
            data = body.read(MAX_JSON + 1)
        try:
            got = json.loads(data) if status == 200 and len(data) <= MAX_JSON else {}
        except ValueError:
            got = {}
        token = str(got.get("token") or got.get("access_token") or "")
        if not token:
            raise ImageError(f"{self.host} gave no anonymous pull token ({status})")
        return token

    # Returns: The JSON document ``digest`` names (a manifest by reference, else a blob),
    #   after checking its bytes hash to ``digest``.
    # Errors: ImageError when they do not, or it is too large or not JSON.
    def json_by_digest(self, digest: str, *, manifest: bool) -> tuple[str, dict]:
        h, body = (self.get(f"manifests/{digest}", _ACCEPT) if manifest
                   else self.get(f"blobs/{digest}"))
        with body:
            data = body.read(MAX_JSON + 1)
        if len(data) > MAX_JSON:
            raise ImageError(f"{digest} is larger than a manifest may be")
        got = "sha256:" + hashlib.sha256(data).hexdigest()
        if got != digest:
            raise ImageError(f"refused: the registry's {digest} has sha256 {got}")
        try:
            doc = json.loads(data)
        except ValueError as exc:
            raise ImageError(f"{digest} is not JSON") from exc
        kind = str(doc.get("mediaType") or h.get("content-type", "").split(";")[0])
        return kind, doc

    # Writes blob ``digest`` to ``dest``, checking its size and sha256 as it streams.
    # Errors: ImageError (the file removed) when either is not the pinned one.
    def blob_to(self, digest: str, size: int, dest: Path) -> None:
        _h, body = self.get(f"blobs/{digest}")
        h = hashlib.sha256()
        n = 0
        try:
            with body, open(dest, "wb") as out:
                while chunk := body.read(1 << 20):
                    n += len(chunk)
                    if n > size:
                        raise ImageError(f"refused: blob {digest} is larger than its "
                                         f"manifest says ({size} bytes)")
                    h.update(chunk)
                    out.write(chunk)
            got = "sha256:" + h.hexdigest()
            if n != size or got != digest:
                raise ImageError(f"refused: blob {digest} arrived as {n} bytes with sha256 "
                                 f"{got}")
        except BaseException:
            dest.unlink(missing_ok=True)
            raise


# Returns: The digest of this machine's Linux manifest in image index ``doc``.
# Errors: ImageError when the index has none for this machine.
def _platform_manifest(doc: dict, machine: str) -> str:
    arch = _ARCH.get(machine, machine)
    for m in doc.get("manifests") or []:
        p = m.get("platform") or {}
        if p.get("os") == "linux" and p.get("architecture") == arch:
            return str(m.get("digest") or "")
    raise ImageError(f"the pinned image has no linux/{arch} manifest")


# Pulls image ``pin`` (unless it is already pulled as pinned) and unpacks it rootless.
# Returns: A line for the person.
# Errors: ImageError (nothing kept) when a digest, a size or a layer is refused; OSError.
def pull(pin: Pin, *, fetch: Fetch | None = None, machine: str | None = None) -> str:
    if installed(pin) is not None:
        return f"image {pin.ref}@{pin.digest} already pulled as pinned"
    reg = _Registry(pin, fetch or _urlopen)
    kind, doc = reg.json_by_digest(pin.digest, manifest=True)
    manifest_digest = pin.digest
    if kind in _INDEX_TYPES or "manifests" in doc:
        # The index pins each platform's manifest by its digest, so this is still pinned.
        manifest_digest = _platform_manifest(doc, machine or os.uname().machine)
        kind, doc = reg.json_by_digest(manifest_digest, manifest=True)
    if kind not in _MANIFEST_TYPES and "layers" not in doc:
        raise ImageError(f"{manifest_digest} is not an image manifest ({kind})")
    cfg = doc.get("config") or {}
    _ckind, image_config = reg.json_by_digest(str(cfg.get("digest") or ""), manifest=False)
    layers = list(doc.get("layers") or [])
    if sum(int(x.get("size") or 0) for x in layers) > MAX_IMAGE:
        raise ImageError(f"the image is larger than {MAX_IMAGE} bytes")
    dest = image_dir(pin)
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=dest.name[:12] + ".partial-", dir=dest.parent))
    try:
        rootfs = work / "rootfs"
        rootfs.mkdir()
        for i, layer in enumerate(layers):
            blob = work / f"layer-{i}"
            reg.blob_to(str(layer.get("digest") or ""), int(layer.get("size") or 0), blob)
            apply_layer(rootfs, blob, str(layer.get("mediaType") or ""))
            blob.unlink()
        (work / MARKER).write_text(json.dumps({
            "ref": pin.ref, "digest": pin.digest, "manifest": manifest_digest,
            "layers": [x.get("digest") for x in layers],
            "config": {"config": {"Env": (image_config.get("config") or {}).get("Env") or []}},
        }, indent=1) + "\n", encoding="utf-8")
        if dest.exists():
            _rmtree(dest)
        work.rename(dest)
    except BaseException:
        _rmtree(work)
        raise
    return (f"image {pin.ref}@{pin.digest} pulled ({len(layers)} layers, every sha256 "
            "checked) and unpacked rootless")


# ---------------------------------------------------------------------------------------
# Unpacking a layer rootless, inside the root filesystem only
# ---------------------------------------------------------------------------------------

# Removes ``path`` whatever it is (a folder whole, even one made read-only by a layer).
def _rmtree(path: Path) -> None:
    def unlock(func, p, _exc):
        with contextlib.suppress(OSError):
            os.chmod(os.path.dirname(p), 0o700)
        with contextlib.suppress(OSError):
            if os.path.isdir(p) and not os.path.islink(p):
                os.chmod(p, 0o700)
        with contextlib.suppress(OSError):
            func(p)

    if path.is_symlink() or not path.is_dir():
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return
    # Every folder opened first, top down (an overlay's own work folder is left mode 000,
    # which rmtree cannot even list).
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    for root, dirs, _files in os.walk(path):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                with contextlib.suppress(OSError):
                    os.chmod(p, 0o700)
    shutil.rmtree(path, onexc=unlock)


# Returns: The parts of member name ``name`` relative to the root.
# Errors: ImageError for a name that climbs out (``..``).
def _parts(name: str) -> list[str]:
    norm = posixpath.normpath("/" + name).lstrip("/")
    if any(p == ".." for p in name.split("/")):
        raise ImageError(f"refused: layer member {name!r} climbs out of the image")
    return [p for p in norm.split("/") if p and p != "."]


# Returns: Where ``parts`` lead inside ``root`` with every link followed as the container
#   would follow it (an absolute link from the root, ``..`` stopping at the root), so
#   nothing written through a link can land outside ``root``. The last part is followed
#   only when ``follow_last``.
# Errors: ImageError after too many links.
def _resolve(root: Path, parts: list[str], *, follow_last: bool = True) -> Path:
    cur: list[str] = []
    todo = list(parts)
    links = 0
    while todo:
        p = todo.pop(0)
        if p in ("", "."):
            continue
        if p == "..":
            if cur:
                cur.pop()
            continue
        here = root.joinpath(*cur, p)
        if (todo or follow_last) and here.is_symlink():
            links += 1
            if links > 40:
                raise ImageError(f"refused: too many links under {'/'.join(parts)}")
            target = os.readlink(here)
            if target.startswith("/"):
                cur = []
            todo = [x for x in target.split("/") if x] + todo
            continue
        cur.append(p)
    return root.joinpath(*cur)


# Removes whatever is at ``path`` (not following a link there).
def _clear(path: Path) -> None:
    if path.is_symlink() or path.exists():
        _rmtree(path)


# Returns: A seekable tar file object for ``blob`` of media type ``kind``.
# Errors: ImageError for a compression Haskap cannot read here.
def _open_layer(blob: Path, kind: str) -> BinaryIO:
    if kind in _GZIP:
        return gzip.open(blob, "rb")  # type: ignore[return-value]
    if kind in _PLAIN:
        return open(blob, "rb")
    raise ImageError(f"refused: unknown layer type {kind!r}")


# Decompresses zstd layer ``blob`` in place, once, into a plain tar: by python-zstandard
# (BSD-3-Clause), installed from Haskap's own hash-locked requirements.lock, never the
# system's zstd.
# Errors: ImageError (nothing kept of the plain tar) when it is not a zstd stream.
def _unzstd(blob: Path) -> None:
    import zstandard

    plain = blob.with_suffix(".tar")
    try:
        with open(blob, "rb") as src, open(plain, "wb") as out:
            zstandard.ZstdDecompressor().copy_stream(src, out)
    except zstandard.ZstdError as exc:
        plain.unlink(missing_ok=True)
        raise ImageError(f"refused: a zstd layer could not be read ({exc})") from exc
    file_lock.replace(plain, blob)


# Applies one layer to ``rootfs``: first its whiteouts (what it deletes from the layers
# below, a whole folder's contents for an opaque one), then its members, each written
# where it leads inside ``rootfs`` (links followed as the container would), as this user:
# no device nodes (skipped), no setuid, setgid or sticky bits, the owner always able to
# read and write (and enter folders), so a later layer can change them.
# Errors: ImageError for a member that climbs out or a link to nothing; OSError.
def apply_layer(rootfs: Path, blob: Path, kind: str) -> None:
    if kind in _ZSTD:
        # Read twice below (whiteouts, then members): decompressed once first.
        _unzstd(blob)
        kind = _PLAIN[0]
    for whiteouts in (True, False):
        with _open_layer(blob, kind) as raw, tarfile.open(fileobj=raw, mode="r:") as tar:
            for member in tar:
                parts = _parts(member.name)
                if not parts:
                    continue
                base = parts[-1]
                if whiteouts:
                    if base == _OPAQUE:
                        d = _resolve(rootfs, parts[:-1])
                        if d.is_dir() and not d.is_symlink():
                            for child in d.iterdir():
                                _rmtree(child)
                    elif base.startswith(_WHITEOUT):
                        _clear(_resolve(rootfs, parts[:-1]) / base[len(_WHITEOUT):])
                    continue
                if base.startswith(_WHITEOUT):
                    continue
                _extract(rootfs, tar, member, parts)


def _extract(rootfs: Path, tar: tarfile.TarFile, m: tarfile.TarInfo, parts: list[str]) -> None:
    parent = _resolve(rootfs, parts[:-1])
    if not parent.is_dir():
        if parent.is_symlink() or parent.exists():
            _rmtree(parent)
        parent.mkdir(parents=True, mode=0o755)
    dest = parent / parts[-1]
    mode = (m.mode & 0o777) | 0o600
    if m.isdir():
        if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
            _clear(dest)
        dest.mkdir(exist_ok=True)
        os.chmod(dest, mode | 0o700)
    elif m.isreg():
        _clear(dest)
        src = tar.extractfile(m)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as out:
            if src is not None:
                shutil.copyfileobj(src, out, 1 << 20)
        os.chmod(dest, mode)
    elif m.issym():
        _clear(dest)
        os.symlink(m.linkname, dest)
        return
    elif m.islnk():
        target = _resolve(rootfs, _parts(m.linkname), follow_last=False)
        if not (target.is_symlink() or target.exists()):
            raise ImageError(f"refused: {m.name} links to {m.linkname}, which is not there")
        _clear(dest)
        os.link(target, dest, follow_symlinks=False)
        return
    else:
        # Device nodes and fifos: a rootless jail has its own /dev; nothing else needs them.
        return
    with contextlib.suppress(OSError):
        os.utime(dest, (m.mtime, m.mtime), follow_symlinks=False)


# ---------------------------------------------------------------------------------------
# The jail's root, and whether containers work on this computer
# ---------------------------------------------------------------------------------------

# Returns: The dynamic loader (PT_INTERP) of ELF executable ``path``, or "".
def _interpreter(path: str) -> str:
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head[:4] != b"\x7fELF" or head[4] != 2:
                return ""
            end = "<" if head[5] == 1 else ">"
            phoff, = struct.unpack_from(end + "Q", head, 32)
            phentsize, phnum = struct.unpack_from(end + "HH", head, 54)
            for i in range(phnum):
                f.seek(phoff + i * phentsize)
                ptype, = struct.unpack(end + "I", f.read(4))
                if ptype == 3:  # PT_INTERP
                    f.seek(phoff + i * phentsize + 8)
                    off, = struct.unpack(end + "Q", f.read(8))
                    f.seek(phoff + i * phentsize + 32)
                    size, = struct.unpack(end + "Q", f.read(8))
                    f.seek(off)
                    return f.read(size).rstrip(b"\0").decode()
    except (OSError, struct.error, UnicodeDecodeError):
        return ""
    return ""


# Returns: The jail root for ``rootfs``: the host's loader and library folders that start
#   the host's Python (the way out's forwarder) inside it.
# Errors: ImageError when the host's Python or its loader is not under /usr (a host
#   without a merged /usr), so the container cannot be given its way out.
def root_for(rootfs: Path, python: str = "/usr/bin/python3") -> Root:
    real = os.path.realpath(python)
    loader = os.path.realpath(_interpreter(real) or "/nonexistent")
    if not real.startswith("/usr/") or not loader.startswith("/usr/") \
            or not os.path.isfile(loader):
        raise ImageError("a container's way out needs the host's Python and its loader "
                         "under /usr (a merged /usr), which this computer does not have")
    machine = os.uname().machine
    dirs = [os.path.dirname(loader), f"/usr/lib/{machine}-linux-gnu", "/usr/lib64",
            "/usr/lib"]
    libdirs = tuple(dict.fromkeys(os.path.realpath(d) for d in dirs if os.path.isdir(d)))
    return Root(rootfs=Path(rootfs), loader=loader, libdirs=libdirs)


# Returns: Why containers cannot run here (bubblewrap too old for an overlay root, or the
#   kernel refusing one to this user, or no host Python under /usr), or "" when they can.
#   Probed once per process the way a container entry's jail starts: an empty image as an
#   overlay root, the host's Python started in it through the host's loader.
@functools.cache
def problem() -> str:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return "needs a container sandbox, and bubblewrap (bwrap) is not installed"
    with tempfile.TemporaryDirectory(prefix="haskap-overlay-probe-") as t:
        try:
            root = root_for(Path(t))
        except ImageError as exc:
            return f"needs a container sandbox, and {exc}"
        from harness.runtime.run_env import subprocess_env

        try:
            r = subprocess.run(
                [bwrap, *root.before(), "--die-with-parent", "--unshare-net", "--proc",
                 "/proc", "--dev", "/dev", "--tmpfs", "/run", *root.after(), "--",
                 *root.through_host(["/usr/bin/python3", "-I", "-c", "pass"])],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False,
                env=subprocess_env(harness_tools=False))
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"needs a container sandbox, and bubblewrap could not be probed ({exc})"
    if r.returncode != 0:
        why = (r.stderr or "").strip().splitlines()[-1:] or [f"exit {r.returncode}"]
        return ("needs a container sandbox, and bubblewrap cannot make an overlay root "
                f"here (bubblewrap 0.8 or later and Linux 5.11 or later): {why[0]}")
    return ""

