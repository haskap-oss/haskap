# harness/entries/py_source_build.py
# Purpose: Builds the Python packages an entry's environment needs that their projects publish
#   only as source (install.environments' ``builds``), at install time, inside a jail of their
#   own with no network: each source archive is fetched by its pinned URL and checked against
#   its sha256 first; the build runs the pinned uv's `uv build --wheel --no-build-isolation
#   --offline` with the environment's own Python, whose packages (and the build requirements,
#   from a hash-locked lockfile of their own) are installed beforehand from wheels only; its C
#   and C++ compiler is the pinned Zig (`zig cc`, `zig c++`), its archiver Zig's, with the
#   pinned CMake and Ninja, the way Hermes Agent's source builds are made
#   (adapters/hermes_agent_adapter/extras.py). The computer's own compilers are not used: only
#   Zig's programs are named to the build (CC, CXX, AR, LDSHARED, CMAKE_TOOLCHAIN_FILE). Each
#   wheel built is installed into the environment before the next archive is built, so a later
#   one may need an earlier one, then the environment is the entry's like any other.
# Used by: harness.entries.install (_environments_into), tests/entries/test_install_environments.py.
#
# A builds file (a manifest's ``builds``) holds one source archive per line, in build order:
#   <https URL of the archive> --hash=sha256:<64 hex>     # comments and blank lines are ignored
# A line whose file is a wheel (its name ends .whl; a URL fragment names it where the address
# does not) is a wheel its project publishes away from the package index: installed as it is.
# Optional ` --env NAME=VALUE` items after the hash are settings that one build reads (a
# project's documented switch, such as its own option to skip a GPU part); a variable that
# would change where programs or libraries come from is refused.

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# The longest one archive's build may take.
BUILD_TIMEOUT = 3600
# The Zig programs each build is given, by the name a build calls them by.
ZIG_PROGRAMS = {"cc": "cc", "gcc": "cc", "clang": "cc", "c++": "c++", "g++": "c++",
                "clang++": "c++", "ar": "ar", "ranlib": "ranlib"}
# The pinned build tools (config/toolchains.yaml) a build runs on.
TOOLS = ("zig", "cmake", "ninja")
# The CMake toolchain file that names Zig's programs to a build that runs CMake itself.
CMAKE_TOOLCHAIN = Path(__file__).resolve().with_name("py_source_build.cmake")
_LINE = re.compile(r"^(https://\S+)\s+--hash=sha256:([0-9a-f]{64})((?:\s+--env\s+\S+)*)\s*$")
_REFUSED_ENV = ("PATH", "HOME", "LD_", "PYTHON", "CC", "CXX", "AR", "LDSHARED", "LDCXXSHARED",
                "CMAKE_TOOLCHAIN_FILE", "UV_", "PIP_", "HASKAP_", "DYLD_")


class BuildError(ValueError):
    pass


@dataclass(frozen=True)
class Archive:
    url: str
    sha256: str
    env: dict[str, str] = field(default_factory=dict)

    # Its file's name: the URL's fragment when it has one (a project that publishes its wheel
    # at an address without its name, such as paperclip.gxl.ai/paperclip.whl), else the
    # address's last part.
    @property
    def filename(self) -> str:
        base, _, fragment = self.url.partition("#")
        return fragment or base.rsplit("/", 1)[-1].split("?", 1)[0]

    # Whether it is a wheel its project publishes away from the package index: installed as
    # it is (checked against its sha256 like any archive), never built.
    @property
    def is_wheel(self) -> bool:
        return self.filename.endswith(".whl")


# Returns: The archives of builds file ``path``, in build order.
# Errors: BuildError for a line that is not an https URL with its sha256, or a refused setting.
def read_builds(path: Path) -> list[Archive]:
    out: list[Archive] = []
    for n, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            raise BuildError(f"{path.name} line {n}: not '<https URL> --hash=sha256:<hex>'")
        env: dict[str, str] = {}
        for item in m.group(3).split("--env")[1:]:
            k, _, v = item.strip().partition("=")
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k) or k.startswith(_REFUSED_ENV):
                raise BuildError(f"{path.name} line {n}: a build may not be given {k!r}")
            env[k] = v
        out.append(Archive(m.group(1), m.group(2), env))
    if not out:
        raise BuildError(f"{path.name} names no source archive")
    names = [a.filename for a in out]
    if len(set(names)) != len(names):
        raise BuildError(f"{path.name} names an archive twice")
    return out


# Returns: (the folders a build's PATH starts with, the variables naming Zig's programs to it)
#   for the build folder ``build``, from the pinned tools' homes ``homes`` ({"zig": Path, ...}).
# Side effects: Writes the compiler programs (each a two-line shell script running Zig) into
#   ``build``/bin.
def toolchain_env(build: Path, homes: dict[str, Path]) -> tuple[list[str], dict[str, str]]:
    from harness.runtime import toolchains

    decl = toolchains.declared()

    def program(name: str) -> Path:
        return homes[name] / str((decl.get(name) or {}).get("binary", name))

    zig = program("zig")
    bin_dir = build / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, sub in ZIG_PROGRAMS.items():
        f = bin_dir / name
        f.write_text(f"#!/bin/sh\nexec {shlex.quote(str(zig))} {sub} \"$@\"\n", encoding="utf-8")
        f.chmod(0o755)
    env = {"CC": str(bin_dir / "cc"), "CXX": str(bin_dir / "c++"), "AR": str(bin_dir / "ar"),
           "HASKAP_RANLIB": str(bin_dir / "ranlib"),
           "LDSHARED": f"{bin_dir / 'cc'} -pthread -shared",
           "LDCXXSHARED": f"{bin_dir / 'c++'} -pthread -shared",
           "CMAKE_TOOLCHAIN_FILE": str(CMAKE_TOOLCHAIN),
           "CMAKE_GENERATOR": "Ninja", "CMAKE_MAKE_PROGRAM": str(program("ninja")),
           "ZIG_GLOBAL_CACHE_DIR": str(build / "zig-cache"),
           "ZIG_LOCAL_CACHE_DIR": str(build / "zig-cache")}
    return [str(bin_dir), str(program("cmake").parent), str(program("ninja").parent)], env


# Returns: The pinned build tools' homes, {"zig": Path, "cmake": Path, "ninja": Path}.
# Errors: BuildError when one is not installed as pinned (./setup.sh installs them, or
#   harness.runtime.toolchain_install for one tool).
def tool_homes() -> dict[str, Path]:
    from harness.runtime import toolchain_install, toolchains

    homes: dict[str, Path] = {}
    for name in TOOLS:
        found = toolchains.pinned_tool(name)
        if found is None:
            try:
                toolchain_install.install_pinned_tool(name)
            except Exception as exc:  # said to the person as the refusal
                raise BuildError(f"the pinned {name} could not be installed: {exc}") from exc
            found = toolchains.pinned_tool(name)
        if found is None:
            raise BuildError(f"the pinned {name} is not installed")
        homes[name] = toolchains.pinned_tool_home(name)
    return homes


# Builds each of ``archives`` (already fetched into ``sources``, by filename) into a wheel and
# installs it into the environment ``venv`` with the pinned ``uv``, in order. ``tmp`` holds the
# build folder; ``interpreter`` is the prefix of the Python ``venv`` runs on (readable in the
# jail); ``readable`` more folders the build reads (the main environment a layered one is
# over). The archives are fetched and checked against their sha256 by the caller; a wheel
# among them is installed as it is.
# Returns: The wheels built (in the build folder under ``tmp``), in order.
# Errors: BuildError when a build fails (its last lines), or the jail cannot be made.
def build_into(venv: Path, archives: list[Archive], sources: Path, *, uv: Path,
               interpreter: Path | None, tmp: Path, say=None,
               readable: tuple[Path, ...] = ()) -> list[Path]:
    from harness.runtime import sandbox
    from harness.runtime.run_env import subprocess_env

    if sys.platform == "darwin" and any(not a.is_wheel for a in archives):
        # Its sandbox is bubblewrap's alone; on macOS a build is refused, never run outside one
        # (harness.entries.install.mac_refusal says so before anything is downloaded).
        raise BuildError("a build from source runs only in bubblewrap's sandbox on Linux; on "
                         "macOS it is not built unconfined")
    # The build tools only when something is built (a wheel is installed as it is).
    homes = tool_homes() if any(not a.is_wheel for a in archives) else {}
    build = Path(tempfile.mkdtemp(prefix="build-", dir=tmp))
    out = build / "wheels"
    out.mkdir()
    folders, tool_env = toolchain_env(build, homes) if homes else ([], {})
    py = venv / "bin" / "python"
    built: list[Path] = []
    for n, a in enumerate(archives):
        if a.is_wheel:
            wheel = out / a.filename
            shutil.copyfile(sources / a.filename, wheel)
            _install(uv, py, wheel, build, a)
            built.append(wheel)
            continue
        if say is not None:
            say(f"Building {a.filename} from source", n, len(archives))
        binds = sandbox.Binds()
        binds.add_ro(Path(uv).resolve().parent, venv, sources, *homes.values(),
                     CMAKE_TOOLCHAIN.parent, interpreter, *readable)
        binds.writable.append(build)
        private = Path(tempfile.mkdtemp(prefix="jail-tmp-", dir=build))
        # Through subprocess_env: the entry's own build variables (a.env) are catalog data,
        # and a credential named among them is stripped like any other.
        env = subprocess_env(
            {"PATH": os.pathsep.join([*folders, str(venv / "bin"), "/usr/bin", "/bin"]),
             "HOME": str(Path.home()), "LANG": "C.UTF-8",
             "UV_CACHE_DIR": str(build / "uv-cache"), "UV_NO_CONFIG": "1",
             "UV_PYTHON_DOWNLOADS": "never", "UV_OFFLINE": "1", "SOURCE_DATE_EPOCH": "315532800",
             **tool_env, **a.env},
            harness_tools=False)
        cmd = [str(uv), "build", "--wheel", "--no-build-isolation", "--offline", "--quiet",
               "--python", str(py), "--out-dir", str(out), str(sources / a.filename)]
        argv = sandbox.bwrap_argv(cmd, binds, private_tmp=private, cwd=build, network=False)
        argv[0] = shutil.which("bwrap") or argv[0]
        # No network at all, not even the computer's loopback: a fresh one of its own.
        argv.insert(1, "--unshare-net")
        before = {p.name for p in out.glob("*.whl")}
        proc = subprocess.run(argv, env=env, capture_output=True, text=True,
                              timeout=BUILD_TIMEOUT, check=False)
        made = sorted({p.name for p in out.glob("*.whl")} - before)
        if proc.returncode != 0 or len(made) != 1:
            tail = (proc.stderr or proc.stdout or "no detail").strip().splitlines()[-6:]
            raise BuildError(f"building {a.filename} from source failed: " + " | ".join(tail)[-900:])
        wheel = out / made[0]
        _install(uv, py, wheel, build, a)
        built.append(wheel)
    return built


# Installs ``wheel`` (built from, or being, archive ``a``) into the environment of ``py`` with
# the pinned ``uv``, from the file alone (no index, no dependencies).
# Errors: BuildError when uv refuses it.
def _install(uv: Path, py: Path, wheel: Path, build: Path, a: Archive) -> None:
    proc = subprocess.run([str(uv), "pip", "install", "--quiet", "--python", str(py),
                           "--no-deps", "--no-index", "--offline", str(wheel)],
                          env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
                               "UV_CACHE_DIR": str(build / "uv-cache"), "UV_NO_CONFIG": "1",
                               "UV_PYTHON_DOWNLOADS": "never"},
                          capture_output=True, text=True, timeout=600, check=False)
    if proc.returncode != 0:
        raise BuildError(f"installing the wheel of {a.filename} failed: "
                         + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
