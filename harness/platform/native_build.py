# harness/platform/native_build.py
# Purpose: Builds the parts of Haskap that are Rust, in a checkout (the desktop app and the Docker
#   backend image bring theirs built, in harness/platform/bin): each folder of
#   harness/platform/<system>/ with a Cargo.toml, unless that names other systems
#   ([package.metadata.haskap] platforms).
#     python -m harness.platform.native_build            builds them, saying a line for each
#     python -m harness.platform.native_build needed     builds only what Haskap cannot start without
#     python -m harness.platform.native_build packages   prints the packages that needs and lacks
#   A library (crate-type "cdylib": shared/native, the part of Haskap's backend that is Rust) is
#   needed: Haskap cannot start without it (harness.platform.native). A program (the exec check's
#   supervisor, the per-tool-call helper) has a Python equivalent, used where it does not build.
#   Rust is this computer's own when recent enough (rust-version in shared/native/Cargo.toml), else,
#   on Linux, the one config/toolchains.yaml pins (rust, rust_std, rust_cargo): the three parts
#   downloaded, each checked against its sha256, and unpacked into rust-<version> under the toolchains.
# Used by: setup.sh; harness.machines.windows_vm and machine_guest ("needed", in the guest);
#   tests/platform/test_native_library.py.

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from harness.platform import native
from harness.runtime import toolchains
from harness.runtime.run_env import subprocess_env

SYSTEM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
BUILD_SECONDS = 7200
# The declarations of config/toolchains.yaml that make one Rust.
PARTS = ("rust", "rust_std", "rust_cargo")


# One Cargo project: its folder, the file of its own that Haskap uses, and whether Haskap needs it.
@dataclass(frozen=True)
class Project:
    folder: Path
    file: str
    needed: bool


# Something that stops the build, said to the person.
class BuildError(Exception):
    pass


# Returns: The projects under ``platform`` (harness/platform) that this system builds.
def projects(platform: Path = native.PLATFORM) -> list[Project]:
    out = []
    for manifest in sorted(platform.glob("*/*/Cargo.toml")):
        made = tomllib.loads(manifest.read_text(encoding="utf-8"))
        package, library = made["package"], made.get("lib", {})
        systems = package.get("metadata", {}).get("haskap", {}).get("platforms")
        if systems and SYSTEM not in systems:
            continue
        if "cdylib" in library.get("crate-type", []):
            out.append(Project(manifest.parent, native.file_of(library.get("name") or package["name"].replace("-", "_")), True))
        else:
            name = next((b["name"] for b in made.get("bin", [])), package["name"])
            out.append(Project(manifest.parent, name + (".exe" if SYSTEM == "windows" else ""), False))
    return out


# Returns: The oldest Rust that builds the library.
def _oldest() -> str:
    return tomllib.loads((native.PROJECT / "Cargo.toml").read_text(encoding="utf-8"))["package"]["rust-version"]


# Returns: ``version`` as numbers to compare ("1.89.0-nightly": (1, 89, 0)).
def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version.partition("-")[0].split(".") if n.isdigit())


# Returns: This computer's cargo when it is recent enough, else None.
def _cargo_here() -> str | None:
    cargo = shutil.which("cargo")
    if cargo is None:
        return None
    try:
        said = subprocess.run([cargo, "--version"], capture_output=True, text=True, timeout=60, check=False,
                              env=subprocess_env(dict(os.environ), harness_tools=False)).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return cargo if len(said) > 1 and _numbers(said[1]) >= _numbers(_oldest()) else None


# Returns: The parts of Haskap's own Rust as config/toolchains.yaml pins them for this machine ([] on a
#   system or a machine it is not pinned for).
def _pinned() -> list[dict]:
    if SYSTEM != "linux" or toolchains.machine() not in ("x86_64", "aarch64"):
        return []
    return [toolchains.declared_one(name) for name in PARTS]


# Returns: The folder Haskap's own Rust is (or would be) in.
def rust_home(parts: list[dict]) -> Path:
    return toolchains.install_root() / f"rust-{parts[0]['version']}"


# Returns: Whether Haskap's own Rust is there, whole (its marker is written last).
def _rust_ready(parts: list[dict]) -> bool:
    marker = rust_home(parts) / toolchains.MARKER
    return marker.is_file() and marker.read_text(encoding="utf-8").strip() == parts[0]["sha256"]


# Downloads and unpacks Haskap's own Rust, unless it is there.
# Returns: Its folder.
# Errors: BuildError when a part is not what its sha256 pins, or cannot be downloaded.
def _own_rust(parts: list[dict]) -> Path:
    home = rust_home(parts)
    if _rust_ready(parts):
        return home
    print(f"  Rust {parts[0]['version']}: downloading, then checking it against its pinned sha256", flush=True)
    home.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home.parent, prefix=".rust-") as tmp:
        made = Path(tmp) / "home"
        for part in parts:
            url, archive = part["url"], Path(tmp) / Path(part["url"]).name
            try:
                with urllib.request.urlopen(url, timeout=300) as answer, archive.open("wb") as fh:
                    shutil.copyfileobj(answer, fh)
            except OSError as exc:
                raise BuildError(f"Downloading Rust failed ({url}: {exc}). Check the connection, then run ./setup.sh again.") from exc
            with archive.open("rb") as fh:
                got = hashlib.file_digest(fh, "sha256").hexdigest()
            if got != part["sha256"]:
                raise BuildError(f"{url} has sha256 {got}, not the pinned {part['sha256']}. It was not used.")
            with tarfile.open(archive) as tar:
                tar.extractall(made, members=_stripped(tar), filter="data")
        (made / toolchains.MARKER).write_text(parts[0]["sha256"] + "\n", encoding="utf-8")
        if home.exists():
            home.rename(Path(tmp) / "replaced")
        made.rename(home)
    return home


# Yields: The members of a Rust part's archive without its two leading folders (rustc-<version>-
#   <machine>/rustc/bin/rustc: bin/rustc), so that the parts make one Rust.
def _stripped(tar):
    for member in tar:
        rest = member.name.split("/", 2)
        if len(rest) == 3 and rest[2] != "manifest.in":
            links = {"linkname": member.linkname.split("/", 2)[2]} if member.islnk() else {}
            yield member.replace(name=rest[2], **links, deep=False)


# Returns: The projects still to build (one staged beside the source is not).
def _wanted() -> list[Project]:
    return [p for p in projects() if not any((place.parent / p.file).is_file() for place in native.staged())]


# Returns: The packages the build needs that this computer lacks: a C compiler, which Rust links with.
def packages() -> list[str]:
    if SYSTEM != "linux" or not _wanted() or shutil.which("cc"):
        return []
    return [name for part in _pinned() for name in part.get("build_packages") or []]


# Builds every project this system needs, saying a line for each; with ``only_needed``, only those
#   Haskap cannot start without.
# Errors: BuildError when Haskap's library cannot be built.
def build(only_needed: bool = False) -> None:
    here = [p for p in projects() if p.needed or not only_needed]
    wanted, base = [p for p in _wanted() if p in here], dict(os.environ)
    cargo = _cargo_here() if wanted else None
    if wanted and cargo is None:
        parts = _pinned()
        if not parts:
            raise BuildError(f"Haskap's native library needs Rust {_oldest()} or newer: install it from https://rustup.rs, "
                             "then run this again.")
        home = _own_rust(parts)
        cargo = str(home / "bin" / "cargo")
        base |= {"PATH": os.pathsep.join([str(home / "bin"), base.get("PATH", os.defpath)]), "CARGO_HOME": str(home / "crates")}
    env = subprocess_env(base, harness_tools=False)
    for project in here:
        name = project.folder.relative_to(native.PLATFORM).as_posix()
        if project not in wanted:
            print(f"Native part {name}: staged")
            continue
        if project.needed:
            print(f"Native part {name}: building; the first time takes a few minutes, longer on a slow computer", flush=True)
        # (In the project's own folder, so its .cargo/config.toml applies: the sandbox helpers are static.)
        done = subprocess.run([cargo, "build", "--quiet", "--release", "--locked"], cwd=project.folder, env=env, text=True,
                              capture_output=True, encoding="utf-8", errors="replace", timeout=BUILD_SECONDS, check=False)
        if done.returncode == 0:
            print(f"Native part {name}: built", flush=True)
        elif project.needed:
            told, lacking = "\n".join(done.stderr.strip().splitlines()[-30:]), " ".join(packages())
            raise BuildError(f"{told}\nHaskap's native library ({name}) did not build (above), and Haskap cannot start without it."
                             + (f" This computer lacks a C compiler ({lacking})." if lacking else ""))
        else:
            print(f"Native part {name}: did not build; its Python equivalent is used", flush=True)


def main(argv: list[str]) -> int:
    if argv == ["packages"]:
        print(" ".join(packages()))
        return 0
    try:
        build(only_needed=argv == ["needed"])
    except (BuildError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
