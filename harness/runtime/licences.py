# harness/runtime/licences.py
# Purpose: Checks installed CAD/document tools against the declared upstream-component licence policy.
# Used by: harness.cad.install, harness.documents.install and tests/cad/test_cad_runtime.py.
#   Also harness.voice.install.
#   Moved from harness.cad.licences, kept there as a re-export of this module for the old
#   system until it is deleted.
#
# The policy permits permissive components, plus unmodified upstream weak-copyleft,
# font and runtime-exception components used as separate or dynamically linked libraries.
# Plain strong copyleft and unknown licences remain blocked. Licence texts stay installed;
# write_notices lists every distribution and its retained text files.

from __future__ import annotations

import fnmatch
import json
import re
import struct
from functools import lru_cache
from pathlib import Path

import yaml

POLICY_FILE = "config/cad/licences.yaml"
FONT_SUFFIXES = (".ttf", ".otf", ".woff", ".woff2", ".ttc")


@lru_cache(maxsize=1)
def policy() -> dict:
    from harness.paths import harness_root

    raw = yaml.safe_load((harness_root() / POLICY_FILE).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"{POLICY_FILE} does not declare a licence policy")
    return raw


def _bad_identifiers(ids: set[str], declared_policy: dict) -> set[str]:
    allowed = set(declared_policy.get("permissive") or ())
    allowed |= set(declared_policy.get("upstream_separate") or ())
    allowed |= set(declared_policy.get("exceptions") or ())
    strong = declared_policy.get("strong_with_exception") or {}
    bad = set()
    for identifier in ids:
        required = strong.get(identifier)
        if identifier not in allowed and not (required and ids.intersection(required)):
            bad.add(identifier)
    return bad


def forbidden_library(name: str) -> bool:
    declared_policy = policy()
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in declared_policy.get("native_allow") or ()):
        return False
    lowered = name.lower()
    return any(fnmatch.fnmatch(lowered, pattern.lower())
               for pattern in declared_policy.get("native_block") or ())


# Returns: The SPDX identifiers of a licence expression (operators and brackets removed).
def identifiers(expression: str) -> set[str]:
    return {token for token in re.split(r"[\s()]+", expression or "")
            if token and token.upper() not in ("AND", "OR", "WITH")}


# Returns: The licence identifiers a METADATA text declares: License-Expression, else the
# licence classifiers, else its License field. Policy aliases normalize common classifier names.
def declared(metadata: str) -> set[str]:
    aliases = policy().get("aliases") or {}
    expr = re.search(r"^License-Expression:\s*(.+)$", metadata, re.MULTILINE)
    if expr:
        return identifiers(expr.group(1).strip())
    found = {aliases.get(match.group(1).strip(), match.group(1).strip())
             for match in re.finditer(r"^Classifier: License :: OSI Approved :: (.+)$", metadata,
                                      re.MULTILINE)}
    if found:
        return found
    field = re.search(r"^License:\s*(.+)$", metadata, re.MULTILINE)
    first = field.group(1).strip() if field else ""
    return identifiers(aliases.get(first, first)) if first else set()


def _text_identifiers(text: str, declared_policy: dict) -> set[str]:
    folded = text.casefold()
    return {identifier for identifier, markers in (declared_policy.get("text_identifiers") or {}).items()
            if all(marker.casefold() in folded for marker in markers)}


def _distribution(dist: Path, declared_policy: dict) -> tuple[set[str], list[Path]]:
    metadata = (dist / "METADATA").read_text(errors="replace")
    ids = declared(metadata)
    files = sorted(path for path in dist.rglob("*") if path.is_file() and path.name != "RECORD")
    if not ids:
        for path in files:
            if path.name != "METADATA":
                ids |= _text_identifiers(path.read_text(errors="replace"), declared_policy)
    return ids, files


def _text_problem(path: Path, text: str, declared_policy: dict) -> str:
    folded = text.casefold()
    if re.search(r"^\s*gnu affero general public license\s*$", folded, re.MULTILINE):
        return f"{path} holds a GNU AFFERO GENERAL PUBLIC LICENSE text"
    exceptions = [marker.casefold() for marker in declared_policy.get("text_exceptions") or ()]
    plain_gpl = re.search(r"^\s*gnu general public license\s*$", folded, re.MULTILINE)
    if plain_gpl and not any(marker in folded for marker in exceptions):
        return f"{path} holds a GNU GENERAL PUBLIC LICENSE text without a permitted exception"
    return ""


# Checks an installed tools folder without executing any of its files.
# Inputs: home is the folder; viewer_licences maps each installed viewer package to its declaration.
# Returns: One exact problem per disallowed item ([] when every item satisfies the policy).
def scan(home: Path, viewer_licences: dict | None = None) -> list[str]:
    home = Path(home)
    declared_policy = policy()
    problems: list[str] = []
    for dist in sorted(home.rglob("*.dist-info")):
        try:
            ids, files = _distribution(dist, declared_policy)
        except OSError:
            problems.append(f"{dist.name} has no readable METADATA")
            continue
        bad = _bad_identifiers(ids, declared_policy)
        if not ids or bad:
            problems.append(f"{dist.name} declares the licence {', '.join(sorted(bad)) or 'none'}, "
                            "which is outside the declared policy")
        for path in files:
            if path.name == "METADATA":
                continue
            problem = _text_problem(path.relative_to(home), path.read_text(errors="replace"), declared_policy)
            if problem:
                problems.append(problem)
    for path in home.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        name = path.name.split(".so")[0] if ".so" in path.name else path.name
        if forbidden_library(name) and (".so" in path.name or path.suffix in (".a", "")):
            problems.append(f"{path.relative_to(home)} is a native library outside the declared policy")
        if ".so" in path.name or path.suffix == "" or path.suffix == ".node":
            for library in needed(path) or ():
                if forbidden_library(library.split(".so")[0]):
                    problems.append(f"{path.relative_to(home)} needs {library}, "
                                    "which is outside the declared policy")
    for name, licence in sorted((viewer_licences or {}).items()):
        ids = identifiers(str(licence))
        bad = _bad_identifiers(ids, declared_policy)
        if not ids or bad:
            problems.append(f"the viewer package {name} declares the licence "
                            f"{', '.join(sorted(bad)) or 'none'}, which is outside the declared policy")
    return problems


# Writes the installed distributions and every retained licence/notice text as JSON.
# The wheel/viewer files remain the canonical texts; this index makes them auditable.
def write_notices(home: Path, viewer_licences: dict | None = None) -> Path:
    home = Path(home)
    declared_policy = policy()
    components = []
    for dist in sorted(home.rglob("*.dist-info")):
        ids, files = _distribution(dist, declared_policy)
        components.append({"name": dist.name.removesuffix(".dist-info"),
                           "licences": sorted(ids),
                           "texts": [path.relative_to(home).as_posix() for path in files]})
    for name, licence in sorted((viewer_licences or {}).items()):
        folder = home / "licences" / "viewer" / name
        components.append({"name": name, "licences": sorted(identifiers(str(licence))),
                           "texts": [path.relative_to(home).as_posix()
                                     for path in sorted(folder.rglob("*")) if path.is_file()]})
    target = home / "licences" / "notices.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"format": 1, "policy": POLICY_FILE, "components": components},
                                 indent=1) + "\n")
    return target


# Returns: The libraries an ELF file needs (DT_NEEDED), or None when it is not a 64-bit
# little-endian ELF file (other architectures are not checked by this x86-64 toolchain audit).
def needed(path: Path) -> list[str] | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return None
    try:
        shoff, = struct.unpack_from("<Q", data, 0x28)
        shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
        sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize)
                    for i in range(shnum)]
        out: list[str] = []
        for section in sections:
            if section[1] != 6:
                continue
            strings = sections[section[6]]
            for offset in range(section[4], section[4] + section[5], 16):
                tag, value = struct.unpack_from("<qQ", data, offset)
                if tag == 0:
                    break
                if tag == 1:
                    start = strings[4] + value
                    out.append(data[start:data.index(b"\0", start)].decode("utf-8", "replace"))
        return out
    except (struct.error, IndexError, ValueError):
        return []
