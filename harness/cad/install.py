# harness/cad/install.py
# Purpose: Builds and installs the CAD tools from their pinned, checked sources into their own folder.
# Used by: harness.runtime.toolchain_install (INSTALLERS["cad"], through harness.install:
#   `./setup.sh` installs them with the other toolchains; `./setup.sh install cad` again).
#
# What config/toolchains.yaml's cad section pins, in this order:
#   1. the numpy and smlibpy source distributions, each checked against its sha256 before it
#      is unpacked (kept in install_root()/.cad-downloads, so a later run reuses them);
#   2. the build tools (config/cad/build-tools.txt, wheels checked by hash) in a temporary
#      environment;
#   3. numpy built without BLAS or LAPACK, and smlibpy built with its font and its unused
#      `mcp` module removed and pyproject.toml changed to say so (exact replacements: a
#      different file is refused). Built wheels are kept in .cad-downloads/wheels-<digest of
#      what they are built from>, so an interrupted run continues after the last finished
#      build;
#   4. the CAD Python: a relocatable virtual environment on the interpreter Haskap runs on,
#      with those two wheels only;
#   5. the viewer: the pinned Node's npm ci from config/cad/viewer/package-lock.json, whose
#      sha256 is pinned and whose three-cad-viewer entry must match the pin; scripts off. Only
#      the built viewer files and each package's licence are kept;
#   6. the licence scan (harness.cad.licences): any OCCT, LGPL or GPL part, or a font, and
#      nothing is installed;
#   7. the CAD reference (harness.cad.reference): smlibpy's documentation and examples from
#      the checked source distribution, its API listed from the installed package, Haskap's
#      recipes, indexed in the folder. Built again when it is out of date (_reference).
# Everything is made in a temporary folder beside the destination and renamed into place with
# the marker written last; the previous state stays until then.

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
# The changes made to smlibpy's pyproject.toml with the removed folders: (old, new) pairs.
PYPROJECT_EDITS = (
    ('license = "MIT AND Apache-2.0 AND OFL-1.1"', 'license = "MIT AND Apache-2.0"'),
    (', "src/smlibpy/fonts/OFL.txt"]', "]"),
    ('[project.scripts]\nsmlibpy-mcp = "smlibpy.mcp.server:main"\n\n', ""),
    ('sdist.include = ["src/smlibpy/mcp/app", ', "sdist.include = ["),
)
# The viewer files kept, and the packages whose licence is kept beside them.
VIEWER_PACKAGES = ("three-cad-viewer", "three", "n8ao", "postprocessing")
BUILD_SECONDS = 3600
# Prints the CAD Python's base interpreter and the installed versions as JSON.
_VERSIONS = ("import sys, json\nfrom importlib.metadata import version\n"
             "import numpy, smlibpy\n"
             "print(json.dumps({'base_prefix': sys.base_prefix, **{n: version(n) for n in"
             " ('numpy', 'smlibpy')}}))\n")


# Prints a progress line for the person running setup.
def _say(text: str) -> None:
    print(f"    {text}", flush=True)


# Runs a build or install step. env passes through subprocess_env again, so no credential
#   reaches the step whatever the caller built.
# Returns: the completed process.
# Errors: InstallError naming the step and the last lines of its output when it fails.
def _run(argv: list[str], *, step: str, cwd: Path, env: dict, timeout: int = BUILD_SECONDS):
    done = subprocess.run(argv, cwd=str(cwd), env=subprocess_env(env, harness_tools=False),
                          capture_output=True, text=True,
                          timeout=timeout, check=False)
    if done.returncode != 0:
        tail = " | ".join((done.stderr or done.stdout).strip().splitlines()[-4:])[-600:]
        raise InstallError(f"refused: {step} failed: {tail or 'no output'}")
    return done


# Returns a downloaded file checked against its pinned sha256: from the downloads folder when
#   an earlier run kept it, else fetched into it.
# Errors: InstallError when the file's sha256 is not the pinned one (it is removed).
def _fetch(url: str, sha256: str, downloads: Path) -> Path:
    # The file keeps its own name (a build tool reads the package's name from it).
    dest = downloads / sha256[:16] / Path(url).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and toolchains.file_sha256(dest) == sha256:
        return dest
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=300) as resp, open(part, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    got = hashlib.sha256(part.read_bytes()).hexdigest()
    if got != sha256:
        part.unlink(missing_ok=True)
        raise InstallError(f"refused: {Path(url).name} has sha256 {got}, not the pinned {sha256}")
    part.replace(dest)
    return dest


# Unpacks a source distribution with tarfile's data filter.
# Returns: the folder it unpacks to (its only top-level folder).
# Errors: InstallError when it does not unpack to exactly one folder.
def _unpack(archive: Path, into: Path) -> Path:
    into.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        tar.extractall(into, filter="data")
    tops = [p for p in into.iterdir() if p.is_dir()]
    if len(tops) != 1:
        raise InstallError(f"refused: {archive.name} does not unpack to one folder")
    return tops[0]


# Removes the pinned folders from smlibpy's source and changes its pyproject.toml to match.
# Errors: InstallError when a folder to remove or a text to change is not there exactly once
#   (another source than the pinned one).
def _strip_smlibpy(src: Path, remove: list[str]) -> None:
    for rel in remove:
        target = (src / rel).resolve()
        if not target.is_relative_to(src.resolve()) or not target.is_dir():
            raise InstallError(f"refused: smlibpy's source has no folder {rel} to remove")
        shutil.rmtree(target)
    pyproject = src / "pyproject.toml"
    text = pyproject.read_text()
    for old, new in PYPROJECT_EDITS:
        if text.count(old) != 1:
            raise InstallError("refused: smlibpy's pyproject.toml is not the pinned one "
                               f"(expected once: {old.splitlines()[0]!r})")
        text = text.replace(old, new)
    pyproject.write_text(text)


# The environment for the build and install commands: no credentials, the build tools first
# on PATH, uv never downloading another Python.
def _env(extra_path: list[str] = ()) -> dict:
    base = dict(os.environ)
    base["PATH"] = os.pathsep.join([*extra_path, "/usr/local/bin", "/usr/bin", "/bin"])
    base["UV_PYTHON_DOWNLOADS"] = "never"
    base.pop("VIRTUAL_ENV", None)
    return subprocess_env(base, harness_tools=False)


# Returns: The uv that installs the CAD tools (the pinned one when installed, as for .venv).
# Errors: InstallError when no uv is found.
def _uv() -> Path:
    found = toolchains.uv()
    if found is None:
        raise InstallError("refused: uv is not installed; run ./setup.sh first")
    return found


# Builds the numpy and smlibpy wheels into wheels (kept between runs: each is built once).
# Side effects: Downloads the pinned sources; makes a build environment under work.
def _wheels(decl: dict, wheels: Path, downloads: Path, work: Path, uv: Path) -> None:
    from harness.paths import harness_root

    numpy, sml = decl["numpy"], decl["smlibpy"]
    have = {p.name.split("-")[0] for p in wheels.glob("*.whl")} if wheels.is_dir() else set()
    if {"numpy", "smlibpy"} <= have:
        _say("numpy and smlibpy: built by an earlier run, reused")
        return
    build = work / "build-env"
    _say("build tools: installing into a temporary environment (each checked by its hash)")
    _run([str(uv), "venv", "--quiet", "--python", sys.executable, str(build)],
         step="making the build environment", cwd=work, env=_env())
    _run([str(uv), "pip", "install", "--quiet", "--python", str(build / "bin" / "python"),
          "--require-hashes", "--only-binary", ":all:", "--no-deps",
          "-r", str(harness_root() / decl["build_tools"])],
         step="installing the build tools", cwd=work, env=_env())
    env = _env([str(build / "bin")])
    staged = work / "wheels"
    staged.mkdir(exist_ok=True)
    if "numpy" not in have:
        src = _fetch(numpy["url"], numpy["sha256"], downloads)
        _say(f"numpy {numpy['version']}: building from its checked source without BLAS "
             "(a few minutes)")
        _run([str(uv), "build", "--quiet", "--wheel", "--no-build-isolation", "--python",
              str(build / "bin" / "python"), "--out-dir", str(staged), str(src),
              *(a for s in numpy.get("setup_args") or () for a in ("-C", f"setup-args={s}"))],
             step=f"building numpy {numpy['version']}", cwd=work, env=env)
    if "smlibpy" not in have:
        src = _unpack(_fetch(sml["url"], sml["sha256"], downloads), work / "smlibpy-src")
        _strip_smlibpy(src, list(sml.get("remove") or ()))
        _say(f"smlibpy {sml['version']} ({sml.get('kernel', 'SMLib')}): building from its "
             "checked source, font and mcp module removed (a few minutes)")
        _run([str(uv), "build", "--quiet", "--wheel", "--no-build-isolation", "--python",
              str(build / "bin" / "python"), "--out-dir", str(staged), str(src)],
             step=f"building smlibpy {sml['version']}", cwd=work, env=env)
    wheels.mkdir(parents=True, exist_ok=True)
    for whl in staged.glob("*.whl"):
        os.replace(whl, wheels / whl.name)


# Installs the viewer with the pinned Node's npm ci into into/viewer and its licences into
# into/licences/viewer.
# Returns: {package: declared licence} of every package npm installed.
# Errors: InstallError when Node is not installed, the lockfile is not the pinned one, its
#   three-cad-viewer entry differs from the pin, npm ci fails, or a viewer file is missing.
def _viewer(decl: dict, into: Path, work: Path) -> dict:
    from harness.paths import harness_root

    pin = decl["viewer"]
    node = toolchains.node()
    if node is None:
        raise InstallError("refused: the viewer is installed with the pinned Node, which is not "
                           "installed")
    lock_path = harness_root() / pin["lockfile"]
    lock_bytes = lock_path.read_bytes()
    if hashlib.sha256(lock_bytes).hexdigest() != pin["lockfile_sha256"]:
        raise InstallError(f"refused: {pin['lockfile']} is not the pinned lockfile")
    entry = (json.loads(lock_bytes).get("packages") or {}).get(f"node_modules/{pin['package']}") or {}
    if entry.get("version") != pin["version"] or entry.get("integrity") != "sha512-" + pin["sha512"] \
            or entry.get("resolved") != pin["url"]:
        raise InstallError(f"refused: the lockfile does not pin {pin['package']} {pin['version']} "
                           "at the declared address and sha512")
    build = work / "viewer-build"
    build.mkdir()
    shutil.copyfile(lock_path.with_name("package.json"), build / "package.json")
    (build / "package-lock.json").write_bytes(lock_bytes)
    (work / "npmrc").write_text("")
    (work / "npmrc-global").write_text("")
    env = {"PATH": f"{node['bin']}:/usr/bin:/bin", "HOME": str(work),
           "npm_config_cache": str(work / "npm-cache"), "npm_config_userconfig": str(work / "npmrc"),
           "npm_config_globalconfig": str(work / "npmrc-global"),
           "npm_config_update_notifier": "false",
           "LANG": os.environ.get("LANG", "C.UTF-8")}
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    _say(f"viewer {pin['package']} {pin['version']}: installing with npm ci (each package "
         "checked against the lockfile's sha512)")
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
    declared: dict = {}
    for pkg in sorted(p for p in modules.glob("*/package.json")):
        meta = json.loads(pkg.read_text())
        declared[str(meta.get("name") or pkg.parent.name)] = str(meta.get("license") or "")
    for name in VIEWER_PACKAGES:
        for lic in (modules / name).glob("LICEN[CS]E*"):
            dest = into / "licences" / "viewer" / name
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(lic, dest / lic.name)
    return declared


# Copies smlibpy's user documentation, examples, licence and notice from its unpacked, checked
# source distribution src into home/UPSTREAM (harness.cad.reference reads them), with
# provenance.json naming the file and its sha256. Replaces an earlier copy whole.
def copy_upstream(src: Path, home: Path, sml: dict) -> None:
    from harness.cad import reference

    work = Path(tempfile.mkdtemp(dir=home, prefix=".upstream-"))
    work.chmod(0o755)
    try:
        (work / "docs").mkdir()
        (work / "examples").mkdir()
        files = []
        for name in reference.UPSTREAM_DOCS:
            if (src / "docs" / f"{name}.md").is_file():
                shutil.copyfile(src / "docs" / f"{name}.md", work / "docs" / f"{name}.md")
                files.append(f"docs/{name}.md")
        for ex in sorted((src / "examples").glob("*.py")):
            shutil.copyfile(ex, work / "examples" / ex.name)
            files.append(f"examples/{ex.name}")
        for name in ("LICENSE", "NOTICE"):
            if not (src / name).is_file():
                raise InstallError(f"refused: smlibpy's source has no {name}")
            shutil.copyfile(src / name, work / name)
        (work / "provenance.json").write_text(json.dumps(
            {"sdist": Path(sml["url"]).name, "url": sml["url"], "sha256": sml["sha256"],
             "version": sml.get("version", ""), "tag": sml.get("tag", ""),
             "commit": sml.get("commit", ""), "licence": "MIT", "files": files}, indent=1) + "\n")
        dest = home / reference.UPSTREAM
        shutil.rmtree(dest, ignore_errors=True)
        work.rename(dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# Builds the CAD reference of the installed CAD tools folder home unless it is current: copies
# the upstream documentation from the pinned source distribution first when an earlier
# installation lacks it (fetched into downloads and checked against its sha256; downloads is
# removed afterwards).
# Returns: A line for the person.
# Errors: InstallError when the reference cannot be built (the CAD tools stay installed).
def _reference(home: Path, decl: dict, downloads: Path) -> str:
    from harness.cad import reference

    try:
        st = reference.state(home)
        if st["state"] == "ready":
            return st["detail"]
        if not (home / reference.UPSTREAM / "provenance.json").is_file():
            sml = decl["smlibpy"]
            _say(f"CAD reference: copying smlibpy {sml['version']}'s documentation from its "
                 "checked source")
            with tempfile.TemporaryDirectory(dir=home.parent, prefix=".cad-") as tmp:
                src = _unpack(_fetch(sml["url"], sml["sha256"], downloads), Path(tmp) / "src")
                copy_upstream(src, home, sml)
        _say("CAD reference: building the local index")
        reference.build(home)
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        raise InstallError(f"the CAD tools are installed, but their CAD reference could not be "
                           f"built: {exc}") from exc
    finally:
        shutil.rmtree(downloads, ignore_errors=True)
    return reference.state(home)["detail"]


# Installs the declared CAD tools unless they are installed and their Python runs the kernel.
# Returns: A line for the person.
# Errors: InstallError when nothing is pinned, a compiler or the C headers of Python are
#   missing, uv or Node is missing, a
#   download does not match its pin, a build fails, or the licence scan finds a part that is
#   not permissive (then nothing is installed). Network and OSError propagate;
#   subprocess.TimeoutExpired after an hour per step.
# Side effects: Downloads and builds (about five minutes on a fast computer); writes
#   install_root()/.cad-downloads and the CAD tools folder; removes the downloads once
#   installed.
def install_cad() -> str:
    from harness.paths import harness_root

    decl = runtime.declared()
    if not decl:
        raise InstallError("refused: config/toolchains.yaml pins no CAD tools")
    found = runtime.find()
    if found is not None and runtime.preflight()["state"] == "ready":
        line = _reference(found.home, decl, found.home.parent / ".cad-downloads")
        return f"CAD tools are installed at {found.home}; {line}"
    missing = runtime.missing_compilers()
    if missing:
        raise InstallError("the CAD tools are built here and need a C and C++ compiler, which "
                           f"this computer lacks ({', '.join(missing)}): run "
                           f"{runtime.INSTALL_HINT}, which installs them with apt (or: "
                           f"{runtime.COMPILER_HINT})")
    if runtime.missing_headers():
        raise InstallError("the CAD tools are built here and need the C headers of the Python "
                           f"Haskap runs on, which this computer lacks: run {runtime.INSTALL_HINT}, "
                           f"which installs them with apt (or: {runtime.headers_hint()})")
    uv = _uv()
    dest = runtime.home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = runtime.digest(decl)
    downloads = dest.parent / ".cad-downloads"
    # Built wheels are kept by what they are built from (sources, setup, build tools) only.
    built_from = hashlib.sha256(json.dumps([decl.get("numpy"), decl.get("smlibpy"), decl.get("python")],
                                           sort_keys=True).encode()
                                + (harness_root() / decl["build_tools"]).read_bytes()).hexdigest()
    wheels = downloads / f"wheels-{built_from[:12]}"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".cad-") as tmp:
        work = Path(tmp)
        _wheels(decl, wheels, downloads, work, uv)
        home = work / "home"
        home.mkdir()
        py = home / "python"
        _run([str(uv), "venv", "--quiet", "--relocatable", "--python", sys.executable, str(py)],
             step="making the CAD Python environment", cwd=work, env=_env())
        _run([str(uv), "pip", "install", "--quiet", "--python", str(py / "bin" / "python"),
              "--link-mode", "copy", "--no-index", "--no-deps",
              *(str(w) for w in sorted(wheels.glob("*.whl")))],
             step="installing numpy and smlibpy", cwd=work, env=_env())
        viewer_licences = _viewer(decl, home, work)
        sml = decl["smlibpy"]
        src = _unpack(_fetch(sml["url"], sml["sha256"], downloads), work / "notices")
        notices = src / "third_party" / "usd-brep" / "THIRD_PARTY_NOTICES.md"
        if notices.is_file():
            (home / "licences").mkdir(exist_ok=True)
            shutil.copyfile(notices, home / "licences" / "usd-brep-THIRD_PARTY_NOTICES.md")
        copy_upstream(src, home, sml)
        probe = _run([str(py / "bin" / "python"), "-I", "-c", _VERSIONS],
                     step="checking the CAD Python", cwd=work, env=_env())
        meta = json.loads(probe.stdout.strip().splitlines()[-1])
        info = {"format": 1, "digest": digest, "base_prefix": meta.pop("base_prefix"),
                "versions": {**meta, "kernel": sml.get("kernel", ""),
                             "kernel_commit": sml.get("kernel_commit", ""),
                             "smlibpy_commit": sml.get("commit", ""),
                             "three-cad-viewer": decl["viewer"]["version"]},
                "removed": list(sml.get("remove") or ()),
                "viewer_licences": viewer_licences}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n")
        problems = licences.scan(home, viewer_licences)
        if problems:
            raise InstallError("refused: the CAD tools would hold parts that are not permissive: "
                               + "; ".join(problems[:5]))
        (home / toolchains.MARKER).write_text(digest + "\n")
        shutil.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    runtime._PROBED.clear()
    line = _reference(dest, decl, downloads)
    return (f"CAD tools installed at {dest} (numpy {meta['numpy']} without BLAS, smlibpy "
            f"{meta['smlibpy']} on {sml.get('kernel', 'SMLib')}, three-cad-viewer "
            f"{decl['viewer']['version']}; sources checked against their sha256, licence scan "
            f"clean; {int(time.monotonic() - started)} s); {line}")
