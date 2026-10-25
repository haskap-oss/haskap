# harness/runtime/dep_set.py
# Purpose: A tree's dependency set: declared and locked dependencies, what an environment holds, and what differs.
# Used by: harness.runtime.run_python, harness.loop.dep_handoff, harness.specialists.deps,
#   harness.specialists.launch.
# A tree's dependency set: what it declares and locks, and what an environment built for
# it holds. A candidate is reproducible only from what its tree declares: a package an agent
# installed without declaring it passes by accident and is missing when the tree is rebuilt.
# For a tree this reads its manifests and lockfiles by digest (files, digest), the names it
# declares and the exact pins of its Python lockfile (declared, lock_pins; the pins are what
# run_python.install_declared installs), what an environment holds beyond the run's own
# environment and the tree's declarations (record: undeclared), and what of its files cannot
# be rebuilt from (problems, through dep_files.contradictions). compare says what differs
# between the set a candidate was verified with and the set rebuilt from its tree.
# Everything is read as data: nothing in the tree or the environment is run.

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

# Manifests: what a tree declares (Python, then JavaScript).
MANIFESTS = ("requirements.txt", "requirements-dev.txt", "requirements-test.txt",
             "requirements_test.txt", "test-requirements.txt", "pyproject.toml", "setup.cfg",
             "setup.py", "Pipfile", "package.json", "pnpm-workspace.yaml")
# Lockfiles: the exact versions resolved. The Python ones are installed from
# (``lock_pins``); npm's by ``npm ci`` and pnpm's by ``pnpm install
# --frozen-lockfile`` where an application is started (``node_install``,
# harness.specialists.launch), and are part of the digest here, with a pnpm
# workspace's packages' package.json files.
LOCKS = ("uv.lock", "pylock.toml", "poetry.lock", "Pipfile.lock", "pdm.lock",
         "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml")
PYTHON_LOCKS = ("uv.lock", "pylock.toml", "poetry.lock", "Pipfile.lock")
_MAX = 2_000_000
_PIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+!_-]{0,63}$")


# Returns a distribution name normalised as the installed listing has it (runs of -_. become -, lowercased).
def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name or "").strip()).lower()


# Returns the first _MAX bytes of a regular file, or b"" when it is missing, not a regular
# file, a symbolic link (final component only) or unreadable. The whole file is read before
# it is cut.
def _read(p: Path) -> bytes:
    if not p.is_file() or p.is_symlink():
        return b""
    try:
        return p.read_bytes()[:_MAX]
    except OSError:
        return b""


# Returns {name: sha256} of the MANIFESTS, LOCKS and pnpm workspace package.json files
# present in the tree as regular files (not links). The digest covers the first _MAX bytes.
def files(tree: Path) -> dict[str, str]:
    out = {}
    for name in (*MANIFESTS, *LOCKS, *_workspace_manifests(Path(tree))):
        p = Path(tree) / name
        if p.is_file() and not p.is_symlink():
            out[name] = hashlib.sha256(_read(p)).hexdigest()
    return out


# Returns the tree-relative package.json paths of a pnpm workspace's packages, from the
# importers of the tree's pnpm-lock.yaml: sorted, at most 200, importers outside the tree
# left out; [] without a readable lockfile.
def _workspace_manifests(tree: Path) -> list[str]:
    from harness.runtime import dep_files

    raw = _read(tree / "pnpm-lock.yaml")
    if not raw:
        return []
    try:
        lock = dep_files.pnpm_lock(raw.decode("utf-8", "replace"))
    except dep_files.Unreadable:
        return []
    return sorted(f"{d}/package.json" for p in lock.importer_paths if p != "."
                  and (d := dep_files._importer_dir("", p)) is not None)[:200]


# Makes a reader of the tree's files as text, for dep_files.
# Returns: read(path), which gives the file's text (UTF-8 with replacement, first _MAX bytes),
# "" for an empty or unreadable regular file, or None when there is no regular file (or it
# is a symbolic link).
def text_reader(tree: Path):
    root = Path(tree)

    # Returns the text of path in the tree, "" for an empty or unreadable regular file, or None for none.
    def read(path: str) -> str | None:
        p = root / path
        raw = _read(p)
        if not raw:
            return "" if p.is_file() and not p.is_symlink() else None
        return raw.decode("utf-8", "replace")
    return read


# Returns the words of each dep_files.contradictions problem for the tree's top; [] when there is none.
def problems(tree: Path) -> list[str]:
    from harness.runtime import dep_files

    return [p.words for p in dep_files.contradictions(text_reader(tree))]


# Returns (lockfile, command) installing the Node project at tree from exactly its
# lockfile (dep_files.node_install over the lockfiles present as regular files), or ("", []).
def node_install(tree: Path) -> tuple[str, list[str]]:
    from harness.runtime import dep_files

    root = Path(tree)
    return dep_files.node_install(n for n in ("package-lock.json", "npm-shrinkwrap.json",
                                              "pnpm-lock.yaml")
                                  if (root / n).is_file() and not (root / n).is_symlink())


# Returns one sha256 over the sorted {name: digest} pairs from files, or "" when there are none.
def digest(found: Mapping[str, str]) -> str:
    if not found:
        return ""
    return hashlib.sha256(json.dumps(sorted(found.items())).encode()).hexdigest()


# Reads the exact registry pins of the tree's Python lockfile.
# Returns: (lockfile name, sorted ["name==version", ...]) from the first of PYTHON_LOCKS
# (uv.lock, pylock.toml, poetry.lock, Pipfile.lock) that yields at least one pin; ("", [])
# when none does. A lockfile that does not parse is skipped. Virtual, editable, path and
# directory sources are not pins; names and versions that do not match _PIN and _VERSION are
# dropped, so a lockfile value can never become an installer option.
def lock_pins(tree: Path) -> tuple[str, list[str]]:
    import tomllib

    tree = Path(tree)
    for name in PYTHON_LOCKS:
        raw = _read(tree / name)
        if not raw:
            continue
        pairs: list[tuple[str, str]] = []
        try:
            if name == "Pipfile.lock":
                data = json.loads(raw.decode("utf-8", "replace"))
                for section in ("default", "develop"):
                    for n, v in (data.get(section) or {}).items():
                        ver = str((v or {}).get("version") or "").lstrip("=")
                        if ver:
                            pairs.append((n, ver))
            else:
                data = tomllib.loads(raw.decode("utf-8", "replace"))
                for pkg in data.get("packages" if name == "pylock.toml" else "package") or ():
                    if not isinstance(pkg, dict):
                        continue
                    src = pkg.get("source") or {}
                    local = {"virtual", "editable", "path", "directory"}
                    # uv.lock names the source; pylock.toml has the key itself.
                    if (isinstance(src, dict) and local & set(src)) or local & set(pkg):
                        continue
                    if pkg.get("name") and pkg.get("version"):
                        pairs.append((str(pkg["name"]), str(pkg["version"])))
        except (ValueError, TypeError, AttributeError):
            continue
        pins = sorted({f"{norm(n)}=={v}" for n, v in pairs
                       if _PIN.match(str(n)) and _VERSION.match(str(v))})
        if pins:
            return name, pins
    return "", []


# Returns the sorted normalised names the tree declares: its manifests' (run_python.declared) and its lockfile pins'.
def declared(tree: Path) -> list[str]:
    from harness.runtime import run_python

    names = {norm(n) for n in run_python.declared(Path(tree))[2]}
    names |= {p.split("==", 1)[0] for p in lock_pins(tree)[1]}
    return sorted(names)


# Reads what each installed distribution requires.
# Inputs: site is a site-packages folder, or None.
# Returns: {normalised name: normalised names} from the Requires-Dist headers of each
# *.dist-info/METADATA (at most 4000 distributions; requirements behind an extra marker left
# out); {} for None or an unreadable folder. Read as data.
def requires(site: Path | None) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    if site is None:
        return out
    try:
        dists = sorted(Path(site).glob("*.dist-info"))[:4000]
    except OSError:
        return out
    for d in dists:
        name = norm(d.name[: -len(".dist-info")].split("-", 1)[0])
        deps: set[str] = set()
        for line in _read(d / "METADATA").decode("utf-8", "replace").splitlines():
            if not line:
                break                      # the headers end at the first blank line
            if line.lower().startswith("requires-dist:"):
                spec = line.split(":", 1)[1].strip()
                if re.search(r"\bextra\s*==", spec):
                    continue
                m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
                if m:
                    deps.add(norm(m.group(1)))
        out[name] = deps
    return out


# Returns names (normalised) with everything they require, transitively, according to req.
def closure(names: Iterable[str], req: Mapping[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    todo = [norm(n) for n in names]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        todo += [d for d in req.get(n, ()) if d not in seen]
    return seen


# Builds the dependency set of tree.
# Inputs: installed is what the environment built for the tree holds ({name: version});
# base is the run's own environment, from which every candidate's is made, so its packages
# are not the candidate's; req is requires() of the environment, so what a declared package
# brings with it is not undeclared.
# Returns: {manifests, sha256, lock, declared, installed (normalised, sorted), undeclared
# (name==version installed, not in base and not reachable from a declared name), problems}.
def record(tree: Path, installed: Mapping[str, str] | None = None,
           base: Mapping[str, str] | None = None, *,
           req: Mapping[str, set[str]] | None = None) -> dict:
    found = files(tree)
    names = declared(tree)
    have = {norm(k): str(v) for k, v in (installed or {}).items()}
    base_n = {norm(k) for k in (base or {})}
    covered = closure(names, req or {})
    undeclared = sorted(f"{n}=={v}" for n, v in have.items()
                        if n not in base_n and n not in covered)
    return {"manifests": found, "sha256": digest(found), "lock": lock_pins(tree)[0],
            "declared": names, "installed": dict(sorted(have.items())),
            "undeclared": undeclared, "problems": problems(tree)}


# Compares the set a candidate was built with (before) and the one rebuilt from its tree (now).
# Inputs: declared_names are the tree's declared names; base is the run's own environment.
# Returns: {hidden: name==version in before, not in now, not in base and not declared;
# drift: "name a->b" for a changed version; missing: declared names in neither now nor base}.
# A package the rebuild lacks is hidden even when a declared package would have brought it.
def compare(before: Mapping[str, str], now: Mapping[str, str], *, declared_names: Iterable[str],
            base: Mapping[str, str] | None = None) -> dict:
    b = {norm(k): str(v) for k, v in before.items()}
    n = {norm(k): str(v) for k, v in now.items()}
    base_n = {norm(k) for k in (base or {})}
    names = {norm(x) for x in declared_names}
    hidden = sorted(f"{k}=={v}" for k, v in b.items() if k not in n and k not in base_n
                    and k not in names)
    drift = sorted(f"{k} {b[k]}->{n[k]}" for k in b.keys() & n.keys() if b[k] != n[k])
    missing = sorted(k for k in names if k not in n and k not in base_n)
    return {"hidden": hidden, "drift": drift, "missing": missing}


# Returns the normalised names in "name==version" or "name a->b" rows.
def names_of(items: Iterable[str]) -> set[str]:
    return {norm(re.split(r"==| ", str(x), maxsplit=1)[0]) for x in items}
