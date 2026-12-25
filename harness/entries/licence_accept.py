# harness/entries/licence_accept.py
# Purpose: A licence the person must accept before an entry is installed (manifest install.accept:
#   Google's Android SDK licence agreement, which Google's own sdkmanager makes everyone accept
#   first): its text, read from the entry's pinned source and checked against the sha256 the
#   manifest pins; whether it is accepted; and the record of who accepted it, when, and the hash
#   of exactly the text they accepted, kept in the entry's state (state_dir/entry-licences/<id>
#   .json, private to the person). Installing is refused until the pinned text is accepted, and
#   a licence that changes (a new pin with another hash) is asked again, as a new text.
#   Using the entry from another one (Game Dev Skills using the Android SDK) asks the same.
# Used by: harness.entries.install (refuses an install), harness.entries.setup (the entry's
#   Setup shows it, before and after it is installed), harness.ui.entry_setup_routes (Accept),
#   harness.machines.vm_session (what the person accepted holds in this computer's Linux VM too),
#   harness.entries.broker (a companion entry is used only once accepted),
#   tests/entries/test_licence_accept.py.

from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import json
import os
from pathlib import Path

from harness import paths
from harness.ui.words import Said

FOLDER = "entry-licences"


# (Kept as its saying: str() its English, the Setup page shows it in the person's language.)
class NotAccepted(Said, ValueError):
    pass


# Returns: The entry whose licence the person accepts before ``entry`` is installed: itself, or
#   the vendor program it needs (manifest pack.requires) that asks for one (Google's Android SDK
#   for Android Skills: accepted once, recorded under the vendor program's own id).
def holder(entry):
    if entry.manifest.install.accept is not None:
        return entry
    from harness.entries import install

    return next((r for r in install.requirements(entry)
                 if r.manifest.install.accept is not None), entry)


# Returns: The file entry ``entry_id``'s acceptance is recorded in (not created).
def record_path(entry_id: str) -> Path:
    return paths.state_dir() / FOLDER / f"{entry_id}.json"


# Returns: The text of ``entry``'s licence to accept, as its pinned source holds it.
# Errors: NotAccepted when its source does not hold it, or it is not the text the manifest pins
#   (the source not fetched, or changed).
def text(entry) -> str:
    entry = holder(entry)
    acc = entry.manifest.install.accept
    if acc is None or entry.source_dir is None:
        raise NotAccepted("{name} has no licence to accept", name=entry.manifest.name)
    f = Path(entry.source_dir) / acc.file
    from harness.entries import upstream

    if upstream.missing_source(Path(entry.source_dir)):
        # The repository keeps only the record: the terms are fetched from the vendor and kept
        # only when they are the pinned text (a vendor terms record's sha256).
        try:
            upstream.restore_from(Path(entry.source_dir))
        except Exception as exc:
            raise NotAccepted("{name}'s licence text could not be fetched ({error}); open its "
                              "Setup again to try again", name=entry.manifest.name,
                              error=str(exc)[:200]) from exc
    try:
        data = f.read_bytes()
    except OSError as exc:
        raise NotAccepted("{name}'s licence text is not here yet ({error}); its pinned source "
                          "is fetched first", name=entry.manifest.name, error=str(exc)) from exc
    if hashlib.sha256(data).hexdigest() != acc.sha256:
        raise NotAccepted("{name}'s licence text is not the pinned text",
                          name=entry.manifest.name)
    return data.decode("utf-8")


# Returns: The record of the person's acceptance of ``entry``'s licence ({"sha256", "title",
#   "accepted_by", "accepted_at"}), whatever text it was for, or None when there is none.
def record(entry) -> dict | None:
    entry = holder(entry)
    try:
        doc = json.loads(record_path(entry.id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("sha256") else None


# Returns: Whether ``entry`` needs no acceptance, or the person accepted exactly its pinned text.
def accepted(entry) -> bool:
    entry = holder(entry)
    acc = entry.manifest.install.accept
    if acc is None:
        return True
    got = record(entry)
    return got is not None and got.get("sha256") == acc.sha256


# Errors: NotAccepted, saying what to do, unless ``accepted(entry)``.
def require(entry) -> None:
    if accepted(entry):
        return
    acc = holder(entry).manifest.install.accept
    again = record(entry) is not None
    if again:
        raise NotAccepted("{name} is installed only once you accept {title} again: it changed "
                          "since you accepted it. Read it and accept it in its Setup, in the "
                          "Catalog.", name=entry.manifest.name, title=acc.title)
    raise NotAccepted("{name} is installed only once you accept {title}. Read it and accept it "
                      "in its Setup, in the Catalog.", name=entry.manifest.name, title=acc.title)


# Returns: What the entry's Setup shows of its licence, or None when it has none to accept:
#   {"title", "sha256", "text" ("" when not readable yet), "problem" (why not, or ""),
#   "accepted": bool, "changed": bool (an earlier text was accepted), "accepted_by",
#   "accepted_at"}.
def status(entry) -> dict | None:
    entry = holder(entry)
    acc = entry.manifest.install.accept
    if acc is None:
        return None
    try:
        body, problem = text(entry), ""
    except NotAccepted as exc:
        body, problem = "", str(exc)
    got = record(entry) or {}
    ok = got.get("sha256") == acc.sha256
    return {"title": acc.title, "sha256": acc.sha256, "text": body, "problem": problem,
            "accepted": ok, "changed": bool(got) and not ok,
            "accepted_by": str(got.get("accepted_by") or "") if ok else "",
            "accepted_at": str(got.get("accepted_at") or "") if ok else ""}


# Records that the person accepted ``entry``'s licence: the text whose sha256 is ``sha256``,
# which must be the pinned text, readable now (the one the Setup showed them).
# ``who``: who accepted it (this computer's account name when not given).
# Returns: The record written.
# Errors: NotAccepted when there is no licence to accept, its text is not readable as pinned,
#   or ``sha256`` is not the pinned text's (the page showed another text).
def accept(entry, sha256: str, who: str = "") -> dict:
    entry = holder(entry)
    acc = entry.manifest.install.accept
    if acc is None:
        raise NotAccepted("{name} has no licence to accept", name=entry.manifest.name)
    text(entry)
    if sha256 != acc.sha256:
        raise NotAccepted("That is not the licence text pinned now: reopen its Setup and read "
                          "it again.")
    doc = {"entry": entry.id, "title": acc.title, "sha256": acc.sha256,
           "accepted_by": who or _account_name(),
           "accepted_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}
    _keep(entry.id, doc)
    return doc


# Keeps acceptance record ``doc`` of entry ``entry_id``, private to the person.
def _keep(entry_id: str, doc: dict) -> None:
    path = record_path(entry_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


# Keeps in a guest (harness.machines.vm_guest) the acceptance ``doc`` the person gave on their own
# computer for ``entry``'s licence, when it is of exactly the text its entry pins here.
# Returns: Whether it was kept.
def carry(entry, doc: dict) -> bool:
    acc = entry.manifest.install.accept
    if acc is None or not isinstance(doc, dict) or doc.get("sha256") != acc.sha256:
        return False
    _keep(entry.id, doc)
    return True


# Returns: This computer's account name, which is whom Haskap's owner session acts as.
def _account_name() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return f"uid {os.getuid()}" if hasattr(os, "getuid") else "this account"
