# harness/checks/deps.py
# Purpose: Extracts which dependencies a unified diff adds or removes, and the dependency files it leaves unreadable or contradictory.
# Used by: harness.checks.candidate.
# Whether a dependency exists or is vulnerable is looked up by harness.checks.packages; which
# dependencies changed is decided here, so a builder cannot hide a new one by not mentioning it. Most manifests and lockfiles
# are read line by line from the diff. pyproject.toml, Cargo.toml, pnpm-lock.yaml and
# pnpm-workspace.yaml are read by their structure (harness.runtime.dep_files): both versions
# are parsed and compared, so the project's own version is never a package; what cannot be
# read or contradicts itself is reported in DependencyView.problems rather than guessed.

from __future__ import annotations

import re
from dataclasses import dataclass

_MANIFESTS = (
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py",
    "setup.cfg", "Pipfile", "package.json", "go.mod", "Cargo.toml", "Gemfile",
    "pom.xml", "build.gradle",
)

_PY_REQ = re.compile(r"^\s*['\"]?([A-Za-z0-9][A-Za-z0-9._-]{0,64})\s*(\[[^\]]*\])?\s*"
                     r"([<>=!~^@;].*)?['\"]?,?\s*$")
# A line of a requirements file that installs from an address or a folder, not by a name.
_PY_FROM = re.compile(r"^(?:-e\s+|--editable[\s=]+)?((?:git|hg|svn|bzr)\+\S+|https?://\S+|file:\S+)"
                      r"|^(?:-e\s+|--editable[\s=]+)(\S+)")
_JS_DEP = re.compile(r'^\s*"([^"]+)"\s*:\s*"([^"]+)"\s*,?\s*$')


# One dependency added (`added`) or removed in `manifest` (a manifest or lockfile path);
# `spec` is the version or range, "" when the line gives none.
@dataclass(frozen=True)
class DependencyChange:
    manifest: str
    name: str
    spec: str
    added: bool


# Returns: True when the path's file name is one of _MANIFESTS.
def _is_manifest(path: str) -> bool:
    leaf = path.rsplit("/", 1)[-1]
    return leaf in _MANIFESTS


# package.json's sections whose entries are dependencies (so a changed script
# or the package's own version is not asked about as a dependency).
_JS_SECTIONS = frozenset({"dependencies", "devDependencies", "peerDependencies",
                          "optionalDependencies", "overrides", "resolutions"})
_JS_OPEN = re.compile(r'^(\s*)"([^"]+)"\s*:\s*\{\s*$')
_GO_REQ = re.compile(r"^(?:require\s+)?([A-Za-z0-9][^\s()]*/\S+)\s+(v\d\S*)(?:\s*//.*)?$")
# What a Gemfile's line says of a gem that is not RubyGems' own.
_GEM_FROM = re.compile(r"""(?::?(?:git|github|gist|bitbucket|path|source)\s*(?::|=>)|git_source).*$""")
_GEM = re.compile(r"""^gem\s+['"]([^'"]+)['"](?:\s*,\s*['"]([^'"]+)['"])?""")
_GRADLE = re.compile(r"""^\w+\s*\(?\s*['"]([^'":\s]+:[^'":\s]+)(?::([^'"\s]+))?['"]""")
_POM_NAME = re.compile(r"<artifactId>\s*([^<\s]+)\s*</artifactId>")
_POM_VERSION = re.compile(r"<version>\s*([^<\s]+)\s*</version>")

# Lockfiles. A change that edits only a lockfile changes what is
# installed while no manifest line changes: then its pinned versions are the
# dependency changes, never "no dependency changed". Each name is the entry's
# nearest name line in the hunk (one line above in every format below).
_LOCKS = ("uv.lock", "poetry.lock", "pdm.lock", "Cargo.lock", "pylock.toml", "Pipfile.lock",
          "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "go.sum", "Gemfile.lock")
_LOCK_NAME = (re.compile(r'^\s*name\s*=\s*"([^"]+)"\s*$'),                 # TOML locks
              re.compile(r'^\s*"(?:[^"]*node_modules/)?([^"]+)"\s*:\s*\{\s*$'),  # JSON locks
              re.compile(r'^"?(@?[^@\s"]+)@[^\n]*:\s*$'))                    # yarn.lock
_LOCK_VERSION = re.compile(r'^\s*"?version"?\s*[:=]?\s*"?=*([^",\s]+)"?,?\s*$')
_LOCK_LINE = (re.compile(r"^(\S+) (v[^\s/]+)(?:/go\.mod)? h1:\S+$"),            # go.sum
              re.compile(r"^ {4}([A-Za-z0-9_.-]+) \(([^)]+)\)$"))                # Gemfile.lock


# Returns: A changed manifest line as a DependencyChange, by the file's format (package.json,
#   go.mod, Gemfile (with where a gem comes from when that is not RubyGems), build.gradle, pom.xml
#   with `near` as its nearest artifactId, quoted setup.py requirements, requirement lines and
#   addresses of .txt/.toml/.cfg/Pipfile); None when the line declares no dependency.
def _manifest_change(current: str, body: str, added: bool, near: str) -> DependencyChange | None:
    leaf = current.rsplit("/", 1)[-1]
    if current.endswith("package.json"):
        js = _JS_DEP.match(body)
        return DependencyChange(current, js.group(1), js.group(2), added) if js else None
    if leaf == "go.mod":
        go = _GO_REQ.match(body)
        return DependencyChange(current, go.group(1), go.group(2), added) if go else None
    if leaf == "Gemfile":
        gem = _GEM.match(body)
        where = _GEM_FROM.search(body)
        return DependencyChange(current, gem.group(1), where.group(0) if where else gem.group(2) or "",
                                added) if gem else None
    if leaf == "build.gradle":
        g = _GRADLE.match(body)
        return DependencyChange(current, g.group(1), g.group(2) or "", added) if g else None
    if leaf == "pom.xml":
        v = _POM_VERSION.search(body)
        return DependencyChange(current, near, v.group(1), added) if v and near else None
    if leaf == "setup.py" and not body.startswith(("'", '"')):
        return None                      # only a quoted requirement is one
    if current.endswith((".txt", ".toml", ".cfg", "Pipfile", "setup.py")):
        if leaf.endswith(".txt") and (at := _PY_FROM.match(body)):
            where = at.group(1) or at.group(2)
            return DependencyChange(current, where.rsplit("/", 1)[-1], f"@ {where}", added)
        py = _PY_REQ.match(body)
        if py and py.group(1) and not body.startswith("["):
            return DependencyChange(current, py.group(1),
                                    (py.group(3) or "").strip(" ,\"'"), added)
    return None


# Reads one file's part of a diff line by line.
# Returns: (manifest changes, lockfile version changes). In package.json only the dependency
#   sections count (not scripts or the package's own version); a deleted manifest's lines
#   count as removals under its old path.
def _line_changes(lines: list[str]) -> tuple[list[DependencyChange], list[DependencyChange]]:
    changes: list[DependencyChange] = []
    locked: list[DependencyChange] = []
    current = old = "<unknown>"
    in_manifest = in_lock = False
    # package.json: the section a line is in, None while the hunk has not shown it.
    section: str | None = None
    depth = -1
    near = ""                            # pom.xml's artifactId, a lockfile's entry name

    for raw in lines:
        if raw.startswith("--- "):
            path = raw[4:].strip()
            old = path[2:] if path.startswith(("a/", "b/")) else path
            continue
        if raw.startswith("+++ "):
            path = raw[4:].strip()
            current = path[2:] if path.startswith(("a/", "b/")) else path
            if current == "/dev/null":
                current = old            # a deleted manifest removes what it declared
            in_manifest = _is_manifest(current)
            in_lock = current.rsplit("/", 1)[-1] in _LOCKS
            continue
        if raw.startswith(("@@", "diff ")):
            section, depth, near = None, -1, ""
            continue
        if raw.startswith("index ") or not (in_manifest or in_lock) or not raw:
            continue
        if raw[0] not in "+- ":
            continue
        body = raw[1:]
        if in_lock:
            _lock_line(current, raw[0], body, locked, near_of := [near])
            near = near_of[0]
            continue
        if current.endswith("package.json"):
            opened = _JS_OPEN.match(body)
            indent = len(body) - len(body.lstrip())
            if body.strip() == "{":
                section, depth = "", indent
            elif opened:
                section, depth = opened.group(2), indent
            elif body.strip() in ("}", "},") and section is not None and indent <= depth:
                section, depth = "", indent - 2
        stripped = body.strip()
        if current.endswith("pom.xml") and (a := _POM_NAME.search(stripped)):
            near = a.group(1)
        if raw[0] == " " or not stripped or stripped.startswith(("#", "//")):
            continue
        if current.endswith("package.json") and section is not None \
                and section not in _JS_SECTIONS:
            continue                     # a script, the package's own version, ...
        change = _manifest_change(current, stripped, raw[0] == "+", near)
        if change is not None:
            changes.append(change)
    return changes, locked


# Reads one line of a lockfile hunk: a name line is kept as near[0]; a changed version (or a
#   go.sum / Gemfile.lock entry line) is appended to `out` with the entry's name.
def _lock_line(lock: str, mark: str, body: str, out: list, near: list) -> None:
    for pattern in _LOCK_LINE:
        m = pattern.match(body)
        if m:
            if mark != " ":
                out.append(DependencyChange(lock, m.group(1), m.group(2), mark == "+"))
            return
    for pattern in _LOCK_NAME:
        m = pattern.match(body)
        if m and not (lock.endswith(".json") and m.group(1) in ("packages", "dependencies",
                                                               "default", "develop", "_meta")):
            near[0] = m.group(1)
            return
    v = _LOCK_VERSION.match(body)
    if v and mark != " " and "version" in body:
        out.append(DependencyChange(lock, near[0] or f"(an entry of {lock})", v.group(1),
                                    mark == "+"))


# ------------------------------------------------------------------ by structure
#
# pyproject.toml, Cargo.toml and pnpm-lock.yaml are read as what they are
# (harness.runtime.dep_files): both versions of the file are parsed and their
# dependency sets compared, so the project's own version is never a package
# and a pnpm lockfile's importers and packages are told apart. The two
# versions come from the diff itself for an added or deleted file, else from
# the candidate's whole file (``read``) with the diff's hunks taken back off
# it, checked line by line against the hunks, so a file that is not the one
# the diff was taken to is never read as it. Without the whole file, each
# hunk is read on its own, by the table and array its lines are in.
# pnpm-workspace.yaml is read the same way (its catalogs and overrides).

_STRUCTURED = ("pyproject.toml", "Cargo.toml", "pnpm-lock.yaml", "pnpm-workspace.yaml")
# Files whose contradictions (dep_files.contradictions) a change can cause.
_TOGETHER = ("pyproject.toml", "uv.lock", "poetry.lock", "pnpm-lock.yaml", "package.json",
             "pnpm-workspace.yaml")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


# What a change does to its dependencies: the changes the dependency check is asked about,
# and `problems` (harness.runtime.dep_files.Problem, each blocking: failed for the change's
# own error, undetermined for a format Haskap does not read).
@dataclass(frozen=True)
class DependencyView:
    changes: tuple[DependencyChange, ...]
    problems: tuple = ()


# One file's part of a patch: its old and new paths, its lines (headers included) and its
# hunks (old start, old length, new start, new length, [(mark, text)]).
@dataclass
class _File:
    old: str
    new: str
    lines: list[str]                     # the file's part of the patch, headers included
    hunks: list[tuple[int, int, int, int, list[tuple[str, str]]]]

    # The file's path: the old one for a deletion, else the new one.
    @property
    def path(self) -> str:
        return self.old if self.new == "/dev/null" else self.new

    # The path's file name.
    @property
    def leaf(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    # The path's directory ("" at the root).
    @property
    def top(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""


# Returns: A diff header path without surrounding whitespace and its a/ or b/ prefix.
def _strip(path: str) -> str:
    path = path.strip()
    return path[2:] if path.startswith(("a/", "b/")) else path


# Returns: The patch split by file (a "---" line followed by "+++"), with its hunks parsed.
def _files(patch: str) -> list[_File]:
    lines = patch.splitlines()
    out: list[_File] = []
    pending: list[str] = []
    i = 0
    while i < len(lines):
        raw = lines[i]
        if raw.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            out.append(_File(_strip(raw[4:]), _strip(lines[i + 1][4:]), [*pending, raw,
                                                                        lines[i + 1]], []))
            pending = []
            i += 2
            continue
        if raw.startswith("diff "):
            pending = [raw]
        elif out:
            f = out[-1]
            f.lines.append(raw)
            m = _HUNK.match(raw)
            if m:
                f.hunks.append((int(m.group(1)), int(m.group(2) or 1), int(m.group(3)),
                                int(m.group(4) or 1), []))
            elif f.hunks and raw[:1] in ("+", "-", " "):
                f.hunks[-1][4].append((raw[0], raw[1:]))
        i += 1
    return out


# Returns: The file before the change: `new_text` with f's hunks undone, or None when the
#   hunks do not match it line for line (so a file other than the one the diff was taken
#   from is never read as it).
def _taken_back(new_text: str, f: _File) -> str | None:
    new = new_text.split("\n")
    out: list[str] = []
    pos = 0
    for _os, _ol, start, length, body in f.hunks:
        at = start - 1 if length > 0 else start
        if at < pos or at > len(new):
            return None
        out += new[pos:at]
        i = at
        for mark, text in body:
            if mark in " +":
                if i >= len(new) or new[i].rstrip("\r") != text.rstrip("\r"):
                    return None
                i += 1
            if mark in " -":
                out.append(text)
        pos = i
    return "\n".join(out + new[pos:])


# Returns: (before, after) text of a file (None for a side where it did not exist): from the
#   hunks for an added or deleted file, else from `read` with the hunks taken back; None when
#   they cannot be known.
def _sides(f: _File, read) -> tuple[str | None, str | None] | None:
    if f.old == "/dev/null":
        return None, "\n".join(t for h in f.hunks for m, t in h[4] if m != "-")
    if f.new == "/dev/null":
        return "\n".join(t for h in f.hunks for m, t in h[4] if m != "+"), None
    after = read(f.path) if read is not None else None
    if after is None:
        return None
    before = _taken_back(after, f)
    return None if before is None else (before, after)


# Returns: A read(path) function for one side of the change: the candidate's files (after) or
#   the base's (before: a changed file taken back; an unchanged file is the same on both).
def _reader(read, files: list[_File], *, before: bool):
    sides: dict[str, tuple[str | None, str | None] | None] = {}

    # Returns: The file's text on this side, or None when it does not exist there.
    # Errors: LookupError when a changed file's sides cannot be known.
    def get(path: str) -> str | None:
        f = next((x for x in files if path in (x.old, x.new)), None)
        if f is None:
            return read(path)
        if path not in sides:
            sides[path] = _sides(f, read)
        got = sides[path]
        if got is None:
            raise LookupError(path)
        return got[0] if before else got[1]
    return get


# Reads a pyproject.toml, Cargo.toml, pnpm-lock.yaml or pnpm-workspace.yaml in the change by structure.
# Returns: (manifest changes, lockfile changes, problems). Both sides are parsed when they can
#   be known, else the hunks alone are read (_by_hunk); only the candidate's side being
#   unreadable is a problem, and then no changes are returned.
def _structured(f: _File, read) -> tuple[list[DependencyChange], list[DependencyChange], list]:
    from harness.runtime import dep_files

    sides = _sides(f, read)
    if sides is None:
        return _by_hunk(f)
    parse = {"pyproject.toml": dep_files.pyproject, "Cargo.toml": dep_files.cargo,
             "pnpm-lock.yaml": dep_files.pnpm_lock,
             "pnpm-workspace.yaml": dep_files.pnpm_workspace_pins}[f.leaf]
    got: list = []
    problems: list = []
    for side, text in enumerate(sides):
        try:
            got.append(parse(text) if text is not None else None)
        except dep_files.Unreadable as exc:
            got.append(None)
            if side == 1:
                # The candidate's file: what it declares cannot be told.
                problems.append(dep_files.Problem(f.path, exc.status, exc.words))
    if problems:
        return [], [], problems
    if f.leaf in ("pyproject.toml", "Cargo.toml"):
        rows = dep_files.requirement_changes(got[0], got[1])
        return [DependencyChange(f.path, n, s, a) for a, n, s in rows], [], []
    if f.leaf == "pnpm-workspace.yaml":
        # Its catalogs and overrides: a version a catalog gives changed is a
        # dependency change of every package naming it (catalog:).
        a, b = got[0] or {}, got[1] or {}
        return ([DependencyChange(f.path, k[1], v, False) for k, v in sorted(a.items())
                 if b.get(k) != v]
                + [DependencyChange(f.path, k[1], v, True) for k, v in sorted(b.items())
                   if a.get(k) != v]), [], []
    rows = dep_files.locked_changes(got[0], got[1])
    return [], [DependencyChange(f.path, n, v, a) for a, n, v in rows], []


# pyproject.toml read hunk by hunk: what a key or a string is depends on the
# table and the array it is in, which the hunk may or may not show.
_TOML_HEADER = re.compile(r"^\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")
_TOML_KEY = re.compile(r"""^\s*("[^"]+"|'[^']+'|[A-Za-z0-9_.-]+)\s*=\s*(.*)$""")
_TOML_STR = re.compile(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'')
# [project] and [tool.poetry] metadata: never a package, whatever table.
_PY_META = frozenset({
    "name", "version", "description", "readme", "requires-python", "license", "license-files",
    "authors", "maintainers", "keywords", "classifiers", "urls", "scripts", "gui-scripts",
    "entry-points", "dynamic", "import-names", "import-namespaces", "homepage", "repository",
    "documentation", "packages", "include", "exclude", "build-backend", "backend-path",
    "python", "requires", "dependencies", "optional-dependencies", "dev-dependencies"})
# Arrays of requirement strings: (table, key), key None for every key.
_DEP_ARRAYS = (("project", "dependencies"), ("project.optional-dependencies", None),
               ("build-system", "requires"), ("dependency-groups", None),
               ("tool.uv", "dev-dependencies"), ("tool.uv", "override-dependencies"),
               ("tool.pdm.dev-dependencies", None))


# Returns: True for a Poetry dependency table name.
def _poetry_table(table: str) -> bool:
    return table in ("tool.poetry.dependencies", "tool.poetry.dev-dependencies") or bool(
        re.fullmatch(r"tool\.poetry\.group\.[^.]+\.dependencies", table))


# Returns: True when strings in array `key` of `table` are requirements; an unknown table or
#   key counts unless what is known rules it out.
def _dep_array(table: str | None, key: str | None) -> bool:
    if table is None:
        return key is None or key in ("dependencies", "requires", "dev-dependencies",
                                      "override-dependencies") or key not in _PY_META
    return any(t == table and (k is None or key is None or k == key) for t, k in _DEP_ARRAYS)


_YAML_ENTRY = re.compile(r"""^\s+['"]?(@?[^\s'":]+)['"]?:\s*['"]?([^'"\s#{\[|>][^'"#]*?)['"]?\s*(#.*)?$""")


# Returns: _structured's result read from the hunks alone (no whole file): pnpm lockfiles by
#   _pnpm_by_hunk, Cargo.toml by every changed "name = value" line (which table it is in is not
#   shown, so what the package says of itself is asked about too), pnpm-workspace.yaml by its changed "name: version" lines, pyproject.toml by
#   the table and array each line is in. A requirement removed and added unchanged in one
#   hunk is not a change.
def _by_hunk(f: _File) -> tuple[list[DependencyChange], list[DependencyChange], list]:
    if f.leaf == "pnpm-lock.yaml":
        return _pnpm_by_hunk(f)
    if f.leaf == "Cargo.toml":
        return *_line_changes(f.lines), []
    if f.leaf == "pnpm-workspace.yaml":
        # Without the whole file: every indented "name: version" line changed
        # (a catalog's or an override's; a nested setting is asked about too).
        rows = [(m == "+", e.group(1), e.group(2).strip()) for *_n, body in f.hunks
                for m, t in body if m != " " and (e := _YAML_ENTRY.match(t))]
        same = {(n, v) for a, n, v in rows if a} & {(n, v) for a, n, v in rows if not a}
        return [DependencyChange(f.path, n, v, a) for a, n, v in rows if (n, v) not in same], [], []
    out: list[DependencyChange] = []
    for *_n, body in f.hunks:
        table: str | None = None
        array: str | None = None        # the open array's key; "" when opened out of view
        rows: list[tuple[bool, str, str]] = []
        for mark, text in body:
            line = text.strip()
            if not line or line.startswith("#"):
                continue
            head = _TOML_HEADER.match(line)
            if head and not _TOML_KEY.match(line):
                table = ".".join(p.strip().strip("\"'") for p in head.group(1).split("."))
                array = None
                continue
            kv = _TOML_KEY.match(line)
            if kv:
                key, value = kv.group(1).strip("\"'"), kv.group(2).strip()
                if value.startswith("["):
                    closed = value.count("[") <= value.count("]")
                    array = None if closed else key
                    if mark != " " and _dep_array(table, key):
                        rows += _requirements(mark, value)
                    continue
                if mark == " ":
                    continue
                poetry = _poetry_table(table) if table is not None else key not in _PY_META
                # A Poetry requirement is a string, a table or a list of them.
                if poetry and key.lower() != "python" and "." not in key \
                        and value[:1] in ("\"", "'", "{"):
                    ver_m = re.search(r'version\s*=\s*"([^"]*)"', value) if value.startswith("{") \
                        else None
                    rows.append((mark == "+", key, ver_m.group(1) if ver_m else value.strip("\"'")))
                continue
            if line.startswith("]"):
                array = None
                continue
            if _TOML_STR.match(line) and mark != " " and _dep_array(table, array):
                rows += _requirements(mark, line, strict=True)
        added = [r for r in rows if r[0]]
        removed = [r for r in rows if not r[0]]
        same = {(n, s) for _a, n, s in added} & {(n, s) for _a, n, s in removed}
        out += [DependencyChange(f.path, n, s, a) for a, n, s in rows if (n, s) not in same]
    return out, [], []


# Returns: The PEP 508 requirement strings on a line as (added, name, spec); with `strict`,
#   a string outside a known array counts only if it reads as a requirement.
def _requirements(mark: str, text: str, *, strict: bool = False) -> list[tuple[bool, str, str]]:
    from harness.runtime import dep_files

    out = []
    for m in _TOML_STR.finditer(text):
        r = dep_files._pep508("", m.group(1) if m.group(1) is not None else m.group(2))
        if r is not None and not (strict and r.spec and r.spec[0] not in "<>=!~^@;(["):
            out.append((mark == "+", r.name, r.spec))
    return out


# pnpm-lock.yaml read hunk by hunk.
_PNPM_VERSION_LINE = re.compile(r"""^lockfileVersion:\s*['"]?([^'"\s]+)['"]?\s*$""")
_PNPM_KEY = re.compile(r"""^ {2}['"]?(/?[^\s'"]+?)['"]?:\s*(\{\})?\s*$""")
_PNPM_NAME = re.compile(r"""^\s+['"]?(@?[^\s'":]+)['"]?:\s*$""")
_PNPM_PIN = re.compile(r"""^\s{2,}['"]?(@?[^\s'":]+)['"]?:\s*['"]?(\d[^\s'"]*)['"]?\s*$""")
_PNPM_RESOLVED = re.compile(r"""^\s+version:\s*['"]?(\d[^\s'"]*)['"]?\s*$""")
_PNPM_NOT_NAMES = frozenset({"specifier", "version", "dependencies", "devDependencies",
                             "optionalDependencies", "packages", "snapshots", "importers",
                             "settings", "overrides", "specifiers", "resolution", "engines",
                             "peerDependencies", "peerDependenciesMeta", "transitivePeerDependencies",
                             "catalogs", "patchedDependencies", "cpu", "os", "libc"})


# Returns: A pnpm-lock.yaml's hunks as lockfile changes (package keys, pinned versions and
#   resolved versions under a name line). A new-side lockfileVersion Haskap does not read is
#   a problem, and then no changes are returned.
def _pnpm_by_hunk(f: _File) -> tuple[list[DependencyChange], list[DependencyChange], list]:
    from harness.runtime import dep_files

    rows: list[tuple[bool, str, str]] = []
    problems: list = []
    for *_n, body in f.hunks:
        near = ""
        for mark, text in body:
            v = _PNPM_VERSION_LINE.match(text)
            if v and mark != "-":
                try:
                    dep_files.pnpm_lock(f"lockfileVersion: '{v.group(1)}'\n")
                except dep_files.Unreadable as exc:
                    problems.append(dep_files.Problem(f.path, exc.status, exc.words))
                continue
            key = _PNPM_KEY.match(text)
            if key:
                got = dep_files._package_key(key.group(1), None, "")
                if got is not None:
                    if mark != " ":
                        rows.append((mark == "+", got[0], dep_files._resolved(got[1])))
                    continue
            name = _PNPM_NAME.match(text)
            if name and name.group(1) not in _PNPM_NOT_NAMES:
                near = name.group(1)
                continue
            pin = _PNPM_PIN.match(text)
            if pin and pin.group(1) not in _PNPM_NOT_NAMES:
                if mark != " ":
                    rows.append((mark == "+", pin.group(1), dep_files._resolved(pin.group(2))))
                continue
            res = _PNPM_RESOLVED.match(text)
            if res and mark != " " and near:
                rows.append((mark == "+", near, dep_files._resolved(res.group(1))))
    if problems:
        return [], [], problems
    same = {(n, s) for a, n, s in rows if a} & {(n, s) for a, n, s in rows if not a}
    return [], [DependencyChange(f.path, n, s, a) for a, n, s in rows if (n, s) not in same], []


# Returns: The contradictions among dependency files (harness.runtime.dep_files.contradictions,
#   e.g. a pnpm lockfile out of sync with package.json) that the change creates and that did
#   not exist before it, in each touched directory and its pnpm workspace root; [] without
#   `read`. A side that cannot be known is skipped.
def _contradictions(files: list[_File], read) -> list:
    from harness.runtime import dep_files

    if read is None:
        return []
    tops = {f.top for f in files if f.leaf in _TOGETHER}
    # A workspace package's package.json is locked by the lockfile at the
    # workspace's root (the nearest pnpm-workspace.yaml above it).
    for top in list(tops):
        d = top
        while d:
            d = d.rsplit("/", 1)[0] if "/" in d else ""
            try:
                if read(f"{d}/pnpm-workspace.yaml" if d else "pnpm-workspace.yaml") is not None:
                    tops.add(d)
                    break
            except LookupError:
                break
    out: list = []
    for top in sorted(tops):
        try:
            now = [p for p in dep_files.contradictions(_reader(read, files, before=False), top)
                   if p.kind == "contradiction"]
            if not now:
                continue
            was = {p.words for p in dep_files.contradictions(_reader(read, files, before=True),
                                                             top)}
        except LookupError:
            continue                     # a side that cannot be known: nothing said of it
        out += [p for p in now if p.words not in was]
    return out


# Returns: package.json changes as a pnpm workspace means them: `workspace:` packages and
#   `link:` paths inside the tree are dropped (the candidate's own code), and a `catalog:`
#   specifier is shown with the range its catalog gives on that side of the change.
def _workspace_specs(changes: list[DependencyChange], files: list[_File],
                     read) -> list[DependencyChange]:
    import posixpath

    from harness.runtime import dep_files

    # Returns: The catalog pins of the nearest pnpm-workspace.yaml above the manifest on the
    #   given side, or {} when there is none or it cannot be read.
    def pins_for(manifest: str, added: bool) -> dict:
        if read is None:
            return {}
        get = _reader(read, files, before=not added)
        d = manifest.rsplit("/", 1)[0] if "/" in manifest else ""
        while True:
            try:
                text = get(f"{d}/pnpm-workspace.yaml" if d else "pnpm-workspace.yaml")
            except LookupError:
                return {}
            if text is not None:
                try:
                    return dep_files.pnpm_workspace_pins(text)
                except dep_files.Unreadable:
                    return {}
            if not d:
                return {}
            d = d.rsplit("/", 1)[0] if "/" in d else ""

    out = []
    for c in changes:
        if c.manifest.endswith("package.json"):
            if c.spec.startswith("workspace:"):
                continue
            if c.spec.startswith("link:"):
                d = c.manifest.rsplit("/", 1)[0] if "/" in c.manifest else ""
                target = posixpath.normpath(posixpath.join(d or ".", c.spec[5:]))
                if not (target.startswith(("/", "..")) or c.spec[5:].startswith("/")):
                    continue
            if c.spec.startswith("catalog:"):
                got = dep_files.catalog_spec(c.spec, c.name, pins_for(c.manifest, c.added))
                c = DependencyChange(c.manifest, c.name, f"{got} ({c.spec})" if got else c.spec,
                                     c.added)
        out.append(c)
    return out


_VIEWS: dict[str, DependencyView] = {}


# Computes the dependency changes of a unified diff and its problems.
# Inputs: read(path) returns the candidate's whole file (None when it has none), for the
#   structured files and contradictions; without it, a view cached for the same patch (made
#   with a reader, such as the gate's) is returned, else each hunk is read on its own.
# Returns: DependencyView; lockfile version changes count only when no manifest changed.
# Side effects: A view made with `read` is cached in-process (64 entries) by the patch's SHA-256.
def dependency_view(patch: str, read=None) -> DependencyView:
    import hashlib

    key = hashlib.sha256(patch.encode("utf-8", "replace")).hexdigest()
    if read is None and key in _VIEWS:
        return _VIEWS[key]
    files = _files(patch)
    changes: list[DependencyChange] = []
    locked: list[DependencyChange] = []
    problems: list = []
    for f in files:
        if f.leaf in _STRUCTURED:
            c, lk, pr = _structured(f, read)
        else:
            c, lk = _line_changes(f.lines)
            pr = []
        changes += c
        locked += lk
        problems += pr
    problems += _contradictions(files, read)
    changes = _workspace_specs(changes, files, read)
    seen: set = set()
    view = DependencyView(tuple(changes) or tuple(
        c for c in locked if not ((c.added, c.name, c.spec) in seen
                                  or seen.add((c.added, c.name, c.spec)))), tuple(problems))
    if read is not None:
        _VIEWS[key] = view
        while len(_VIEWS) > 64:
            _VIEWS.pop(next(iter(_VIEWS)))
    return view


# Returns: A read(path) function over a candidate's committed tree
#   (harness.runtime.git_ops.candidate_tree), giving text (first 8 MB, invalid UTF-8
#   replaced) or None for a missing file, a symlink or a path resolving outside the tree;
#   None when the build has no worktree.
def reader_of(build):
    from pathlib import Path

    where = str(getattr(build, "worktree_path", "") or "")
    if not where or not Path(where).is_dir():
        return None
    from harness.runtime.git_ops import candidate_tree

    tree = candidate_tree(where).resolve()

    # Returns: The file's text, or None (see reader_of).
    def read(path: str) -> str | None:
        p = (tree / path)
        try:
            if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(tree):
                return None
            return p.read_bytes()[:_READ_MAX].decode("utf-8", "replace")
        except OSError:
            return None
    return read


_READ_MAX = 8_000_000
