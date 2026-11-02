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
from pathlib import Path

from harness.runtime import toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import InstallError, _fetch, _require_pin
from harness.writing import runtime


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
        h.update(path.read_bytes())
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


def _graphviz(home: Path, decl: dict, build_tools: dict) -> None:
    (home / "bin").mkdir(parents=True, exist_ok=True)
    for name in ("m4", "bison", "flex"):
        _autotools(home, build_tools[name], name)
    data = _download(decl["url"], decl["sha256"], 60_000_000)
    with tempfile.TemporaryDirectory(dir=home.parent, prefix=".graphviz-build-") as tmp:
        source = Path(tmp) / "source"
        source.mkdir()
        _unpack(data, source, "gz")
        roots = [path for path in source.iterdir() if path.is_dir()]
        if len(roots) != 1:
            raise InstallError("refused: the Graphviz archive has an unexpected layout")
        build = Path(tmp) / "build"
        build.mkdir()
        env = subprocess_env({"PATH": f"{home}/bin:/usr/local/bin:/usr/bin:/bin",
                              "M4": str(home / "bin" / "m4")}, harness_tools=False)
        _command(["cmake", "-S", str(roots[0]), "-B", str(build),
                  f"-DCMAKE_INSTALL_PREFIX={home}", "-DWITH_X=OFF"],
                 cwd=build, env=env, step="Graphviz configuration", timeout=300)
        _command(["cmake", "--build", str(build), "--target", "install", "-j2"],
                 cwd=build, env=env, step="Graphviz build", timeout=1200)
        if not (home / "bin" / "dot_builtins").is_file():
            raise InstallError("refused: Graphviz did not install its built-in renderer")
        if shutil.which("ps2pdf", path=env["PATH"]) is None:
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
        _tectonic(home, decl["tectonic"])
        graphviz_problem = ""
        try:
            _require_pin("Graphviz", decl["graphviz"])
            _graphviz(home, decl["graphviz"], decl)
        except InstallError as exc:
            graphviz_problem = str(exc)
        _mermaid(home, decl["mermaid"])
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
