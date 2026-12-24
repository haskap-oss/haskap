# harness/checks/packages.py
# Purpose: The dependency check: looks up each package a change adds or updates in its public registry, has
#   the release it would install scanned, and decides by fixed rules whether the change may take it.
# Used by: harness.host.packages.
#
# No model is asked. What a release holds is judged by the catalog's own scanners, which the caller runs
# (``scan``, harness.host.packages: OSV-Scanner for known vulnerabilities, GuardDog for malware). A package
# (harness.checks.deps names them) is held when it is
#   refused: its registry has no such package, or no release its version rule allows (models invent
#     names); the release it would install was withdrawn, is known malware or rated high risk by GuardDog,
#     or has a known vulnerability rated above low or not rated; or the package first appeared less than
#     NEW_DAYS ago (a name models invent is one others register); or when
#   Haskap could not tell: a registry or scanner does not answer, the package comes from anywhere else
#     (Git, an address, another registry), or its rule cannot be read.
# The person may allow what is held (``allow``), except known malware. Whatever else is held fails the
# gate: a refusal as a defect of the change, the rest as a check that did not finish. What does not hold
# a package (a low or informational advisory, a suspicious but not high risk rating) is a note.
# Only the packages the change names are looked up, not the ones those bring with them; for a range, the
# newest release it allows is judged, which is what a new install takes. A scanner is given a name only
# once its public registry has it, so a private package's name reaches the registry alone.

from __future__ import annotations

import json
import posixpath
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote

from harness.checks import version_ranges
from harness.checks.candidate import DependencyAssessment

NEW_DAYS = 14
# npm gives a package's dates only with everything else it has on it: read for one with fewer releases
# than this.
FEW = 200
MAX_PACKAGES = 150
MAX_BYTES = 64 * 1024 * 1024
TIMEOUT = 30.0
AT_ONCE = 8

PYPI, NPM, CRATES, GO, GEMS, MAVEN = "PyPI", "npm", "crates.io", "Go", "RubyGems", "Maven"
_SHOWN = {GO: "Go's module proxy", MAVEN: "Maven Central"}
_OF_FILE = {"package.json": NPM, "pnpm-lock.yaml": NPM, "pnpm-workspace.yaml": NPM, "yarn.lock": NPM,
            "package-lock.json": NPM, "npm-shrinkwrap.json": NPM, "Cargo.toml": CRATES,
            "Cargo.lock": CRATES, "go.mod": GO, "go.sum": GO, "Gemfile": GEMS, "Gemfile.lock": GEMS,
            "build.gradle": MAVEN, "pom.xml": MAVEN}
_NAMES = {PYPI: r"[A-Za-z0-9][A-Za-z0-9._-]*", NPM: r"(@[a-z0-9~_.-]+/)?[A-Za-z0-9~_.-]+",
          CRATES: r"[A-Za-z0-9][A-Za-z0-9_-]*", GO: r"[A-Za-z0-9][A-Za-z0-9._~/-]*",
          GEMS: r"[A-Za-z0-9][A-Za-z0-9._-]*", MAVEN: r"[A-Za-z0-9._-]+:[A-Za-z0-9._-]+"}
# Where a project says its packages come from another place than the public registry: the file, beside
# the manifest or above it, and what says so in it. The public registries' own addresses do not count.
_ELSEWHERE = {
    PYPI: (("requirements.txt", r"^\s*(?:-i|--index-url|--extra-index-url|--find-links|-f)[\s=]+(\S+)"),
           ("requirements-dev.txt",
            r"^\s*(?:-i|--index-url|--extra-index-url|--find-links|-f)[\s=]+(\S+)"),
           ("pyproject.toml", (r"^\s*\[\[?\s*(tool\.(?:uv\.index|uv\.sources|poetry\.source|pdm\.source)"
                               r"[^\]]*)\]|^\s*((?:extra-)?index-url\s*=.*|find-links\s*=.*)")),
           ("uv.toml", r"^\s*((?:extra-)?index(?:-url)?\s*=.*|\[\[index\]\])"),
           ("Pipfile", r"^\s*url\s*=\s*[\"']([^\"']+)")),
    NPM: ((".npmrc", r"^\s*(?:@[^:\s]+:)?registry\s*=\s*(\S+)"),
          (".yarnrc.yml", r"^\s*npmRegistryServer:\s*[\"']?([^\s\"']+)"),
          (".yarnrc", r"^\s*registry\s+[\"']?([^\s\"']+)")),
    CRATES: ((".cargo/config.toml", r"^\s*(replace-with\s*=.*|\[patch.*)"),
             (".cargo/config", r"^\s*(replace-with\s*=.*|\[patch.*)")),
    GO: (("go.mod", r"^\s*(?:replace\s+)?\S+(?:\s+v\S+)?\s+=>\s+(\S.*)"),),
    GEMS: (("Gemfile", r"^\s*(?:source|git|github|path)\s*\(?\s*[\"']([^\"']+)"),),
    MAVEN: (("build.gradle", r"^\s*(?:maven\s*\{\s*)?url\s*[=(]?\s*(?:uri\()?\s*[\"']([^\"']+)"),
            ("settings.gradle", r"^\s*(?:maven\s*\{\s*)?url\s*[=(]?\s*(?:uri\()?\s*[\"']([^\"']+)")),
}
_PUBLIC = re.compile(r"^(https://(pypi\.org|registry\.npmjs\.org|registry\.yarnpkg\.com|rubygems\.org|"
                     r"repo1?\.maven\.(apache\.)?org)(/\S*)?|\.\.?/\S*)$")


# A registry that did not give a usable answer; its words name it.
class Unreachable(Exception):
    pass


# One package to look up: where it is from, its name there, its version rule, and how the change names it.
@dataclass(frozen=True)
class _Wanted:
    system: str
    name: str
    rule: str
    said: str


# One release a scanner is to look at; ``said`` is how the change names the package.
@dataclass(frozen=True)
class Release:
    system: str
    name: str
    version: str
    said: str


# What the scanners found: the advisories on each release (OSV's records), why one is rated high risk,
# why one could not be scanned ("" for all: which scanner failed is in ``why``), and what is worth knowing.
@dataclass
class Scanned:
    advisories: dict[Release, list[dict]] = field(default_factory=dict)
    risky: dict[Release, str] = field(default_factory=dict)
    unscanned: dict[Release, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


# A package that is held, and why: ``refused`` on what was found, else Haskap could not tell. ``final``:
# nobody may allow it (known malware).
@dataclass(frozen=True)
class Held:
    package: str
    why: str
    refused: bool = False
    final: bool = False

    # Returns: it in words, its package first unless ``why`` names it.
    @property
    def words(self) -> str:
        return f"{self.package}: {self.why}"


# GETs ``url`` as ``accept``, once more when the first try fails.
# Returns: the answer's bytes, or None when there is no such page (404 or 410).
# Errors: Unreachable.
def fetch(url: str, *, accept: str = "*/*") -> bytes | None:
    from harness.runtime.egress_guard import LocalOnlyRefused, urlopen

    host = url.split("/")[2]
    req = urllib.request.Request(url, headers={"User-Agent": "haskap-package-check", "Accept": accept})
    why = ""
    for attempt in range(2):
        try:
            with urlopen(req, timeout=TIMEOUT) as r:
                got = r.read(MAX_BYTES + 1)
            if len(got) > MAX_BYTES:
                raise Unreachable(f"{host} answered with too much to read")
            return got
        except LocalOnlyRefused as exc:
            raise Unreachable(str(exc.reason)) from None
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                return None
            why = f"{host} answered {exc.code}"
        except (OSError, ValueError) as exc:
            why = f"{host} could not be reached ({getattr(exc, 'reason', exc)})"[:200]
        if not attempt:
            time.sleep(1)
    raise Unreachable(why)


Get = Callable[..., "bytes | None"]


# ------------------------------------------------------------------ what the change names

# Returns: Which registry the packages of the file at ``manifest`` come from.
def _system(manifest: str) -> str:
    return _OF_FILE.get(manifest.rsplit("/", 1)[-1], PYPI)


# Returns: Whether ``path``, named by the manifest at ``manifest``, stays in the project.
def _inside(manifest: str, path: str) -> bool:
    if path.startswith(("/", "~")) or re.match(r"^[A-Za-z]:|^\w+://", path):
        return False
    return not posixpath.normpath(posixpath.join(posixpath.dirname(manifest) or ".", path)).startswith("..")


# Returns: What to look up for dependency change ``c`` (harness.checks.deps.DependencyChange), None when
#   it is a folder of the project itself or its workspace's own version, or why it cannot be looked up.
def _wanted(c) -> _Wanted | None | Held:
    system, name, rule = _system(c.manifest), str(c.name), str(c.spec or "").strip()
    # (An address can hold a password: what stands before an @ is not repeated.)
    said = re.sub(r"//[^/@\s]*@", "//", " ".join(x for x in (name, rule) if x))[:200]
    if system == PYPI:
        rule = re.sub(r"^\[[^\]]*\]\s*", "", rule).split(";")[0].strip()
        if m := re.match(r"^\((.*)\)$", rule):
            rule = m.group(1)
        name = re.sub(r"[-_.]+", "-", name).lower()
    if system == NPM:
        rule = re.sub(r"\s*\(catalog:[^)]*\)$", "", rule)
        if m := re.match(r"^npm:(@?[^@]+)(?:@(.*))?$", rule):
            name, rule = m.group(1), m.group(2) or ""
        if rule == "latest":
            rule = ""
    if system == CRATES and rule.startswith("{"):
        entry = json.loads(rule)
        if entry.get("workspace") is True:
            return None
        if entry.get("git") or entry.get("registry") or entry.get("registry-index"):
            return Held(said, "it does not come from crates.io")
        if entry.get("path"):
            return None if _inside(c.manifest, str(entry["path"])) else Held(said, "a folder outside the project")
        name, rule = str(entry.get("package") or name), str(entry.get("version") or "")
    if m := re.match(r"^(?:path |file:|link:|portal:)(.*)$", rule):
        return None if _inside(c.manifest, m.group(1).strip()) else Held(said, "a folder outside the project")
    if "/" in rule or ":" in rule or rule.startswith("@"):
        return Held(said, f"it does not come from {_SHOWN.get(system, system)}")
    if c.manifest.endswith("pom.xml"):
        return Held(said, "pom.xml's packages cannot be looked up yet")
    if not re.fullmatch(_NAMES[system], name) or ".." in name:
        return Held(said, f"not a name {_SHOWN.get(system, system)} can have")
    return _Wanted(system, name, rule, said)


# Returns: Why the packages of the file at ``manifest`` may come from another place than the public
#   registry, as the project's own files say (``read(path)`` gives one's text or None), or "".
def _elsewhere(manifest: str, read) -> str:
    if read is None:
        return ""
    folder = posixpath.dirname(manifest)
    while True:
        for leaf, says in _ELSEWHERE[_system(manifest)]:
            path = posixpath.join(folder, leaf)
            for m in re.finditer(says, read(path) or "", re.MULTILINE):
                where = next(g for g in m.groups() if g).strip()
                if not _PUBLIC.match(where):
                    # (An address can hold a password: what stands before an @ is not repeated.)
                    return f"{path} takes packages from another place ({re.sub(r'//[^/@]*@', '//', where)[:120]})"
        if not folder:
            return ""
        folder = posixpath.dirname(folder)


# ------------------------------------------------------------------ the registries

# Returns: The releases of ``w`` its registry has ({version: withdrawn}), None when it has no such package.
def _releases(w: _Wanted, get: Get) -> dict[str, bool] | None:
    if w.system == GO:
        # (Go names one exact version; a list leaves out those between releases.)
        path = re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), w.name)
        version = re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), w.rule)
        got = get(f"https://proxy.golang.org/{quote(path)}/@v/{quote(version, safe='!+')}.info")
        return None if got is None else {str(json.loads(got)["Version"]): False}
    if w.system == PYPI:
        got = get(f"https://pypi.org/pypi/{quote(w.name)}/json")
        return None if got is None else {v: all(f.get("yanked") for f in files) for v, files in
                                         json.loads(got)["releases"].items() if files}
    if w.system == NPM:
        got = get(f"https://registry.npmjs.org/{quote(w.name, safe='@')}",
                  accept="application/vnd.npm.install-v1+json")
        return None if got is None else dict.fromkeys(json.loads(got)["versions"], False)
    if w.system == CRATES:
        n = w.name.lower()
        at = f"{len(n)}/{n}" if len(n) < 3 else f"3/{n[0]}/{n}" if len(n) == 3 else f"{n[:2]}/{n[2:4]}/{n}"
        got = get(f"https://index.crates.io/{at}")
        return None if got is None else {r["vers"]: bool(r.get("yanked")) for r in
                                         map(json.loads, got.decode().splitlines()) if r}
    if w.system == GEMS:
        got = get(f"https://rubygems.org/api/v1/versions/{quote(w.name)}.json")
        return None if got is None else {r["number"]: False for r in json.loads(got)}
    group, artifact = w.name.split(":")
    got = get(f"https://repo1.maven.org/maven2/{group.replace('.', '/')}/{artifact}/maven-metadata.xml")
    return None if got is None else dict.fromkeys(re.findall(r"<version>([^<]+)</version>", got.decode()), False)


# Returns: When ``w`` first appeared in its registry (seconds since 1970), None where that is not known.
def _first_seen(w: _Wanted, get: Get) -> float | None:
    if w.system == PYPI:
        got = get(f"https://pypi.org/pypi/{quote(w.name)}/json")
        times = [f["upload_time_iso_8601"] for fs in json.loads(got or b'{"releases": {}}')["releases"].values()
                 for f in fs]
    elif w.system == NPM:
        got = get(f"https://registry.npmjs.org/{quote(w.name, safe='@')}")
        times = [t] if (t := (json.loads(got or b"{}").get("time") or {}).get("created")) else []
    elif w.system == CRATES:
        got = get(f"https://crates.io/api/v1/crates/{quote(w.name)}?include=")
        times = [t] if (t := (json.loads(got or b"{}").get("crate") or {}).get("created_at")) else []
    elif w.system == GEMS:
        got = get(f"https://rubygems.org/api/v1/versions/{quote(w.name)}.json")
        times = [r["created_at"] for r in json.loads(got or b"[]")]
    else:
        return None
    return min((datetime.fromisoformat(t).timestamp() for t in times), default=None)


# ------------------------------------------------------------------ what a scanner found

# Returns: The first release after ``at``'s in which advisory ``v`` is fixed for it, "" for none.
def _fixed(v: dict, at: Release) -> str:
    now = version_ranges.key(at.version)
    out = [e["fixed"] for a in v.get("affected") or [] if (a.get("package") or {}).get("ecosystem") == at.system
           for r in a.get("ranges") or [] if r.get("type") != "GIT" for e in r.get("events") or []
           if e.get("fixed") and (k := version_ranges.key(e["fixed"])) and (now is None or k > now)]
    return min(out, key=version_ranges.key, default="")


# Judges the advisories ``vulns`` (OSV's records) on release ``at``.
# Returns: (why it is held or None, what is only worth knowing).
def _judged(at: Release, vulns: list[dict]) -> tuple[Held | None, list[str]]:
    vulns = [v for v in vulns if not v.get("withdrawn")]
    here = f"{at.name} {at.version}"
    if bad := [v["id"] for v in vulns if v["id"].startswith("MAL-")]:
        return Held(here, f"known malware ({', '.join(bad[:3])})", refused=True, final=True), []
    rated: dict[str, str] = {}
    for v in vulns:
        level = str((v.get("database_specific") or {}).get("severity") or "").upper()
        for i in (v["id"], *(v.get("aliases") or [])):
            rated[i] = rated.get(i) or level
    serious, fixes, notes, unfixed = [], [], [], False
    seen: set[str] = set()
    for v in vulns:
        ids = {v["id"], *(v.get("aliases") or [])}
        if ids & seen:
            seen |= ids
            continue
        seen |= ids
        level = next((rated[i] for i in sorted(ids) if rated.get(i)), "")
        info = next((x for a in v.get("affected") or []
                     if (x := (a.get("database_specific") or {}).get("informational"))), "")
        words = f"{v['id']}{' (' + level.lower() + ')' if level else ''}"
        if info or level == "LOW":
            notes.append(f"{here}: {words} {info or v.get('summary') or ''}".strip()[:200])
            continue
        serious.append(words)
        fix = _fixed(v, at)
        fixes, unfixed = [*fixes, *([fix] if fix else [])], unfixed or not fix
    if not serious:
        return None, notes
    more = f" and {len(serious) - 4} more" if len(serious) > 4 else ""
    return Held(here, f"known vulnerabilities {', '.join(serious[:4])}{more}; " + (
        "not all are fixed in any release: use another package" if unfixed else
        f"fixed in {max(fixes, key=version_ranges.key)}"), refused=True), notes


# ------------------------------------------------------------------ the check

# Looks ``w`` up in its registry. Returns: the release it would install, or why it is held.
def _look_up(w: _Wanted, get: Get, now: float) -> Release | Held:
    place = _SHOWN.get(w.system, w.system)
    try:
        releases = _releases(w, get)
        if not releases:
            # (Google's own Android packages, and others, are in repositories beside Maven Central.)
            return Held(w.said, f"{place} has no such package" + (" at that version" if w.system == GO else ""),
                        refused=w.system != MAVEN)
        kept = [v for v, withdrawn in releases.items() if not withdrawn]
        if w.system in (GO, MAVEN):
            version = next(iter(releases)) if w.system == GO else w.rule if w.rule in releases else ""
            if not version and re.search(r"[\[(,+$]|^$|latest", w.rule):
                return Held(w.said, "its version is not one release")
        else:
            style = {CRATES: "cargo", NPM: "npm"}.get(w.system, "")
            version = version_ranges.newest(kept, w.rule, style=style)
            if not version and version_ranges.newest(list(releases), w.rule, style=style):
                return Held(w.said, f"every release it allows was withdrawn from {place}", refused=True)
        if not version:
            return Held(w.said, f"{place} has no release that it allows", refused=True)
        if (w.system != NPM or len(releases) < FEW) and (born := _first_seen(w, get)) and now - born < NEW_DAYS * 86400:
            return Held(w.said, f"it first appeared on {place} {max(0, int((now - born) // 86400))} days ago: "
                                f"a package this new is not taken before it is {NEW_DAYS} days old", refused=True)
        return Release(w.system, w.name, version, w.said)
    except version_ranges.Unread:
        return Held(w.said, "its version rule cannot be read")
    except Unreachable as exc:
        return Held(w.said, str(exc))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return Held(w.said, f"an answer about it could not be read ({type(exc).__name__})")


# Decides the dependency changes ``changes`` (harness.checks.deps.DependencyChange). ``read(path)`` gives a
#   file of the changed project (None: no such file); ``scan(releases)`` has the scanners look at them
#   (Scanned); ``allow(held)`` gives those of the held packages the person allows; ``get`` asks a registry
#   (fetch); ``now`` is the time.
# Returns: the answer (harness.checks.candidate.DependencyAssessment): refused with every reason, else
#   incomplete with what could not be told, else approved, its notes what was looked up first.
def assess(changes: Iterable, read=None, *, scan: Callable[[list[Release]], Scanned],
           allow: Callable[[list[Held]], Iterable[Held]] = lambda held: (), get: Get = fetch,
           now: float | None = None) -> DependencyAssessment:
    added = [c for c in changes if c.added]
    # A project that takes packages from elsewhere: their names are not asked about in public.
    elsewhere = {m: _elsewhere(m, read) for m in {c.manifest: None for c in added}}
    held = [Held(", ".join(dict.fromkeys(str(c.name) for c in added if c.manifest == m))[:200], why)
            for m, why in elsewhere.items() if why]
    wanted: dict[tuple, _Wanted] = {}
    for c in added:
        w = None if elsewhere[c.manifest] else _wanted(c)
        if isinstance(w, Held):
            held.append(w)
        elif w is not None:
            wanted.setdefault((w.system, w.name, w.rule), w)
    if len(wanted) > MAX_PACKAGES:
        return DependencyAssessment(approved=False, incomplete=True, unknown_packages=(
            f"{len(wanted)} packages at once (at most {MAX_PACKAGES} are looked up)",))
    when = time.time() if now is None else now
    with ThreadPoolExecutor(AT_ONCE) as pool:
        got = list(pool.map(lambda w: _look_up(w, get, when), wanted.values()))
    held += [g for g in got if isinstance(g, Held)]
    releases = [g for g in got if isinstance(g, Release)]
    scanned = scan(releases) if releases else Scanned()
    notes, clear = list(scanned.notes), []
    for r in releases:
        bad, more = _judged(r, scanned.advisories.get(r) or [])
        notes += more
        why = [bad] if bad else []
        if r in scanned.risky:
            why.append(Held(f"{r.name} {r.version}", scanned.risky[r], refused=True))
        if r in scanned.unscanned:
            why.append(Held(f"{r.name} {r.version}", scanned.unscanned[r]))
        held += why
        if not why:
            clear.append(f"{r.name} {r.version} ({_SHOWN.get(r.system, r.system)})")
    held = list(dict.fromkeys(held))
    if held and not any(h.final for h in held):
        allowed = set(allow(held))
        notes += [f"allowed by you: {h.words}" for h in held if h in allowed]
        held = [h for h in held if h not in allowed]
    if held:
        refused = tuple(h.words for h in held if h.refused)
        return DependencyAssessment(approved=False, incomplete=not refused, findings=refused, notes=tuple(notes),
                                    unknown_packages=tuple(h.words for h in held if not h.refused))
    return DependencyAssessment(approved=True, risk="none", notes=(
        *((f"looked up {', '.join(clear)}: no known vulnerability above low",) if clear else ()), *notes)
        or ("nothing new comes from a registry",))


__all__ = ("Held", "Release", "Scanned", "Unreachable", "assess", "fetch")
