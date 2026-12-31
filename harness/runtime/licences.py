# harness/runtime/licences.py
# Purpose: Checks installed tools against the declared upstream-component licence policy
#   (config/licences.yaml).
# Used by: harness.documents.install, harness.voice.install, harness.local_llm.install and
#   harness.local_llm.catalogue.
#
# The policy permits permissive components, plus unmodified upstream weak-copyleft,
# font and runtime-exception components used as separate or dynamically linked libraries.
# Plain strong copyleft and unknown licences remain blocked. Licence texts stay installed;
# write_notices lists every distribution and its retained text files.

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import yaml

from harness.platform import native

POLICY_FILE = "config/licences.yaml"
_RUST = native.part("licences")


@lru_cache(maxsize=1)
def policy() -> dict:
    from harness.paths import harness_root

    raw = yaml.safe_load((harness_root() / POLICY_FILE).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"{POLICY_FILE} does not declare a licence policy")
    return raw


# Checks an installed tools folder without executing any of its files.
# Inputs: home is the folder; viewer_licences maps each installed viewer package to its declaration.
# Returns: One exact problem per disallowed item ([] when every item satisfies the policy).
def scan(home: Path, viewer_licences: dict | None = None) -> list[str]:
    viewer = [(name, str(licence)) for name, licence in sorted((viewer_licences or {}).items())]
    return _RUST.scan(home, viewer, policy())


# Writes the installed distributions and every retained licence/notice text as JSON.
# The wheel/viewer files remain the canonical texts; this index makes them auditable.
def write_notices(home: Path, viewer_licences: dict | None = None) -> Path:
    home = Path(home)
    components = [{"name": name, "licences": sorted(ids), "texts": texts}
                  for name, ids, texts in _RUST.components(home, policy())]
    for name, licence in sorted((viewer_licences or {}).items()):
        components.append({"name": name, "licences": sorted(_RUST.identifiers(str(licence))),
                           "texts": _RUST.texts(home, home / "licences" / "viewer" / name)})
    target = home / "licences" / "notices.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"format": 1, "policy": POLICY_FILE, "components": components},
                                 indent=1) + "\n", encoding="utf-8")
    return target
