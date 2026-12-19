# adapters/_shared/injail/pi_filter.py
# Purpose: What a pi package entry with filters ({"source", "extensions", "skills", "prompts",
#   "themes", "autoload"} in a .pi/settings.json "packages" list) loads from the package's
#   folder, computed as pi computes it (packages/coding-agent/src/core/package-manager.ts in
#   catalog_upstream/pi: collectPackageResources, applyPackageFilter, applyPackageDeltaFilter,
#   collectManifestFiles, applyPatterns, matchesAnyPattern, matchesAnyExactPattern and the
#   collect* walkers), so a hosted pi session can be given exactly those files one by one
#   (-e, --skill, --prompt-template, --theme): its -e takes a package whole, and its own
#   settings file would be the run's to write.
#   Where the pinned pi is at hand (its cli.js in the session's command), pi's own code computes
#   it (pi_filter.mjs: DefaultPackageManager.collectPackageResources, with pi's own minimatch,
#   ignore and Node's globSync), so every pattern, manifest glob and ignore file comes out as pi
#   has it. Otherwise, or where that cannot run, it is computed here, and only what is matched
#   the way pi matches it: a pattern with brace, bracket or extglob syntax (minimatch's, which
#   this does not reimplement), a manifest entry that is a glob, an ignore file (.gitignore,
#   .ignore, .fdignore) in a folder pi would read it from, or a filter of a shape pi does not
#   take, raises Unsupported saying why: the entry is then named and not given, never given
#   more than its filters name.
# Used by: injail/project_session.py (hosted pi sessions). Standard library only.

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

TYPES = ("extensions", "skills", "prompts", "themes")
FILE_PATTERNS = {"extensions": (".ts", ".js"), "skills": (".md",), "prompts": (".md",),
                 "themes": (".json",)}
IGNORE_FILES = (".gitignore", ".ignore", ".fdignore")
# pi's own computation: its script, and how long it may take.
PI_SCRIPT = Path(__file__).resolve().with_name("pi_filter.mjs")
PI_SECONDS = 30


class Unsupported(Exception):
    pass


# Returns: ``path`` with "/" separators (pi's toPosixPath).
def _posix(path: str) -> str:
    return path.replace(os.sep, "/")


# Raises Unsupported where the folder ``d`` holds an ignore file pi would read there.
def _no_ignore(d: str) -> None:
    for name in IGNORE_FILES:
        if os.path.exists(os.path.join(d, name)):
            raise Unsupported(f"an ignore file ({name}) in {d}")


# Returns: Whether ``s`` is a glob in pi's sense of one in a manifest entry (* or ?).
def _has_glob(s: str) -> bool:
    return "*" in s or "?" in s


def _override(s: str) -> bool:
    return s.startswith(("!", "+", "-"))


# Returns: The segment pattern ``pat`` (only * and ? as magic) as a regular expression, or None
#   where it holds no magic.
def _segment_regex(pat: str):
    if not _has_glob(pat):
        return None
    out = ""
    for ch in re.sub(r"\*+", "*", pat):
        out += ".*" if ch == "*" else "." if ch == "?" else re.escape(ch)
    return re.compile(out, re.DOTALL)


# Returns: Whether the path ``text`` matches minimatch's ``pattern`` with its default options
#   (no dot matching: a segment that starts with "." is matched only by a pattern segment that
#   starts with a literal "."; ** as a whole segment spans none or more segments, none starting
#   with "."). Raises Unsupported for pattern syntax beyond * ? ** and literal characters.
def _minimatch(text: str, pattern: str) -> bool:
    if (not pattern or re.search(r"[\[\]{}()\\]", pattern) or pattern[0] in "!#"
            or "//" in pattern or pattern.endswith("/") or pattern.startswith("./")
            or any(s in ("..", ".") for s in pattern.split("/"))):
        raise Unsupported(f"the pattern {pattern!r} (not a plain * ? ** glob)")
    pats = ["**" if re.fullmatch(r"\*\*+", s) else s for s in pattern.split("/")]
    parts = text.split("/")

    def go(i: int, j: int) -> bool:
        if i == len(pats):
            return j == len(parts)
        if pats[i] == "**":
            # (The empty segment before an absolute path's first "/" is spanned too.)
            def spans(k: int) -> bool:
                return not parts[k].startswith(".") and (parts[k] != "" or k == 0)

            if i == len(pats) - 1:
                return j < len(parts) and all(spans(k) for k in range(j, len(parts)))
            k = j
            while True:
                if go(i + 1, k):
                    return True
                if k >= len(parts) or not spans(k):
                    return False
                k += 1
        if j >= len(parts):
            return False
        rx = _segment_regex(pats[i])
        seg = parts[j]
        if rx is None:
            ok = seg == pats[i]
        else:
            ok = rx.fullmatch(seg) is not None and (not seg.startswith(".")
                                                    or pats[i].startswith("."))
        return ok and go(i + 1, j + 1)

    return go(0, 0)


# Returns: (the forms pi tests a pattern against for ``path``: its path relative to ``base``, its
#   name, its absolute path, and for a SKILL.md its folder's three too, each as given).
def _forms(path: str, base: str) -> list[str]:
    forms = [_posix(os.path.relpath(path, base)), os.path.basename(path), _posix(path)]
    if os.path.basename(path) == "SKILL.md":
        parent = os.path.dirname(path)
        forms += [_posix(os.path.relpath(parent, base)), os.path.basename(parent), _posix(parent)]
    return forms


# Returns: Whether ``path`` matches any of ``patterns`` (pi's matchesAnyPattern).
def _matches_any(path: str, patterns: list[str], base: str) -> bool:
    forms = _forms(path, base)
    skill = os.path.basename(path) == "SKILL.md"
    for pat in patterns:
        pat = _posix(pat)
        if any(_minimatch(f, pat) for f in forms[:3]):
            return True
        if skill and any(_minimatch(f, pat) for f in forms[3:]):
            return True
    return False


# Returns: Whether ``path`` is named exactly by any of ``patterns`` (pi's matchesAnyExactPattern).
def _matches_exact(path: str, patterns: list[str], base: str) -> bool:
    if not patterns:
        return False
    forms = _forms(path, base)
    skill = os.path.basename(path) == "SKILL.md"
    for pat in patterns:
        pat = _posix(pat[2:] if pat.startswith(("./", ".\\")) else pat)
        if pat in (forms[0], forms[2]):
            return True
        if skill and pat in (forms[3], forms[5]):
            return True
    return False


# Returns: The paths of ``paths`` the patterns leave enabled (pi's applyPatterns: plain patterns
#   include, ! excludes, + force-includes exactly, - force-excludes exactly), in order.
def _apply_patterns(paths: list[str], patterns: list[str], base: str) -> list[str]:
    inc = [p for p in patterns if not p.startswith(("+", "-", "!"))]
    exc = [p[1:] for p in patterns if p.startswith("!")]
    fin = [p[1:] for p in patterns if p.startswith("+")]
    fex = [p[1:] for p in patterns if p.startswith("-")]
    result = [p for p in paths if _matches_any(p, inc, base)] if inc else list(paths)
    if exc:
        result = [p for p in result if not _matches_any(p, exc, base)]
    if fin:
        result += [p for p in paths if p not in result and _matches_exact(p, fin, base)]
    if fex:
        result = [p for p in result if not _matches_exact(p, fex, base)]
    return result


# Returns: ``path``'s kind as pi sees it through a link: "file", "dir" or "" (not either).
def _kind(path: str) -> str:
    try:
        return "dir" if os.path.isdir(path) else "file" if os.path.isfile(path) else ""
    except OSError:
        return ""


# Returns: The entries of ``d`` a walker takes up (not a dot name, not node_modules), sorted.
def _entries(d: str) -> list[str]:
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    return [n for n in names if not n.startswith(".") and n != "node_modules"]


# Returns: The "pi" manifest of the package.json at ``path`` as pi reads it (readPiManifest: each
#   field that is a list of strings), or None.
def _manifest(path: str) -> dict | None:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    pi = doc.get("pi") if isinstance(doc, dict) else None
    if not isinstance(pi, dict):
        return None
    return {k: pi[k] for k in TYPES
            if isinstance(pi.get(k), list) and all(isinstance(x, str) for x in pi[k])}


# Returns: The extension files of the folder ``d`` as pi's resolveExtensionEntries has them: its
#   package.json's pi.extensions that exist, else its index.ts or index.js, else None.
def _extension_entries(d: str) -> list[str] | None:
    manifest = _manifest(os.path.join(d, "package.json"))
    if manifest and manifest.get("extensions"):
        found = [os.path.normpath(os.path.join(d, e)) for e in manifest["extensions"]]
        found = [e for e in found if os.path.exists(e)]
        if found:
            return found
    for name in ("index.ts", "index.js"):
        if os.path.exists(os.path.join(d, name)):
            return [os.path.join(d, name)]
    return None


# Returns: The extensions of the folder ``d`` (pi's collectAutoExtensionEntries).
def _auto_extensions(d: str) -> list[str]:
    if not os.path.exists(d):
        return []
    own = _extension_entries(d)
    if own is not None:
        return own
    _no_ignore(d)
    out: list[str] = []
    for name in _entries(d):
        full = os.path.join(d, name)
        kind = _kind(full)
        if kind == "file" and name.endswith((".ts", ".js")):
            out.append(full)
        elif kind == "dir":
            out += _extension_entries(full) or []
    return out


# Returns: The skills of the folder ``d`` (pi's collectSkillEntries, "pi" mode): its SKILL.md
#   alone where it has one, else the .md files at the top and the skills of each folder in it.
def _skills(d: str, root: str | None = None) -> list[str]:
    if not os.path.exists(d):
        return []
    root = root or d
    _no_ignore(d)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    if "SKILL.md" in names and _kind(os.path.join(d, "SKILL.md")) == "file":
        return [os.path.join(d, "SKILL.md")]
    out: list[str] = []
    for name in [n for n in names if not n.startswith(".") and n != "node_modules"]:
        full = os.path.join(d, name)
        kind = _kind(full)
        if kind == "file" and name.endswith(".md") and d == root:
            out.append(full)
        elif kind == "dir":
            out += _skills(full, root)
    return out


# Returns: The files of the folder ``d`` whose name ends as ``suffixes`` say, at any depth (pi's
#   collectFiles).
def _files(d: str, suffixes: tuple[str, ...]) -> list[str]:
    if not os.path.exists(d):
        return []
    _no_ignore(d)
    out: list[str] = []
    for name in _entries(d):
        full = os.path.join(d, name)
        kind = _kind(full)
        if kind == "dir":
            out += _files(full, suffixes)
        elif kind == "file" and name.endswith(suffixes):
            out.append(full)
    return out


# Returns: The resources of type ``kind`` in the folder ``d`` (pi's collectResourceFiles).
def _collect(d: str, kind: str) -> list[str]:
    if kind == "skills":
        return _skills(d)
    if kind == "extensions":
        return _auto_extensions(d)
    return _files(d, FILE_PATTERNS[kind])


# Returns: The files the manifest ``entries`` of the package at ``root`` name (pi's
#   collectFilesFromManifestEntries).
def _manifest_files(entries: list[str], root: str, kind: str) -> list[str]:
    out: list[str] = []
    for entry in entries:
        if _override(entry):
            continue
        if _has_glob(entry):
            raise Unsupported(f"its manifest's glob entry {entry!r}")
        p = os.path.normpath(os.path.join(root, entry))
        if not os.path.exists(p):
            continue
        out += [p] if _kind(p) == "file" else _collect(p, kind) if _kind(p) == "dir" else []
    return out


# Returns: (the files of the package at ``root`` for ``kind`` its manifest names (those its own
#   ! + - patterns leave), else its folder of that name's): pi's collectManifestFiles.
def _manifest_all(root: str, kind: str) -> list[str]:
    manifest = _manifest(os.path.join(root, "package.json"))
    entries = (manifest or {}).get(kind)
    if entries:
        files = _manifest_files(entries, root, kind)
        patterns = [e for e in entries if _override(e)]
        return list(dict.fromkeys(_apply_patterns(files, patterns, root) if patterns else files))
    return list(dict.fromkeys(_collect(os.path.join(root, kind), kind)))


# Returns: The files of ``kind`` a package at ``root`` loads when its filter says nothing of
#   that kind (pi's collectDefaultResources).
def _default(root: str, kind: str) -> list[str]:
    manifest = _manifest(os.path.join(root, "package.json"))
    entries = (manifest or {}).get(kind)
    if entries is not None:
        files = _manifest_files(entries, root, kind)
        return list(dict.fromkeys(_apply_patterns(files, [e for e in entries if _override(e)],
                                                  root)))
    return list(dict.fromkeys(_collect(os.path.join(root, kind), kind)))


# Returns: (the pinned node, pi's dist/core/package-manager.js) of the pi whose
#   node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js ``command`` runs (its install
#   folder's node/bin/node, on Windows node\node.exe, as adapters/pi_adapter/runner.py runs it;
#   its path by either separator there), or None.
def pi_install(command: list[str] | None) -> tuple[str, str] | None:
    windows = sys.platform == "win32"
    for a in command or ():
        given = str(a).replace("\\", "/") if windows else str(a)
        if not given.endswith("/pi-coding-agent/dist/bundle/cli.js"):
            continue
        cli = Path(a)
        if len(cli.parents) <= 5:
            continue
        node = cli.parents[5] / "node" / ("node.exe" if windows else "bin/node")
        manager = cli.parents[1] / "core" / "package-manager.js"
        if node.is_file() and manager.is_file():
            return str(node), str(manager)
    return None


# Returns: What pi's own code (pi_filter.mjs) says the package folder ``root`` loads under
#   ``filt``, or None where it cannot be run or its answer is not of that shape.
def resolve_with_pi(root: str, filt: dict, pi: tuple[str, str]) -> dict[str, list[str]] | None:
    node, manager = pi
    env = {k: v for k, v in os.environ.items() if k != "NODE_OPTIONS"}
    try:
        done = subprocess.run([node, str(PI_SCRIPT), manager, root, json.dumps(filt)],
                              capture_output=True, timeout=PI_SECONDS, env=env, check=False)
        got = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not (isinstance(got, dict) and all(
            isinstance(got.get(k), list) and all(isinstance(f, str) for f in got[k])
            for k in TYPES)):
        return None
    return {k: list(got[k]) for k in TYPES}


# Returns: {"extensions": [file], "skills": [file], "prompts": [file], "themes": [file]}: the
#   files the package folder ``root`` loads under ``filt`` (its entry's keys), as pi's
#   settings give them: by pi's own code where ``command`` runs the pinned pi
#   (resolve_with_pi), else computed here. A source that is a file is its extension, as pi
#   takes it. Raises Unsupported (saying why) for what is not computed (see the head of this
#   file).
def resolve(root: str, filt: dict, command: list[str] | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {k: [] for k in TYPES}
    if os.path.isfile(root):
        out["extensions"] = [root]
        return out
    auto = filt.get("autoload")
    if auto is not None and not isinstance(auto, bool):
        raise Unsupported("an autoload that is not true or false")
    for kind in TYPES:
        pats = filt.get(kind)
        if pats is not None and not (isinstance(pats, list)
                                     and all(isinstance(x, str) for x in pats)):
            raise Unsupported(f"its {kind} filter (not a list of patterns)")
    pi = pi_install(command)
    if pi is not None:
        own = resolve_with_pi(root, {k: filt[k] for k in (*TYPES, "autoload") if k in filt}, pi)
        if own is not None:
            return own
    for kind in TYPES:
        pats = filt.get(kind)
        if auto is False:
            # (Only what its patterns name: each in turn, a later one over an earlier.)
            if not pats:
                continue
            all_files = _manifest_all(root, kind)
            state: dict[str, bool] = {}
            for pat in pats:
                target = pat[1:] if pat.startswith(("+", "-", "!")) else pat
                on = not pat.startswith(("-", "!"))
                exact = pat.startswith(("+", "-"))
                for f in all_files:
                    if (_matches_exact(f, [target], root) if exact
                            else _matches_any(f, [target], root)):
                        state[f] = on
            out[kind] = [f for f, on in state.items() if on]
        elif pats is None:
            out[kind] = _default(root, kind)
        elif not pats:
            out[kind] = []
        else:
            out[kind] = _apply_patterns(_manifest_all(root, kind), pats, root)
    return out
