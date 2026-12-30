# harness/custom_entries/store.py
# Purpose: Haskap's own records of the person's custom entries: where each came from, which
#   version the person approved and what its checks said, with Haskap's own copy of every
#   version approved; and its Trash.
# Used by: harness.custom_entries (registry, checking, making, sharing), harness.ui
#   .custom_entries_routes, harness.haskap_agents.catalog_view.
#
# In Haskap's private data (harness.paths.data_dir()/custom-entries), never in the entry's folder:
#   records.json                 {"entries": {slug: record}, "declined": {offer: when},
#                                "runs": {slug: the last run that made or checked it}}
#   versions/<slug>/<hash>/      the approved versions, as they were then: what runs
#   trash/<slug>/                a removed entry's folder, until it is restored or deleted
#   received/<id>/               one somebody sent, unpacked and not yet added (sharing.py)
# A record: {"origin": "made" | "folder" | "file" | "crew", "from": who sent it, "by": their crew
#   id, "added_at", "approved": hash, "approved_at", "checks": {hash: {"ok", "problems", "at", "run"}},
#   "versions": [{"hash", "at"}]}.
# A version is approved by the hash the person was shown, so a folder that changed between the
# card and the click is refused.
# One somebody else made is used only while the folder still has that hash. One the person made
# here goes on working while they edit it: Haskap's copy of the last version that passed is what
# runs (working), and a new version takes its place by itself once its checks pass (checked),
# unless it can access more than the approved one: then the person is asked.

from __future__ import annotations

import json
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness import paths
from harness.custom_entries import folder, manifest
from harness.custom_entries.refusals import CustomRefused
from harness.runtime import file_lock, private_json

LOCK = "custom-entries.lock"
ORIGINS = ("made", "folder", "file", "crew")
KEEP_VERSIONS = 10
MAX_PROBLEMS = 12


# One custom entry as it is now. ``state``: "new" (its folder is there, never approved),
# "changed" (not as it was approved: the person is asked), "edited" (made here, not as it was
# approved, and nothing more that it can access: Haskap checks it by itself), "unchecked"
# (approved, its checks have not run), "failed" (approved, its checks found problems), "ready"
# (usable) or "broken" (its folder cannot be read as an entry: ``problem`` says why).
# ``works``: the hash of the version that runs meanwhile ("" for none).
@dataclass(frozen=True)
class View:
    slug: str
    state: str
    digest: str = ""
    authored: manifest.Authored | None = None
    packages: tuple = ()
    problem: Exception | None = None
    record: dict = field(default_factory=dict)
    works: str = ""

    @property
    def id(self) -> str:
        return manifest.PREFIX + self.slug

    # Whether the version that is there now passed its checks.
    @property
    def passed(self) -> bool:
        return bool((self.record.get("checks") or {}).get(self.digest, {}).get("ok"))


# Returns: The folder of Haskap's records of custom entries (not created).
def place() -> Path:
    return paths.data_dir() / "custom-entries"


# Returns: The saved records; empty ones when there are none or they cannot be read.
def _read() -> dict:
    try:
        doc = json.loads((place() / "records.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    rows = doc.get("entries") if isinstance(doc.get("entries"), dict) else {}
    ran = doc.get("runs") if isinstance(doc.get("runs"), dict) else {}
    return {"entries": {k: v for k, v in rows.items()
                        if folder.SLUG.match(str(k)) and isinstance(v, dict)},
            "runs": {k: v for k, v in ran.items() if isinstance(v, dict)},
            "declined": doc.get("declined") if isinstance(doc.get("declined"), dict) else {}}


def _write(doc: dict) -> None:
    file_lock.mkdir_private(place(), parents=True, exist_ok=True)
    private_json.write_json(place() / "records.json", doc)


# Returns: Entry ``slug``'s record ({} for one Haskap has none of).
def record(slug: str) -> dict:
    return _read()["entries"].get(slug) or {}


# Returns: The hash of the version of record ``rec`` that runs: the approved one, or for an entry
#   made here whose approved version has not passed its checks, the last one that did.
def working(rec: dict) -> str:
    approved, checks = str(rec.get("approved") or ""), rec.get("checks") or {}

    def ok(h: str) -> bool:
        return bool((checks.get(h) or {}).get("ok"))

    if not approved or ok(approved) or rec.get("origin") != "made":
        return approved
    return next((r["hash"] for r in reversed(rec.get("versions") or [])
                 if isinstance(r, dict) and ok(str(r.get("hash")))), approved)


# Returns: Where Haskap keeps version ``digest`` of entry ``slug``.
def version_dir(slug: str, digest: str) -> Path:
    if not folder.SLUG.match(slug) or len(digest) != 64 or not digest.isalnum():
        raise CustomRefused("There is no such custom entry.")
    return place() / "versions" / slug / digest


# Copies the entry in ``src`` into Haskap's own versions of ``slug``.
# Returns: The hash of the copy (what was copied, whatever happens to ``src`` meanwhile).
# Errors: CustomRefused when the folder cannot be an entry's.
def keep_version(slug: str, src: Path) -> str:
    import secrets

    base = place() / "versions" / slug
    file_lock.mkdir_private(place(), parents=True, exist_ok=True)
    base.mkdir(parents=True, exist_ok=True)
    work = base / f".new-{secrets.token_hex(6)}"
    try:
        folder.copy(src, work)
        digest = folder.digest(work)
        dest = version_dir(slug, digest)
        if dest.exists() and folder.digest(dest) != digest:
            file_lock.rmtree(dest)          # (Damaged since: made again.)
        if not dest.exists():
            file_lock.replace(work, dest)
        return digest
    finally:
        if work.exists():
            file_lock.rmtree(work, ignore_errors=True)


# The last hash of each folder by what its files' times and sizes say: a listing of the Catalog
# asks for every entry's, and a folder is read whole only when something in it changed. (Only a
# list is made from it: a run checks Haskap's own copy byte for byte, registry.why_not.)
_HASHED: dict[str, tuple[tuple, str]] = {}
_HASHED_LOCK = threading.Lock()


# Returns: The hash of the entry in ``where``, read again only when a file changed.
# Errors: CustomRefused, as folder.files.
def quick_digest(where: Path) -> str:
    sig = []
    for i in folder.files(where):
        st = (where / i.rel).lstat()
        sig.append((i.rel, i.executable, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
    key, sig = str(where), tuple(sig)
    with _HASHED_LOCK:
        kept = _HASHED.get(key)
    if kept is not None and kept[0] == sig:
        return kept[1]
    digest = folder.digest(where)
    with _HASHED_LOCK:
        if len(_HASHED) > 256:
            _HASHED.clear()
        _HASHED[key] = (sig, digest)
    return digest


# Returns: What is wrong with the entry in ``where`` as an entry (a CustomRefused), or None;
#   with its hash, manifest and packages as far as they could be read.
def examined(where: Path) -> tuple[str, manifest.Authored | None, tuple, CustomRefused | None]:
    digest, a = "", None
    try:
        digest = quick_digest(where)
        a = manifest.authored(where)
        packages = tuple(manifest.locked(where))
        rows = {i.rel for i in folder.files(where)}
        # (An entry point an agent does is started by no runner.py.)
        starts = any(not p.uses and not manifest.is_call(a.full, p) for p in a.entry_points)
        for need in (folder.README, *([f"{folder.ADAPTER}/{folder.RUNNER}"] if starts else [])):
            if need not in rows:
                raise CustomRefused("Its folder has no {file}.", file=need)
        manifest.completed(a, "entry", digest)
        return digest, a, packages, None
    except CustomRefused as exc:
        return digest, a, (), exc


# Returns: {id: name} of every built-in entry and every custom one but ``slug``, for the names a
#   custom entry may not take.
def taken_names(slug: str = "") -> dict[str, str]:
    from harness.entries import registry

    out = {i: e.manifest.name for i, e in registry.entries().items()}
    for i in registry.required():
        got = registry.requirement(i)
        if got is not None:
            out[i] = got.manifest.name
    for s in folder.slugs():
        if s == slug or not record(s).get("approved"):
            continue
        try:
            out[manifest.PREFIX + s] = manifest.authored(folder.of(s)).name
        except CustomRefused:
            continue
    return out


# Returns: Why the entry named ``name`` in folder ``slug`` cannot have that name, or None.
def name_refusal(name: str, slug: str) -> CustomRefused | None:
    other = manifest.name_refusal(name, taken_names(slug))
    return CustomRefused("The name “{name}” is taken or too close to another entry's: "
                         "“{other}”.", name=name, other=other) if other else None


# Returns: Entry ``slug`` as it is now.
# Errors: CustomRefused when there is no such folder.
def view(slug: str) -> View:
    where = folder.of(slug)
    if where.is_symlink() or not where.is_dir():
        raise CustomRefused("There is no such custom entry.")
    rec = record(slug)
    digest, a, packages, why = examined(where)
    if why is None:
        why = name_refusal(a.name, slug)
    works = working(rec)
    if why is not None:
        return View(slug, "broken", digest, a, packages, why, rec, works)
    if not rec.get("approved"):
        state = "new"
    elif rec["approved"] != digest:
        state = "changed" if rec.get("origin") != "made" \
            or _more(slug, rec["approved"], a, packages) else "edited"
    else:
        got = (rec.get("checks") or {}).get(digest)
        state = "unchecked" if not got else "ready" if got.get("ok") else "failed"
    return View(slug, state, digest, a, packages, None, rec, works)


# Returns: What the version ``a`` (with ``packages``) of entry ``slug`` can access that its
#   approved version ``approved`` cannot (manifest.grew's names); one that cannot be told counts
#   as more.
def _more(slug: str, approved: str, a: manifest.Authored, packages) -> list[str]:
    try:
        old = version_dir(slug, approved)
        return manifest.grew(manifest.access(manifest.authored(old), manifest.locked(old)),
                             manifest.access(a, list(packages)))
    except CustomRefused:
        return ["files"]


# Returns: Every custom entry whose folder is there, by name.
def views() -> list[View]:
    out = []
    for slug in folder.slugs():
        try:
            out.append(view(slug))
        except CustomRefused:
            continue
    return sorted(out, key=lambda v: (v.authored.name if v.authored else v.slug).casefold())


# Returns: What differs between the approved version of ``v`` and its folder now: {"added",
#   "removed", "changed", "access": the fields of what it can access that are not the same}.
def difference(v: View) -> dict:
    approved = str(v.record.get("approved") or "")
    out: dict = {"added": [], "removed": [], "changed": [], "access": []}
    if not approved or approved == v.digest:
        return out
    try:
        old = version_dir(v.slug, approved)
        out.update(folder.changes(folder.listing(old), folder.listing(folder.of(v.slug))))
        if v.authored is not None:
            was = manifest.access(manifest.authored(old), manifest.locked(old))
            now = manifest.access(v.authored, list(v.packages))
            out["access"] = [k for k in now if k not in ("points", "reasons", "confirm",
                                                         "requests") and was[k] != now[k]]
    except CustomRefused:
        out["changed"] = out["changed"] or [folder.ADAPTER + "/" + folder.MANIFEST]
    return out


# Returns: The unified text difference between the approved version of entry ``slug`` and its
#   folder now, at most ``limit`` characters, for the person to read before approving again.
def diff_text(slug: str, limit: int = 60_000) -> str:
    import difflib

    v = view(slug)
    approved = str(v.record.get("approved") or "")
    if not approved:
        return ""
    old, new = version_dir(slug, approved), folder.of(slug)
    ch = difference(v)
    out: list[str] = []
    size = 0

    def lines(where: Path, rel: str) -> list[str]:
        try:
            return folder.read(where, rel).decode("utf-8").splitlines()
        except UnicodeDecodeError:
            return ["(not text)"]
        except CustomRefused:
            return []

    for rel in sorted({*ch["added"], *ch["removed"], *ch["changed"]}):
        for line in difflib.unified_diff(lines(old, rel), lines(new, rel), rel, rel,
                                         lineterm="", n=2):
            size += len(line) + 1
            if size > limit:
                return "\n".join([*out, "..."])
            out.append(line[:400])
    return "\n".join(out)


# Changes entry ``slug``'s record by ``change(record)``, one writer at a time.
# Returns: The record as saved.
def _update(slug: str, change) -> dict:
    with private_json.locked(LOCK):
        doc = _read()
        rec = doc["entries"].setdefault(slug, {"added_at": time.time()})
        change(rec)
        _write(doc)
    return rec


# Says where entry ``slug`` came from: ``origin`` (ORIGINS), the name of who sent it and their id
#   in the crew ``by``.
def came_from(slug: str, origin: str, sender: str = "", run: str = "", by: str = "") -> None:
    if origin not in ORIGINS:
        raise ValueError(origin)

    def change(rec: dict) -> None:
        rec.update({"origin": origin, "from": str(sender)[:80], "added_at": time.time(),
                    "by": by})
        if run:
            rec["run"] = run

    _update(slug, change)


# Says that only the saved agent ``agent`` uses entry ``slug`` ("": plans and every agent may).
def only(slug: str, agent: str) -> None:
    _update(slug, lambda rec: rec.update(only=agent) if agent else rec.pop("only", None))


# Returns: The name of the one saved agent that entry ``slug`` is a tool of alone, or "": plans and
#   every agent may use it (also once that agent is deleted).
def only_for(slug: str) -> str:
    from harness.catalog import custom

    agent = str(record(slug).get("only") or "")
    a = custom.get(agent) if agent else None
    return a.name if a is not None else ""


# Approves entry ``slug`` as the version ``seen``, the hash of what the person was shown: that
#   version is copied into Haskap's data, and is what runs from now on.
# Returns: The entry as it is then.
# Errors: CustomRefused when the folder is no usable entry, or changed since it was shown.
def approve(slug: str, seen: str) -> View:
    v = view(slug)
    if v.state == "broken":
        raise v.problem
    digest = keep_version(slug, folder.of(slug))
    if digest != seen or v.digest != seen:
        raise CustomRefused("Its folder changed since you looked at it. Look at it again before "
                            "you approve it.")

    _tidy(slug, _update(slug, lambda rec: _approved(rec, digest)))
    return view(slug)


# Copies entry ``slug``'s folder as it is now into Haskap's versions, to check it, in place of any
#   earlier copy that was only checked. Returns: its hash. Errors: CustomRefused.
def keep_edited(slug: str) -> str:
    digest = keep_version(slug, folder.of(slug))
    _tidy(slug, record(slug), digest)
    return digest


# Makes ``digest`` the approved version of record ``rec``.
def _approved(rec: dict, digest: str) -> None:
    rec.setdefault("origin", "folder")
    works = working(rec)
    rec["approved"], rec["approved_at"] = digest, time.time()
    rows = [r for r in rec.get("versions") or [] if r.get("hash") != digest]
    # (The one that runs until this one has passed is kept, however old it is.)
    held = [r for r in rows[:-(KEEP_VERSIONS - 1)] if r.get("hash") == works]
    rec["versions"] = [*held, *rows[-(KEEP_VERSIONS - 1):],
                       {"hash": digest, "at": rec["approved_at"]}]
    rec["checks"] = {h: c for h, c in (rec.get("checks") or {}).items()
                     if h == digest or any(r["hash"] == h for r in rec["versions"])}


# Removes Haskap's copies of versions of entry ``slug`` that its record ``rec`` keeps no more, but
#   for version ``also``.
def _tidy(slug: str, rec: dict, also: str = "") -> None:
    kept = {also, *(r["hash"] for r in rec.get("versions") or [])}
    base = place() / "versions" / slug
    for old in base.iterdir() if base.is_dir() else ():
        if old.name not in kept and not old.name.startswith(".new-"):
            file_lock.rmtree(old, ignore_errors=True)


# Saves what the checks of version ``digest`` of entry ``slug`` said (``problems``: sayings or
#   texts; none when it passed), what of it could not be tried here (``untried``) and what its MCP
#   tools say of themselves (``tools``), from run ``run``. A new version of an entry made here that passed,
#   and can access nothing more than the approved one, is approved with that: its maker is the
#   person, who saw what it can access.
def checked(slug: str, digest: str, problems: list, run: str = "", untried: list = (),
            tools: list = ()) -> None:
    rec = record(slug)
    approved = str(rec.get("approved") or "")
    takes = False
    if not problems and rec.get("origin") == "made" and approved and approved != digest:
        try:
            new = version_dir(slug, digest)
            a = manifest.authored(new)
            takes = folder.digest(new) == digest \
                and not _more(slug, approved, a, manifest.locked(new, a))
        except CustomRefused:
            takes = False

    def change(rec: dict) -> None:
        rows = dict(rec.get("checks") or {})
        rows[digest] = {"ok": not problems, "problems": list(problems)[:MAX_PROBLEMS],
                        "at": time.time(), "run": run,
                        **({"untried": list(untried)[:MAX_PROBLEMS]} if untried else {}),
                        **({"tools": list(tools)[:200]} if tools else {})}
        kept = {r.get("hash") for r in rec.get("versions") or []}
        rec["checks"] = {h: c for n, (h, c) in enumerate(rows.items())
                         if h in kept or n >= len(rows) - KEEP_VERSIONS}
        if takes and rec.get("approved") == approved:
            _approved(rec, digest)

    rec = _update(slug, change)
    if takes and rec.get("approved") == digest:
        _tidy(slug, rec)


# Says that run ``run_id`` makes or checks entry ``slug``, called ``name``, for conversation
#   ``cid`` and offer ``offer`` ("" for none); ``checks``: it only checks one that is there, in its
#   version ``digest``.
def making(slug: str, run_id: str, name: str, cid: str = "", offer: str = "",
           checks: bool = False, digest: str = "") -> None:
    with private_json.locked(LOCK):
        doc = _read()
        doc["runs"][slug] = {
            "run_id": run_id, "name": name, "conversation": cid, "offer": offer,
            "checks": checks, "digest": digest, "at": time.time()}
        # (By time: the file keeps its keys sorted, not in the order they were written.)
        doc["runs"] = dict(sorted(doc["runs"].items(), key=_when)[-200:])
        _write(doc)


# Returns: The last run that made or checked entry ``slug`` (making), or {}.
def run_of(slug: str) -> dict:
    return _read()["runs"].get(slug) or {}


# Returns: When run row ``pair`` (slug, making's row) started, to put rows in order.
def _when(pair: tuple[str, dict]) -> float:
    return float(pair[1].get("at") or 0)


# Returns: {slug: its last run} of every entry made or checked for conversation ``cid``, the newest last.
def runs_of(cid: str) -> dict[str, dict]:
    return {k: v for k, v in sorted(_read()["runs"].items(), key=_when)
            if cid and v.get("conversation") == cid}


# Returns: Who made the entry, as it is said wherever it is named: {"who": "you" | "name" |
#   "unknown", "name"}. ``named`` is who its manifest says made it; the name of who sent it over a
#   crew, which is the crew's own, comes before it.
def maker(rec: dict, named: str = "") -> dict:
    if rec.get("origin") == "made":
        return {"who": "you", "name": ""}
    name = str(rec.get("from") or "") or named
    return {"who": "name", "name": name[:60]} if name else {"who": "unknown", "name": ""}


# Returns: A folder name for an entry named ``name`` that no entry has, there or in Trash.
def free_slug(name: str) -> str:
    slug = folder.slugged(name)
    doc = _read()
    taken = {*folder.slugs(), *doc["entries"], *doc["runs"], *(r["slug"] for r in trashed())}
    if slug not in taken and not (folder.root() / slug).exists():
        return slug
    n = 2
    while f"{slug[:40]}-{n}" in taken or (folder.root() / f"{slug[:40]}-{n}").exists():
        n += 1
    return f"{slug[:40]}-{n}"


# Puts the entry in ``src`` into the person's folder as ``slug``: a new one, or a new version of
#   the one that is there (whose files are then exactly ``src``'s).
# Errors: CustomRefused, as folder.files; OSError when it cannot be written.
def place_in_folder(slug: str, src: Path) -> Path:
    import secrets

    dest = folder.of(slug)
    folder.root().mkdir(parents=True, exist_ok=True)
    work = folder.root() / f".new-{secrets.token_hex(6)}"
    try:
        folder.copy(src, work)
        work.chmod(0o755)
        if dest.exists():
            aside = folder.root() / f".old-{secrets.token_hex(6)}"
            file_lock.replace(dest, aside)
            file_lock.replace(work, dest)
            file_lock.rmtree(aside, ignore_errors=True)
        else:
            file_lock.replace(work, dest)
    finally:
        if work.exists():
            file_lock.rmtree(work, ignore_errors=True)
    return dest


# ------------------------------------------------------------------ removing one

# Removes entry ``slug``: it is no entry any more, and its folder is moved to Trash, or with
#   ``keep_folder`` left where it is (then listed as not approved).
# Returns: {"slug", "name", "kept"}.
# Errors: CustomRefused when there is no such entry.
def remove(slug: str, keep_folder: bool = False) -> dict:
    v = view(slug)
    name = v.authored.name if v.authored else slug
    if not keep_folder:
        dest = place() / "trash" / slug
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            file_lock.rmtree(dest)
        shutil.move(str(folder.of(slug)), str(dest))
        file_lock.replace(_side_record(slug, {"name": name, "trashed_at": time.time(),
                                              "record": v.record}), dest.parent / f"{slug}.json")
    with private_json.locked(LOCK):
        doc = _read()
        doc["entries"].pop(slug, None)
        doc["runs"].pop(slug, None)
        _write(doc)
    file_lock.rmtree(place() / "versions" / slug, ignore_errors=True)
    _uninstall(slug)
    _sign_out(slug)
    return {"slug": slug, "name": name, "kept": bool(keep_folder)}


# Writes ``doc`` beside the records, for a rename into place. Returns: its path.
def _side_record(slug: str, doc: dict) -> Path:
    path = place() / f".{slug}.json"
    private_json.write_json(path, doc)
    return path


# Removes what Haskap installed for entry ``slug`` (its Python packages, every version).
def _uninstall(slug: str) -> None:
    from harness.entries import install

    root = install.toolchains.install_root() / "entries" / (manifest.PREFIX + slug)
    if root.is_dir() and not root.is_symlink():
        file_lock.rmtree(root, ignore_errors=True)


# Forgets the accounts of its own that entry ``slug`` was connected with, and the sites' sign-ins
#   chosen for it: with the entry gone nothing else may use them.
def _sign_out(slug: str) -> None:
    from adapters.gstack_adapter import browser_signins
    from harness.custom_entries import accounts

    accounts.forget(slug)
    browser_signins.forget(manifest.PREFIX + slug)


# Returns: The removed entries in Trash, newest first: [{"slug", "name", "trashed_at"}].
def trashed() -> list[dict]:
    out = []
    base = place() / "trash"
    for p in base.glob("*.json") if base.is_dir() else ():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if folder.SLUG.match(p.stem) and (base / p.stem).is_dir():
            out.append({"slug": p.stem, "name": str(doc.get("name") or p.stem),
                        "trashed_at": private_json.number(doc.get("trashed_at"))})
    return sorted(out, key=lambda r: -r["trashed_at"])


# Brings the removed entry ``slug`` back into the person's folder. It has to be approved again:
#   its version kept by Haskap was deleted with it.
# Errors: CustomRefused when it is not in Trash or another folder has its name now.
def restore(slug: str) -> str:
    base = place() / "trash"
    if slug not in {r["slug"] for r in trashed()}:
        raise CustomRefused("It is not in Trash.")
    dest = folder.of(slug)
    if dest.exists():
        raise CustomRefused("Another custom entry has its folder's name now. Remove or rename "
                            "that one first.")
    try:
        rec = json.loads((base / f"{slug}.json").read_text(encoding="utf-8")).get("record") or {}
    except (OSError, ValueError):
        rec = {}
    folder.root().mkdir(parents=True, exist_ok=True)
    shutil.move(str(base / slug), str(dest))
    (base / f"{slug}.json").unlink(missing_ok=True)
    if rec.get("origin") in ORIGINS:
        came_from(slug, rec["origin"], str(rec.get("from") or ""), by=str(rec.get("by") or ""))
    return slug


# Deletes the removed entry ``slug`` for good. Errors: CustomRefused when it is not in Trash.
def purge(slug: str) -> None:
    if slug not in {r["slug"] for r in trashed()}:
        raise CustomRefused("It is not in Trash.")
    file_lock.rmtree(place() / "trash" / slug)
    (place() / "trash" / f"{slug}.json").unlink(missing_ok=True)


# ------------------------------------------------------------------ offers

# Says that the person does not want offer ``key`` (making.offers), so it is not made again.
def decline(key: str) -> None:
    with private_json.locked(LOCK):
        doc = _read()
        doc["declined"] = dict(list({**doc["declined"], str(key)[:200]: time.time()}.items())
                               [-500:])
        _write(doc)


# Returns: Whether the person said Not now to offer ``key``.
def declined(key: str) -> bool:
    return str(key)[:200] in _read()["declined"]
