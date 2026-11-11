# harness/writing/install.py
# Purpose: Installs pinned offline TeX and diagram tools and warms the five-template TeX cache.
# Used by: harness.runtime.toolchain_install.INSTALLERS["writing"].

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from harness.runtime import toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import InstallError, _fetch, _require_pin
from harness.writing import runtime


@contextmanager
def _stage(name: str):
    """Report setup's critical path, including failed/interrupted stages."""
    started = time.monotonic()
    print(f"    Writing: {name} ...", flush=True)
    state = "failed or interrupted"
    try:
        yield
        state = "completed"
    finally:
        print(f"    Writing: {name}: {state} in {time.monotonic() - started:.1f}s", flush=True)


def _download(url: str, expected: str, limit: int) -> bytes:
    data = _fetch(url, limit=limit)
    got = hashlib.sha256(data).hexdigest()
    if got != expected:
        raise InstallError(f"refused: {url} has sha256 {got}, expected {expected}")
    return data


def _unpack(data: bytes, dest: Path, suffix: str) -> None:
    import io

    with tarfile.open(fileobj=io.BytesIO(data), mode=f"r:{suffix}") as archive:
        archive.extractall(dest, filter="data")


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        h.update(str(path.relative_to(root)).encode())
        # TeX cache files can be large: preserve the exact digest without a
        # whole-file allocation on memory-constrained desktop hosts/VMs.
        with path.open("rb") as source:
            while block := source.read(1024 * 1024):
                h.update(block)
    return h.hexdigest()


def _keep_text(source: Path, home: Path, name: str) -> None:
    for candidate in ("COPYING", "LICENSE", "LICENSE.txt"):
        if (source / candidate).is_file():
            dest = home / "licences" / name
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / candidate, dest / candidate)
            return


def _command(argv: list[str], *, cwd: Path, env: dict, step: str, timeout: int) -> None:
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                          check=False, env=subprocess_env(env, harness_tools=False))
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise InstallError(f"refused: {step} failed: " + (lines[-1][:500] if lines else "no output"))


# The autoconf-cache answers for every printf-family "%n directive" probe a gnulib configure may
# run; applied to the build of M4, Bison and Flex on Linux in _autotools (see there why).
NO_N_DIRECTIVE = {f"gl_cv_func_{fn}_directive_n": "no"
                  for fn in ("fprintf", "printf", "snprintf", "sprintf", "vfprintf",
                             "vprintf", "vsnprintf", "vsprintf")}


def _autotools(home: Path, decl: dict, name: str) -> None:
    suffix = "xz" if decl["url"].endswith(".xz") else "gz"
    data = _download(decl["url"], decl["sha256"], 20_000_000)
    with tempfile.TemporaryDirectory(dir=home.parent, prefix=f".{name}-build-") as tmp:
        source = Path(tmp) / "source"
        source.mkdir()
        _unpack(data, source, suffix)
        roots = [path for path in source.iterdir() if path.is_dir()]
        if len(roots) != 1:
            raise InstallError(f"refused: the {name} archive has an unexpected layout")
        if decl.get("compatibility_patch"):
            from harness.paths import harness_root

            env = subprocess_env(harness_tools=False)
            _command(["patch", "-p1", "-d", str(roots[0]), "-i",
                      str(harness_root() / decl["compatibility_patch"])],
                     cwd=Path(tmp), env=env, step=f"{name} compatibility patch", timeout=60)
        build = Path(tmp) / "build"
        build.mkdir()
        env = subprocess_env({"PATH": f"{home}/bin:/usr/local/bin:/usr/bin:/bin",
                              "M4": str(home / "bin" / "m4")}, harness_tools=False)
        # glibc 2.37+ fortifies printf and kills (SIGABRT, a coredump each) the configure probes
        # that run %n in a writable format string, while configure itself just records "no".
        # Seeding that same answer skips the runs, so the built tools stay exactly as before.
        # Linux only: macOS never fortifies by default, so its configure probes run as always.
        if not toolchains.is_darwin():
            env.update(NO_N_DIRECTIVE)
        _command([str(roots[0] / "configure"), f"--prefix={home}"], cwd=build, env=env,
                 step=f"{name} configuration", timeout=300)
        _command(["make", "-j2"], cwd=build, env=env, step=f"{name} build", timeout=1200)
        _command(["make", "install"], cwd=build, env=env, step=f"{name} installation", timeout=300)
        if not (home / "bin" / name).is_file():
            raise InstallError(f"refused: {name} is not present after installation")
        _keep_text(roots[0], home, name)


def _tectonic(home: Path, decl: dict) -> None:
    data = _download(decl["url"], decl["sha256"], 30_000_000)
    (home / "bin").mkdir(parents=True, exist_ok=True)
    _unpack(data, home, "gz")
    if (home / "tectonic").is_file():
        (home / "tectonic").replace(home / "bin" / "tectonic")
    if not (home / "bin" / "tectonic").is_file():
        raise InstallError("refused: the Tectonic archive does not contain its executable")
    _keep_text(home, home, "tectonic")


# Prefixes a Mac Graphviz build must not find libraries in (Homebrew, MacPorts, XQuartz,
# /usr/local): the build uses only the macOS SDK and Apple's frameworks, so the same pinned
# sources give the same program on every Mac.
MAC_IGNORED_PREFIXES = ("/opt/homebrew", "/usr/local", "/opt/local", "/usr/X11R6", "/opt/X11")
# Optional Graphviz parts a Mac build leaves off: only the command-line tools and their
# built-in plugins (core, dot and neato layouts, Quartz) are built.
MAC_CMAKE_OPTIONS = ("-DENABLE_LTDL=OFF", "-DWITH_GVEDIT=OFF", "-DWITH_SMYRNA=OFF",
                     "-DENABLE_TCL=OFF", "-DENABLE_SWIG=OFF", "-DENABLE_SHARP=OFF",
                     "-DENABLE_D=OFF", "-DENABLE_GO=OFF", "-DENABLE_GUILE=OFF",
                     "-DENABLE_JAVA=OFF", "-DENABLE_JAVASCRIPT=OFF", "-DENABLE_LUA=OFF",
                     "-DENABLE_PERL=OFF", "-DENABLE_PHP=OFF", "-DENABLE_PYTHON=OFF",
                     "-DENABLE_R=OFF", "-DENABLE_RUBY=OFF", "-DWITH_EXPAT=ON",
                     "-DWITH_ZLIB=ON", "-DGRAPHVIZ_CLI=ON")


# Unpacks Kitware's CMake (decl: the resolved cmake pin) into tmp after checking its sha256,
# then requires CMake.app to pass the Developer ID checks (codesign --strict --deep, the
# pinned team and identifier, Gatekeeper's notarization).
# Returns: the folder holding its cmake executable.
# Errors: InstallError when the digest or a signature check fails.
def _mac_cmake(decl: dict, tmp: Path) -> Path:
    from harness.runtime.toolchain_install import _check_mac_signature

    _require_pin("CMake", decl)
    data = _download(decl["url"], decl["sha256"], 150_000_000)
    where = tmp / "cmake"
    where.mkdir()
    _unpack(data, where, "gz")
    app = where / decl["app"]
    if not (app / "Contents" / "bin" / "cmake").is_file():
        raise InstallError("refused: the CMake archive has an unexpected layout")
    _check_mac_signature(app, decl["team_id"], bundle_id=decl["bundle_id"], is_app=True)
    return app / "Contents" / "bin"


# Lists the libraries binary loads that are neither the system's (/usr/lib, /System) nor
# Graphviz's own (@rpath): [] for a self-contained Mac build.
def _foreign_libraries(binary: Path) -> list[str]:
    done = subprocess.run(["/usr/bin/otool", "-L", str(binary)], capture_output=True, text=True,
                          timeout=60, check=False)
    if done.returncode != 0:
        return [f"otool failed on {binary.name}"]
    out = []
    for line in done.stdout.splitlines()[1:]:
        lib = line.strip().split(" (", 1)[0]
        if lib and not lib.startswith(("/usr/lib/", "/System/Library/", "@rpath/")):
            out.append(lib)
    return out


# Renders a two-node graph with home's dot_builtins as SVG and PDF (and on a Mac PNG) into
# a temporary folder and checks each output's signature.
# Errors: InstallError when a format is missing or wrong.
def _smoke(home: Path, formats: tuple[str, ...]) -> None:
    dot = home / "bin" / "dot_builtins"
    magic = {"svg": b"<?xml", "pdf": b"%PDF-", "png": b"\x89PNG"}
    with tempfile.TemporaryDirectory(prefix="graphviz-check-") as tmp:
        source = Path(tmp) / "check.dot"
        source.write_text('digraph g { a [label="Start"]; a -> b [label="edge"]; }\n')
        for fmt in formats:
            target = Path(tmp) / f"check.{fmt}"
            done = subprocess.run([str(dot), f"-T{fmt}", str(source), "-o", str(target)],
                                  capture_output=True, text=True, timeout=60, check=False,
                                  env=subprocess_env({"PATH": "/usr/bin:/bin"},
                                                     harness_tools=False))
            if done.returncode != 0 or not target.is_file() \
                    or not target.read_bytes().startswith(magic[fmt]):
                raise InstallError(f"refused: the built Graphviz does not write {fmt.upper()}")


def _graphviz(home: Path, decl: dict, build_tools: dict) -> None:
    mac = toolchains.is_darwin()
    (home / "bin").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home.parent, prefix=".graphviz-build-") as tmp:
        # On a Mac, Kitware's verified CMake first (nothing is built when it fails its checks).
        cmake_bin = _mac_cmake(build_tools["cmake"], Path(tmp)) if mac else None
        for name in ("m4", "bison", "flex"):
            with _stage(f"{name} source build"):
                _autotools(home, build_tools[name], name)
        data = _download(decl["url"], decl["sha256"], 60_000_000)
        source = Path(tmp) / "source"
        source.mkdir()
        _unpack(data, source, "gz")
        roots = [path for path in source.iterdir() if path.is_dir()]
        if len(roots) != 1:
            raise InstallError("refused: the Graphviz archive has an unexpected layout")
        build = Path(tmp) / "build"
        build.mkdir()
        tools = f"{home}/bin:" + (f"{cmake_bin}:" if cmake_bin else "")
        env = subprocess_env({"PATH": tools + ("/usr/bin:/bin" if mac else "/usr/local/bin:/usr/bin:/bin"),
                              "M4": str(home / "bin" / "m4")}, harness_tools=False)
        options = [f"-DCMAKE_INSTALL_PREFIX={home}", "-DWITH_X=OFF"]
        if mac:
            options += [*MAC_CMAKE_OPTIONS,
                        "-DCMAKE_IGNORE_PREFIX_PATH=" + ";".join(MAC_IGNORED_PREFIXES),
                        "-DCMAKE_FIND_FRAMEWORK=LAST", "-DCMAKE_BUILD_TYPE=Release"]
        _command(["cmake", "-S", str(roots[0]), "-B", str(build), *options],
                 cwd=build, env=env, step="Graphviz configuration", timeout=600)
        _command(["cmake", "--build", str(build), "--target", "install", "-j2"],
                 cwd=build, env=env, step="Graphviz build", timeout=1800)
        if not (home / "bin" / "dot_builtins").is_file():
            raise InstallError("refused: Graphviz did not install its built-in renderer")
        if mac:
            # Self-contained: only the system's and its own libraries, and it really draws.
            foreign = _foreign_libraries(home / "bin" / "dot_builtins")
            for lib in sorted((home / "lib").glob("lib*.dylib")):
                if lib.name.startswith(("libcdt", "libcgraph", "libgvc", "libgvpr",
                                        "libpathplan", "libxdot")):
                    foreign += _foreign_libraries(lib)
            for lib in sorted((home / "lib" / "graphviz").glob("*.dylib")):
                foreign += _foreign_libraries(lib)
            if foreign:
                raise InstallError("refused: the Mac Graphviz build links libraries outside "
                                   "macOS: " + ", ".join(sorted(set(foreign)))[:400])
            _smoke(home, ("svg", "pdf", "png"))
        elif shutil.which("ps2pdf", path=env["PATH"]) is None:
            raise InstallError("refused: Graphviz PDF rendering needs the offline ps2pdf converter")
        _keep_text(roots[0], home, "graphviz")


def _write_notices(home: Path, decl: dict) -> None:
    components = []
    for name in ("tectonic", "m4", "bison", "flex", "graphviz", "mermaid"):
        if toolchains.unavailable(decl[name]):
            continue
        folder = home / "licences" / name
        components.append({"name": name, "version": decl[name]["version"],
                           "licence": decl[name]["licence"],
                           "texts": [path.relative_to(home).as_posix()
                                     for path in sorted(folder.rglob("*")) if path.is_file()]})
    target = home / "licences" / "notices.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"format": 1, "components": components}, indent=1) + "\n")


def _mermaid(home: Path, decl: dict) -> None:
    from harness.paths import harness_root

    data = _download(decl["url"], decl["sha256"], 20_000_000)
    package = home / "mermaid" / "mermaid-cli.tgz"
    package.parent.mkdir(parents=True, exist_ok=True)
    package.write_bytes(data)
    for name in ("package.json", "package-lock.json"):
        shutil.copy2(harness_root() / "config" / "writing" / "mermaid" / name,
                     home / "mermaid" / name)
    lock = (home / "mermaid" / "package-lock.json").read_bytes()
    if hashlib.sha256(lock).hexdigest() != decl["lockfile_sha256"]:
        raise InstallError("refused: the Mermaid lockfile digest differs from its pin")
    node = toolchains.node()
    if node is None:
        raise InstallError("refused: the pinned Node toolchain is not installed")
    done = subprocess.run([str(node["home"] / "bin" / "npm"), "ci", "--ignore-scripts", "--no-audit",
                           "--no-fund", "--prefix", str(home / "mermaid")],
                          capture_output=True, text=True, timeout=600, check=False,
                          env=subprocess_env({"PATH": str(node["home"] / "bin")
                                              + ":/usr/local/bin:/usr/bin:/bin"}, harness_tools=False))
    if done.returncode != 0:
        raise InstallError("refused: Mermaid installation failed: "
                           + (done.stderr or done.stdout).strip().splitlines()[-1][:500])
    if not (home / "mermaid" / "node_modules" / ".bin" / "mmdc").is_file():
        raise InstallError("refused: Mermaid CLI is not present after installation")
    _keep_text(home / "mermaid" / "node_modules" / "@mermaid-js" / "mermaid-cli", home, "mermaid")


def _warm(home: Path) -> dict:
    from harness.paths import harness_root

    cache = home / "cache"
    out = home / "cache-check"
    cache.mkdir(exist_ok=True)
    out.mkdir(exist_ok=True)
    for row in runtime.templates():
        source = harness_root() / row["source"]
        done = subprocess.run([str(home / "bin" / "tectonic"), "--untrusted", "--synctex",
                               "--outdir", str(out), source.name], cwd=source.parent,
                              capture_output=True, text=True, timeout=300, check=False,
                              env=subprocess_env({"XDG_CACHE_HOME": str(cache)}, harness_tools=False))
        if done.returncode != 0:
            raise InstallError(f"refused: could not pre-fill the {row['id']} TeX cache: "
                               + (done.stderr or done.stdout).strip().splitlines()[-1][:500])
        done = subprocess.run([str(home / "bin" / "tectonic"), "--only-cached", "--untrusted",
                               "--synctex", "--outdir", str(out), source.name], cwd=source.parent,
                              capture_output=True, text=True, timeout=300, check=False,
                              env=subprocess_env({"XDG_CACHE_HOME": str(cache)}, harness_tools=False))
        if done.returncode != 0:
            raise InstallError(f"refused: {row['id']} does not compile offline: "
                               + (done.stderr or done.stdout).strip().splitlines()[-1][:500])
    return {"sha256": _tree_digest(cache), "templates": [row["id"] for row in runtime.templates()]}


# Returns: decl with each tool's declaration resolved for this machine (its "aarch64:",
#   "darwin-arm64:" or "darwin-x64:" block applied; a Mac tool with blocks but none for this
#   Mac, or whose block says why, gets "unavailable"), the other keys unchanged.
def _resolved(decl: dict) -> dict:
    tag = toolchains.platform_tag()
    return {k: toolchains.resolve(v, tag) if isinstance(v, dict) else v for k, v in decl.items()}


def install_writing() -> str:
    raw = runtime.declared()
    if not raw:
        raise InstallError("refused: config/toolchains.yaml pins no writing tools")
    decl = _resolved(raw)
    if runtime.installed() and all(runtime.preflight().values()):
        return f"Writing tools are installed at {runtime.home_dir()}"
    dest = runtime.home_dir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".writing-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        _require_pin("Tectonic", decl["tectonic"])
        with _stage("Tectonic download and verification"):
            _tectonic(home, decl["tectonic"])
        graphviz_problem = ""
        try:
            _require_pin("Graphviz", decl["graphviz"])
            with _stage("Graphviz source build and verification"):
                _graphviz(home, decl["graphviz"], decl)
        except InstallError as exc:
            graphviz_problem = str(exc)
        with _stage("Mermaid verified dependency installation"):
            _mermaid(home, decl["mermaid"])
        with _stage("TeX cache warming and offline verification"):
            cache = _warm(home)
        _write_notices(home, decl)
        (home / runtime.MARKER_INFO).write_text(json.dumps(
            {"format": 1, "digest": runtime.digest(raw), "cache": cache,
             "graphviz_problem": graphviz_problem,
             "versions": {k: decl[k]["version"]
                          for k in ("tectonic", "m4", "bison", "flex", "graphviz", "mermaid")}},
            indent=1) + "\n")
        (home / toolchains.MARKER).write_text(runtime.digest(raw) + "\n")
        shutil.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    detail = "; all five TeX templates compile offline with SyncTeX"
    if graphviz_problem:
        return f"Writing tools installed at {dest}{detail}. Graphviz is unavailable: {graphviz_problem}"
    return f"Writing tools installed at {dest}{detail}"
