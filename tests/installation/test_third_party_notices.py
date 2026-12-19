# tests/installation/test_third_party_notices.py
# Purpose: Checks that THIRD_PARTY_NOTICES.md keeps up with the catalog: every entry in
#   adapters/index.yaml and every pinned upstream source (the .haskap-upstream.json records in
#   catalog_upstream/, nonfree_upstream/ and system_upstream/) is named there, at the commit
#   its record pins, and every non-free entry with the publisher's terms (LicenseRef-...) its
#   manifest or record gives.
# Used by: pytest (scripts/run_tests.py collects it).
#
# An entry is named when its upstream repository (owner/name, any case) or its id appears.
# An id counts only as a whole token, case and all ("rea" in "already" or "Rea" does not,
# nor "aide" in "aide_adapter"), so generic words in prose never stand in for an entry. Where
# several entries or sources share one repository (an entry and the non-free parts of it kept
# apart: Scientific Skills and its rowan, what-if-oracle and deepspot-m), the repository names
# none of them: each must appear by its id. A record's commit must appear (its first 8
# characters, as the notices abbreviate some); a vendor terms record, which has no commit, must
# appear by the sha256 of the terms it pins.

from __future__ import annotations

import contextlib
import json
import re
import subprocess
from pathlib import Path

import yaml

from harness.entries import upstream

ROOT = Path(__file__).resolve().parents[2]
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"


# Returns the text of THIRD_PARTY_NOTICES.md.
def _notices() -> str:
    return NOTICES.read_text(encoding="utf-8")


# Returns: "owner/name" of a repository URL, lower-cased, without ".git" or a trailing slash;
# "" when the URL is not a repository on a forge (a vendor's terms page).
def _slug(repo: str) -> str:
    m = re.match(r"https?://(?:www\.)?(github\.com|gitlab\.com|codeberg\.org)/([^/]+)/([^/]+?)"
                 r"(?:\.git)?/?$", (repo or "").strip())
    return f"{m.group(2)}/{m.group(3)}".lower() if m else ""


# Returns: every pinned upstream source as (folder, id, record), from the records in the
# checkout's catalog_upstream/, nonfree_upstream/ and system_upstream/ that ship: the ones git
# tracks. A folder left on disk by an entry that has since left the catalog (its record no
# longer tracked) is not shipped and needs no notice. Outside a git checkout (a release
# archive), every record on disk is what ships.
def _records() -> list[tuple[str, str, dict]]:
    tracked = None
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        done = subprocess.run(["git", "ls-files", "-z", "--", *[f"{f}/*/{upstream.RECORD}" for f in upstream.FOLDERS]],
                              cwd=ROOT, capture_output=True, timeout=30, check=True)
        tracked = {Path(x) for x in done.stdout.decode().split("\0") if x}
    found = []
    for folder in upstream.FOLDERS:
        # Each source, and each non-free part of a free entry (nonfree_upstream/<entry>/<part>:
        # named by its part's folder, as the notices name it).
        for path in sorted([*(ROOT / folder).glob(f"*/{upstream.RECORD}"),
                            *(ROOT / folder).glob(f"*/*/{upstream.RECORD}")]):
            if tracked is not None and path.relative_to(ROOT) not in tracked:
                continue
            found.append((folder, path.parent.name, json.loads(path.read_text(encoding="utf-8"))))
    return found


# Returns: the ids adapters/index.yaml lists.
def _index() -> list[str]:
    return list(yaml.safe_load((ROOT / "adapters/index.yaml").read_text(encoding="utf-8"))["entries"])


# Returns: the manifest of the catalog entry ``entry_id``.
def _manifest(entry_id: str) -> dict:
    path = ROOT / "adapters" / f"{entry_id.replace('-', '_')}_adapter" / "manifest.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# Returns: {id: repository URL} for every catalog entry and pinned source, the record's
# repository where there is one, else the manifest's.
def _subjects() -> dict[str, str]:
    subjects = {i: (_manifest(i).get("upstream") or {}).get("repo") or "" for i in _index()}
    for _folder, ident, record in _records():
        subjects[ident] = record.get("repo") or subjects.get(ident, "")
    return subjects


# Returns: True when ``ident`` appears in ``text`` as a whole token: not inside a longer id,
# word or path segment (letters, digits, "-" and "_" on either side end it), case and all.
def _has_id(text: str, ident: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_-]){re.escape(ident)}(?![A-Za-z0-9_-])", text) is not None


# Returns: the ids THIRD_PARTY_NOTICES.md does not name, by the rule in the header.
def _unnamed(text: str, subjects: dict[str, str]) -> list[str]:
    by_slug: dict[str, set[str]] = {}
    for ident, repo in subjects.items():
        if _slug(repo):
            by_slug.setdefault(_slug(repo), set()).add(ident)
    lowered = text.lower()
    missing = []
    for ident, repo in sorted(subjects.items()):
        slug = _slug(repo)
        by_repo = bool(slug) and len(by_slug[slug]) == 1 and slug in lowered
        if not (by_repo or _has_id(text, ident)):
            missing.append(f"{ident} ({slug or repo or 'no repository'})")
    return missing


# Checks the matching rule itself: an id is a whole, case-exact token; a repository names an
# entry only when no other entry shares it.
def test_the_matching_rule_ignores_generic_words_and_shared_repositories():
    text = ("Already done. Community. See adapters/aide_adapter and Rea. "
            "acme/work-plugins (part: acme-legal). "
            "catalog_upstream/vale and WecoAI/AideML.")
    subjects = {
        "rea": "https://github.com/morluto/rea",
        "unity": "https://github.com/Unity-Technologies/UnityCsReference",
        "aide": "https://github.com/WecoAI/aideml",
        "vale": "https://github.com/vale-cli/vale",
        "acme-legal": "https://github.com/acme/work-plugins",
        "acme-data": "https://github.com/acme/work-plugins.git",
        "android-sdk": "https://dl.google.com/android/repository/repository2-3.xml",
    }
    assert _unnamed(text, subjects) == [
        "acme-data (acme/work-plugins)",
        "android-sdk (https://dl.google.com/android/repository/repository2-3.xml)",
        "rea (morluto/rea)",
        "unity (unity-technologies/unitycsreference)",
    ]


# Checks that every entry in adapters/index.yaml, and every source with a pin record (the
# catalog's, the non-free area's and Haskap's own in system_upstream/), is named in the notices.
def test_every_catalog_entry_and_pinned_source_is_named_in_the_notices():
    subjects = _subjects()
    assert set(_index()) <= set(subjects) and len(subjects) > len(_index())
    missing = _unnamed(_notices(), subjects)
    assert not missing, ("THIRD_PARTY_NOTICES.md does not name these entries or sources (by "
                         "their upstream repository or id): " + ", ".join(missing))


# Checks that the notices give every record's commit (or a vendor terms record's terms
# sha256), so a pin that moves without its notice is found.
def test_every_pinned_commit_is_in_the_notices():
    text = _notices()
    stale = []
    for folder, ident, record in _records():
        if record.get("kind") == upstream.VENDOR_TERMS:
            want = (record.get("terms") or {}).get("sha256") or ""
        else:
            want = (record.get("commit") or "")[:8]
        if not want or want not in text:
            stale.append(f"{folder}/{ident} ({want or 'no commit in its record'})")
    assert not stale, ("THIRD_PARTY_NOTICES.md does not give the pinned commit (or terms "
                       "sha256) of: " + ", ".join(stale))


# Checks that every publisher's terms an entry is used under (a LicenseRef-... licence in its
# manifest or record) is named in the notices word for word.
def test_every_publishers_terms_are_named_in_the_notices():
    text = _notices()
    refs = {(_manifest(i).get("upstream") or {}).get("licence") or "" for i in _index()}
    refs |= {record.get("licence") or "" for _f, _i, record in _records()}
    missing = sorted(r for r in refs if r.startswith("LicenseRef-") and r not in text)
    assert not missing, "THIRD_PARTY_NOTICES.md does not name: " + ", ".join(missing)
