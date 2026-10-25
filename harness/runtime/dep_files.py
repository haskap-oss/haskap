# harness/runtime/dep_files.py
# Purpose: Parses pyproject.toml and pnpm lockfiles by their structure, and finds contradictions among a tree's dependency files.
# Used by: harness.runtime.dep_set, harness.decide.checks.deps, harness.specialists.deps,
#   harness.specialists.launch.
# Reads dependency files by their structure, not by text lines (a line match would take
# the project's own version = "0.2.0" for a package named "version", and cannot read a pnpm
# lockfile at all): pyproject.toml with tomllib (PEP 621 project tables, PEP 518
# build-system.requires, PEP 735 dependency-groups, and the Poetry, uv and PDM tool tables
# that declare packages; other tables are ignored), and pnpm-lock.yaml of lockfile versions
# 5.x, 6.x and 9.x (other versions are Unreadable, never guessed). YAML is parsed with the
# safe loader only.
# contradictions reads a tree's files together through a reader callable, so a tree on disk
# and either side of a diff are read the same way. pnpm_install checks, as data, whether
# pnpm install --frozen-lockfile in a directory would install exactly what the lockfile and
# package.json files declare, inside the workspace root. Nothing is run.

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

FAILED, UNDETERMINED = "failed", "undetermined"


# A dependency file that cannot be read as its format.
# words says why; status is FAILED (an error in the tree that its author can fix) or
# UNDETERMINED (a format version Haskap does not read).
class Unreadable(ValueError):

    # Stores words (also the exception message) and status.
    def __init__(self, words: str, status: str = FAILED) -> None:
        super().__init__(words)
        self.words, self.status = words, status


# Returns a Python distribution name normalised as in PEP 503 (runs of -_. become -, lowercased).
def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name or "").strip()).lower()


# ------------------------------------------------------------------ pyproject.toml

# One requirement declared in a pyproject.toml: its section, name and the specifier text after the name.
@dataclass(frozen=True)
class Requirement:

    section: str          # e.g. "project.dependencies", "dependency-groups.test"
    name: str
    spec: str             # what follows the name: version, URL, marker


# A pyproject.toml as read: the project's own version (never a dependency) and its requirements.
@dataclass(frozen=True)
class Pyproject:

    version: str          # the project's own version: never a dependency
    requirements: tuple[Requirement, ...]


_PEP508 = re.compile(r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(\[[^\]]*\])?\s*(.*)$",
                     re.DOTALL)


# Parses a PEP 508 string into a Requirement in section.
# Returns: The Requirement (extras dropped, the rest of the string with whitespace collapsed
# as spec), or None for a non-string item (such as {include-group = ...}) or a string that
# does not start with a valid name.
def _pep508(section: str, item) -> Requirement | None:
    if not isinstance(item, str):
        return None                      # {include-group = "..."}: a group, not a package
    m = _PEP508.match(item)
    if not m:
        return None
    return Requirement(section, m.group(1), " ".join(m.group(3).split()))


# Turns a Poetry dependency value into one specifier string.
# Returns: A string value as is; for a table, its version, or "git X", "url X" or "path X"
# (first present), else ""; for a list, the parts joined with "; "; anything else as str().
# Other table keys (markers, extras, python) are not included.
def _poetry_spec(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("version", "git", "url", "path"):
            if value.get(key):
                return f"{key} {value[key]}" if key != "version" else str(value[key])
        return ""
    if isinstance(value, list):
        return "; ".join(_poetry_spec(v) for v in value)
    return str(value)


# Returns the nested table d[k1][k2]..., or {} where a key is missing or a value is not a dict.
def _table(d, *keys) -> dict:
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d if isinstance(d, dict) else {}


# Parses pyproject.toml text into its version and declared requirements.
# Returns: Pyproject with requirements from project.dependencies, each
# project.optional-dependencies extra, build-system.requires, each dependency-groups group,
# tool.uv dev- and override-dependencies, tool.pdm.dev-dependencies, and the Poetry
# dependencies, dev-dependencies and group tables (the python entry left out). The version
# is project.version, else tool.poetry.version, else "".
# Errors: Unreadable (FAILED) when the text is not valid TOML.
def pyproject(text: str) -> Pyproject:
    import tomllib

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise Unreadable(f"pyproject.toml is not valid TOML ({exc})") from None
    reqs: list[Requirement] = []

    # Appends to reqs each item of a list that parses as a PEP 508 requirement; a non-list adds nothing.
    def strings(section: str, items) -> None:
        for item in items if isinstance(items, list) else ():
            r = _pep508(section, item)
            if r is not None:
                reqs.append(r)

    project = _table(data, "project")
    strings("project.dependencies", project.get("dependencies"))
    for extra, items in sorted(_table(project, "optional-dependencies").items()):
        strings(f"project.optional-dependencies.{extra}", items)
    strings("build-system.requires", _table(data, "build-system").get("requires"))
    for group, items in sorted(_table(data, "dependency-groups").items()):
        strings(f"dependency-groups.{group}", items)
    uv = _table(data, "tool", "uv")
    strings("tool.uv.dev-dependencies", uv.get("dev-dependencies"))
    strings("tool.uv.override-dependencies", uv.get("override-dependencies"))
    for group, items in sorted(_table(data, "tool", "pdm", "dev-dependencies").items()):
        strings(f"tool.pdm.dev-dependencies.{group}", items)
    poetry = _table(data, "tool", "poetry")
    tables = [("tool.poetry.dependencies", _table(poetry, "dependencies")),
              ("tool.poetry.dev-dependencies", _table(poetry, "dev-dependencies"))]
    tables += [(f"tool.poetry.group.{g}.dependencies", _table(body, "dependencies"))
               for g, body in sorted(_table(poetry, "group").items())]
    for section, table in tables:
        for name, value in table.items():
            if name.lower() != "python":     # the interpreter it runs on, not a package
                reqs.append(Requirement(section, str(name), _poetry_spec(value)))
    version = project.get("version") or poetry.get("version") or ""
    return Pyproject(str(version), tuple(reqs))


# Selects the requirements of pp that a lockfile named lock must contain.
# Returns: For "uv.lock", requirements from project.dependencies, optional dependencies,
# dependency groups and tool.uv.dev-dependencies; for any other name, the project ones plus
# every tool.poetry table. Left out: a spec containing ";" (a PEP 508 marker, which a universal
# lock may drop for its requires-python, and also a joined Poetry constraint list), and
# path, git, url and direct "@" references. A marker given in a Poetry table is not seen,
# so that requirement stays in.
def locked_by_python_lock(pp: Pyproject, lock: str) -> list[Requirement]:
    prefixes = ["project.dependencies", "project.optional-dependencies.", "dependency-groups."]
    prefixes += ["tool.uv.dev-dependencies"] if lock == "uv.lock" else ["tool.poetry."]
    return [r for r in pp.requirements if any(r.section.startswith(p) for p in prefixes)
            and ";" not in r.spec and not r.spec.startswith(("path ", "git ", "url ", "@"))]


# Compares two pyproject.toml readings requirement by requirement, keyed by section and
# normalised name.
# Inputs: old and new may be None (no file).
# Returns: A list of (added, name, spec): removed and changed-old entries first (added False),
# then added and changed-new entries (added True). The project version is never compared.
def requirement_changes(old: Pyproject | None, new: Pyproject | None
                        ) -> list[tuple[bool, str, str]]:
    # Returns {(section, normalised name): Requirement} for a reading (empty for None).
    def keyed(pp):
        return {(r.section, norm(r.name)): r for r in (pp.requirements if pp else ())}

    a, b = keyed(old), keyed(new)
    out = [(False, r.name, r.spec) for k, r in a.items() if k not in b or b[k].spec != r.spec]
    out += [(True, r.name, r.spec) for k, r in b.items() if k not in a or a[k].spec != r.spec]
    return out


# ------------------------------------------------------------------ pnpm-lock.yaml

SUPPORTED_PNPM = ("5", "6", "9")
PNPM_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")
_PNPM_VERSION = re.compile(r"^(\d+)(?:\.\d+)?(?:-inlineSpecifiers)?$")


# One direct dependency of a pnpm lockfile importer: importer path, section, name, specifier and resolved version.
@dataclass(frozen=True)
class LockedDep:

    importer: str         # "." the root project, else a workspace package's path
    section: str          # dependencies, devDependencies or optionalDependencies
    name: str
    specifier: str        # as package.json says it
    version: str          # resolved: "4.17.21", "link:../b" for a workspace package


# A pnpm-lock.yaml as read by pnpm_lock: version, importers' direct dependencies, every
# package (name, version), whether it has importers other than ".", importer paths, overridden
# package names, 9.x catalog entries and the local paths its packages resolve to.
@dataclass(frozen=True)
class PnpmLock:

    version: str
    importers: tuple[LockedDep, ...]
    packages: tuple[tuple[str, str], ...]     # every package (name, version)
    workspace: bool
    importer_paths: tuple[str, ...]
    overridden: frozenset[str]
    # 9.x ``catalogs``: (catalog, name, specifier) the lockfile was made for.
    catalogs: tuple[tuple[str, str, str], ...] = ()
    # The local paths its packages resolve to (``resolution.directory``, a
    # ``file:`` tarball), relative to the lockfile's directory.
    local_paths: tuple[str, ...] = ()


# Returns a resolved version without its peer suffix (6.x/9.x "(react@18.2.0)", 5.x
# "_react@18.2.0"); a link: or file: value is returned unchanged.
def _resolved(v) -> str:
    s = str(v if v is not None else "").strip()
    if s.startswith(("link:", "file:")):
        return s
    s = re.sub(r"\(.*\)$", "", s)
    return s.split("_", 1)[0] if re.match(r"^\d", s) else s


# Parses a packages or snapshots key into (name, version).
# Inputs: major is the lockfile's major version ("5", "6", "9", or "" to guess from the key).
# Returns: The entry's own name and version when the body has both (non-registry packages);
# else the name and version from the key (5.x "/name/1.0.0_peer", 6.x "/name@1.0.0(peer)",
# 9.x "name@1.0.0(peer)"); None when either is empty, the name contains "://" or the version
# does not start with a digit.
def _package_key(key: str, body, major: str) -> tuple[str, str] | None:
    if isinstance(body, dict) and body.get("name") and body.get("version"):
        return str(body["name"]), str(body["version"])
    k = re.sub(r"\(.*\)$", "", str(key).strip())
    if major == "5" or (not major and re.match(r"^/(?:@[^/]+/)?[^/@]+/\d", k)):
        name, _, ver = k.lstrip("/").rpartition("/")
        ver = ver.split("_", 1)[0]
    else:
        k = k.lstrip("/")
        at = k.rfind("@")
        if at <= 0:
            return None
        name, ver = k[:at], k[at + 1:]
    if not name or not ver or "://" in name or not re.match(r"^\d", ver):
        return None
    return name, ver


# Parses pnpm-lock.yaml text.
# Returns: PnpmLock. Without an importers mapping the whole document is the root importer ".".
# Direct dependencies come from dependencies, devDependencies and optionalDependencies (5.x
# specifiers from the separate specifiers map). settings, patchedDependencies and checksums
# are not read.
# Errors: Unreadable (FAILED) when the text is not YAML, not a mapping, or has no
# lockfileVersion; Unreadable (UNDETERMINED) for a lockfile version other than 5.x, 6.x or 9.x.
# Parsed with the C safe loader when available, else the Python safe loader; the size is
# not bounded here.
def pnpm_lock(text: str) -> PnpmLock:
    import yaml

    try:
        data = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise Unreadable("pnpm-lock.yaml is not valid YAML ("
                         + " ".join(str(exc).split())[:200] + ")") from None
    if not isinstance(data, dict) or "lockfileVersion" not in data:
        raise Unreadable("pnpm-lock.yaml has no lockfileVersion: it is not a pnpm lockfile")
    raw = data["lockfileVersion"]
    version = (f"{raw:.1f}" if isinstance(raw, float) else str(raw)).strip()
    m = _PNPM_VERSION.match(version)
    if not m or m.group(1) not in SUPPORTED_PNPM:
        raise Unreadable(f"pnpm lockfile version {version} isn't supported (Haskap reads "
                         "lockfile versions 5.x, 6.x and 9.x)", UNDETERMINED)
    major = m.group(1)
    importers = data.get("importers")
    bodies = ({str(k): v for k, v in importers.items()} if isinstance(importers, dict)
              else {".": data})
    deps: list[LockedDep] = []
    for path, body in sorted(bodies.items()):
        body = body if isinstance(body, dict) else {}
        # 5.x keeps the specifiers apart, one map for every section.
        specifiers = body.get("specifiers") if isinstance(body.get("specifiers"), dict) else {}
        for section in PNPM_SECTIONS:
            entries = body.get(section)
            for name, v in (entries.items() if isinstance(entries, dict) else ()):
                if isinstance(v, dict):
                    spec, ver = v.get("specifier"), v.get("version")
                else:
                    spec, ver = specifiers.get(name), v
                deps.append(LockedDep(path, section, str(name),
                                      "" if spec is None else str(spec), _resolved(ver)))
    packages: set[tuple[str, str]] = set()
    local: set[str] = set()
    for table in ("packages", "snapshots"):
        entries = data.get(table)
        for key, body in (entries.items() if isinstance(entries, dict) else ()):
            got = _package_key(str(key), body, major)
            if got is not None:
                packages.add(got)
            res = body.get("resolution") if isinstance(body, dict) else None
            if isinstance(res, dict):
                where = res.get("directory") or (str(res.get("tarball") or "")[5:]
                                                 if str(res.get("tarball") or "").startswith("file:")
                                                 else "")
                if where:
                    local.add(str(where))
    catalogs = data.get("catalogs")
    pinned = [(str(c), str(n), str((e or {}).get("specifier", "")))
              for c, entries in (catalogs.items() if isinstance(catalogs, dict) else ())
              if isinstance(entries, dict) for n, e in entries.items() if isinstance(e, dict)]
    overrides = data.get("overrides")
    return PnpmLock(version=version, importers=tuple(deps), packages=tuple(sorted(packages)),
                    workspace=any(p != "." for p in bodies), importer_paths=tuple(sorted(bodies)),
                    overridden=frozenset(_override_name(k) for k in
                                         (overrides if isinstance(overrides, dict) else {})),
                    catalogs=tuple(sorted(pinned)), local_paths=tuple(sorted(local)))


# Returns the package an overrides key names: "foo", "foo@<2", "bar>foo" give foo; "@scope/foo@1" gives @scope/foo.
def _override_name(key) -> str:
    s = str(key).rsplit(">", 1)[-1]
    return "@" + s[1:].split("@", 1)[0] if s.startswith("@") else s.split("@", 1)[0]


# Compares what two pnpm lockfiles resolve.
# Inputs: old and new may be None (no lockfile).
# Returns: A de-duplicated list of (added, name, version): changed direct dependencies per
# importer and section (link: versions, which are workspace packages, left out), then
# packages removed from and added to the packages set.
def locked_changes(old: PnpmLock | None, new: PnpmLock | None) -> list[tuple[bool, str, str]]:
    # Returns {(importer, section, name): version} of a lockfile's direct non-link dependencies.
    def direct(lk):
        return {(d.importer, d.section, d.name): d.version for d in (lk.importers if lk else ())
                if not d.version.startswith("link:")}

    a, b = direct(old), direct(new)
    out = [(False, k[2], v) for k, v in a.items() if b.get(k) != v]
    out += [(True, k[2], v) for k, v in b.items() if a.get(k) != v]
    pa, pb = set(old.packages if old else ()), set(new.packages if new else ())
    out += [(False, n, v) for n, v in sorted(pa - pb)] + [(True, n, v) for n, v in sorted(pb - pa)]
    seen: set = set()
    return [x for x in out if not (x in seen or seen.add(x))]


# Lists what pnpm install --frozen-lockfile would refuse because package.json and the
# lockfile disagree.
# Inputs: manifests maps importer path to its parsed package.json, or None when it has none;
# only paths present in manifests and in the lockfile (or ".") are compared.
# Returns: Sentences: an importer (other than ".") without package.json; a declared dependency
# the lockfile does not lock; a specifier different from the one locked (skipped when the
# locked specifier is empty); a locked dependency no longer declared. Names in overrides are
# skipped.
def pnpm_out_of_sync(lock: PnpmLock, manifests: dict[str, dict | None]) -> list[str]:
    out: list[str] = []
    for path in sorted({".", *lock.importer_paths} & set(manifests)):
        pkg = manifests.get(path)
        where = "package.json" if path == "." else f"{path}/package.json"
        if pkg is None:
            if path in lock.importer_paths and path != ".":
                out.append(f"the lockfile has importer {path}, which has no package.json")
            continue
        declared = {(s, str(n)): str(v) for s in PNPM_SECTIONS
                    for n, v in ((pkg.get(s) or {}).items() if isinstance(pkg.get(s), dict)
                                 else ())}
        locked = {(d.section, d.name): d.specifier for d in lock.importers if d.importer == path}
        for (s, n), v in sorted(declared.items()):
            if n in lock.overridden:
                continue
            if (s, n) not in locked:
                out.append(f"{where} declares {n} {v} in {s}, which the lockfile does not lock")
            elif locked[(s, n)] and locked[(s, n)] != v:
                out.append(f"{where} asks for {n} {v}, the lockfile was made for "
                           f"{locked[(s, n)]}")
        for (s, n), v in sorted(locked.items()):
            if (s, n) not in declared and n not in lock.overridden:
                out.append(f"the lockfile locks {n} in {s} of {where}, which no longer "
                           "declares it")
    return out


# Reads the dependency entries of a pnpm-workspace.yaml.
# Returns: {(table, name): spec} for the default catalog ("catalog:"), each named catalog
# ("catalog:<name>", "default" mapped to "catalog:") and overrides ("overrides"). Entries
# whose value is None, a mapping or a list are skipped; other settings are ignored.
# Errors: Unreadable (FAILED) when the text is not YAML or not a mapping.
def pnpm_workspace_pins(text: str) -> dict[tuple[str, str], str]:
    import yaml

    try:
        data = yaml.safe_load(text or "") or {}
    except yaml.YAMLError as exc:
        raise Unreadable("pnpm-workspace.yaml is not valid YAML ("
                         + " ".join(str(exc).split())[:200] + ")") from None
    if not isinstance(data, dict):
        raise Unreadable("pnpm-workspace.yaml is not a mapping of pnpm settings")
    tables = [("catalog:", data.get("catalog")), ("overrides", data.get("overrides"))]
    named = data.get("catalogs")
    tables += [(f"catalog:{c}" if c != "default" else "catalog:", t)
               for c, t in (named.items() if isinstance(named, dict) else ())]
    return {(table, str(n)): str(v) for table, entries in tables if isinstance(entries, dict)
            for n, v in entries.items() if v is not None and not isinstance(v, (dict, list))}


# Resolves a package.json catalog: or catalog:<name> specifier through pins.
# Returns: The catalog's version range, "" when the catalog has no entry for name, or any
# other specifier unchanged (stripped).
def catalog_spec(spec: str, name: str, pins: dict[tuple[str, str], str]) -> str:
    s = str(spec).strip()
    if not s.startswith("catalog:"):
        return s
    table = "catalog:" if s in ("catalog:", "catalog:default") else s
    return pins.get((table, name), "")


# ------------------------------------------------------------------ a tree's files together

# A problem with a tree's dependency files: the file (relative to the tree), status (FAILED
# or UNDETERMINED), words, and kind ("unreadable" or "contradiction").
@dataclass(frozen=True)
class Problem:
    file: str             # the file it is about, relative to the tree
    status: str           # FAILED or UNDETERMINED
    words: str
    # "unreadable": the file itself; "contradiction": it and another disagree.
    kind: str = "unreadable"


# Returns a lockfile importer's directory joined below top (empty and "." parts removed,
# backslashes treated as separators), or None when the path is absolute or has a ".." part.
def _importer_dir(top: str, path: str) -> str | None:
    parts = [p for p in str(path).replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or str(path).startswith("/"):
        return None
    return "/".join([*(p for p in [top] if p), *parts])


# Finds what in the dependency files at top cannot be rebuilt from.
# Inputs: read(path) returns a file's text or None when there is none; top is the directory
# relative to the tree.
# Returns: A list of Problem: pyproject.toml that is not TOML; the first present of uv.lock
# and poetry.lock that is not TOML (then the next one is tried) or does not lock a
# requirement from locked_by_python_lock (checked only when pyproject.toml parsed);
# pnpm-lock.yaml that is unreadable, names an importer outside the tree, is out of sync with
# its importers' package.json files, or (9.x catalogs) with pnpm-workspace.yaml's catalogs;
# pnpm-workspace.yaml that is unreadable when the lockfile has catalogs.
# Errors: Only through read. A package.json that is not a JSON object is compared as {}.
def contradictions(read: Callable[[str], str | None], top: str = "") -> list[Problem]:
    # Returns name joined below top.
    def at(name: str) -> str:
        return f"{top}/{name}" if top else name

    out: list[Problem] = []
    pp: Pyproject | None = None
    text = read(at("pyproject.toml"))
    if text is not None:
        try:
            pp = pyproject(text)
        except Unreadable as exc:
            out.append(Problem(at("pyproject.toml"), exc.status, exc.words))
    for lock in ("uv.lock", "poetry.lock"):
        raw = read(at(lock)) if pp is not None else None
        if raw is None:
            continue
        import tomllib

        try:
            data = tomllib.loads(raw)
        except tomllib.TOMLDecodeError as exc:
            out.append(Problem(at(lock), FAILED, f"{lock} is not valid TOML ({exc})"))
            continue
        pkgs = data.get("package")
        # Only an array of tables locks anything ("package = 5" would raise TypeError).
        have = {norm(p.get("name")) for p in (pkgs if isinstance(pkgs, list) else ())
                if isinstance(p, dict)}
        gone = sorted({r.name for r in locked_by_python_lock(pp, lock)
                       if norm(r.name) not in have})
        if gone:
            out.append(Problem(at(lock), FAILED,
                               f"pyproject.toml declares {', '.join(gone[:8])}, which {lock} does "
                               "not lock: the lockfile is out of date with pyproject.toml, and an "
                               "environment rebuilt from it would not have "
                               + ("it" if len(gone) == 1 else "them"), "contradiction"))
        break                            # only the first readable one of uv.lock, poetry.lock
    raw = read(at("pnpm-lock.yaml"))
    if raw is not None:
        try:
            lk = pnpm_lock(raw)
        except Unreadable as exc:
            out.append(Problem(at("pnpm-lock.yaml"), exc.status, exc.words))
        else:
            manifests: dict[str, dict | None] = {}
            for path in {".", *lk.importer_paths}:
                where = _importer_dir(top, path)
                if where is None:
                    out.append(Problem(at("pnpm-lock.yaml"), FAILED,
                                       f"pnpm-lock.yaml names importer {path}, outside the tree"))
                    continue
                pj = read(f"{where}/package.json" if where else "package.json")
                try:
                    got = json.loads(pj) if pj is not None else None
                except ValueError:
                    got = {}
                manifests[path] = got if isinstance(got, dict) or got is None else {}
            wrong = pnpm_out_of_sync(lk, manifests)
            ws, cat = read(at("pnpm-workspace.yaml")), len(wrong)
            if ws is not None and lk.catalogs:
                try:
                    pins = pnpm_workspace_pins(ws)
                except Unreadable as exc:
                    out.append(Problem(at("pnpm-workspace.yaml"), exc.status, exc.words))
                    pins = None
                for c, n, spec in lk.catalogs if pins is not None else ():
                    table = "catalog:" if c == "default" else f"catalog:{c}"
                    if pins.get((table, n)) != spec:
                        wrong.append(f"the lockfile was made for {n} {spec} from catalog {c}, "
                                     "and pnpm-workspace.yaml's catalog gives "
                                     + pins.get((table, n), "none"))
            if wrong:
                out.append(Problem(at("pnpm-lock.yaml"), FAILED,
                                   "pnpm-lock.yaml is out of sync with package.json"
                                   + (" and pnpm-workspace.yaml" if len(wrong) > cat else "") + " (" + "; ".join(wrong[:6]) + (f"; {len(wrong) - 6} more"
                                                             if len(wrong) > 6 else "")
                                   + "): pnpm install --frozen-lockfile refuses it",
                                   "contradiction"))
    return out


# Chooses the command that installs a Node project from exactly its lockfile.
# Inputs: names are the files at the project's top.
# Returns: ("package-lock.json" or "npm-shrinkwrap.json", ["npm", "ci"]) first, else
# ("pnpm-lock.yaml", ["pnpm", "install", "--frozen-lockfile"]), else ("", []).
def node_install(names: Iterable[str]) -> tuple[str, list[str]]:
    have = set(names)
    for lock in ("package-lock.json", "npm-shrinkwrap.json"):
        if lock in have:
            return lock, ["npm", "ci"]
    if "pnpm-lock.yaml" in have:
        return "pnpm-lock.yaml", ["pnpm", "install", "--frozen-lockfile"]
    return "", []


# ------------------------------------------------------------------ pnpm workspaces
#
# A pnpm workspace installs from the one pnpm-lock.yaml at its root (the nearest
# directory with a pnpm-workspace.yaml), whichever of its packages
# `pnpm install --frozen-lockfile` runs in, with its `workspace:` packages linked.
# pnpm_install refuses, in words and before anything runs, what would install
# something other than what the lockfile and the packages' package.json files
# declare, or reach outside the root (behaviour of pnpm 10.34.7, exercised by
# tests/execution/test_pnpm_workspace.py):
#
# * hoisting (nodeLinker hoisted or pnp, shamefullyHoist, publicHoistPattern): one
#   node_modules for every package, where a package loads what it does not declare;
#   injected workspace packages: a copy taken at install, which a later build of the
#   package never reaches;
# * a lockfile per package (sharedWorkspaceLockfile false); recursiveInstall false at
#   the root, or ignoreWorkspace (only the root is installed and its packages start
#   without their dependencies, silently; in a package's directory pnpm installs it
#   and what it depends on); a filter that leaves out a workspace package the service
#   depends on (its dependencies are never installed, silently);
# * a package glob, link, file: source or directory setting (storeDir,
#   virtualStoreDir, modulesDir, ...) outside the root: pnpm takes
#   pnpm-workspace.yaml over the sandbox's own settings;
# * a packageManager naming another manager or another pnpm major version (Haskap
#   never fetches another pnpm, and pnpm 10 would run anyway).

PNPM_INSTALL_ARGS = ("--frozen-lockfile", "--prod", "-P")
_PNPM_FILTER = ("--filter", "-F")
_PNPM_PATH_SETTINGS = ("storeDir", "virtualStoreDir", "modulesDir", "cacheDir", "stateDir",
                       "globalDir", "globalBinDir", "lockfileDir")


# Returns the parent of a tree-relative directory ("" for the top).
def _parent(d: str) -> str:
    return d.rsplit("/", 1)[0] if "/" in d else ""


# Returns where and each directory above it, ending with the tree's top ("").
def _up(where: str) -> list[str]:
    out = [where]
    while out[-1]:
        out.append(_parent(out[-1]))
    return out


# Returns name joined below the tree-relative directory d.
def _at(d: str, name: str) -> str:
    return f"{d}/{name}" if d else name


# Returns a directory for messages ("the repository's top" for "").
def _label(d: str) -> str:
    return d or "the repository's top"


# Returns whether a path from a setting or link, relative to the root, leaves it: an
# absolute path, one starting with ~ or $ (not expanded here), a drive letter, or one that
# normalises to a leading "..". An empty path does not leave it.
def _off_root(rel: str) -> bool:
    import posixpath

    s = str(rel).strip().replace("\\", "/")
    if not s or s.startswith(("/", "~", "$")) or re.match(r"^[A-Za-z]:", s):
        return bool(s)
    return posixpath.normpath(s).split("/")[0] == ".."


# Returns whether a setting value is True or the text "true" (any case).
def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() == "true"


# Says why a pnpm setting makes an install Haskap does not run.
# Inputs: src names where it is set (for the message); key is in camelCase.
# Returns: A sentence for nodeLinker other than isolated, shamefullyHoist true, a non-empty
# publicHoistPattern, injectWorkspacePackages true, sharedWorkspaceLockfile set to a value
# other than true, ignoreWorkspace true, or a _PNPM_PATH_SETTINGS path outside the root;
# "" otherwise. recursiveInstall is judged by pnpm_install.
def _setting_problem(src: str, key: str, value) -> str:
    if key == "nodeLinker" and str(value).strip() not in ("", "isolated"):
        how = ("puts no node_modules in place at all (Plug'n'Play)" if str(value).strip() == "pnp"
               else "puts every package's dependencies in one node_modules at the root, where a "
                    "package loads what it does not declare")
        return (f"{src} sets nodeLinker {value}, which {how}: Haskap installs pnpm's isolated "
                "layout only (remove the setting)")
    if key == "shamefullyHoist" and _truthy(value):
        return (f"{src} sets shamefullyHoist, which hoists every dependency to the root "
                "node_modules, where any package loads it undeclared: remove the setting")
    if key == "publicHoistPattern" and value not in (None, "", [], "[]"):
        return (f"{src} sets publicHoistPattern, which hoists dependencies to the root "
                "node_modules, where any package loads them undeclared: remove the setting")
    if key == "injectWorkspacePackages" and _truthy(value):
        return (f"{src} sets injectWorkspacePackages: an injected workspace package is a copy "
                "taken at install, which a later build of that package never reaches, so the "
                "application would not run the candidate's code: remove the setting")
    if key == "sharedWorkspaceLockfile" and not _truthy(value) and value is not None:
        return (f"{src} sets sharedWorkspaceLockfile false (a lockfile per package): Haskap "
                "installs a workspace from the one pnpm-lock.yaml at its root")
    if key == "ignoreWorkspace" and _truthy(value):
        return (f"{src} sets ignoreWorkspace, so pnpm install would install one package without "
                "the workspace's lockfile: remove the setting")
    if key in _PNPM_PATH_SETTINGS and value not in (None, "") and _off_root(str(value)):
        return (f"{src} sets {key} {str(value)[:80]!r}, outside the workspace root: Haskap "
                f"installs inside the root only (remove {key}, or give a path inside it)")
    return ""


# Parses .npmrc text into {setting: value}, names converted from kebab-case to camelCase.
# Blank lines, lines starting with # or ; and lines without = are skipped; surrounding quotes
# are removed. Sections and ${VAR} expansion are not handled.
def _npmrc(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in "#;" or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = re.sub(r"-([a-z])", lambda m: m.group(1).upper(), k.strip())
        out[k] = v.strip().strip("\"'")
    return out


# Says why package.json's packageManager stops the pinned pnpm from installing the project.
# Inputs: pm is the packageManager value; pinned is the pinned pnpm version ("" when unknown);
# strict is whether packageManagerStrictVersion is on.
# Returns: A sentence when pm is not name@version, names another manager, names another pnpm
# major version than pinned, or (strict) another exact version; "" otherwise. The version
# checks are skipped when pinned is "".
def _package_manager_problem(pm, pinned: str, strict: bool) -> str:
    m = re.fullmatch(r"(@?[^@\s]+)@([^+\s]+)(\+\S+)?", str(pm).strip())
    if not m:
        return (f"package.json's packageManager {str(pm)[:60]!r} is not name@version: set it to "
                f"pnpm@{pinned}" if pinned else f"package.json's packageManager {str(pm)[:60]!r} "
                "is not name@version")
    name, ver = m.group(1), m.group(2)
    if name != "pnpm":
        return (f"package.json says the project uses {name} {ver} (packageManager), and pnpm "
                "refuses to install a project set for another package manager: set "
                f"packageManager to pnpm@{pinned or '<version>'}, or commit a package-lock.json "
                "for npm ci")
    if pinned and ver.split(".")[0] != pinned.split(".")[0]:
        return (f"package.json pins pnpm {ver} (packageManager), and the pinned pnpm is {pinned}, "
                "another major version (Haskap never fetches another pnpm): set packageManager "
                f"to pnpm@{pinned} and update the lockfile with it")
    if pinned and strict and ver != pinned:
        return (f"package.json pins pnpm {ver} (packageManager) with packageManagerStrictVersion "
                f"on, and the pinned pnpm is {pinned}: set packageManager to pnpm@{pinned}")
    return ""


# What pnpm install --frozen-lockfile in a directory would install from: the root
# (relative to the tree, "" its top; None when there is no root to install from), its parsed
# lockfile (None when absent or unreadable), the service's importer path there, whether it is
# a workspace, and the problems Haskap refuses it for. No problems means Haskap would run it.
@dataclass(frozen=True)
class PnpmInstall:
    root: str | None
    lock: PnpmLock | None
    importer: str
    workspace: bool
    problems: tuple[str, ...]


# Finds the directory pnpm installs where from.
# Returns: (nearest directory at or above where with pnpm-workspace.yaml, True); else
# (where, False) when where has pnpm-lock.yaml; else (None, False).
def pnpm_root(read: Callable[[str], str | None], where: str) -> tuple[str | None, bool]:
    for d in _up(where):
        if read(_at(d, "pnpm-workspace.yaml")) is not None:
            return d, True
    return (where, False) if read(_at(where, "pnpm-lock.yaml")) is not None else (None, False)


# Returns a package.json read through read as a dict ({} when absent, empty, not JSON or not an object).
def _manifest(read, path: str) -> dict:
    try:
        got = json.loads(read(path) or "null")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


# Returns a tree-relative directory normalised with posixpath ("" for the top). A leading ".." is kept, not rejected.
def _dir(path: str) -> str:
    import posixpath

    d = posixpath.normpath(str(path or ".").replace("\\", "/"))
    return "" if d == "." else d


# Returns path relative to start, both tree-relative ("" read as ".").
def _relpath(path: str, start: str) -> str:
    import posixpath

    return posixpath.relpath(path or ".", start or ".")


# Checks, as data, a pnpm install that Haskap would run in where.
# Inputs: read(path) returns a file's text or None; where is a tree-relative directory; args
# are the arguments after "install"; pinned is the pinned pnpm version; escapes(dir) says
# whether a tree directory leaves the tree by a symbolic link (None: not checked).
# Returns: PnpmInstall. Its problems list every refusal found: an argument other than
# --frozen-lockfile, --prod, -P and --filter/-F <name>; workspace: dependencies without a
# pnpm-workspace.yaml at or above where; no root lockfile, or one only above a non-workspace
# directory; --filter outside a workspace; a lockfile between where and the root;
# pnpm-workspace.yaml that is not YAML, not a mapping, or whose packages globs are not strings
# or leave the root; any setting from pnpm-workspace.yaml or the .npmrc at the root and at
# where that _setting_problem refuses; recursiveInstall false at the workspace root; a root
# packageManager that _package_manager_problem refuses; an unreadable lockfile; an importer
# path outside the root or (escapes) leaving the tree by a link; dependenciesMeta injected;
# link: or file: dependencies and lockfile links or local paths outside the root; a service
# directory that is not an importer; filters that are not package names, that leave out the
# service's own package (when it has dependencies), or that leave out a workspace package a
# chosen one links to.
# Errors: None raised itself; exceptions from read or escapes propagate.
# Path checks are textual (_off_root) except the optional escapes check, which covers
# importer directories only. .pnpmfile.cjs, lifecycle scripts and registry settings are not
# checked here. Nothing is run.
def pnpm_install(read: Callable[[str], str | None], where: str, args: Iterable[str] = (), *,
                 pinned: str = "", escapes: Callable[[str], bool] | None = None) -> PnpmInstall:
    import posixpath

    import yaml

    where = _dir(where)
    out: list[str] = []
    args = list(args)
    filters: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in _PNPM_FILTER and i + 1 < len(args):
            filters.append(args[i + 1])
            i += 2
            continue
        if a.startswith("--filter="):
            filters.append(a.split("=", 1)[1])
        elif a not in PNPM_INSTALL_ARGS:
            out.append(f"its preparation gives pnpm install {a[:60]!r}; Haskap runs it with "
                       "--frozen-lockfile and, in a workspace, --filter <package>... and --prod "
                       "only")
            break
        i += 1
    root, workspace = pnpm_root(read, where)
    own = _manifest(read, _at(where, "package.json"))
    linked = sorted(n for s in PNPM_SECTIONS
                    for n, v in ((own.get(s) or {}).items() if isinstance(own.get(s), dict)
                                 else ()) if str(v).startswith("workspace:"))
    if not workspace and linked:
        out.append(f"{_at(where, 'package.json')} names workspace packages ({', '.join(linked[:4])}"
                   ": workspace:), and the repository has no pnpm-workspace.yaml at or above it: "
                   "the workspace's root is outside the repository, and Haskap installs a "
                   "workspace only from its root in the repository")
        return PnpmInstall(None, None, ".", False, tuple(out))
    if root is None:
        above = next((d for d in _up(where)[1:] if read(_at(d, "pnpm-lock.yaml")) is not None), None)
        out.append("it runs pnpm install --frozen-lockfile, and the candidate has no "
                   "pnpm-lock.yaml: commit the lockfile" if above is None else
                   f"pnpm-lock.yaml is in {_label(above)}, above the service's directory {where}, "
                   "and there is no pnpm-workspace.yaml: pnpm would install the service's "
                   "directory on its own, without a lockfile (prepare it from "
                   f"{_label(above)}, or make that a workspace)")
        return PnpmInstall(None, None, ".", False, tuple(out))
    importer = _relpath(where, root)
    if filters and not workspace:
        out.append("its preparation filters (--filter) a project that is not a workspace (no "
                   "pnpm-workspace.yaml): leave the filter out")
    text = read(_at(root, "pnpm-lock.yaml"))
    for d in _up(where)[:-1] if root == "" else _up(where)[:_up(where).index(root)]:
        if d != root and read(_at(d, "pnpm-lock.yaml")) is not None:
            out.append(f"{_at(d, 'pnpm-lock.yaml')}: a package of the workspace at {_label(root)} "
                       "has a lockfile of its own; pnpm installs a workspace from the one "
                       "pnpm-lock.yaml at its root: remove it")
    if workspace:
        src = _at(root, "pnpm-workspace.yaml")
        try:
            ws = yaml.safe_load(read(src) or "") or {}
        except yaml.YAMLError as exc:
            ws = None
            out.append(f"{src} is not valid YAML (" + " ".join(str(exc).split())[:160] + ")")
        if ws is not None and not isinstance(ws, dict):
            out.append(f"{src} is not a mapping of pnpm settings")
            ws = {}
        ws = ws or {}
        globs = ws.get("packages")
        if globs is not None and not (isinstance(globs, list)
                                      and all(isinstance(g, str) for g in globs)):
            out.append(f"{src}: packages is not a list of paths")
            globs = []
        for g in globs or ():
            if _off_root(g.lstrip("!")):
                out.append(f"{src} takes packages from {g!r}, outside the workspace root: Haskap "
                           "installs a workspace whose packages are all inside its root")
        settings = [(src, k, v) for k, v in ws.items() if k != "packages"]
    else:
        settings = []
    for d in dict.fromkeys((root, where)):
        rc = read(_at(d, ".npmrc"))
        if rc is not None:
            settings += [(_at(d, ".npmrc"), k, v) for k, v in _npmrc(rc).items()]
    strict = False
    for src, k, v in settings:
        words = _setting_problem(src, str(k), v)
        if (k == "recursiveInstall" and not _truthy(v) and v is not None and workspace
                and importer == "."):
            # In a package's directory pnpm installs it and the packages it
            # depends on; at the root, the root alone.
            words = (f"{src} sets recursiveInstall false, so pnpm install at the root would "
                     "install the root alone and the workspace's packages would start without "
                     "their dependencies: remove the setting, or prepare the service's package "
                     "in its own directory")
        if words and words not in out:
            out.append(words)
        strict = strict or (k == "packageManagerStrictVersion" and _truthy(v))
    top = _manifest(read, _at(root, "package.json"))
    if top.get("packageManager"):
        words = _package_manager_problem(top["packageManager"], pinned, strict)
        if words:
            out.append(words)
    if text is None:
        out.append(f"it runs pnpm install --frozen-lockfile, and the workspace at {_label(root)} "
                   "has no pnpm-lock.yaml at its root: commit the lockfile there")
        return PnpmInstall(root, None, importer, workspace, tuple(out))
    try:
        lock = pnpm_lock(text)
    except Unreadable as exc:
        out.append(exc.words)
        return PnpmInstall(root, None, importer, workspace, tuple(out))
    paths = {".", *lock.importer_paths}
    names: dict[str, str] = {}
    for path in sorted(paths):
        if _off_root(path):
            out.append(f"pnpm-lock.yaml installs the package {path}, outside the workspace "
                       "root: Haskap installs a workspace whose packages are all inside its root")
            continue
        d = _dir(_at(root, path))
        if escapes is not None and escapes(d):
            out.append(f"{_label(d)} leaves the repository by a symbolic link: Haskap installs "
                       "a workspace whose packages are all inside its root")
            continue
        pkg = _manifest(read, _at(d, "package.json"))
        if pkg.get("name"):
            names[str(pkg["name"])] = path
        meta = pkg.get("dependenciesMeta") if isinstance(pkg.get("dependenciesMeta"), dict) else {}
        injected = sorted(n for n, m in meta.items() if isinstance(m, dict) and _truthy(m.get("injected")))
        if injected:
            out.append(f"{_at(d, 'package.json')} injects {', '.join(injected[:4])} "
                       "(dependenciesMeta injected): an injected package is a copy taken at "
                       "install, which a later build of it never reaches, so the application "
                       "would not run the candidate's code: remove it")
        for s in PNPM_SECTIONS:
            for n, v in ((pkg.get(s) or {}).items() if isinstance(pkg.get(s), dict) else ()):
                given = str(v)
                if given.startswith(("link:", "file:")) and _off_root(
                        posixpath.join(path, given.split(":", 1)[1])):
                    out.append(f"{_at(d, 'package.json')} takes {n} from {given[:80]!r}, outside "
                               "the workspace root: Haskap installs only what is inside it")
    edges: dict[str, set[str]] = {p: set() for p in paths}
    for dep in lock.importers:
        if dep.version.startswith(("link:", "file:")):
            target = posixpath.normpath(posixpath.join(dep.importer, dep.version.split(":", 1)[1]))
            if _off_root(target):
                words = (f"pnpm-lock.yaml links {dep.name} of {dep.importer} to {dep.version}, "
                         "outside the workspace root: Haskap installs only what is inside it")
                if words not in out:
                    out.append(words)
            elif target in paths:
                edges.setdefault(dep.importer, set()).add(target)
    for local in lock.local_paths:
        if _off_root(local):
            out.append(f"pnpm-lock.yaml takes a package from {local[:80]!r}, outside the "
                       "workspace root: Haskap installs only what is inside it")
    if workspace and importer not in paths:
        out.append(f"the service's directory {where} is not one of the packages pnpm-lock.yaml "
                   f"installs (its importers: {', '.join(sorted(paths))[:200]}): run it from "
                   "the workspace root or one of its packages")
    if workspace and filters and importer in paths:
        # Returns p and every importer it links to, directly or through others (edges).
        def closure(p: str) -> set[str]:
            seen, todo = set(), [p]
            while todo:
                q = todo.pop()
                if q not in seen:
                    seen.add(q)
                    todo += sorted(edges.get(q, ()))
            return seen

        chosen: set[str] = set()
        for f in filters:
            name = f.removesuffix("...")
            if name not in names or name.startswith((".", "!", "^", "{", "[")) or "*" in name:
                out.append(f"--filter {f!r} is not a package of the workspace by its name; Haskap "
                           "takes --filter <package name>... (the package and what it depends "
                           "on)")
                continue
            chosen |= closure(names[name]) if f.endswith("...") else {names[name]}
        # The service's own package, unless it has nothing to install (a
        # root that starts one of its packages).
        if (importer not in chosen and not any(w.startswith("--filter ") for w in out)
                and any(d.importer == importer for d in lock.importers)):
            out.append(f"the filtered install does not install the service's own package "
                       f"({importer}): filter it, --filter <its name>...")
        for p in sorted(chosen):
            for q in sorted(edges.get(p, set()) - chosen):
                out.append(f"the filtered install installs {p} without the workspace package {q} "
                           "it depends on, whose own dependencies would then be missing: add "
                           "... to the filter (--filter <name>...)")
    return PnpmInstall(root, lock, importer, workspace, tuple(out))
