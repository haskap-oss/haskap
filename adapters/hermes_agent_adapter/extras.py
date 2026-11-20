# adapters/hermes_agent_adapter/extras.py
# Purpose: Hermes Agent's Python extras on demand: a persistent, writable package layer in the
#   home Haskap keeps for it (python-extras/site-packages, on its PYTHONPATH over its read-only
#   environment), filled only from its own uv.lock. A request names one of its declared extras
#   (`hermes-agent[voice]`) or a package its lock pins (`faster-whisper`, optionally with a
#   version the lock's satisfies); its closure is resolved from the lock alone (each dependency's
#   markers evaluated for its Python 3.14 on this platform), the packages its environment already
#   has are left out, and every other package's wheel for this platform is downloaded and checked
#   against the sha256 the lock records before anything is unpacked. Anything not in its lock (a
#   package it does not pin, a version it does not pin, a URL, a file, a requirements file, a
#   package with no wheel for this platform, since a source build would run its code) is refused
#   whole, saying why; each refusal is recorded in the layer (refused.json) so its page's Setup
#   lists it, and each install in installed.json (name, version, sha256, what asked for it).
#
# Two callers, one code: its page's Setup (Haskap's own process, downloading through Haskap's
#   installer) and, inside its jail during a run, `pip install ...` (the pip on its PATH is this
#   file, run by its own Python; its downloads leave through the jail's one way out, recorded and
#   counted like the rest of its web use); a refusal in the run is printed for it and written to
#   the run's refusal log (HASKAP_EXTRAS_LOG), which the runner reports with its outcome.
# Standard library and `packaging` only (which its environment holds), so it runs in both.
# Used by: adapters/hermes_agent_adapter/runner.py (prepare: the layer and pip on its PATH;
#   interpret: the run's refusals; add_extra and home_listing for Setup),
#   tests/entries/test_hermes_agent_adapter.py.

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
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


# Returns: The best wheel of lock entry ``p`` for ``tags`` (its url, sha256 and file name).
# Errors: Refused when its lock has none for this platform (a source build would run its code).
def wheel_for(p: dict, tags: list) -> dict:
    from packaging.utils import parse_wheel_filename

    rank = {str(t): i for i, t in enumerate(tags)}
    best = None
    for w in p.get("wheels", ()):
        fname = w["url"].rsplit("/", 1)[-1]
        try:
            _n, _v, _b, wtags = parse_wheel_filename(fname)
        except Exception:  # noqa: BLE001 - a name that is not a wheel's is never chosen
            continue
        score = min((rank[str(t)] for t in wtags if str(t) in rank), default=None)
        if score is not None and (best is None or score < best[0]):
            best = (score, w, fname)
    if best is None:
        raise Refused(f"Hermes Agent's uv.lock has no wheel of {p['name']} {p['version']} for "
                      f"this platform, and Haskap does not build one from source (that would "
                      f"run its code)")
    _s, w, fname = best
    algo, _, digest = str(w.get("hash", "")).partition(":")
    if algo != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise Refused(f"its uv.lock records no sha256 for {fname}")
    return {"url": w["url"], "sha256": digest, "file": fname}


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


@contextlib.contextmanager
def _locked(layer: Path):
    layer.mkdir(parents=True, exist_ok=True)
    with open(layer / ".lock", "a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read(path: Path) -> list:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return got if isinstance(got, list) else []


def _write(path: Path, rows: list) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# Records refusal ``why`` of ``request`` (asked from ``where``: "setup" or "run") in the layer.
def record_refusal(home: Path, request: str, why: str, where: str) -> None:
    layer = Path(home) / LAYER
    with _locked(layer):
        rows = _read(layer / REFUSED)
        rows.append({"request": request, "why": why, "where": where,
                     "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        _write(layer / REFUSED, rows[-KEEP_REFUSED:])


# Installs ``requests`` into the layer of ``home`` from the uv.lock at ``lock_path``, leaving out
# what ``base`` (its read-only environment's site-packages) has. ``fetch(url, sha256, dest)``
# downloads (Setup: Haskap's installer, which checks the sha256 too).
# Returns: The packages installed now: [{"name", "version", "sha256", "for"}].
# Errors: Refused (recorded, from ``where``) for anything its lock does not pin, a wheel whose
#   sha256 is not its lock's, or one with no wheel for this platform; nothing is installed then.
def install(home: Path, lock_path: Path, requests: list[str], base: Path, *,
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
            have = present(base, site)
            wanted = [(p, wheel_for(p, tags)) for p in pkgs if norm(p["name"]) not in have]
            got = []
            with tempfile.TemporaryDirectory(dir=layer, prefix=".fetch-") as t:
                staged = Path(t) / SITE
                staged.mkdir()
                for p, w in wanted:
                    whl = Path(t) / w["file"]
                    fetch(w["url"], w["sha256"], whl)
                    seen = _sha256(whl)
                    if seen != w["sha256"]:
                        raise Refused(f"{w['file']} does not match the sha256 Hermes Agent's "
                                      f"uv.lock records for it (got {seen[:16]}…, expected "
                                      f"{w['sha256'][:16]}…)")
                    _unpack(whl, Path(t), staged, python or sys.executable)
                    got.append({"name": p["name"], "version": p["version"],
                                "sha256": w["sha256"], "for": asked})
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


# Returns: What the layer of ``home`` holds and refused, for Setup: {"available": [its declared
#   extras], "installed": [{"name", "version", "sha256", "for"}], "refused": [{"request", "why",
#   "where", "when"}] (newest first)}.
def listing(home: Path, lock_path: Path | None) -> dict:
    layer = Path(home) / LAYER
    available = []
    if lock_path is not None and Path(lock_path).is_file():
        with contextlib.suppress(Exception):
            available = declared(load_lock(lock_path))
    return {"available": available, "installed": _read(layer / INSTALLED),
            "refused": list(reversed(_read(layer / REFUSED)))}


# The pip on its PATH in its jail: `pip install NAME...` installs from its uv.lock into the layer
# (options it does not need are refused with the rest), `pip list` shows the layer.
# Returns: Its exit status.
def pip_main(argv: list[str]) -> int:
    home = Path(os.environ["HASKAP_EXTRAS_HOME"])
    lock = Path(os.environ["HASKAP_EXTRAS_LOCK"])
    base = Path(os.environ["HASKAP_EXTRAS_BASE"])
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
    names = [a for a in argv[1:] if a not in ("-q", "--quiet", "-U", "--upgrade",
                                               "--no-input", "--disable-pip-version-check")]
    flags = [a for a in names if a.startswith("-")]
    try:
        if flags:
            raise Refused(f"pip option {flags[0]} is not offered here: {WHY_NOT_LOCKED}")
        got = install(home, lock, names, base, where="run")
    except Refused as exc:
        if flags:
            record_refusal(home, " ".join(argv[1:]), str(exc), "run")
        why = f"Haskap refused to install {' '.join(argv[1:])}: {exc}"
        print(why, file=sys.stderr)
        if log:
            with contextlib.suppress(OSError), open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"request": " ".join(argv[1:]), "why": str(exc)}) + "\n")
        return 1
    except Exception as exc:  # noqa: BLE001 - a download that failed: said, nothing installed
        print(f"Haskap could not install {' '.join(names)}: {exc}", file=sys.stderr)
        return 1
    for row in got:
        print(f"Installed {row['name']} {row['version']} (sha256 {row['sha256'][:16]}…, "
              f"as Hermes Agent's uv.lock pins it)")
    if not got:
        print("Nothing to install: it is there already.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "pip":
        sys.exit(pip_main(sys.argv[2:]))
    print("usage: extras.py pip install NAME...", file=sys.stderr)
    sys.exit(2)
