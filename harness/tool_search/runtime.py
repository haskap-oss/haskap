# harness/tool_search/runtime.py
# Purpose: Finds the installed search model of tool search (its runtime and model files) and says whether it is ready.
# Used by: harness.tool_search.install, harness.tool_search.worker, harness.haskap_agents.tool_search,
#   harness.install (the setup component), tests/tool_search/.
#
# config/toolchains.yaml pins tool search (section tool_search): the runtime's wheels by sha256
# in config/tool_search/requirements.txt, and each model file by its Hugging Face URL at a
# fixed revision, its size and its sha256, with the licence file of the model's base model.
# harness.tool_search.install puts them into install_root()/tool-search-<digest>/ (engine/,
# model/), where digest covers the section, the requirement file, the self-check file and the
# licence policy, so any change of a pin makes a new folder. A folder counts only when its
# .haskap-sha256 marker equals the digest (the installer writes it last, after checking every
# file's sha256 and a confined self-check of the model). Nothing here updates itself.

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from harness.runtime import toolchains
from harness.ui.words import tr

PREFIX = "tool-search-"
# Changes when the installed folder's layout changes (a new folder then).
LAYOUT = 1
INFO = "runtime.json"
ENGINE = "engine"
MODEL = "model"
LICENCE = "LICENSE"
INSTALL_HINT = "./setup.sh install tool-search"
# The model files the worker reads, by their names in the pin.
PARTS = ("config", "weights", "tokenizer", "prompts", "pooling", "card")


# One installed tool-search folder: the runtime's import folder and the model folder.
@dataclass(frozen=True)
class Runtime:
    home: Path
    engine: Path
    model: Path
    revision: str
    query_prompt: str
    name: str = "Qwen3-Embedding-0.6B"


# Returns: The tool_search section of config/toolchains.yaml ({} when none).
def declared() -> dict:
    return toolchains.declared_one("tool_search")


# Returns: The sha256 hex digest of the pins: the section, LAYOUT and the files it names (the
#   requirement file, the self-check and the licence policy; an unreadable one counts as empty).
def digest(decl: dict | None = None) -> str:
    from harness.paths import harness_root

    decl = declared() if decl is None else decl
    h = hashlib.sha256(json.dumps({"layout": LAYOUT, "tool_search": decl},
                                  sort_keys=True).encode())
    for rel in (decl.get("requirements"), decl.get("check"), decl.get("licence_policy")):
        try:
            h.update((harness_root() / str(rel or "")).read_bytes())
        except OSError:
            h.update(b"")
    return h.hexdigest()


# Returns: The folder the declared tool search is installed in: install_root()/tool-search-<12>.
def home_dir(decl: dict | None = None) -> Path:
    return toolchains.install_root() / f"{PREFIX}{digest(decl)[:12]}"


# Returns: The folders of earlier pins of tool search (tool-search-<12 hex> other than
#   home_dir()) that Haskap installed (they carry its marker), while the declared one is
#   installed: each holds its own PyTorch and model, about 2 GB, and nothing reads it any more.
def superseded() -> list[Path]:
    if find() is None:
        return []
    root, now = toolchains.install_root(), home_dir()
    return [h for h in sorted(root.glob(PREFIX + "*"))
            if re.fullmatch(re.escape(PREFIX) + r"[0-9a-f]{12}", h.name) and h != now
            and h.is_dir() and not h.is_symlink() and _marker(h)]


# Returns: The download URL of path in Hugging Face repository source at revision.
def file_url(source: str, revision: str, path: str) -> str:
    return f"{str(source).rstrip('/')}/resolve/{revision}/{path}"


# Returns: The digest in a folder's marker (stripped), or "" when unreadable.
def _marker(home: Path) -> str:
    try:
        return (home / toolchains.MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# Returns: The installed tool search of the declared pins, or None (files only; nothing runs).
def find() -> Runtime | None:
    decl = declared()
    model = decl.get("model") or {}
    if not decl or toolchains.unavailable(decl) or not model.get("revision"):
        return None
    home = home_dir(decl)
    if _marker(home) != digest(decl) or not (home / ENGINE).is_dir():
        return None
    return Runtime(home=home, engine=home / ENGINE, model=home / MODEL,
                   revision=str(model["revision"]), query_prompt=str(model.get("query_prompt") or ""),
                   name=str(model.get("name") or "the pinned model"))


# Says whether the search model can be used here (files only; the installer ran its self-check).
# Returns: {"state": "ready"|"not_installed"|"unavailable", "detail", "fix", "home", "model"}.
def preflight() -> dict:
    decl = declared()
    if not decl:
        return {"state": "unavailable", "detail": tr("This Haskap pins no search model."),
                "fix": "", "home": "", "model": ""}
    if toolchains.unavailable(decl):
        return {"state": "unavailable", "detail": tr("Tool search uses keyword matching: {why}.",
                                                     why=toolchains.unavailable(decl)),
                "fix": "", "home": "", "model": ""}
    rt = find()
    if rt is None:
        return {"state": "not_installed",
                "detail": tr("The search model is not installed, so tool search uses keyword "
                             "matching. Run {command} to install it (about 2 GB; nothing is "
                             "sent anywhere when Haskap searches).", command=INSTALL_HINT),
                "fix": INSTALL_HINT, "home": str(home_dir(decl)), "model": ""}
    return {"state": "ready", "detail": tr("Tool search: ready."), "fix": "", "home": str(rt.home),
            "model": rt.name}


# Returns: The sha256 hex digest of a file, read in 1 MiB blocks.
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()
