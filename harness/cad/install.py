# harness/cad/install.py
# Purpose: Installs the pinned build123d/OCP CAD wheels, viewer, blocks and local reference into their own folder.
# Used by: harness.runtime.toolchain_install (INSTALLERS["cad"], through ./setup.sh).

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

from harness.cad import licences, runtime
from harness.runtime import toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import InstallError

REGISTRY = "https://registry.npmjs.org/"
VIEWER_PACKAGES = ("three-cad-viewer", "three", "n8ao", "postprocessing")
BUILD_SECONDS = 3600


def _say(text: str) -> None:
    print(f"    {text}", flush=True)


def _run(argv: list[str], *, step: str, cwd: Path, env: dict, timeout: int = BUILD_SECONDS):
    done = subprocess.run(argv, cwd=str(cwd), env=subprocess_env(env, harness_tools=False),
                          capture_output=True, text=True, timeout=timeout, check=False)
    if done.returncode != 0:
        tail = " | ".join((done.stderr or done.stdout).strip().splitlines()[-4:])[-600:]
        raise InstallError(f"refused: {step} failed: {tail or 'no output'}")
    return done


def _fetch(url: str, sha256: str, downloads: Path) -> Path:
    dest = downloads / sha256[:16] / Path(url).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and toolchains.file_sha256(dest) == sha256:
        return dest
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=300) as resp, open(part, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    with part.open("rb") as source:
        got = hashlib.file_digest(source, "sha256").hexdigest()
    if got != sha256:
        part.unlink(missing_ok=True)
        raise InstallError(f"refused: {Path(url).name} has sha256 {got}, not the pinned {sha256}")
    part.replace(dest)
    return dest


def _unpack(archive: Path, into: Path) -> Path:
    into.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(into, filter="data")
    tops = [p for p in into.iterdir() if p.is_dir()]
    if len(tops) != 1:
        raise InstallError(f"refused: {archive.name} does not unpack to one folder")
    return tops[0]


def _env(extra_path: list[str] = ()) -> dict:
    base = dict(os.environ)
    base["PATH"] = os.pathsep.join([*extra_path, "/usr/local/bin", "/usr/bin", "/bin"])
    base["UV_PYTHON_DOWNLOADS"] = "never"
    base.pop("VIRTUAL_ENV", None)
    return subprocess_env(base, harness_tools=False)


def _uv() -> Path:
    found = toolchains.uv()
    if found is None:
        raise InstallError("refused: uv is not installed; run ./setup.sh first")
    return found


def _viewer(decl: dict, into: Path, work: Path) -> dict:
    from harness.paths import harness_root

    pin = decl["viewer"]
    node = toolchains.node()
    if node is None:
        raise InstallError("refused: the viewer is installed with the pinned Node, which is not installed")
    lock_path = harness_root() / pin["lockfile"]
    lock_bytes = lock_path.read_bytes()
    if hashlib.sha256(lock_bytes).hexdigest() != pin["lockfile_sha256"]:
        raise InstallError(f"refused: {pin['lockfile']} is not the pinned lockfile")
    entry = (json.loads(lock_bytes).get("packages") or {}).get(f"node_modules/{pin['package']}") or {}
    if entry.get("version") != pin["version"] or entry.get("integrity") != "sha512-" + pin["sha512"] \
            or entry.get("resolved") != pin["url"]:
        raise InstallError(f"refused: the lockfile does not pin {pin['package']} {pin['version']}")
    build = work / "viewer-build"
    build.mkdir()
    shutil.copyfile(lock_path.with_name("package.json"), build / "package.json")
    (build / "package-lock.json").write_bytes(lock_bytes)
    (work / "npmrc").write_text("")
    (work / "npmrc-global").write_text("")
    env = {"PATH": f"{node['bin']}:/usr/bin:/bin", "HOME": str(work),
           "npm_config_cache": str(work / "npm-cache"), "npm_config_userconfig": str(work / "npmrc"),
           "npm_config_globalconfig": str(work / "npmrc-global"),
           "npm_config_update_notifier": "false", "LANG": os.environ.get("LANG", "C.UTF-8")}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    _say(f"viewer {pin['package']} {pin['version']}: installing with npm ci")
    _run([str(node["bin"] / "npm"), "ci", "--ignore-scripts", "--omit=optional", "--no-audit",
          "--no-fund", f"--registry={REGISTRY}"], step="npm ci of the viewer", cwd=build,
         env=subprocess_env(env, harness_tools=False), timeout=900)
    modules = build / "node_modules"
    got = json.loads((modules / pin["package"] / "package.json").read_text())
    if got.get("version") != pin["version"]:
        raise InstallError("refused: npm ci installed another version of the viewer")
    dist = modules / pin["package"] / "dist"
    (into / "viewer").mkdir(parents=True)
    for name in runtime.VIEWER_FILES:
        if not (dist / name).is_file():
            raise InstallError(f"refused: the viewer has no {name}")
        shutil.copyfile(dist / name, into / "viewer" / name)
    declared = {}
    for pkg in sorted(p for p in modules.glob("*/package.json")):
        meta = json.loads(pkg.read_text())
        declared[str(meta.get("name") or pkg.parent.name)] = str(meta.get("license") or "")
    for name in VIEWER_PACKAGES:
        for lic in (modules / name).glob("LICEN[CS]E*"):
            dest = into / "licences" / "viewer" / name
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(lic, dest / lic.name)
    return declared


def copy_upstream(src: Path, home: Path, declaration: dict) -> None:
    from harness.cad import reference

    work = Path(tempfile.mkdtemp(dir=home, prefix=".upstream-"))
    work.chmod(0o755)
    try:
        files = []
        for folder in ("docs", "examples"):
            source = src / folder
            if not source.is_dir():
                continue
            for page in source.rglob("*"):
                if page.is_file() and page.suffix.lower() in (".md", ".rst", ".py"):
                    dest = work / page.relative_to(src)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(page, dest)
                    files.append(dest.relative_to(work).as_posix())
        for name in ("LICENSE", "LICENSE.txt", "NOTICE"):
            if (src / name).is_file():
                shutil.copyfile(src / name, work / name)
        (work / "provenance.json").write_text(json.dumps(
            {"sdist": Path(declaration["url"]).name, "url": declaration["url"],
             "sha256": declaration["sha256"], "version": declaration.get("version", ""),
             "licence": "Apache-2.0", "files": files}, indent=1) + "\n")
        dest = home / reference.UPSTREAM
        shutil.rmtree(dest, ignore_errors=True)
        work.rename(dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _reference(home: Path, decl: dict, downloads: Path) -> str:
    from harness.cad import reference

    try:
        state = reference.state(home)
        if state["state"] == "ready":
            return state["detail"]
        if not (home / reference.UPSTREAM / "provenance.json").is_file():
            upstream = decl["upstream"]
            _say(f"CAD reference: copying build123d {upstream['version']}'s checked documentation")
            with tempfile.TemporaryDirectory(dir=home.parent, prefix=".cad-") as tmp:
                src = _unpack(_fetch(upstream["url"], upstream["sha256"], downloads), Path(tmp) / "src")
                copy_upstream(src, home, upstream)
        _say("CAD reference: building the local API, recipe and block index")
        reference.build(home)
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        raise InstallError(f"the CAD tools are installed, but their CAD reference could not be built: {exc}") from exc
    finally:
        shutil.rmtree(downloads, ignore_errors=True)
    return reference.state(home)["detail"]


def _install_blocks(home: Path) -> None:
    from harness.paths import harness_root

    site = next((home / "python" / "lib").glob("python*/site-packages"))
    shutil.copytree(harness_root() / "harness" / "cad" / "blocks", site / "haskap_cad_blocks",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def install_cad() -> str:
    from harness.paths import harness_root

    decl = runtime.declared()
    if not decl:
        raise InstallError("refused: config/toolchains.yaml pins no CAD tools")
    found = runtime.find()
    if found is not None and runtime.preflight()["state"] == "ready":
        line = _reference(found.home, decl, found.home.parent / ".cad-downloads")
        return f"CAD tools are installed at {found.home}; {line}"
    uv = _uv()
    dest = runtime.home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = runtime.digest(decl)
    downloads = dest.parent / ".cad-downloads"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".cad-") as tmp:
        work = Path(tmp)
        home = work / "home"
        home.mkdir()
        py = home / "python"
        _run([str(uv), "venv", "--quiet", "--relocatable", "--python", sys.executable, str(py)],
             step="making the CAD Python environment", cwd=work, env=_env())
        requirements = harness_root() / decl["requirements"]
        _say("build123d, OCP and their transitive dependencies: installing hash-pinned official wheels")
        _run([str(uv), "pip", "install", "--quiet", "--python", str(py / "bin" / "python"),
              "--require-hashes", "--only-binary", ":all:", "-r", str(requirements)],
             step="installing build123d and OCP", cwd=work, env=_env())
        viewer_licences = _viewer(decl, home, work)
        upstream = decl["upstream"]
        src = _unpack(_fetch(upstream["url"], upstream["sha256"], downloads), work / "notices")
        copy_upstream(src, home, upstream)
        _install_blocks(home)
        probe = _run([str(py / "bin" / "python"), "-I", "-c", runtime.VERSIONS],
                     step="checking the CAD Python", cwd=work, env=_env())
        meta = json.loads(probe.stdout.strip().splitlines()[-1])
        info = {"format": 1, "digest": digest, "base_prefix": meta.pop("base_prefix"),
                "versions": {**meta, "three-cad-viewer": decl["viewer"]["version"]},
                "viewer_licences": viewer_licences}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n")
        problems = licences.scan(home, viewer_licences)
        if problems:
            raise InstallError("refused: the CAD tools would hold parts outside the licence policy: "
                               + "; ".join(problems[:8]))
        licences.write_notices(home, viewer_licences)
        (home / toolchains.MARKER).write_text(digest + "\n")
        shutil.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    runtime._PROBED.clear()
    line = _reference(dest, decl, downloads)
    return (f"CAD tools installed at {dest} (build123d {meta['build123d']} on OCP "
            f"{meta['cadquery-ocp-novtk']}, bd_warehouse {meta['bd-warehouse']}, three-cad-viewer "
            f"{decl['viewer']['version']}; hash-pinned wheels, licence scan clean; "
            f"{int(time.monotonic() - started)} s); {line}")
