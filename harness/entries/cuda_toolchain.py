# harness/entries/cuda_toolchain.py
# Purpose: The pinned CUDA build toolchains an entry's Python source builds may declare
#   (install.environments ``cuda``, harness.entries.py_source_build): for a package whose
#   setup.py compiles a CUDA extension against PyTorch (OpenFold, TRELLIS.2's kernels), which
#   Zig cannot build: PyTorch's wheels are built with GCC against libstdc++, and a CUDA
#   extension is compiled by NVIDIA's nvcc with a GCC it supports as its host compiler. Each
#   toolchain (config/cuda-toolchains.yaml) is conda packages, each by its URL, sha256 and
#   size: conda-forge's GCC and G++ (gcc_impl_linux-64, gxx_impl_linux-64), binutils, the
#   glibc sysroot and kernel headers they build against, libgcc and libstdc++ (their -devel
#   files), and NVIDIA's own conda packages of the CUDA toolkit's nvcc, runtime and headers
#   (cuBLAS, cuSPARSE, cuSOLVER, cuRAND: their headers alone, the libraries being in
#   PyTorch's wheels). Each package is downloaded once, checked, and unpacked into one folder
#   (a prefix) under Haskap's toolchains folder (cuda-toolchains/<name>-<digest of its pins>),
#   with conda's own prefix rewriting (each file its info/paths.json or info/has_prefix names,
#   text and binary, as conda does it), marked last; the folder is shared by every entry that
#   declares the same toolchain and is read-only in a build's jail. It is prepared only for an
#   environment that is built (a GPU environment: on a computer with an NVIDIA GPU, or ahead
#   when asked), never at Haskap's own setup. Linux x86-64 only.
# Used by: harness.entries.install (_environments_into, _environments_pin),
#   harness.entries.py_source_build (toolchain_env), tests/entries/test_cuda_toolchain.py.

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from harness.paths import harness_root
from harness.platform import native
from harness.runtime import file_lock

DECLARED = "config/cuda-toolchains.yaml"
# The marker written last into a prepared toolchain's folder: its pin.
MARK = ".haskap-cuda-toolchain"
# What changes how a toolchain is laid out: part of its pin, so a change here makes it anew.
LAYOUT = 1
# GCC's target triple in conda-forge's packages: its programs' prefix.
TRIPLE = "x86_64-conda-linux-gnu"
# The programs a build calls by their plain names, each the toolchain's own (GCC's or
# binutils'): the name it is given to a build by, then the program's own name.
PROGRAMS = {"cc": "gcc", "gcc": "gcc", "c++": "g++", "g++": "g++", "cpp": "cpp", "ar": "ar",
            "ranlib": "ranlib", "ld": "ld", "nm": "nm", "strip": "strip", "objcopy": "objcopy",
            "objdump": "objdump", "readelf": "readelf", "as": "as"}
_NAME = re.compile(r"^[0-9]+\.[0-9]+$")


class ToolchainError(ValueError):
    pass


# Returns: config/cuda-toolchains.yaml's toolchains, {name: {"compiler", "cuda", "packages":
#   [{"url", "sha256", "size", "only"?}]}}, the compiler's packages first.
# Errors: ToolchainError when the file is not as described in its header.
def declared() -> dict[str, dict]:
    path = harness_root() / DECLARED
    try:
        st = os.stat(path)
        at = str(path), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
    except OSError as exc:
        raise ToolchainError(f"{DECLARED} could not be read: {exc}") from exc
    had = _DECLARED.get("had")
    if had is None or had[0] != at:
        had = _DECLARED["had"] = (at, _declared(path))
    return had[1]


# declared() as last read, and what the file was then: every entry with a GPU build is pinned by it.
_DECLARED: dict[str, tuple] = {}


def _declared(path: Path) -> dict[str, dict]:
    import yaml

    try:
        doc = native.part("manifest").yaml(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ToolchainError(f"{DECLARED} could not be read: {exc}") from exc
    compilers, out = doc.get("compilers") or {}, {}
    for name, t in (doc.get("toolchains") or {}).items():
        name = str(name)
        comp = compilers.get(t.get("compiler"))
        if not _NAME.match(name) or comp is None:
            raise ToolchainError(f"{DECLARED}: toolchain {name!r} names no declared compiler")
        packages = [*comp.get("packages", ()), *t.get("packages", ())]
        for p in packages:
            if not (str(p.get("url", "")).startswith("https://conda.anaconda.org/")
                    and re.fullmatch(r"[0-9a-f]{64}", str(p.get("sha256", "")))
                    and isinstance(p.get("size"), int) and p["size"] > 0
                    and str(p["url"]).endswith((".conda", ".tar.bz2"))):
                raise ToolchainError(f"{DECLARED}: a package of {name} is not a conda package "
                                     f"by its URL, sha256 and size: {p!r}")
            for only in p.get("only", ()):
                if only.startswith("/") or ".." in Path(only).parts:
                    raise ToolchainError(f"{DECLARED}: {p['url']}'s 'only' is a folder in it")
        out[name] = {"compiler": str(t["compiler"]), "cuda": name,
                     "gcc": str(comp.get("version", "")), "packages": packages}
    return out


# Returns: What pins toolchain ``name`` (its packages and this layout): a sha256.
# Errors: ToolchainError for a toolchain not declared.
def pin(name: str) -> str:
    t = declared().get(name)
    if t is None:
        raise ToolchainError(f"there is no CUDA build toolchain {name!r} ({DECLARED})")
    return hashlib.sha256(json.dumps({"layout": LAYOUT, "packages": t["packages"]},
                                     sort_keys=True).encode()).hexdigest()


# Returns: The folder toolchain ``name`` is laid out in.
def home(name: str) -> Path:
    from harness.runtime import toolchains

    return toolchains.install_root() / "cuda-toolchains" / f"cuda-{name}-{pin(name)[:12]}"


# Returns: Toolchain ``name``'s folder when it is there whole as pinned (its marker), else None.
def ready(name: str) -> Path | None:
    where = home(name)
    mark = where / MARK
    try:
        if mark.is_symlink() or mark.read_text(encoding="utf-8") != pin(name) + "\n":
            return None
    except OSError:
        return None
    return where


@contextmanager
def _lock(where: Path):

    where.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(where.parent / f".lock-{where.name}", os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW,
                 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)


# Lays toolchain ``name`` out (each package downloaded once, from ``downloads_url`` at the
# same path when given, checked against its sha256 and size, unpacked into its folder with
# conda's prefix rewriting), marked last; one already there as pinned is kept. ``say(phase,
# done, total)`` reports progress.
# Returns: Its folder.
# Errors: ToolchainError when it is not declared, this is not Linux x86-64, or a package is
#   not the pinned one or cannot be unpacked (nothing is marked then).
def prepare(name: str, say=None, downloads_url: str = "") -> Path:
    from harness.runtime import toolchains

    if toolchains.platform_tag() != "linux-x64":
        raise ToolchainError("a CUDA build toolchain is pinned for Linux x86-64 only")
    t = declared().get(name)
    if t is None:
        raise ToolchainError(f"there is no CUDA build toolchain {name!r} ({DECLARED})")
    where = home(name)
    with _lock(where):
        got = ready(name)
        if got is not None:
            return got
        partial = where.with_name(where.name + ".partial")
        file_lock.rmtree(partial, ignore_errors=True)
        partial.mkdir(parents=True)
        try:
            with tempfile.TemporaryDirectory(prefix="haskap-cuda-", dir=str(where.parent)) as tmp:
                for n, p in enumerate(t["packages"]):
                    file = Path(tmp) / p["url"].rsplit("/", 1)[-1]
                    if say is not None:
                        say(f"Downloading the CUDA {name} build toolchain's "
                            f"{file.name}", n, len(t["packages"]))
                    _download(p, file, downloads_url)
                    # Unpacked where it will be: its prefix is the folder's final path.
                    unpack(file, partial, where, tuple(p.get("only", ())))
                    file.unlink()
            _finish(partial)
            (partial / MARK).write_text(pin(name) + "\n", encoding="utf-8")
            file_lock.rmtree(where, ignore_errors=True)
            partial.rename(where)
        finally:
            file_lock.rmtree(partial, ignore_errors=True)
    return where


# Downloads package ``p`` to ``dest``, checked against its sha256 and size.
# Errors: ToolchainError when it cannot be fetched or is not the pinned file.
def _download(p: dict, dest: Path, downloads_url: str) -> None:
    from harness.entries import install

    try:
        install._fetch(p["url"], p["sha256"], dest, downloads_url, p["size"])
    except install.InstallError as exc:
        raise ToolchainError(str(exc).removeprefix("refused: ")) from exc


# Unpacks conda package ``pkg`` (.conda or .tar.bz2) into ``dest``, its files' recorded prefix
# made ``prefix`` (the folder's path once it is in place): only regular files, folders and
# links inside it (tarfile's "data" filter); with ``only``, just the members under those
# folders (a library's headers out of a package that also holds the library).
# Errors: ToolchainError for an archive that is not a conda package or a member refused.
def unpack(pkg: Path, dest: Path, prefix: Path, only: tuple[str, ...] = ()) -> None:
    def wanted(name: str) -> bool:
        return not only or any(name == o.rstrip("/") or name.startswith(o.rstrip("/") + "/")
                               for o in only)

    try:
        if pkg.name.endswith(".conda"):
            import zstandard

            with zipfile.ZipFile(pkg) as z:
                names = z.namelist()
                info = [n for n in names if n.startswith("info-") and n.endswith(".tar.zst")]
                body = [n for n in names if n.startswith("pkg-") and n.endswith(".tar.zst")]
                if len(info) != 1 or len(body) != 1:
                    raise ToolchainError(f"{pkg.name} is not a conda package")
                meta = _tar_files(zstandard.ZstdDecompressor().stream_reader(z.open(info[0])))
                with zstandard.ZstdDecompressor().stream_reader(z.open(body[0])) as raw, \
                        tarfile.open(fileobj=raw, mode="r|") as tar:
                    _extract(tar, dest, wanted)
        else:
            with tarfile.open(pkg, mode="r:bz2") as tar:
                meta = {m.name: tar.extractfile(m).read() for m in tar.getmembers()
                        if m.isfile() and m.name in ("info/paths.json", "info/has_prefix")}
            with tarfile.open(pkg, mode="r:bz2") as tar:
                _extract(tar, dest, lambda n: not n.startswith("info/") and wanted(n))
    except (OSError, tarfile.TarError, zipfile.BadZipFile, ValueError, KeyError) as exc:
        if isinstance(exc, ToolchainError):
            raise
        raise ToolchainError(f"{pkg.name} could not be unpacked: {exc}") from exc
    for path, placeholder, mode in _prefixed(meta):
        if wanted(path):
            _rewrite(dest / path, placeholder.encode(), str(prefix).encode(), mode)


# Returns: The info/paths.json and info/has_prefix files of a conda package's info tar stream.
def _tar_files(stream) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with stream, tarfile.open(fileobj=stream, mode="r|") as tar:
        for m in tar:
            if m.isfile() and m.name in ("info/paths.json", "info/has_prefix"):
                out[m.name] = tar.extractfile(m).read()
    return out


# Extracts the members of ``tar`` that ``wanted(name)`` takes into ``dest``, through tarfile's
# "data" filter, an earlier package's file at the same path replaced.
def _extract(tar: tarfile.TarFile, dest: Path, wanted) -> None:
    for m in tar:
        if not wanted(m.name):
            continue
        target = dest / m.name
        if (target.is_symlink() or target.exists()) and not m.isdir() and not target.is_dir():
            target.unlink()
        tar.extract(m, dest, filter="data")


# Returns: [(path, placeholder, "text" or "binary")] of the files whose recorded prefix conda
#   rewrites, from a package's info/paths.json (or its older info/has_prefix).
def _prefixed(meta: dict[str, bytes]) -> list[tuple[str, str, str]]:
    if "info/paths.json" in meta:
        doc = json.loads(meta["info/paths.json"])
        return [(p["_path"], p["prefix_placeholder"], p.get("file_mode", "text"))
                for p in doc.get("paths", ()) if p.get("prefix_placeholder")]
    out = []
    for line in meta.get("info/has_prefix", b"").decode().splitlines():
        parts = shlex.split(line)
        if len(parts) == 3:
            out.append((parts[2], parts[0], parts[1]))
        elif len(parts) == 1:
            out.append((parts[0], "/opt/anaconda1anaconda2anaconda3", "text"))
    return out


# Rewrites the recorded prefix ``old`` in ``path`` to ``new`` as conda does: everywhere in a
# text file; in a binary one each C string holding it, padded with NULs to its own length, so
# no offset in the file moves.
# Errors: ToolchainError when ``new`` is longer than ``old`` in a binary file.
def _rewrite(path: Path, old: bytes, new: bytes, mode: str) -> None:
    if path.is_symlink() or not path.is_file():
        return
    data = path.read_bytes()
    if old not in data:
        return
    if mode == "binary":
        if len(new) > len(old):
            raise ToolchainError(f"{path.name}'s recorded prefix is shorter than {new.decode()}")

        def pad(m: re.Match) -> bytes:
            s = m.group()
            return s.replace(old, new) + b"\0" * ((len(old) - len(new)) * s.count(old))

        data = re.sub(re.escape(old) + rb"([^\0]*?)\0", pad, data)
    else:
        data = data.replace(old, new)
    st = path.stat()
    path.chmod(st.st_mode | 0o200)
    path.write_bytes(data)
    path.chmod(st.st_mode)


# Makes the unpacked prefix ``root`` a CUDA home as a build looks for one: NVIDIA's packages
# that keep their files under targets/x86_64-linux/ get include/ and lib/ beside bin/ (links
# to each of its files that the prefix has no file of its own for).
def _finish(root: Path) -> None:
    # conda-forge's GCC links every program and library with an RPATH of its own prefix's lib/
    # (its specs file), which only a conda environment has: dropped, so what is built finds
    # libstdc++ where PyTorch's own libraries do (the system's), never this build folder.
    for specs in root.glob(f"lib/gcc/{TRIPLE}/*/specs"):
        text = specs.read_text(encoding="utf-8")
        specs.write_text(re.sub(r"\s*%\{!static:-rpath [^}]*\}", "", text), encoding="utf-8")
    target = root / "targets" / "x86_64-linux"
    for part in ("include", "lib"):
        src = target / part
        if not src.is_dir():
            continue
        for f in sorted(src.rglob("*")):
            if f.is_dir() and not f.is_symlink():
                continue
            link = root / part / f.relative_to(src)
            if link.exists() or link.is_symlink():
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(os.path.relpath(f, link.parent))


# Returns: (the folders a build's PATH starts with, the variables naming the toolchain to it)
#   for toolchain ``prefix`` (a prepared folder) and the build folder ``build``: GCC's and
#   binutils' programs by their plain names (two-line shell scripts in ``build``/bin, each
#   running the toolchain's own), CC, CXX, AR, LDSHARED and LDCXXSHARED; LIBRARY_PATH its
#   lib/ and lib/stubs/ (the driver API's stub library); CUDA_HOME (and
#   CUDA_PATH, CUDACXX and CUDAHOSTCXX, for a CMake build) the prefix, whose bin/ holds nvcc.
# Side effects: Writes those programs.
def build_env(prefix: Path, build: Path) -> tuple[list[str], dict[str, str]]:
    bin_dir = build / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, own in PROGRAMS.items():
        real = prefix / "bin" / f"{TRIPLE}-{own}"
        f = bin_dir / name
        f.write_text(f"#!/bin/sh\nexec {shlex.quote(str(real))} \"$@\"\n", encoding="utf-8")
        f.chmod(0o755)
    env = {"CC": str(bin_dir / "gcc"), "CXX": str(bin_dir / "g++"), "AR": str(bin_dir / "ar"),
           "HASKAP_RANLIB": str(bin_dir / "ranlib"),
           "LDSHARED": f"{bin_dir / 'gcc'} -pthread -shared",
           "LDCXXSHARED": f"{bin_dir / 'g++'} -pthread -shared",
           "CUDA_HOME": str(prefix), "CUDA_PATH": str(prefix),
           # Where the linker finds the toolkit's libraries and the driver API's stub (an
           # extension linked with -lcuda -lnvrtc: nvdiffrec), after any the build names.
           "LIBRARY_PATH": f"{prefix / 'lib'}:{prefix / 'lib' / 'stubs'}",
           "CUDACXX": str(prefix / "bin" / "nvcc"), "CUDAHOSTCXX": str(bin_dir / "g++")}
    return [str(bin_dir), str(prefix / "bin")], env

