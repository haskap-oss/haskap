# harness/platform/native.py
# Purpose: Loads haskap_native, the part of Haskap's own backend that is written in Rust
#   (harness/platform/shared/native), and hands its parts to the Python modules that stand in front
#   of them (native.part("kinds"): harness.entries.kinds). There is no Python copy of what it does: a
#   Haskap without it cannot start, and says how to build it.
#   Where the library is looked for, first found wins:
#   * harness/platform/bin/: where a desktop build stages it (desktop/electron/build.cjs), and where
#     the Docker backend image's build stage puts its own (desktop/windows/backend/Dockerfile);
#   * harness/platform/bin/linux-x64/ or linux-arm64/, on Linux: the one the Windows package carries
#     for its Linux VM and for a saved Linux machine, which get their copy of Haskap from that PC
#     (harness/machines/windows_vm.py, machine_guest.py);
#   * harness/platform/shared/native/target/release/: a checkout's, built by setup.sh or
#     `cargo build --release` there. One older than its own source is refused, because it would
#     answer by yesterday's rules.
# Used by: harness.entries.broker, kinds, overlaps, signals and target; harness.record.jsonl, library and redaction; harness.paths; harness.platform.native_build and leaving; tests/platform/test_native_library.py.

from __future__ import annotations

import contextlib
import functools
import importlib.util
import os
import platform
import re
import stat
import sys
from importlib.machinery import ExtensionFileLoader
from pathlib import Path

NAME = "haskap_native"
PLATFORM = Path(__file__).resolve().parent
PROJECT = PLATFORM / "shared" / "native"
# The folder of the library carried for each Linux machine, by the machine's own name.
CARRIED = {"x86_64": "linux-x64", "aarch64": "linux-arm64"}
BUILD = "cargo build --release --locked --manifest-path harness/platform/shared/native/Cargo.toml"


# Returns: The file cargo makes of the library ``name`` on this system.
def file_of(name: str) -> str:
    return {"win32": f"{name}.dll", "darwin": f"lib{name}.dylib"}.get(sys.platform, f"lib{name}.so")


FILE = file_of(NAME)


# Returns: Where a library that was built elsewhere may be, in the order looked at (see the header).
def staged() -> list[Path]:
    carried = CARRIED.get(platform.machine()) if sys.platform == "linux" else None
    return [PLATFORM / "bin" / FILE, *([PLATFORM / "bin" / carried / FILE] if carried else [])]


# Returns: Where the library may be, in the order looked at (see the header).
def candidates() -> list[Path]:
    return [*staged(), PROJECT / "target" / "release" / FILE]


# Returns: Whether a checkout's library at ``path`` was built before its source last changed (the
#   files cargo noted beside it, its name with ".d": "<what was made>: <source> <source> ..." a line;
#   one that is not there means a checkout that was moved, or a file taken away).
def _is_old(path: Path) -> bool:
    noted = path.with_suffix(".d")
    if not noted.is_file():
        return False
    built = path.stat().st_mtime
    # (Every program of Haskap's asks this as it starts, of some 200 files: one look at each, no more.)
    for line in noted.read_text(encoding="utf-8").splitlines():
        for source in re.findall(r"(?:\\ |\S)+", line.partition(": ")[2]):
            try:
                of = os.stat(source.replace("\\ ", " "))
            except OSError:
                return True
            if of.st_mtime > built or not stat.S_ISREG(of.st_mode):
                return True
    return False


# Returns: Whether this copy of Haskap carries the library for Linux too (the Windows package does:
#   desktop/electron/build.cjs), so that a Linux guest given the copy has nothing to build.
def carried_for_linux() -> bool:
    return all((PLATFORM / "bin" / tag / f"lib{NAME}.so").is_file() for tag in CARRIED.values())


# Returns: The library's file.
# Errors: ImportError, saying how to build it, when it is not here or older than its source.
def library() -> Path:
    *elsewhere, built = candidates()
    for path in elsewhere:
        if path.is_file():
            return path
    if not built.is_file():
        raise ImportError(f"Haskap's native library is not built. Run ./setup.sh, or, in {PLATFORM.parents[1]}: {BUILD}")
    if _is_old(built):
        raise ImportError("Haskap's native library is older than its source. "
                          f"Run ./setup.sh, or, in {PLATFORM.parents[1]}: {BUILD}")
    return built


# Asks the system for all of file ``path`` at once: it is used from end to end as it is loaded, which a hard disk that
#   has not read it yet would otherwise go back and forth for. (A request for more than a piece may be cut short unsaid.)
def _read_ahead(path: str, piece: int = 128 * 1024) -> None:
    if not hasattr(os, "posix_fadvise"):
        return
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        try:
            for at in range(0, os.fstat(fd).st_size, piece):
                os.posix_fadvise(fd, at, piece, os.POSIX_FADV_WILLNEED)
        finally:
            os.close(fd)


# Returns: The module haskap_native, loaded once.
# Errors: ImportError (see library), or the system's own when it cannot load the file.
@functools.cache
def _module():
    loader = ExtensionFileLoader(NAME, str(library()))
    _read_ahead(loader.path)
    spec = importlib.util.spec_from_file_location(NAME, loader.path, loader=loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


# Returns: Whether this process holds the library.
def loaded() -> bool:
    return _module.cache_info().currsize > 0


# Returns: The functions of the library's part ``name`` ("kinds").
def part(name: str):
    return getattr(_module(), name)


# Returns: YAML document ``text`` as Python data, as PyYAML's safe loader reads it, much faster (model/yaml.rs).
# Errors: PyYAML's (yaml_error); ImportError without the library.
def yaml(text: str):
    return part("manifest").yaml(text)


# Returns: The error of a text that is no YAML. PyYAML is loaded for it: name it in the ``except`` that needs it.
def yaml_error() -> type[Exception]:
    import yaml

    return yaml.YAMLError


# Returns: ``value`` as text Rust can hold: half of a surrogate pair (half an emoji, which JSON may
#   carry) as the replacement character.
def text(value) -> str:
    return re.sub("[\ud800-\udfff]", "\ufffd", str(value))
