# harness/entries/optional_terms.py
# Purpose: The person's answer, kept once, about an optional data set of an entry that waits for
#   their yes before it is fetched (install.optional_data with first_use, under terms of its own
#   or larger than run.FIRST_USE_ASK_BYTES: godogen_assets, which has no licence; Qwen-Image-2.1
#   under the Qwen Research License; marker's surya models under CC BY-NC-SA): "on" (fetched by
#   the next run that can use it), "off" (never fetched, never asked about on a run again), or
#   "asked" (asked once on a run's page, not answered there: treated as off until the person
#   answers in its Setup). The record keeps who answered, when, where (Setup or a run) and the
#   sha256 of the terms they answered, so terms that change are asked about again, as a new
#   text; a run's question still open is kept with it, so a later run can take its answer. Kept
#   in the entry's state (state_dir/entry-licences/<id>.optional.<set>.json, private to the
#   person), beside the licences harness.entries.licence_accept records.
# Used by: harness.entries.run (_pack_first_use), harness.entries.setup (its Setup's optional
#   downloads), harness.ui.entry_setup_routes (Turn on, Turn off),
#   tests/entries/test_optional_terms.py.

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path

from harness import paths
from harness.entries import licence_accept
from harness.entries.refusals import EntryRefused

ANSWERS = ("on", "off", "asked")


# Returns: Whether optional data set ``d`` waits for the person's yes before it is fetched (its
#   own terms, or its size above ``ask_bytes``).
def needs_yes(d, ask_bytes: int) -> bool:
    return bool(d.first_use) and (bool(d.terms) or sum(f.size or 0 for f in d.files) > ask_bytes)


# Returns: The sha256 of what the person answers about set ``d``: its terms and what it is.
def text_sha(d) -> str:
    return hashlib.sha256(json.dumps({"why": d.why, "terms": d.terms}, sort_keys=True)
                          .encode()).hexdigest()


# Returns: The file the answer about set ``name`` of entry ``entry_id`` is recorded in.
def record_path(entry_id: str, name: str) -> Path:
    return paths.state_dir() / licence_accept.FOLDER / f"{entry_id}.optional.{name}.json"


# Returns: The record of the person's answer about ``entry``'s set ``name`` ({"answer", "sha256",
#   "by", "at", "where", and "run_dir"/"question" while a run's question is open}), whatever
#   text it was for, or None.
def record(entry, name: str) -> dict | None:
    try:
        doc = json.loads(record_path(entry.id, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("answer") in ANSWERS else None


# Returns: The person's answer about ``entry``'s set ``name`` for its text now ("on", "off",
#   "asked"), or "" when there is none (never asked, or its terms changed since).
def answer(entry, name: str) -> str:
    d = entry.manifest.install.optional_data[name]
    got = record(entry, name)
    return got["answer"] if got is not None and got.get("sha256") == text_sha(d) else ""


# Records the person's answer ``ans`` about ``entry``'s set ``name`` (its text now), ``where``
# they gave it ("setup", "run"), ``who`` (this computer's account name when not given), with
# ``more`` (a run's open question). Returns: The record written.
# Errors: ValueError for a set it does not have or an answer that is not one of ANSWERS.
def decide(entry, name: str, ans: str, *, where: str = "setup", who: str = "",
           more: dict | None = None) -> dict:
    sets = entry.manifest.install.optional_data
    if name not in sets or ans not in ANSWERS:
        raise EntryRefused("{name} has no optional download “{set}” to answer “{answer}” for",
                           name=entry.manifest.name, set=name, answer=ans)
    doc = {"entry": entry.id, "set": name, "answer": ans, "sha256": text_sha(sets[name]),
           "where": where, "by": who or licence_accept._account_name(),
           "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), **(more or {})}
    path = record_path(entry.id, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return doc


# Returns: What ``entry``'s Setup shows of its optional downloads that wait for a yes, for the
#   platform it runs as here (its Linux VM's where it runs there: vm_session.run_platform), in
#   order:
#   [{"set", "why", "terms", "sha256", "bytes", "gpu", "answer" ("on", "off", "asked" or ""),
#   "changed" (an earlier text was answered), "by", "at", "where", "here" (fetched)}].
def status(entry, ask_bytes: int) -> list[dict]:
    from harness.entries import install
    from harness.machines import vm_session

    out = []
    where = vm_session.run_platform(entry.manifest)
    for name, d in sorted(entry.manifest.install.optional_data.items()):
        if not needs_yes(d, ask_bytes) or not install.for_here(d, where):
            continue
        got = record(entry, name) or {}
        ans = answer(entry, name)
        out.append({"set": name, "why": d.why, "terms": d.terms, "sha256": text_sha(d),
                    "bytes": sum(f.size or 0 for f in d.files), "gpu": d.gpu, "answer": ans,
                    "changed": bool(got) and not ans,
                    "by": str(got.get("by") or "") if ans else "",
                    "at": str(got.get("at") or "") if ans else "",
                    "where": str(got.get("where") or "") if ans else "",
                    "here": install.optional_ready(entry, name) is not None})
    return out
