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
#   An environment that declares a CUDA build toolchain (install.environments ``cuda``) is built
#   with that toolchain's GCC, binutils and nvcc in Zig's place (harness.entries.cuda_toolchain:
#   conda-forge's GCC and NVIDIA's CUDA packages, pinned by sha256), CUDA_HOME its folder.
#   On Windows the jail is Haskap's own Windows one (an AppContainer and job with no network,
#   harness.platform.windows.windows_jail), given the same folders; Zig's Windows build compiles for
#   x86_64-windows-gnu (MinGW-w64 on the UCRT, Python's own C runtime), named to setuptools as
#   its mingw32 compiler (CC, CXX and a configuration file DIST_EXTRA_CONFIG names), and links
#   against the interpreter's own import library (libs\python3XY.lib); a build that runs CMake
#   itself has no toolchain file there yet.
# Used by: harness.entries.install (_environments_into), tests/entries/test_install_environments.py.
#
# A builds file (a manifest's ``builds``) holds one source archive per line, in build order:
#   <https URL of the archive> --hash=sha256:<64 hex>     # comments and blank lines are ignored
# A line whose file is a wheel (its name ends .whl; a URL fragment names it where the address
# does not) is a wheel its project publishes away from the package index: installed as it is.
# Optional ` --env NAME=VALUE` items after the hash are settings that one build reads (a
# project's documented switch, such as its own option to skip a GPU part); a variable that
# would change where programs or libraries come from is refused. "{install}" in a value is the
# installation being made (JAVA_HOME={install}/jdk), read-only in the build's jail.
# ` --sub <folder>` after a source archive's hash builds that folder of it (a package kept in a
# subfolder of its repository: TRELLIS.2's o-voxel), its `+` lines still unpacked at the top.
# A line `+ <https URL> --hash=sha256:<64 hex>` under a source archive is a file its setup.py
# would otherwise download while it builds (PufferLib's Raylib and Box2D releases): fetched by
# its sha256 like the archive and unpacked (.zip, .tar.gz) into the archive's own source
# folder before the build, so its setup.py finds it there and downloads nothing. With
# ` --to <folder>` after its hash it is a git submodule's or a dependency's own archive (one top
# folder, GitHub's or GitLab's of a commit): its top folder's contents unpacked at that folder of
# the source (CuMesh's third_party/cubvh, o-voxel's third_party/eigen), which may be there empty.
# "{source}" in a --env value is the archive's unpacked source folder (a build finds its own
# dependencies there: CMAKE_PREFIX_PATH naming a `+` wheel's CMake package, Kimodo's Eigen).
# ` --pure <path>[,<path>]` last on a source archive's line says its package is plain Python (the
# folder or the single module at that path of the archive; another single file is a command of
# it: fitparse's scripts/fitdump) and is put in place without a build:
# Haskap writes the wheel itself (pure_wheel), its files as the archive has them, and runs
# nothing of the archive's, so it needs no sandbox and works on a Mac too.
# ` --npm <folder> [--legacy-peer-deps] --npx <command...>` last on a source archive's line is
# a web client its package carries built (viser's src/viser/client, whose build/ its wheel
# holds; its Python would otherwise build it at run time with a Node it downloads): that
# folder of the package has its own package.json and package-lock.json, pinned with the
# archive by its sha256; its packages are installed there by npm ci on the pinned Node from
# the registry, each checked against the lock's integrity hash, no install script run, this
# platform's optional packages taken (--legacy-peer-deps as the project's own install
# passes it), then the command (the rest of the line: what the project runs, `vite build
# --base ./ --outDir build`) is run there by `npm exec` on the pinned Node, in the build's jail
# with no network and nothing installed, and node_modules removed before the package is built.

from __future__ import annotations

import dataclasses
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from harness.runtime import file_lock, toolchains

# The longest one archive's build may take.
BUILD_TIMEOUT = 3600
# The Zig programs each build is given, by the name a build calls them by.
ZIG_PROGRAMS = {"cc": "cc", "gcc": "cc", "clang": "cc", "c++": "c++", "g++": "c++",
                "clang++": "c++", "ar": "ar", "ranlib": "ranlib"}
# The pinned build tools (config/toolchains.yaml) a build runs on.
TOOLS = ("zig", "cmake", "ninja")
# The CMake toolchain file that names Zig's programs to a build that runs CMake itself.
CMAKE_TOOLCHAIN = Path(__file__).resolve().with_name("py_source_build.cmake")
_LINE = re.compile(r"^(https://\S+)\s+--hash=sha256:([0-9a-f]{64})"
                   r"(?:\s+--sub\s+([A-Za-z0-9_./+-]+))?((?:\s+--env\s+\S+)*)"
                   r"(?:\s+--npm\s+([A-Za-z0-9_./+-]+)(\s+--legacy-peer-deps)?"
                   r"\s+--npx((?:\s+[A-Za-z0-9_./=:@+-]+)+))?"
                   r"(?:\s+--pure\s+([A-Za-z0-9_./,+-]+))?\s*$")
_WITH = re.compile(r"^\+\s+(https://\S+)\s+--hash=sha256:([0-9a-f]{64})"
                   r"(?:\s+--to\s+([A-Za-z0-9_./+-]+))?\s*$")
_REFUSED_ENV = ("PATH", "HOME", "LD_", "PYTHON", "CC", "CXX", "AR", "LDSHARED", "LDCXXSHARED",
                "CMAKE_TOOLCHAIN_FILE", "UV_", "PIP_", "HASKAP_", "DYLD_")


class BuildError(ValueError):
    pass


@dataclass(frozen=True)
class Archive:
    url: str
    sha256: str
    env: dict[str, str] = field(default_factory=dict)
    # The files unpacked into its source folder before it is built (`+` lines).
    extras: tuple[Archive, ...] = ()
    # An extra's folder in the source its one top folder is unpacked at (`--to`); "" for the
    #   source folder itself, as it is.
    to: str = ""
    # The folder of the archive that is the package built (`--sub`: o-voxel in TRELLIS.2's
    #   repository), its extras still unpacked from the archive's top; "" for its top.
    sub: str = ""
    # The folder of the package built (``sub``, or the source's top) holding a web client
    #   built before it (`--npm`: viser's src/viser/client); "" for none.
    npm: str = ""
    # Whether its npm ci is given --legacy-peer-deps (as the project's own install is).
    npm_legacy_peer_deps: bool = False
    # The command `npm exec` runs in that folder to build it (`--npx`: vite build ...).
    npx: tuple[str, ...] = ()
    # The archive's plain Python folders, modules and commands put in place without a build
    #   (`--pure`: jieba's jieba, docopt's docopt.py); () for an archive that is built.
    pure: tuple[str, ...] = ()

    # Whether it is unpacked to be built (its extras, a subfolder, or a web client to build
    # first), rather than built from its archive as it is.
    @property
    def unpacked(self) -> bool:
        return bool(self.extras or self.sub or self.npm)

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

    # Whether something of the archive's own runs to install it (its build), which needs the
    # sandbox: neither a wheel nor plain Python put in place (``pure``).
    @property
    def is_built(self) -> bool:
        return not (self.is_wheel or self.pure)


# Returns: The archives of builds file ``path``, in build order.
# Errors: BuildError for a line that is not an https URL with its sha256, or a refused setting.
def read_builds(path: Path) -> list[Archive]:
    out: list[Archive] = []
    for n, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        w = _WITH.match(line)
        if w:
            if not out or not out[-1].is_built or not w.group(1).split("?")[0].endswith(
                    (".zip", ".tar.gz")):
                raise BuildError(f"{path.name} line {n}: a '+' line is a .zip or .tar.gz under "
                                 "a source archive")
            to = w.group(3) or ""
            if to and (to.startswith("/") or ".." in Path(to).parts):
                raise BuildError(f"{path.name} line {n}: a '+' line's --to is a folder of the "
                                 "source")
            last = out[-1]
            out[-1] = dataclasses.replace(
                last, extras=(*last.extras, Archive(w.group(1), w.group(2), to=to)))
            continue
        m = _LINE.match(line)
        if not m:
            raise BuildError(f"{path.name} line {n}: not '<https URL> --hash=sha256:<hex>'")
        env: dict[str, str] = {}
        sub = m.group(3) or ""
        if sub and (sub.startswith("/") or ".." in Path(sub).parts):
            raise BuildError(f"{path.name} line {n}: --sub is a folder of the archive")
        for item in m.group(4).split("--env")[1:]:
            k, _, v = item.strip().partition("=")
            if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k) or k.startswith(_REFUSED_ENV):
                raise BuildError(f"{path.name} line {n}: a build may not be given {k!r}")
            if "{" in v.replace("{install}", "").replace("{source}", ""):
                raise BuildError(f"{path.name} line {n}: {k}'s placeholders are {{install}} "
                                 "and {source}")
            env[k] = v
        npm = m.group(5) or ""
        if npm and (npm.startswith("/") or ".." in Path(npm).parts):
            raise BuildError(f"{path.name} line {n}: --npm is a folder of the package")
        if npm and m.group(1).split("#")[0].split("?")[0].endswith(".whl"):
            raise BuildError(f"{path.name} line {n}: a wheel has no web client to build")
        pure = tuple(m.group(8).split(",")) if m.group(8) else ()
        if any(not p or p.startswith("/") or ".." in Path(p).parts for p in pure):
            raise BuildError(f"{path.name} line {n}: --pure names folders and files of the "
                             "archive")
        if pure and (sub or env or npm
                     or not m.group(1).split("#")[0].split("?")[0].endswith((".tar.gz", ".zip"))):
            raise BuildError(f"{path.name} line {n}: --pure is for a .tar.gz or .zip that is "
                             "not built, so it has no build setting")
        out.append(Archive(m.group(1), m.group(2), env, sub=sub, npm=npm, pure=pure,
                           npm_legacy_peer_deps=bool(m.group(6)),
                           npx=tuple((m.group(7) or "").split())))
    if not out:
        raise BuildError(f"{path.name} names no source archive")
    names = [x.filename for a in out for x in (a, *a.extras)]
    if len(set(names)) != len(names):
        raise BuildError(f"{path.name} names an archive twice")
    return out


# What a plain Python package never holds: a source or a library a build would compile or load.
_COMPILED = (".pyx", ".c", ".cc", ".cpp", ".f", ".f90", ".rs", ".so", ".pyd", ".dll", ".dylib")


# Returns: {its path in the archive without the archive's own top folder: its bytes} for every
#   file of the source archive at ``path`` (.tar.gz or .zip), read, nothing unpacked.
# Errors: BuildError for a path that leaves the archive, or an archive that cannot be read.
def _files_of(path: Path) -> dict[str, bytes]:
    import tarfile
    import zipfile

    found: dict[str, bytes] = {}
    try:
        if path.name.endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                found = {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}
        else:
            with tarfile.open(path) as t:
                for i in t:
                    if i.isfile():
                        found[i.name] = t.extractfile(i).read()
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise BuildError(f"{path.name} could not be read: {exc}") from None
    out = {}
    for name, data in found.items():
        parts = name.removeprefix("./").split("/")
        if ".." in parts or name.startswith("/") or "\\" in name:
            raise BuildError(f"{path.name} holds a path outside it: {name!r}")
        if len(parts) > 1:
            out["/".join(parts[1:])] = data
    return out


# Returns: The "Requires-Dist" lines of a setuptools requires.txt ``text`` (an archive's
#   *.egg-info), as a build writes them: "[extra:marker]" heads the packages of an extra, of a
#   marker, or of both.
def _requires_dist(text: str) -> str:
    out, when = [], ""
    for line in filter(None, map(str.strip, text.splitlines())):
        if line.startswith("["):
            extra, _, marker = line[1:-1].partition(":")
            extra = extra and f'extra == "{re.sub(r"[-_.]+", "-", extra).lower()}"'
            when = f"({marker}) and {extra}" if marker and extra else marker or extra
        else:
            out.append(f"Requires-Dist: {line}{f'; {when}' if when else ''}\n")
    return "".join(out)


# Writes the wheel of ``a``, a plain Python package (``--pure``), into ``out`` from its source
# archive at ``source``: the folders and modules it names, each file as the archive has it (at
# the top of site-packages: src/x is x), its commands (a file it names that is no module), with
# the archive's own PKG-INFO as its metadata, and the packages it needs and the entry points it
# declares from the archive's own *.egg-info where it has one.
# Nothing of the archive is run: neither its setup.py nor its package.
# Returns: The wheel.
# Errors: BuildError when a named path is not there, its folder holds something to compile, or it
#   does not say its name and version.
def pure_wheel(a: Archive, source: Path, out: Path) -> Path:
    import base64
    import hashlib
    import zipfile

    files = _files_of(source)
    info = files.get("PKG-INFO", b"").decode("utf-8", "replace")
    said = [re.search(rf"^{k}: *(\S+)", info, re.MULTILINE) for k in ("Name", "Version")]
    if not all(said):
        raise BuildError(f"{a.filename} does not say its name and version (PKG-INFO)")
    name, version = (re.sub(r"[^A-Za-z0-9.+!]+", "_", s.group(1)) for s in said)
    placed: dict[str, bytes] = {}
    commands: dict[str, bytes] = {}
    for p in (p.rstrip("/") for p in a.pure):
        top = p.rsplit("/", 1)[-1]
        if p in files and not p.endswith(".py"):
            # (A wheel's own mark for the environment's Python, which its installer fills in.)
            commands[f"{name}-{version}.data/scripts/{top}"] = re.sub(
                rb"\A#!.*python[\d.]*", b"#!python", files[p])
            continue
        here = {top + f[len(p):]: d for f, d in files.items() if f == p or f.startswith(p + "/")}
        if not here:
            raise BuildError(f"{a.filename} has no {p}")
        placed.update(here)
    compiled = sorted(f for f in placed if f.lower().endswith(_COMPILED))
    if compiled:
        raise BuildError(f"{a.filename} is not plain Python alone: {', '.join(compiled[:3])}")
    placed.update(commands)
    folder = f"{name}-{version}.dist-info"
    about = {f.rsplit("/", 1)[1]: d for f, d in files.items()
             if re.fullmatch(r"(?:src/)?[^/]+\.egg-info/(?:requires|entry_points)\.txt", f)}
    head, gap, body = files["PKG-INFO"].partition(b"\n\n")
    if b"\nRequires-Dist:" not in head:
        head = head.rstrip(b"\n") + b"\n" + _requires_dist(
            about.get("requires.txt", b"").decode("utf-8")).encode("utf-8").rstrip(b"\n")
    placed[f"{folder}/METADATA"] = head.rstrip(b"\n") + (gap + body if gap else b"\n")
    if about.get("entry_points.txt", b"").strip():
        placed[f"{folder}/entry_points.txt"] = about["entry_points.txt"]
    placed[f"{folder}/WHEEL"] = (b"Wheel-Version: 1.0\nGenerator: haskap\n"
                                 b"Root-Is-Purelib: true\nTag: py3-none-any\n")
    for f, d in files.items():
        if "/" not in f and f.upper().startswith(("LICEN", "COPYING", "NOTICE",
                                                                "AUTHORS")):
            placed[f"{folder}/licenses/{f}"] = d
    # (Each file's sha256 as a wheel's RECORD writes it: url-safe base64 without padding.)
    rows = [f"{f},sha256="
            f"{base64.urlsafe_b64encode(hashlib.sha256(d).digest()).rstrip(b'=').decode()},{len(d)}"
            for f, d in sorted(placed.items())]
    placed[f"{folder}/RECORD"] = "\n".join([*rows, f"{folder}/RECORD,,", ""]).encode("utf-8")
    wheel = out / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as z:
        for f, d in placed.items():
            entry = zipfile.ZipInfo(f, (1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o644 << 16
            z.writestr(entry, d, zipfile.ZIP_DEFLATED)
    return wheel


# Returns: (the folders a build's PATH starts with, the variables naming Zig's programs to it)
#   for the build folder ``build``, from the pinned tools' homes ``homes`` ({"zig": Path, ...}).
# Side effects: Writes the compiler programs (each a two-line shell script running Zig) into
#   ``build``/bin.
def toolchain_env(build: Path, homes: dict[str, Path]) -> tuple[list[str], dict[str, str]]:
    from harness.runtime import toolchains

    if sys.platform == "win32":
        return _windows_toolchain_env(build, homes)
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


# The setuptools configuration a Windows build reads (DIST_EXTRA_CONFIG): its compiler is the
# mingw32 one, whose programs are CC and CXX (Zig's), never Microsoft's Visual C++.
WINDOWS_SETUPTOOLS_CFG = "[build]\ncompiler = mingw32\n\n[build_ext]\ncompiler = mingw32\n"


# Returns: toolchain_env's answer on Windows: (the pinned tools' folders, the variables naming
#   Zig to setuptools as its mingw32 compiler). A program's path is given with "/" and quoted,
#   as setuptools splits CC the way a POSIX shell does.
# Side effects: Writes the setuptools configuration (WINDOWS_SETUPTOOLS_CFG) into ``build``.
def _windows_toolchain_env(build: Path, homes: dict[str, Path]) -> tuple[list[str], dict[str, str]]:
    decl = toolchains.declared()

    def program(name: str) -> Path:
        return homes[name] / str((decl.get(name) or {}).get("binary", name))

    zig = program("zig").as_posix()
    cfg = build / "setuptools-mingw.cfg"
    cfg.write_text(WINDOWS_SETUPTOOLS_CFG, encoding="utf-8")
    env = {"CC": f'"{zig}" cc', "CXX": f'"{zig}" c++', "AR": f'"{zig}" ar',
           "DIST_EXTRA_CONFIG": str(cfg),
           "CMAKE_GENERATOR": "Ninja", "CMAKE_MAKE_PROGRAM": str(program("ninja")),
           "ZIG_GLOBAL_CACHE_DIR": str(build / "zig-cache"),
           "ZIG_LOCAL_CACHE_DIR": str(build / "zig-cache")}
    return [str(program(t).parent) for t in TOOLS], env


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


# Returns: The pinned Node's home (config/toolchains.yaml node), which a web client (--npm) is
#   built on.
# Errors: BuildError when it is not installed as pinned and cannot be.
def pinned_node() -> Path:
    from harness.runtime import toolchain_install, toolchains

    found = toolchains.node()
    if found is None:
        try:
            toolchain_install.install_node()
        except Exception as exc:  # said to the person as the refusal
            raise BuildError(f"the pinned Node could not be installed: {exc}") from exc
        found = toolchains.node()
    if found is None:
        raise BuildError("the pinned Node is not installed")
    return Path(found["home"])


# Returns: Whether builds file ``path`` builds a web client (--npm), so the pinned Node is one
#   of its build tools; False for a file that cannot be read (refused where it is built).
def uses_node(path: Path) -> bool:
    try:
        return any(a.npm for a in read_builds(path))
    except (OSError, BuildError):
        return False


# Builds archive ``a``'s web client (its --npm folder of ``target``, the package's unpacked
# source) before the package, on the pinned Node at ``node``: npm ci from the folder's own
# package.json and package-lock.json (the archive's, pinned by its sha256), each package from
# the registry checked against the lock's integrity hash, no install script run, this
# platform's optional packages taken; then its --npx command by `npm exec`, in the build's
# jail (``binds``, ``private`` its /tmp) with no network, offline and installing nothing; then
# its node_modules removed, so the package built holds the client's build and not its tools.
# Errors: BuildError when the folder has no package.json and package-lock.json, npm ci fails,
#   or the command fails.
def _web_client(a: Archive, target: Path, build: Path, node: Path, binds, private: Path) -> None:
    from harness.runtime import jail_scope, sandbox
    from harness.runtime.run_env import subprocess_env
    from harness.runtime.toolchain_install import npm_ci

    client = target / a.npm
    if client.is_symlink() or not all((client / f).is_file() and not (client / f).is_symlink()
                                      for f in ("package.json", "package-lock.json")):
        raise BuildError(f"{a.filename} has no web client at {a.npm} (its package.json and "
                         "package-lock.json)")
    scratch = Path(tempfile.mkdtemp(prefix="npm-", dir=build))
    node_bin = node / "bin"
    proc = npm_ci(client, node_bin, scratch, optional=True,
                  legacy_peer_deps=a.npm_legacy_peer_deps)
    if proc.returncode != 0:
        raise BuildError(f"npm ci did not install {a.filename}'s {a.npm} packages: "
                         + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
    env = subprocess_env(
        {"PATH": f"{node_bin}:/usr/bin:/bin", "HOME": str(scratch), "LANG": "C.UTF-8",
         "npm_config_cache": str(scratch / "cache"),
         "npm_config_userconfig": str(scratch / "npmrc"),
         "npm_config_globalconfig": str(scratch / "npmrc-global"),
         "npm_config_update_notifier": "false", "npm_config_offline": "true",
         "npm_config_yes": "false", "DO_NOT_TRACK": "1", "CI": "1"},
        harness_tools=False)
    cmd = [*toolchains.npm_argv(node_bin), "exec", "--offline", "--no", "--", *a.npx]
    try:
        argv = sandbox.bwrap_argv(cmd, binds, private_tmp=private, cwd=client, network=False)
    except ValueError as exc:
        raise BuildError(str(exc)) from None
    argv[0] = shutil.which("bwrap") or argv[0]
    argv.insert(1, "--unshare-net")
    proc = subprocess.run(jail_scope.apart(argv), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=BUILD_TIMEOUT, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "no detail").strip().splitlines()[-6:]
        raise BuildError(f"building {a.filename}'s web client ({' '.join(a.npx)}) failed: "
                         + " | ".join(tail)[-900:])
    file_lock.rmtree(client / "node_modules", ignore_errors=True)


# Builds each of ``archives`` (already fetched into ``sources``, by filename) into a wheel and
# installs it into the environment ``venv`` with the pinned ``uv``, in order. ``tmp`` holds the
# build folder; ``interpreter`` is the prefix of the Python ``venv`` runs on (readable in the
# jail); ``readable`` more folders the build reads (the main environment a layered one is
# over); ``install`` the installation being made, read-only, which "{install}" in a build's
# --env names; ``build_path`` folders of it first on the build's PATH (a pinned JDK's bin/, a
# pinned GNU Make); ``cuda`` a prepared CUDA build toolchain (harness.entries.cuda_toolchain),
# read-only, whose GCC and nvcc build in Zig's place. The archives are fetched and checked
# against their sha256 by the caller; a wheel among them is installed as it is, and plain
# Python (``pure``) as the wheel pure_wheel writes of it.
# Returns: The wheels built (in the build folder under ``tmp``), in order.
# Errors: BuildError when a build fails (its last lines), or the jail cannot be made.
def build_into(venv: Path, archives: list[Archive], sources: Path, *, uv: Path,
               interpreter: Path | None, tmp: Path, say=None,
               readable: tuple[Path, ...] = (),
               install: Path | None = None, build_path: tuple[Path, ...] = (),
               cuda: Path | None = None, confined=None) -> list[Path]:
    from harness.runtime import jail_scope, sandbox
    from harness.runtime.run_env import subprocess_env

    if sys.platform == "darwin" and any(a.is_built for a in archives):
        # Its sandbox is bubblewrap's alone; on macOS a build is refused, never run outside one
        # (harness.entries.install.mac_refusal says so before anything is downloaded).
        raise BuildError("a build from source runs only in bubblewrap's sandbox on Linux; on "
                         "macOS it is not built unconfined")
    # The build tools only when something is built (a wheel is installed as it is, and plain
    # Python is put in place).
    homes = tool_homes() if any(a.is_built for a in archives) else {}
    # The pinned Node, only when a web client is built (--npm).
    node = pinned_node() if any(a.npm for a in archives) else None
    build = Path(tempfile.mkdtemp(prefix="build-", dir=tmp))
    out = build / "wheels"
    out.mkdir()
    folders, tool_env = toolchain_env(build, homes) if homes else ([], {})
    if homes and cuda is not None:
        # A CUDA build (install.environments cuda): the pinned CUDA toolchain's GCC, binutils
        # and nvcc in Zig's place (harness.entries.cuda_toolchain), with the same CMake,
        # Ninja and CMake toolchain file, which names whichever compiler CC and CXX are.
        from harness.entries import cuda_toolchain

        gcc_folders, gcc_env = cuda_toolchain.build_env(cuda, build)
        for name in set(ZIG_PROGRAMS) - set(cuda_toolchain.PROGRAMS):
            (build / "bin" / name).unlink()
        folders = [*gcc_folders, *folders[1:]]
        tool_env = {k: v for k, v in tool_env.items() if not k.startswith("ZIG_")}
        tool_env.update(gcc_env)
    folders = [*map(str, build_path), *folders]
    # The environment's interpreter: bin/python, on Windows Scripts\python.exe.
    py = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if sys.platform == "win32":
        # The folder its python.exe starts (pyvenv.cfg's home), with its standard library and
        # its import library (libs), read-only in the jail.
        interpreter = _windows_interpreter(venv) or interpreter
    built: list[Path] = []
    for n, a in enumerate(archives):
        if not a.is_built:
            if a.pure:
                wheel = pure_wheel(a, sources / a.filename, out)
            else:
                wheel = out / a.filename
                shutil.copyfile(sources / a.filename, wheel)
            _install(uv, py, wheel, build, a, confined)
            built.append(wheel)
            continue
        if say is not None:
            say(f"Building {a.filename} from source", n, len(archives))
        binds = sandbox.Binds()
        binds.add_ro(Path(uv).resolve().parent, venv, sources, *homes.values(),
                     CMAKE_TOOLCHAIN.parent, interpreter, *readable,
                     *((install,) if install else ()), *((cuda,) if cuda else ()),
                     *((node,) if a.npm and node else ()))
        binds.writable.append(build)
        private = Path(tempfile.mkdtemp(prefix="jail-tmp-", dir=build))
        target = _with_extras(a, sources, build / f"src-{n}") if a.unpacked \
            else sources / a.filename
        if a.npm and node is not None:
            if sys.platform == "win32":
                raise BuildError(f"{a.filename}'s web client ({a.npm}) is built with npm in "
                                 "bubblewrap's sandbox, which has no Windows form yet")
            _web_client(a, target, build, node, binds, private)
        cmd = [str(uv), "build", "--wheel", "--no-build-isolation", "--offline", "--quiet",
               "--python", str(py), "--out-dir", str(out), str(target)]
        before = {p.name for p in out.glob("*.whl")}
        if sys.platform == "win32":
            proc = _run_in_windows_jail(
                cmd, binds, build=build, private=private,
                env={"PATH": os.pathsep.join([*folders, str(venv / "Scripts"), *_system32()]),
                     **tool_env, **_placed(a, install, target if a.unpacked else None)})
        else:
            # Through subprocess_env: the entry's own build variables (a.env, "{source}" its
            # unpacked source folder) are catalog data, and a credential named among them is
            # stripped like any other.
            env = subprocess_env(
                {"PATH": os.pathsep.join([*folders, str(venv / "bin"), "/usr/bin", "/bin"]),
                 "HOME": str(Path.home()), "LANG": "C.UTF-8",
                 "UV_CACHE_DIR": str(build / "uv-cache"), "UV_NO_CONFIG": "1",
                 "UV_PYTHON_DOWNLOADS": "never", "UV_OFFLINE": "1",
                 "SOURCE_DATE_EPOCH": "315532800",
                 **tool_env, **_placed(a, install, target if a.unpacked else None)},
                harness_tools=False)
            try:
                argv = sandbox.bwrap_argv(cmd, binds, private_tmp=private, cwd=build,
                                          network=False)
            except ValueError as exc:
                raise BuildError(str(exc)) from None
            argv[0] = shutil.which("bwrap") or argv[0]
            # No network at all, not even the computer's loopback: a fresh one of its own.
            argv.insert(1, "--unshare-net")
            proc = subprocess.run(jail_scope.apart(argv), env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=BUILD_TIMEOUT, check=False)
        made = sorted({p.name for p in out.glob("*.whl")} - before)
        if proc.returncode != 0 or len(made) != 1:
            tail = (proc.stderr or proc.stdout or "no detail").strip().splitlines()[-6:]
            raise BuildError(f"building {a.filename} from source failed: " + " | ".join(tail)[-900:])
        wheel = out / made[0]
        _install(uv, py, wheel, build, a, confined)
        built.append(wheel)
    return built


# Returns: Windows' own program folder (%SYSTEMROOT%\System32), for a build's PATH there.
def _system32() -> list[str]:
    root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or ""
    return [os.path.join(root, "System32")] if root else []


# Returns: The folder holding the interpreter of the Python environment ``venv`` (its
#   pyvenv.cfg's ``home``: on Windows python.exe is there, with its Lib and libs), or None.
def _windows_interpreter(venv: Path) -> Path | None:
    try:
        lines = (Path(venv) / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "home" and value.strip():
            return Path(value.strip())
    return None


# Runs ``cmd`` (one archive's `uv build`) in a Windows jail of its own (an AppContainer and job,
# harness.platform.windows.windows_jail): it reads ``binds``' read-only folders, writes ``build`` alone,
# and has no network at all. ``env`` (its PATH and its build tools' variables) is given over
# what every build has: its own empty home, temporary folder (``private``) and uv cache in
# ``build``, uv offline with no configuration, and a fixed date for reproducible archives.
# Returns: The finished process (its stdout and stderr captured as text).
# Errors: BuildError when the jail cannot be made; subprocess.TimeoutExpired past BUILD_TIMEOUT.
def _run_in_windows_jail(cmd: list[str], binds, *, build: Path, private: Path,
                         env: dict[str, str]) -> subprocess.CompletedProcess:
    from harness.platform.windows import windows_jail
    from harness.runtime import jail
    from harness.runtime.run_env import subprocess_env

    home = build / "home"
    home.mkdir(exist_ok=True)
    seen: set[str] = set()
    mounts: list[tuple[str, ...]] = []
    for p in binds.read_only:
        key = os.path.normcase(os.path.realpath(p))
        if key not in seen and os.path.exists(p):
            seen.add(key)
            mounts.append(jail.ro(p))
    mounts += [jail.rw(p) for p in binds.writable]
    layout = jail.JailSpec(chdir=build, mounts=(*mounts, ("--unshare-net",)))
    try:
        argv = windows_jail.argv(layout, cmd, missing=BuildError(
            "a build from source runs only in Windows' sandbox, which this PC cannot give: "
            + windows_jail.problem()))
    except (windows_jail.Unsupported, ValueError) as exc:
        raise BuildError(f"the build's jail could not be made: {exc}") from None
    run_env = subprocess_env(
        {"HOME": str(home), "USERPROFILE": str(home), "TEMP": str(private),
         "TMP": str(private), "TMPDIR": str(private), "LANG": "C.UTF-8",
         "PYTHONUTF8": "1", "UV_CACHE_DIR": str(build / "uv-cache"), "UV_NO_CONFIG": "1",
         "UV_PYTHON_DOWNLOADS": "never", "UV_OFFLINE": "1", "SOURCE_DATE_EPOCH": "315532800",
         **env},
        harness_tools=False)
    return subprocess.run(argv, env=run_env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=BUILD_TIMEOUT, check=False)


# Returns: Archive ``a``'s own build settings, "{install}" in each value made ``install``.
# Errors: BuildError when one names it and there is no installation.
def _placed(a: Archive, install: Path | None, source: Path | None = None) -> dict[str, str]:
    if install is None and any("{install}" in v for v in a.env.values()):
        raise BuildError(f"{a.filename}'s build settings name {{install}}, and none is given")
    if source is None and any("{source}" in v for v in a.env.values()):
        raise BuildError(f"{a.filename}'s build settings name {{source}}, which only an archive "
                         "with '+' lines is unpacked to")
    return {k: v.replace("{install}", str(install)).replace("{source}", str(source))
            for k, v in a.env.items()}


# Returns: The source folder of archive ``a`` (an sdist, fetched into ``sources`` with its
#   extras), unpacked into ``dest`` with each of its extras unpacked into it, to be built.
# Errors: BuildError for an archive that is not one top folder, or a member outside it.
def _with_extras(a: Archive, sources: Path, dest: Path) -> Path:
    import tarfile
    import zipfile

    def unpack(f: Path, into: Path) -> None:
        try:
            if f.name.endswith(".zip"):
                with zipfile.ZipFile(f) as z:
                    for name in z.namelist():
                        if name.startswith("/") or ".." in Path(name).parts:
                            raise BuildError(f"{f.name} has a member outside it: {name}")
                    z.extractall(into)
            else:
                with tarfile.open(f) as t:
                    t.extractall(into, filter="data")
        except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
            raise BuildError(f"{f.name} could not be unpacked: {exc}") from exc

    dest.mkdir()
    unpack(sources / a.filename, dest)
    tops = [p for p in dest.iterdir()]
    if len(tops) != 1 or not tops[0].is_dir():
        raise BuildError(f"{a.filename} is not one source folder")
    for x in a.extras:
        if not x.to:
            unpack(sources / x.filename, tops[0])
            continue
        # A submodule's or dependency's archive: its one top folder's contents at x.to.
        held = dest.parent / f"{dest.name}-extra-{x.sha256[:12]}"
        held.mkdir()
        unpack(sources / x.filename, held)
        inner = list(held.iterdir())
        if len(inner) != 1 or not inner[0].is_dir():
            raise BuildError(f"{x.filename} is not one top folder")
        at = tops[0] / x.to
        if at.is_symlink() or (at.exists() and (not at.is_dir() or any(at.iterdir()))):
            raise BuildError(f"{a.filename}'s {x.to} is not an empty folder to unpack "
                             f"{x.filename} at")
        at.parent.mkdir(parents=True, exist_ok=True)
        if at.exists():
            at.rmdir()
        inner[0].rename(at)
        held.rmdir()
    if a.sub:
        at = tops[0] / a.sub
        if at.is_symlink() or not at.is_dir():
            raise BuildError(f"{a.filename} has no folder {a.sub} to build")
        return at
    return tops[0]


# Installs ``wheel`` (built from, or being, archive ``a``) into the environment of ``py`` with
# the pinned ``uv``, from the file alone (no index, no dependencies); ``confined(argv, cwd=)``
# is its command in a sandbox, for an environment whose own Python may not run here.
# Errors: BuildError when uv refuses it.
def _install(uv: Path, py: Path, wheel: Path, build: Path, a: Archive, confined=None) -> None:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
           "UV_CACHE_DIR": str(build / "uv-cache"), "UV_NO_CONFIG": "1",
           "UV_PYTHON_DOWNLOADS": "never"}
    if sys.platform == "win32":
        # Where Windows itself is (SYSTEMROOT and the rest), which uv needs there.
        from harness.runtime.run_env import subprocess_env

        env = subprocess_env(env, harness_tools=False)
    argv = [str(uv), "pip", "install", "--quiet", "--python", str(py),
            "--no-deps", "--no-index", "--offline", str(wheel)]
    proc = subprocess.run(confined(argv, cwd=build) if confined is not None else argv,
                          env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, check=False)
    if proc.returncode != 0:
        raise BuildError(f"installing the wheel of {a.filename} failed: "
                         + (proc.stderr.strip().splitlines() or ["no detail"])[-1][:300])
