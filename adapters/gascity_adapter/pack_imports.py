# adapters/gascity_adapter/pack_imports.py
# Purpose: Finds the packs a project's own Gas City pack imports (its [imports.<name>] tables:
#   docs/reference/specs/pack-spec.md 1.2.3), on Haskap's side, before the city starts: the
#   sandbox itself reaches no git host. A source is read as Gas City reads one
#   (internal/remotesource/remotesource.go): a folder beside the pack, a git repository with an
#   optional //folder and #ref, or a GitHub tree URL. A repository's version is chosen as Gas City
#   chooses it (internal/packman/resolve.go: "sha:<commit>", or the highest tag its constraint
#   takes, and without any tag the branch its URL names or the default one) the first time, and
#   pinned then: its commit and the sha256 of its whole tree are kept in Haskap's data
#   (gascity-packs/pins.json), and every later run uses that commit. It is fetched
#   over https, from public addresses alone, with none of the person's git settings or sign-ins, by
#   the same code that fetches a Copilot CLI marketplace (adapters/copilot_cli_adapter/plugins.py).
# Used by: adapters/gascity_adapter/own_pack.py; tests/entries/test_gascity_own_pack.py.

from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path
from typing import NamedTuple

from adapters._shared.injail.copilot_plugins import Withheld, inside, pin_key
from harness.runtime import file_lock

# The packs every city Haskap makes has already (`gc init`'s Gastown template: Gastown and the
# core, bd and dolt packs it stands on), by repository and folder
# (internal/builtinpacks/registry.go). Gas City's planning pack (gascity) is in its program too,
# but not in that city: it is fetched as any other.
BUNDLED = {"gascity": ("internal/bootstrap/packs/core", "examples/bd", "examples/bd/dolt",
                       "examples/dolt", "examples/gastown/packs/gastown"),
           "gascity-packs": ("gastown",)}
_HOME = re.compile(r"https://github\.com/gastownhall/(gascity|gascity-packs)(?:\.git)?")
_SHA = re.compile(r"[0-9a-f]{40}")


# A pack's source: the repository's address ("" for a folder beside the pack), the pack's folder
# in it, and the branch, tag or commit named.
class Source(NamedTuple):
    url: str
    folder: str
    ref: str


# Returns: ``source`` read as Gas City reads one.
def read_source(source: str) -> Source:
    text = source.strip()
    bare, _hash, ref = text.rpartition("#") if "#" in text else (text, "", "")
    if m := re.match(r"^(?:https?://)?github\.com/([^/]+)/([^/]+)/(?:tree|blob)/([^/]+)/?(.*)$", bare):
        folder = re.sub(r"(^|/)pack\.toml$", "", m.group(4).strip("/"))
        return Source(f"https://github.com/{m.group(1)}/{m.group(2)}", folder, ref or m.group(3))
    if not re.match(r"^(git@|ssh://|https?://|file://|github\.com/)", bare):
        return Source("", bare, "")
    start = bare.find("://") + 3 if "://" in bare else 0
    at = bare.find("//", start)
    url, folder = (bare[:at], bare[at + 2:]) if at >= 0 else (bare, "")
    if url.startswith("github.com/"):
        url = "https://" + url
    return Source(url.rstrip("/"), folder.strip("/"), ref)


# Returns: Whether ``source`` is a pack the city has already.
def is_bundled(source: Source) -> bool:
    home = _HOME.fullmatch(source.url)
    return bool(home) and source.folder in BUNDLED[home.group(1)]


# Returns: ``text`` as (major, minor, patch), or None when it is no version Gas City takes.
def _version(text: str) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None


# Returns: Whether ``version`` meets every part of ``constraint`` ("^1.2", "~1.2", ">=1,<2", "1.4").
def meets(version: tuple[int, int, int], constraint: str) -> bool:
    for part in (p.strip() for p in constraint.split(",")):
        if not part:
            continue
        op, rest = re.match(r"(\^|~|>=|<=|>|<|)(.*)$", part, re.DOTALL).groups()
        base = _version(rest)
        if base is None:
            return False
        above = {"^": (base[0] + 1, 0, 0) if base[0] else (0, base[1] + 1, 0),
                 "~": (base[0], base[1] + 1, 0)}
        if not {"^": version >= base and version < above["^"],
                "~": version >= base and version < above["~"],
                ">=": version >= base, "<=": version <= base, ">": version > base,
                "<": version < base, "": version == base}[op]:
            return False
    return True


# Returns: The commit of the highest version tag of the repository at ``url`` that meets
#   ``constraint``; for "" (no version named) in a repository without version tags, the commit of
#   ``ref`` ("" for its default branch), as `gc import add` takes one.
# Errors: Withheld when there is none.
def chosen(url: str, constraint: str, ref: str) -> str:
    from adapters.copilot_cli_adapter import plugins

    found: dict[tuple[int, int, int], str] = {}
    # (An annotated tag is listed twice; its second line, ^{}, is the commit.)
    for line in plugins._git(["ls-remote", "--tags", "--", url]).splitlines():
        sha, _tab, tag = line.partition("\t")
        name = tag.removeprefix("refs/tags/").removesuffix("^{}").removeprefix("v")
        if (v := _version(name)) and meets(v, constraint):
            found[v] = sha
    if found:
        return found[max(found)]
    if constraint:
        raise Withheld(f"{url} has no version tag that meets {constraint!r}")
    return plugins.resolve(url, ref)


# Returns: Haskap's file of pins and its folder of fetched trees.
def store() -> tuple[Path, Path]:
    from harness import paths

    return (paths.data_dir() / "gascity-packs" / "pins.json",
            paths.cache_dir() / "gascity-packs" / "trees")


# Holds Haskap's file of pins for one run at a time (two may start at once).
@contextlib.contextmanager
def _held(pins: Path):
    pins.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(pins.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | file_lock.NOFOLLOW, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)


# Returns: The pins in the file ``pins``.
# Errors: Withheld when it cannot be read: what was pinned is never chosen anew in silence.
def _known(pins: Path) -> dict:
    try:
        known = json.loads(pins.read_text(encoding="utf-8")) if pins.exists() else {}
    except (OSError, ValueError):
        known = None
    if not isinstance(known, dict):
        raise Withheld(f"Haskap's record of the versions it keeps to ({pins}) cannot be read; "
                       "remove it to have them chosen again")
    return known


# Returns: The repository's whole tree and the folder of the pack at ``source`` in it, its
#   ``version`` chosen and pinned on its first use, and what it is, in words.
# Errors: Withheld when it cannot be fetched, or is not what was pinned.
def fetched(source: Source, version: str) -> tuple[Path, Path, str]:
    from adapters.copilot_cli_adapter import plugins

    pins, trees = store()
    want = {"source": "git", "url": source.url}
    if version.startswith("sha:"):
        want["sha"] = version[4:]
        if not want["sha"]:
            raise Withheld("its version names no commit after sha:")
    elif _SHA.fullmatch(source.ref):
        want["sha"] = source.ref
    plugins.repository(want)       # (Refused before anything is asked of it.)
    with _held(pins):
        known = _known(pins)
        if "sha" not in want:
            name = f"version {version or 'any'}" + (f" or {source.ref}" if source.ref else "")
            # (`pinned` keeps a ref under its name: the commit its tag has now is said once.)
            if pin_key(source.url, name, "") not in known:
                commit = chosen(source.url, version, source.ref)
                plugins.pinned({**want, "sha": commit}, pins, trees)
                known = _known(pins)
                known[pin_key(source.url, name, "")] = known[pin_key(source.url, "", commit)]
                new = pins.with_suffix(".new")
                new.write_text(json.dumps(known, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                file_lock.replace(new, pins)
            want["ref"] = name
        tree, commit, _new = plugins.pinned(want, pins, trees)
    return tree, inside(tree, source.folder or "."), f"{source.url} at {commit[:12]}"
