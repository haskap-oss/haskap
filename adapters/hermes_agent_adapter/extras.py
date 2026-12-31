# adapters/hermes_agent_adapter/extras.py
# Purpose: Hermes Agent's Python extras on demand: a package layer beside the home Haskap keeps for it
#   (python-extras/site-packages, on its PYTHONPATH over its read-only environment), written by its
#   extras entry point alone and read-only in its other runs, and one of the same shape for each
#   project, which the pip of that project's runs fills for the programs its agent starts
#   (added.py), each filled only from its own uv.lock. A request names one of its declared extras
#   (`hermes-agent[voice]`) or a package its lock pins (`faster-whisper`, optionally with a
#   version the lock's satisfies); its closure is resolved from the lock alone (each dependency's
#   markers evaluated for its Python 3.14 on this platform), the packages its environment already
#   has are left out, and every other package's wheel for this platform is downloaded and checked
#   against the sha256 the lock records before anything is unpacked. A package its lock pins only
#   as source (no wheel for this platform) is built from that source, pinned by the sha256 the
#   lock records, inside its jail (the sandbox its own code runs in): its build requirements come
#   only from its lock, or, for a build tool its lock does not pin, from build-tools.lock beside
#   this file (each wheel pinned by sha256 the same way); the build runs its build backend
#   (PEP 517) in a process of its own Python with nothing else on its path, with the pinned
#   build toolchain the runner names (Zig as its C and C++ compiler, CMake with Ninja; in its
#   extras run the computer's own compilers are hidden from its jail; CMAKE_POLICY_VERSION_MINIMUM
#   set as Hermes sets it for python-olm), and the wheel it makes is unpacked into the layer
#   like any other.
#   Anything not in its lock (a package it does not pin, a version it does not pin, a URL, a
#   file, a requirements file, a package with neither a wheel for this platform nor a source
#   archive, a build requirement nothing pins) is refused whole, saying why (a package its lock
#   pins as a git commit is fetched at that commit by git, which checks every object against its
#   hash, and built the same way); each refusal is
#   recorded in the layer (refused.json) so its page's Setup lists it, and each install in
#   installed.json (name, version, sha256, what asked for it, and "source" for one built from
#   its source).
#
# It always runs inside its jail, run by its own Python, its downloads leaving through the jail's
#   one way out (recorded and counted like the rest of its web use): as its "extras" entry point,
#   which its page's Setup starts for an extra the person adds (and harness.entries.run for what a
#   run needs first: steps), and as the pip on its PATH in any run (`pip install ...`); a refusal is printed and written to the run's refusal log
#   (HASKAP_EXTRAS_LOG), which the runner reports with its outcome. Haskap's own process only
#   checks a request against its lock before starting the run (check) and lists the layer.
# Its own installer (pm) may also add an extra a tool asks for, building a whole environment of
#   its own (uv --frozen from its uv.lock) in the run's scratch; the next run has it from here
#   (added.note; runner.py: UV_NO_INDEX, UV_FIND_LINKS).
# Standard library and `packaging` only (which its environment holds), so it runs in both.
# Used by: adapters/hermes_agent_adapter/runner.py (prepare: the layer and pip on its PATH, and
#   the extras entry point; interpret: the run's refusals; add_extra and home_listing for Setup),
#   tests/entries/test_hermes_agent_adapter.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

LAYER = "python-extras"
SITE = "site-packages"
INSTALLED = "installed.json"
REFUSED = "refused.json"
OWN = "hermes-agent"
# Its Python (the pinned interpreter it is built from).
PYTHON = (3, 14)
# The most refusals the layer remembers for Setup.
KEEP_REFUSED = 50
# Build tools its lock does not pin (a build requirement of a package it pins only as source),
# pinned here the same way: uv.lock's shape, each wheel by its sha256.
BUILD_TOOLS = Path(__file__).resolve().with_name("build-tools.lock")
# The longest one source build may take.
BUILD_TIMEOUT = 1800
WHY_NOT_LOCKED = ("only what Hermes Agent's own uv.lock pins can be installed (each wheel "
                  "checked against the sha256 it records)")


class Refused(ValueError):
    pass


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def site_dir(home: Path) -> Path:
    return Path(home) / LAYER / SITE


# Returns: {normalized name: [its package entries]} of the uv.lock at ``path``.
def load_lock(path: Path) -> dict[str, list[dict]]:
    import tomllib

    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    out: dict[str, list[dict]] = {}
    for p in data.get("package", []):
        out.setdefault(norm(p["name"]), []).append(p)
    return out


# Returns: The extras its lock declares for it (its optional dependencies), sorted.
def declared(lock: dict) -> list[str]:
    own = (lock.get(OWN) or [{}])[0]
    return sorted(own.get("optional-dependencies", {}))


def _environment(python=PYTHON) -> dict:
    from packaging.markers import default_environment

    env = dict(default_environment())
    if sys.version_info[:2] != tuple(python):
        v = ".".join(str(n) for n in python)
        env.update(python_version=v, python_full_version=v + ".0",
                   implementation_name="cpython", implementation_version=v + ".0",
                   platform_python_implementation="CPython")
    return env


# Returns: The wheel tags its Python accepts on this machine, best first.
def supported_tags(python=PYTHON) -> list:
    from packaging import tags

    if sys.version_info[:2] == tuple(python) and sys.implementation.name == "cpython":
        return list(tags.sys_tags())
    platforms = list(tags.platform_tags())
    return [*tags.cpython_tags(tuple(python), platforms=platforms),
            *tags.compatible_tags(tuple(python), f"cp{python[0]}{python[1]}", platforms)]


# Returns: Whether this is Linux on x86-64 (where its lock's source-only packages are known).
def platform_tag_is_linux_x64() -> bool:
    import platform

    return sys.platform.startswith("linux") and platform.machine() in ("x86_64", "AMD64")


def _true(marker: str | None, env: dict) -> bool:
    if not marker:
        return True
    from packaging.markers import Marker

    return Marker(marker).evaluate(env)


def _candidate(lock: dict, name: str, version: str | None, env: dict) -> dict | None:
    found = list(lock.get(norm(name), ()))
    if version:
        found = [p for p in found if p.get("version") == version]
    if len(found) > 1:
        found = [p for p in found
                 if not p.get("resolution-markers")
                 or any(_true(m, env) for m in p["resolution-markers"])] or found
    return found[0] if found else None


# Returns: The packages (lock entries) the requests need, in a stable order, and the
#   extras of its own those requests name.
# Errors: Refused, saying why, for anything its lock does not pin.
def resolve(lock: dict, requests: list[str], env: dict) -> tuple[list[dict], list[str]]:
    from packaging.requirements import InvalidRequirement, Requirement

    starts: list[tuple[str, frozenset, str | None]] = []
    extras: list[str] = []
    for text in requests:
        try:
            req = Requirement(text)
        except InvalidRequirement:
            raise Refused(f"{text!r} is not a package name: {WHY_NOT_LOCKED}") from None
        if req.url:
            raise Refused(f"{text!r} names a URL: {WHY_NOT_LOCKED}")
        name = norm(req.name)
        if name == OWN:
            unknown = sorted(set(req.extras) - set(declared(lock)))
            if unknown:
                raise Refused(f"Hermes Agent's uv.lock declares no extra {', '.join(unknown)}: "
                              f"{WHY_NOT_LOCKED}")
            extras += sorted(req.extras)
            starts.append((OWN, frozenset(req.extras), None))
            continue
        p = _candidate(lock, name, None, env)
        if p is None:
            raise Refused(f"{req.name} is not in Hermes Agent's own uv.lock: {WHY_NOT_LOCKED}")
        if req.specifier and not req.specifier.contains(p["version"], prereleases=True):
            raise Refused(f"Hermes Agent's uv.lock pins {req.name} {p['version']}, not "
                          f"{req.specifier}: {WHY_NOT_LOCKED}")
        unknown = sorted(set(req.extras) - set(p.get("optional-dependencies", {})))
        if unknown:
            raise Refused(f"its uv.lock has no extra {', '.join(unknown)} of {req.name}: "
                          f"{WHY_NOT_LOCKED}")
        starts.append((name, frozenset(req.extras), p["version"]))
    out: dict[str, dict] = {}
    done: set[tuple[str, frozenset]] = set()
    todo = list(starts)
    while todo:
        name, want, version = todo.pop()
        if (name, want) in done:
            continue
        done.add((name, want))
        p = _candidate(lock, name, version, env)
        if p is None:
            raise Refused(f"{name} is needed but not in Hermes Agent's own uv.lock: "
                          f"{WHY_NOT_LOCKED}")
        if name != OWN:
            out.setdefault(name, p)
            deps = list(p.get("dependencies", ()))
        else:
            deps = []
        for e in sorted(want):
            deps += p.get("optional-dependencies", {}).get(e, ())
        for d in deps:
            if _true(d.get("marker"), env):
                todo.append((norm(d["name"]), frozenset(d.get("extra", ())), d.get("version")))
    return [out[k] for k in sorted(out)], extras


# Returns: The best wheel of lock entry ``p`` for ``tags`` (its url, sha256 and file name), or,
#   when its lock pins none for this platform but pins its source archive (and ``source``), that
#   archive (with "source": True), to build.
# Errors: Refused when its lock has neither.
def wheel_for(p: dict, tags: list, source: bool = True) -> dict:
    from packaging.utils import parse_wheel_filename

    rank = {str(t): i for i, t in enumerate(tags)}
    best = None
    for w in p.get("wheels", ()):
        fname = w["url"].rsplit("/", 1)[-1]
        try:
            _n, _v, _b, wtags = parse_wheel_filename(fname)
        except Exception:
            continue
        score = min((rank[str(t)] for t in wtags if str(t) in rank), default=None)
        if score is not None and (best is None or score < best[0]):
            best = (score, w, fname)
    if best is None:
        sd = p.get("sdist") or {}
        git = str((p.get("source") or {}).get("git") or "")
        if source and git:
            # A package its lock pins as a git commit (misaki, for kittentts): that commit,
            # fetched by git, which checks every object against its hash.
            url, _, rest = git.partition("?")
            commit = rest.rpartition("#")[2] or git.rpartition("#")[2]
            if not re.fullmatch(r"[0-9a-f]{40}", commit) or not url.startswith("https://"):
                raise Refused(f"its uv.lock pins {p['name']} to {git}, not an https:// "
                              f"repository at a full commit")
            return {"git": url, "commit": commit, "file": f"{p['name']}@{commit[:12]}",
                    "sha256": "", "source": True}
        if source and sd.get("url"):
            fname = sd["url"].rsplit("/", 1)[-1]
            algo, _, digest = str(sd.get("hash", "")).partition(":")
            if algo != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise Refused(f"its uv.lock records no sha256 for {fname}")
            return {"url": sd["url"], "sha256": digest, "file": fname, "source": True}
        raise Refused(f"Hermes Agent's uv.lock pins neither a wheel of {p['name']} "
                      f"{p['version']} for this platform nor its source")
    _s, w, fname = best
    algo, _, digest = str(w.get("hash", "")).partition(":")
    if algo != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise Refused(f"its uv.lock records no sha256 for {fname}")
    return {"url": w["url"], "sha256": digest, "file": fname}


# The build backend's hooks (PEP 517), run in a process of its own: argv is the build
# environment, the backend ("module:object"), its backend-path (os.pathsep-joined, may be empty), the
# hook ("requires" or "wheel") and the folder for the wheel. Prints its answer as JSON last.
_HOOK = r"""
import importlib, json, os, sys
benv, backend, bpath, hook, out = sys.argv[1:6]
sys.path[:0] = [benv] + [os.path.abspath(p) for p in bpath.split(os.pathsep) if p]
mod, _, obj = backend.partition(":")
b = importlib.import_module(mod)
for part in [x for x in obj.split(".") if x]:
    b = getattr(b, part)
if hook == "requires":
    got = list(getattr(b, "get_requires_for_build_wheel", lambda c=None: [])({}))
else:
    got = b.build_wheel(out, {})
print("\nHASKAP-HOOK " + json.dumps(got))
"""


class BuildFailed(RuntimeError):
    pass


# Returns: {normalized name: [entries]} of build-tools.lock (empty when there is none).
def build_tools() -> dict[str, list[dict]]:
    return load_lock(BUILD_TOOLS) if BUILD_TOOLS.is_file() else {}


# Unpacks source archive ``sdist`` (a .tar.gz or .zip) into ``dest`` (nothing outside it, no
# link or device). Returns: Its top folder (the one holding its build files).
def _unpack_source(sdist: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    if sdist.name.endswith(".zip"):
        with zipfile.ZipFile(sdist) as z:
            for name in z.namelist():
                parts = Path(name).parts
                if name.startswith("/") or ".." in parts:
                    raise Refused(f"{sdist.name} holds a file outside its own folder: {name}")
            z.extractall(dest)
    else:
        with tarfile.open(sdist) as t:
            t.extractall(dest, filter="data")
    tops = [d for d in dest.iterdir() if d.is_dir()]
    return tops[0] if len(tops) == 1 else dest


def _build_system(src: Path) -> tuple[list[str], str, list[str]]:
    import tomllib

    try:
        data = tomllib.loads((src / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    bs = data.get("build-system") or {}
    if not bs:
        # PEP 517's default for a project with no build-system table.
        return ["setuptools>=40.8.0"], "setuptools.build_meta:__legacy__", []
    return (list(bs.get("requires") or []), str(bs.get("build-backend") or
                                                  "setuptools.build_meta:__legacy__"),
            list(bs.get("backend-path") or []))


def _run_hook(python: str, benv: Path, src: Path, backend: str, bpath: list[str], hook: str,
              out: Path, env: dict):
    proc = subprocess.run([python, "-I", "-c", _HOOK, str(benv), backend, os.pathsep.join(bpath), hook,
                           str(out)], cwd=src, env=env, capture_output=True, text=True,
                          timeout=BUILD_TIMEOUT, check=False)
    tail = (proc.stdout + proc.stderr)[-1500:]
    line = next((x for x in reversed(proc.stdout.splitlines()) if x.startswith("HASKAP-HOOK ")),
                None)
    if proc.returncode or line is None:
        # Its whole output kept beside the layer (build-logs/), the newest build's per package.
        home = os.environ.get("HASKAP_EXTRAS_HOME", "")
        if home:
            with contextlib.suppress(OSError):
                logs = Path(home) / LAYER / "build-logs"
                logs.mkdir(parents=True, exist_ok=True)
                (logs / f"{src.name}.log").write_text(proc.stdout + "\n" + proc.stderr,
                                                      encoding="utf-8")
        raise BuildFailed(f"its build failed ({hook}, exit {proc.returncode}): {tail}")
    return json.loads(line[len("HASKAP-HOOK "):])


# The environment of a source build: its own (in its jail: the pinned toolchain's CC, CXX,
# LDSHARED and CMake generator, runner.build_toolchain; else the system's cc, as its Python was
# built with another), CMake's old-minimum policy as Hermes sets it (pm/environment.py), and no
# PYTHONPATH (the build sees only its build environment).
def _build_env(work: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.setdefault("CC", "cc")
    env.setdefault("CXX", "c++")
    env.setdefault("LDSHARED", "cc -pthread -shared")
    env.setdefault("LDCXXSHARED", "c++ -pthread -shared")
    env.setdefault("CMAKE_POLICY_VERSION_MINIMUM", "3.5")
    env["TMPDIR"] = str(work)
    env["HOME"] = str(work)
    if sys.platform == "win32":
        env.update(TEMP=str(work), TMP=str(work), USERPROFILE=str(work))
    return env


# Fetches commit ``commit`` of git repository ``url`` into ``dest`` (git checks every object
# against its hash; the checkout must be that commit). In its jail, through its way out.
def fetch_git(url: str, commit: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
           "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(dest.parent)}
    for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", url, commit],
                 ["-c", "advice.detachedHead=false", "checkout", "-q", "FETCH_HEAD"]):
        proc = subprocess.run(["git", *args], cwd=dest, env=env, capture_output=True,
                              text=True, timeout=600, check=False)
        if proc.returncode:
            raise BuildFailed(f"git {args[0]} of {url} failed: {(proc.stderr or '')[-600:]}")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=dest, env=env, capture_output=True,
                          text=True, check=False).stdout.strip()
    if head != commit:
        raise Refused(f"{url} gave commit {head}, not the {commit} its uv.lock pins")
    return dest


# Builds a wheel from source archive ``sdist`` (already checked against its lock's sha256; or a
# folder of source fetched at its pinned git commit) in
# ``work``: its build requirements from ``lock`` (then build-tools.lock), each wheel fetched and
# checked against its pinned sha256 and unpacked into a build environment of its own; then its
# build backend's build_wheel, run by ``python``.
# Returns: The wheel it built.
# Errors: Refused for a build requirement nothing pins; BuildFailed when the build fails.
def build_from_source(sdist: Path, work: Path, lock: dict, env: dict, tags: list, fetch,
                      python: str) -> Path:
    src = sdist if sdist.is_dir() else _unpack_source(sdist, work / "src")
    requires, backend, bpath = _build_system(src)
    pinned = dict(lock)
    for k, v in build_tools().items():
        pinned.setdefault(k, v)
    benv, out = work / "benv", work / "out"
    benv.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    have: set[str] = set()
    benv_env = _build_env(work)

    def provide(reqs: list[str]) -> None:
        try:
            pkgs, _ = resolve(pinned, reqs, env)
        except Refused as exc:
            raise Refused(f"building {sdist.name} needs {', '.join(reqs)}, but {exc}") from None
        for p in pkgs:
            if norm(p["name"]) in have:
                continue
            w = wheel_for(p, tags, source=False)
            whl = work / w["file"]
            # Its installation's copy (the build tools it installs with, by the same pins), else
            # downloaded; checked against its pinned sha256 either way.
            local = Path(os.environ.get("HASKAP_EXTRAS_BUILD_WHEELS", "") or "/nonexistent")
            if (local / w["file"]).is_file():
                shutil.copyfile(local / w["file"], whl)
            else:
                fetch(w["url"], w["sha256"], whl)
            if _sha256(whl) != w["sha256"]:
                raise Refused(f"{w['file']} does not match the sha256 pinned for it")
            _unpack(whl, work / "benv-extra", benv, python)
            have.add(norm(p["name"]))

    provide(requires)
    more = _run_hook(python, benv, src, backend, bpath, "requires", out, benv_env)
    if more:
        provide([str(r) for r in more])
    name = _run_hook(python, benv, src, backend, bpath, "wheel", out, benv_env)
    built = out / str(name)
    if not built.is_file():
        raise BuildFailed(f"its build made no wheel ({name})")
    return built


# Returns: {normalized name: version} of the distributions in ``sites`` (its read-only
#   environment's, or the layer's).
def present(*sites: Path) -> dict[str, str]:
    out = {}
    for site in sites:
        if not Path(site).is_dir():
            continue
        for d in Path(site).glob("*.dist-info"):
            stem = d.name[:-len(".dist-info")]
            name, _, version = stem.rpartition("-")
            if name:
                out[norm(name)] = version
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Downloads ``url`` to ``dest`` (in its jail: through its way out); its sha256 is checked by
# ``install`` after.
def download(url: str, sha256: str, dest: Path) -> None:
    if not url.startswith("https://"):
        raise Refused(f"its uv.lock names {url}, not an https:// address")
    req = urllib.request.Request(url, headers={"User-Agent": "haskap-extras"})
    with urllib.request.urlopen(req, timeout=300) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)


# Unpacks wheel ``whl`` into the layer: its packages into ``site``, its scripts into ``bin``
#   (their #!python line naming ``python``), the rest of its .data under ``data``.
def _unpack(whl: Path, layer: Path, site: Path, python: str) -> None:
    with zipfile.ZipFile(whl) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            parts = Path(info.filename).parts
            if not parts or info.filename.startswith("/") or ".." in parts or "\\" in \
                    info.filename:
                raise Refused(f"{whl.name} holds a file outside its own folder: {info.filename}")
            dest = site.joinpath(*parts)
            if parts[0].endswith(".data") and len(parts) > 2:
                kind, rest = parts[1], parts[2:]
                dest = {"purelib": site, "platlib": site, "scripts": layer / "bin"}.get(
                    kind, layer / "data" / kind).joinpath(*rest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = z.read(info)
            if parts[0].endswith(".data") and len(parts) > 2 and parts[1] == "scripts" \
                    and data.startswith(b"#!python"):
                data = b"#!" + python.encode() + data[len(b"#!python"):]
            dest.write_bytes(data)
            mode = (info.external_attr >> 16) & 0o777
            if mode & 0o111 or dest.parent == layer / "bin":
                dest.chmod(0o755)


# Holds the layer's lock while the block runs, waiting for another run of it to let go. Its own:
# this file runs in the jail, where Haskap's modules cannot be imported.
@contextlib.contextmanager
def _locked(layer: Path, name: str = ".lock"):
    layer.mkdir(parents=True, exist_ok=True)
    # (No link is followed there, and no pipe waited for.)
    fd = os.open(layer / name, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), 0o644)
    with os.fdopen(fd, "r+b") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("the lock of its extras is no plain file")
        if sys.platform == "win32":
            import msvcrt

            while True:
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.2)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if sys.platform == "win32":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# (A pipe a run left under that name is not waited for, and no link is followed.)
def _read(path: Path) -> list:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, encoding="utf-8") as fh:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return []
            got = json.loads(fh.read())
    except (OSError, ValueError):
        return []
    return got if isinstance(got, list) else []


def _write(path: Path, rows: list) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# Records refusal ``why`` of ``request`` (asked from ``where``: "setup" or "run") in the layer, once. Under a lock of
#   that list alone: a run that ends does not wait for one that installs (which may download and build for an hour).
def record_refusal(home: Path, request: str, why: str, where: str) -> None:
    layer = Path(home) / LAYER
    with _locked(layer, ".refused.lock"):
        rows = [r for r in _read(layer / REFUSED) if not isinstance(r, dict)
                or (r.get("request"), r.get("why"), r.get("where")) != (request, why, where)]
        rows.append({"request": request, "why": why, "where": where,
                     "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        _write(layer / REFUSED, rows[-KEEP_REFUSED:])


# Installs ``requests`` into the layer of ``home`` from the uv.lock at ``lock_path``, leaving out
# what ``bases`` (its read-only environment's site-packages, and in a run Setup's layer's) have.
# ``fetch(url, sha256, dest)``
# downloads (Setup: Haskap's installer, which checks the sha256 too).
# Returns: The packages installed now: [{"name", "version", "sha256", "for", "source"?}].
# Errors: Refused (recorded, from ``where``) for anything its lock does not pin, a file whose
#   sha256 is not its lock's, or a build requirement nothing pins; BuildFailed when a source
#   build fails; nothing is installed then.
def install(home: Path, lock_path: Path, requests: list[str], *bases: Path,
            where: str = "setup", fetch=download, python: str = "") -> list[dict]:
    layer = Path(home) / LAYER
    site = layer / SITE
    asked = " ".join(requests)
    try:
        if not requests:
            raise Refused("name an extra (hermes-agent[NAME]) or a package its uv.lock pins")
        lock = load_lock(lock_path)
        env = _environment()
        tags = supported_tags()
        pkgs, _extras = resolve(lock, requests, env)
        with _locked(layer):
            have = present(*bases, site)
            wanted = [(p, wheel_for(p, tags)) for p in pkgs if norm(p["name"]) not in have]
            got = []
            with tempfile.TemporaryDirectory(dir=layer, prefix=".fetch-") as t:
                staged = Path(t) / SITE
                staged.mkdir()
                for p, w in wanted:
                    whl = Path(t) / w["file"]
                    if w.get("git"):
                        tree = fetch_git(w["git"], w["commit"], Path(t) / ("git-" + norm(p["name"])))
                        whl = build_from_source(tree, Path(t) / ("build-" + norm(p["name"])),
                                                lock, env, tags, fetch,
                                                python or sys.executable)
                        _unpack(whl, Path(t), staged, python or sys.executable)
                        got.append({"name": p["name"], "version": p["version"], "sha256": "",
                                    "commit": w["commit"], "for": asked, "source": True})
                        continue
                    fetch(w["url"], w["sha256"], whl)
                    seen = _sha256(whl)
                    if seen != w["sha256"]:
                        raise Refused(f"{w['file']} does not match the sha256 Hermes Agent's "
                                      f"uv.lock records for it (got {seen[:16]}…, expected "
                                      f"{w['sha256'][:16]}…)")
                    if w.get("source"):
                        whl = build_from_source(whl, Path(t) / ("build-" + norm(p["name"])),
                                                lock, env, tags, fetch,
                                                python or sys.executable)
                    _unpack(whl, Path(t), staged, python or sys.executable)
                    got.append({"name": p["name"], "version": p["version"],
                                "sha256": w["sha256"], "for": asked,
                                **({"source": True} if w.get("source") else {})})
                site.mkdir(parents=True, exist_ok=True)
                for item in sorted(staged.iterdir()):
                    target = site / item.name
                    if target.exists():
                        if item.is_dir():
                            shutil.copytree(item, target, dirs_exist_ok=True)
                        else:
                            os.replace(item, target)
                    else:
                        os.replace(item, target)
                for kind in ("bin", "data"):
                    if (Path(t) / kind).is_dir():
                        shutil.copytree(Path(t) / kind, layer / kind, dirs_exist_ok=True)
            if got:
                _write(layer / INSTALLED, [*_read(layer / INSTALLED), *got])
        return got
    except Refused as exc:
        record_refusal(home, asked, str(exc), where)
        raise


# Checks ``request`` against the uv.lock at ``lock_path`` (Setup's check before it starts the
# run that installs it).
# Returns: The packages it would bring (lock entries).
# Errors: Refused (recorded, from Setup), saying why, for anything its lock does not pin.
def check(home: Path, lock_path: Path, request: str) -> list[dict]:
    try:
        if not request:
            raise Refused("name an extra (hermes-agent[NAME]) or a package its uv.lock pins")
        lock = load_lock(lock_path)
        pkgs, _ = resolve(lock, [request], _environment())
        return pkgs
    except Refused as exc:
        record_refusal(home, request, str(exc), "setup")
        raise


# The packages Haskap installs with it (its requirements.lock, exported from its uv.lock with
# the extras that file names).
BASE_LOCK = Path(__file__).resolve().with_name("requirements.lock")


# Returns: {normalized name: version} of what Haskap installs with it (BASE_LOCK).
def base_packages(path: Path = BASE_LOCK) -> dict[str, str]:
    out: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s;\\]+)", line)
            if m:
                out[norm(m.group(1))] = m.group(2)
    return out


# Returns: (the declared extras that would add something here, the ones whose every package is
#   already there: in what Haskap installs with it or added to its layer), each sorted. An
#   extra its lock cannot give here stays in the first list (adding it says why not).
def split_extras(lock: dict, have: dict[str, str]) -> tuple[list[str], list[str]]:
    env = _environment()
    add, there = [], []
    for x in declared(lock):
        try:
            need, _ = resolve(lock, [f"{OWN}[{x}]"], env)
        except Refused:
            add.append(x)
            continue
        if all(have.get(norm(q["name"])) == q["version"] for q in need):
            there.append(x)
        else:
            add.append(x)
    return add, there


# What the page says an extra is for this entry.
HELP = ("Optional features Hermes can add to itself, each a set of Python packages (voice "
        "input, a Microsoft Teams bot, Amazon Bedrock models…).")

# What each of its extras adds, by group, in the order Setup lists the groups: {extra: (group,
#   what it adds)}. An extra not named here is listed under "Other" by its own name.
GROUPS = ("Messaging", "Voice and speech", "Web search and reading", "Documents",
          "Models and providers", "Runs elsewhere", "Tools", "Other")
ABOUT = {
    "messaging": ("Messaging", "Telegram, Discord and Slack together"),
    "telegram": ("Messaging", "A Telegram bot"),
    "discord": ("Messaging", "A Discord bot, with voice channels"),
    "slack": ("Messaging", "A Slack app"),
    "matrix": ("Messaging", "A Matrix account, with end-to-end encryption"),
    "teams": ("Messaging", "A Microsoft Teams bot"),
    "google-chat": ("Messaging", "A Google Chat app"),
    "feishu": ("Messaging", "A Feishu (Lark) bot"),
    "dingtalk": ("Messaging", "A DingTalk bot"),
    "wecom": ("Messaging", "A WeCom (WeChat Work) bot"),
    "sms": ("Messaging", "Text messages (SMS)"),
    "silk": ("Messaging", "WeChat voice messages read aloud to it"),
    "google-meet": ("Messaging", "Joining Google Meet calls"),
    "voice": ("Voice and speech", "Talking to it out loud: speech in and out on this computer"),
    "stt-whisper": ("Voice and speech", "Speech to text on this computer (Whisper)"),
    "audio-io": ("Voice and speech", "Using this computer's microphone and speakers"),
    "wake": ("Voice and speech", "A wake word, so it listens when called"),
    "wake-openwakeword": ("Voice and speech", "A wake word with openWakeWord"),
    "wake-sherpa": ("Voice and speech", "A wake word with sherpa-onnx"),
    "wake-porcupine": ("Voice and speech", "A wake word with Porcupine"),
    "edge-tts": ("Voice and speech", "Microsoft Edge voices to read answers aloud"),
    "neutts": ("Voice and speech", "NeuTTS voices made on this computer"),
    "kittentts": ("Voice and speech", "KittenTTS voices made on this computer"),
    "piper": ("Voice and speech", "Piper voices made on this computer"),
    "tts-premium": ("Voice and speech", "ElevenLabs voices (your ElevenLabs account)"),
    "mistral": ("Voice and speech", "Mistral's Voxtral speech in and out (your Mistral account)"),
    "exa": ("Web search and reading", "Searching the web with Exa (your Exa account)"),
    "firecrawl": ("Web search and reading", "Reading web pages with Firecrawl (your account)"),
    "parallel-web": ("Web search and reading", "Searching with Parallel (your account)"),
    "ddgs": ("Web search and reading", "Searching with DuckDuckGo, no account needed"),
    "youtube": ("Web search and reading", "Reading YouTube videos' transcripts"),
    "web": ("Web search and reading", "Its own web dashboard"),
    "documents": ("Documents", "Writing Word, Excel, PowerPoint and PDF files"),
    "documents-pdf": ("Documents", "Reading PDF files closely, tables included"),
    "doc-extract": ("Documents", "Reading documents of many kinds as text"),
    "anthropic": ("Models and providers", "Claude models through Anthropic's own API"),
    "bedrock": ("Models and providers", "Models on Amazon Bedrock"),
    "vertex": ("Models and providers", "Models on Google Vertex AI"),
    "azure-identity": ("Models and providers", "Signing in to Azure for its models"),
    "google": ("Models and providers", "Google's Gemini models and services"),
    "fal": ("Models and providers", "Making pictures with fal.ai (your account)"),
    "modal": ("Runs elsewhere", "Running its code on Modal (your account)"),
    "daytona": ("Runs elsewhere", "Running its code on Daytona (your account)"),
    "vercel": ("Runs elsewhere", "Running its code on Vercel (your account)"),
    "mcp": ("Tools", "Using MCP servers' tools"),
    "computer-use": ("Tools", "Using a computer's screen, mouse and keyboard"),
    "acp": ("Tools", "Working inside editors that speak ACP (Zed and others)"),
    "keychain": ("Tools", "Keeping its keys in this computer's keychain"),
    "otlp": ("Tools", "Sending traces of its work to an OpenTelemetry server"),
    "trace-upload": ("Tools", "Uploading traces of its work to Hugging Face"),
    "uvloop": ("Tools", "A faster event loop for its gateway"),
    "termux": ("Other", "What it needs on Android's Termux"),
    "termux-all": ("Other", "Everything it can use on Android's Termux"),
    "all": ("Other", "Every optional feature at once (a large download)"),
}
# The extra each of its accounts needs, when the account is one an extra serves: connecting the
#   account offers the extra on its row (adding it stays the person's choice: an install).
FOR_ACCOUNT = {"hermes-matrix": "matrix", "hermes-teams": "teams",
               "hermes-google-chat": "google-chat", "hermes-feishu": "feishu",
               "hermes-dingtalk": "dingtalk", "hermes-wecom": "wecom", "hermes-sms": "sms",
               "elevenlabs": "tts-premium", "exa": "exa", "firecrawl": "firecrawl",
               "parallel": "parallel-web", "daytona": "daytona", "modal": "modal",
               "fal": "fal"}


# Returns: Each extra of ``names`` as Setup lists it: [{"name", "group", "adds"}], by GROUPS
#   order, then name.
def about(names) -> list[dict]:
    rows = [{"name": n, "group": ABOUT.get(n, ("Other", ""))[0],
             "adds": ABOUT.get(n, ("Other", ""))[1] or n} for n in names]
    return sorted(rows, key=lambda r: (GROUPS.index(r["group"]), r["name"]))


# Returns: What the layer of ``home`` holds and refused, for Setup: {"available": [its declared
#   extras that would add something], "included": [those already there: every package of
#   each comes with it or was added], "installed": [{"name", "version", "sha256" (or "commit"),
#   "for", "source"?}], "refused": [{"request", "why", "where", "when"}] (newest first), "own":
#   ``own`` (the extras added before, by its own installer for a tool that asked or in an earlier
#   version, that its next run's step installs here: added.waiting), "problem": a plain
#   sentence when the extras on offer could not be worked out (else ""), "help": what an
#   extra is for, "about": each available one by what it adds (about()), "for_account": {an
#   account's id: the available extra it needs}}.
def listing(home: Path, lock_path: Path | None, own=()) -> dict:
    layer = Path(home) / LAYER
    available: list[str] = []
    included: list[str] = []
    problem = ""
    if lock_path is not None and Path(lock_path).is_file():
        try:
            have = base_packages()
            for q in _read(layer / INSTALLED):
                if isinstance(q, dict) and q.get("name"):
                    have[norm(str(q["name"]))] = str(q.get("version") or "")
            available, included = split_extras(load_lock(lock_path), have)
        except Exception as exc:  # noqa: BLE001 - said in the listing, the page still draws
            problem = f"The extras on offer could not be worked out: {exc}"
    return {"available": available, "included": included, "problem": problem,
            "help": HELP, "about": about(available),
            "for_account": {a: x for a, x in FOR_ACCOUNT.items() if x in available},
            "installed": _read(layer / INSTALLED),
            "refused": list(reversed(_read(layer / REFUSED))),
            "own": list(own)}


# Returns: A line saying which C compiler a source build here uses and whether the computer's
#   own compilers can be seen (in its extras run they are hidden from its jail).
def toolchain_said() -> str:
    cc = os.environ.get("CC", "cc")
    own = [n for n in ("gcc", "g++", "cc", "c++", "clang", "cmake", "make")
           if sys.platform != "win32" and shutil.which(n, path="/usr/bin:/usr/local/bin:/bin")]
    return (f"Source builds use {cc}; the computer's own compilers are "
            + (f"visible here ({', '.join(own)})." if own else "hidden from this jail."))


# The pip on its PATH in its jail: `pip install NAME...` installs from its uv.lock into the layer
# (options it does not need are refused with the rest), `pip list` shows the layer.
# Returns: Its exit status.
def pip_main(argv: list[str]) -> int:
    home = Path(os.environ["HASKAP_EXTRAS_HOME"])
    lock = Path(os.environ["HASKAP_EXTRAS_LOCK"])
    bases = [Path(p) for p in os.environ["HASKAP_EXTRAS_BASE"].split(os.pathsep)]
    log = os.environ.get("HASKAP_EXTRAS_LOG", "")
    cmd = argv[0] if argv else ""
    if cmd in ("list", "freeze"):
        for row in _read(home / LAYER / INSTALLED):
            print(f"{row['name']}=={row['version']}")
        return 0
    if cmd != "install":
        print("Haskap: this pip installs only what Hermes Agent's own uv.lock pins: "
              "pip install NAME (or hermes-agent[EXTRA]); pip list shows what it added.",
              file=sys.stderr)
        return 2
    args = list(argv[1:])
    entry_point = args[:1] == ["--haskap-request-file"] and len(args) == 2
    if entry_point:
        # The extras entry point: the request Setup wrote for it, and the toolchain a source
        # build of it would use (said in its run's record).
        args = Path(args[1]).read_text(encoding="utf-8").split()
        argv = ["install", *args]
        print(toolchain_said())
    names = [a for a in args if a not in ("-q", "--quiet", "-U", "--upgrade",
                                          "--no-input", "--disable-pip-version-check")]
    flags = [a for a in names if a.startswith("-")]
    try:
        if flags:
            raise Refused(f"pip option {flags[0]} is not offered here: {WHY_NOT_LOCKED}")
        got = install(home, lock, names, *bases, where="run")
    except Refused as exc:
        if flags:
            record_refusal(home, " ".join(argv[1:]), str(exc), "run")
        why = f"Haskap refused to install {' '.join(argv[1:])}: {exc}"
        print(why, file=sys.stderr)
        if entry_point:
            print(why)
        if log:
            with contextlib.suppress(OSError), open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"request": " ".join(argv[1:]), "why": str(exc)}) + "\n")
        return 1
    except Exception as exc:
        said = f"Haskap could not install {' '.join(names)}: {exc}"
        print(said, file=sys.stderr)
        if entry_point:
            print(said)
        return 1
    for row in got:
        how = "built from its source, " if row.get("source") else ""
        pin = (f"commit {row['commit'][:12]}" if row.get("commit")
               else f"sha256 {row['sha256'][:16]}…")
        print(f"Installed {row['name']} {row['version']} ({how}{pin}, "
              f"as Hermes Agent's uv.lock pins it)")
    if not got:
        print("Nothing to install: it is there already.")
    return 0


# Installs each of ``requests`` by itself, one after the other, also after one that failed.
# Returns: 0, or the status of the last that failed.
def each_main(requests: list[str]) -> int:
    failed = 0
    for r in requests:
        failed = pip_main(["install", r]) or failed
    return failed


# Runs each command of the list in the file ``plan`` after the one before it, also after one that failed.
# Returns: 0, or the status of the last that failed.
def steps_main(plan: str) -> int:
    print(toolchain_said(), flush=True)
    failed = 0
    for argv in json.loads(Path(plan).read_text(encoding="utf-8")):
        failed = subprocess.run(argv, stdin=subprocess.DEVNULL, check=False).returncode or failed
    return failed


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "pip":
        sys.exit(pip_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "each":
        sys.exit(each_main(sys.argv[2:]))
    if len(sys.argv) == 3 and sys.argv[1] == "steps":
        sys.exit(steps_main(sys.argv[2]))
    print("usage: extras.py pip install NAME...", file=sys.stderr)
    sys.exit(2)
