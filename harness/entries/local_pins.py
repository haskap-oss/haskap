# harness/entries/local_pins.py
# Purpose: An entry upgraded on this computer, with the person's approval, to a newer release of
#   its upstream than the one this Haskap pins (gstack's own gstack-upgrade): its own pin here,
#   used in place of the shipped one until the person goes back to it. An adapter that can be
#   upgraded has an upgrade.py: latest() (its upstream's newest release: {"tag", "commit"}) and
#   plan(entry, source) (what of its manifest that release changes, read from that release's
#   own source: its downloads, each by the sha256 its upstream records or, where it records
#   none, the one Haskap records on first fetching it, and the skills it adds or drops; and,
#   under "locks", the lockfiles it needs in place of the adapter's: {name: text}), and
#   starts(entry) (the installed release started here as a run starts it, harness.entries
#   .start_check: a ValueError saying why when it does not). The
#   release's source is fetched at its exact commit (harness.entries.upstream.fetch) into this
#   computer's data, with its record and tree hash as a shipped pin's, so a copy changed since
#   is refused as one in the checkout is; its installation is the one installer's
#   (harness.entries.install.install), into a folder of its own, the shipped pin's left as it
#   was, so going back is at once.
# Used by: harness.entries.registry (applied: the entries this computer loads),
#   adapters/gstack_adapter/sender.py (approve, start: gstack-upgrade in a run),
#   adapters/godot_ai_adapter/sender.py (the same: Godot AI's own update),
#   harness.entries.setup and harness.ui.entry_setup_routes (its Setup's Version row, Go back),
#   tests/entries/test_local_pins.py.
#
# Files, in Haskap's data (entry-pins/):
#   <id>.json            {"entry", "tag", "commit", "from": {"tag", "commit"}, "state"
#                        (approved, installing, ready, failed), "error", "approved": {"at",
#                        "run"}, "patches": {dotted manifest field: value}, "locks": {lockfile
#                        name: its sha256}, "at"}
#   <id>/<commit>/       that release's source, with its .haskap-upstream.json
#   <id>/<commit>.locks/ the lockfiles planned for it
#   <id>.lock            held while it is being installed
# Only a "ready" pin is applied, and a pin is ready only once its release was seen to start here.
# Started from a run, the installation runs in a process of its
# own (``python -m harness.entries.local_pins <id>``), so it goes on after the run ends; its
# state is in its file, where the entry's Setup reads it.

from __future__ import annotations

import contextlib
import datetime as _dt
import functools
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from harness.runtime import file_lock

FOLDER = "entry-pins"
# What switches every local pin off for this process (a script that writes the checkout's own
# records from its shipped pins: scripts/tool_search_skills.py).
OFF_ENV = "HASKAP_NO_LOCAL_PINS"
STATES = ("approved", "installing", "ready", "failed")


# Returns: Haskap's folder of local pins (not made).
def root() -> Path:
    from harness import paths

    return paths.data_dir() / FOLDER


def record_path(entry_id: str) -> Path:
    return root() / f"{entry_id}.json"


# Returns: Where the lockfiles planned for release ``commit`` of entry ``entry_id`` are kept.
def lock_dir(entry_id: str, commit: str) -> Path:
    return root() / entry_id / f"{commit}.locks"


# Keeps the lockfiles ``locks`` ({name: text}) planned for release ``commit`` of ``entry_id``.
# Returns: {name: its sha256}, for the pin's record.
def _keep_locks(entry_id: str, commit: str, locks: dict[str, str]) -> dict[str, str]:
    folder, out = lock_dir(entry_id, commit), {}
    for name, text in (locks or {}).items():
        if Path(name).name != name:
            raise ValueError(f"{name!r} is not a lockfile's name")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(text.encode())
        out[name] = hashlib.sha256(text.encode()).hexdigest()
    return out


# Returns: Where release ``commit`` of entry ``entry_id`` keeps its source.
def source_dir(entry_id: str, commit: str) -> Path:
    return root() / entry_id / commit


# Returns: The adapter module ``name`` of ``entry`` (its upgrade.py), or None when it has none.
def adapter_module(entry, name: str = "upgrade"):
    # (A custom entry's code never runs in Haskap's process: harness.custom_entries.)
    if getattr(entry, "custom", False) \
            or not (Path(entry.adapter_dir) / f"{name}.py").is_file():
        return None
    return importlib.import_module(f"adapters.{Path(entry.adapter_dir).name}.{name}")


# Returns: Whether ``entry`` can be upgraded here (its adapter has an upgrade.py). Asked of
#   every entry on every catalog look-up, so the answer is kept by adapter folder: an
#   adapter gains an upgrade.py only with a new Haskap, which is a new process.
def upgradable(entry) -> bool:
    return entry is not None and not getattr(entry, "custom", False) and _has_upgrade(str(entry.adapter_dir))


@functools.cache
def _has_upgrade(adapter_dir: str) -> bool:
    return (Path(adapter_dir) / "upgrade.py").is_file()


# Returns: Entry ``entry_id``'s local pin record, or None.
def read(entry_id: str) -> dict | None:
    try:
        d = json.loads(record_path(entry_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("state") in STATES else None


# Writes entry ``entry_id``'s record (owner-only, replaced whole).
def write(entry_id: str, rec: dict) -> dict:
    where = record_path(entry_id)
    where.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(where.parent, 0o700)
    tmp = where.with_name(f".{where.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, indent=1)
    os.replace(tmp, where)
    return rec


def _now() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")


# Returns: ``manifest`` with ``patches`` ({dotted field: value}) applied, validated again.
# Errors: ValueError (pydantic's) when the result is not a valid manifest.
def patched(manifest, patches: dict):
    d = manifest.model_dump(by_alias=True)
    for dotted, value in (patches or {}).items():
        keys = str(dotted).split(".")
        at = d
        for k in keys[:-1]:
            at = at.setdefault(k, {})
        at[keys[-1]] = value
    return type(manifest).model_validate(d)


# Returns: ``entry`` as this computer has it: with its ready local pin applied (its manifest
#   patched, its source the release's), or ``entry`` itself when it has none, it is switched
#   off, or the pin cannot be applied (its source missing or changed: the shipped pin is used).
def applied(entry):
    if entry is None or os.environ.get(OFF_ENV) or not upgradable(entry):
        return entry
    if entry.id in _TRYING:
        return _TRYING[entry.id]
    try:
        rec = read(entry.id)
    except Exception:  # noqa: BLE001 - no data folder here (a script): the shipped pin
        return entry
    if rec is None or rec.get("state") != "ready":
        return entry
    # (Its source's tree hash is checked once per record and entry, not on every look-up.)
    try:
        st = record_path(entry.id).stat()
    except OSError:
        return entry
    key = (entry.id, st.st_mtime_ns, st.st_size, entry.manifest.upstream.commit)
    if key not in _APPLIED:
        _APPLIED.clear() if len(_APPLIED) > 64 else None
        _APPLIED[key] = _with(entry, rec)
    return _APPLIED[key] or entry


# The entries a ready local pin was applied to, by (id, record's mtime and size, shipped commit).
_APPLIED: dict = {}
# The upgraded entries this process is starting to see them work, by id, before they are ready:
# used in place of the shipped pin in this process alone (install_upgrade).
_TRYING: dict = {}


# Starts ``upgraded``'s installed release as its adapter's upgrade.py says (starts), with this
# process alone using it meanwhile.
# Errors: ValueError with why when it does not start.
def _seen_to_start(upgraded) -> None:
    check = getattr(adapter_module(upgraded), "starts", None)
    if check is None:
        return
    _TRYING[upgraded.id] = upgraded
    try:
        check(upgraded)
    finally:
        _TRYING.pop(upgraded.id, None)


# Returns: ``entry`` with record ``rec``'s pin applied, or None when it cannot be (its source is
#   missing, changed, or not that commit; its manifest refused).
def _with(entry, rec: dict):
    from dataclasses import replace

    from harness.entries import upstream

    src = source_dir(entry.id, str(rec.get("commit") or ""))
    if upstream.refusal(src, str(rec.get("commit") or "")):
        return None
    locks = lock_dir(entry.id, str(rec["commit"])) if rec.get("locks") else None
    try:
        # (Each of its lockfiles as it was planned.)
        if any(hashlib.sha256((locks / name).read_bytes()).hexdigest() != sha
               for name, sha in (rec.get("locks") or {}).items()):
            return None
        # What its Mac and Windows parts were made for moves with the person's own upgrade, which
        # their adapter planned from that release: only those behind the shipped pin stay behind.
        was, now = entry.manifest.upstream, str(rec["commit"])[:12]
        made = was.other_systems
        made = ({p: now if v == was.short_pin else v for p, v in made.items()}
                if isinstance(made, dict) else now if made == was.short_pin else made)
        m = patched(entry.manifest, {**(rec.get("patches") or {}),
                                     "upstream.commit": rec["commit"],
                                     "upstream.tag": rec.get("tag") or "",
                                     "upstream.other_systems": made})
    except (OSError, ValueError, KeyError):
        return None
    return replace(entry, manifest=m, source_dir=src, lock_dir=locks)


# Records the person's approval of upgrading ``entry`` to ``target`` ({"tag", "commit"}),
# replacing any record but one being installed now.
# Returns: The record.
# Errors: ValueError while another upgrade of it is being installed.
def approve(entry, target: dict, *, run: str = "") -> dict:
    cur = read(entry.id)
    if cur is not None and cur.get("state") in ("approved", "installing") and _locked(entry.id):
        raise ValueError(f"{entry.manifest.name} is being upgraded already")
    shipped = shipped_pin(entry)
    return write(entry.id, {"entry": entry.id, "tag": target["tag"], "commit": target["commit"],
                            "from": shipped, "state": "approved", "error": "",
                            "approved": {"at": _now(), "run": run}, "patches": {},
                            "at": _now()})


# Returns: {"tag", "commit"} of the pin this Haskap ships for ``entry`` (its checkout's).
def shipped_pin(entry) -> dict:
    from harness.entries import registry

    up = registry.load_one(entry.id).manifest.upstream
    return {"tag": up.tag, "commit": up.commit}


# Starts installing entry ``entry_id``'s approved upgrade in a process of its own, which goes on
# when the run that asked for it ends.
def start(entry_id: str) -> None:
    from harness.runtime.run_env import subprocess_env

    log = root() / f"{entry_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as out:
        subprocess.Popen([sys.executable, "-m", "harness.entries.local_pins", entry_id],
                         cwd=str(Path(__file__).resolve().parents[2]),
                         env=subprocess_env(harness_tools=False), stdin=subprocess.DEVNULL,
                         stdout=out, stderr=subprocess.STDOUT, start_new_session=True)


def _lock_path(entry_id: str) -> Path:
    return root() / f"{entry_id}.lock"


# Returns: Whether an installation of entry ``entry_id``'s upgrade is under way (its lock held).
def _locked(entry_id: str) -> bool:
    try:
        fd = os.open(_lock_path(entry_id), os.O_RDONLY)
    except OSError:
        return False
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


# Installs entry ``entry_id``'s approved upgrade: fetches its release's source at its exact
# commit, has its adapter plan what that release changes, installs it with the one installer
# and has its adapter start it (_seen_to_start); marks it ready (applied from then on) once it
# was seen to start, or failed with why (the shipped pin kept).
# Returns: The record after.
def install_upgrade(entry_id: str) -> dict:
    from harness.entries import install, registry, upstream

    rec = read(entry_id)
    if rec is None or rec.get("state") not in ("approved", "failed"):
        return rec or {}
    root().mkdir(parents=True, exist_ok=True)
    fd = os.open(_lock_path(entry_id), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
    except OSError:
        os.close(fd)
        return rec
    try:
        entry = registry.load_one(entry_id)
        rec = write(entry_id, {**rec, "state": "installing", "error": "", "at": _now()})
        commit, tag = rec["commit"], rec.get("tag") or ""
        src = source_dir(entry_id, commit)
        if upstream.refusal(src, commit):
            # Its source at exactly that commit, with a record and tree hash of its own.
            if src.exists():
                file_lock.rmtree(src)
            work = src.with_name(f".{commit}.fetch")
            if work.exists():
                file_lock.rmtree(work)
            work.mkdir(parents=True)
            upstream.fetch(entry.manifest.upstream.repo, commit, work)
            upstream.write_record(work, repo=entry.manifest.upstream.repo, commit=commit,
                                  tag=tag, licence=entry.manifest.upstream.licence,
                                  imported=_now()[:10])
            os.replace(work, src)
        patches = dict(adapter_module(entry).plan(entry, src))
        locks = _keep_locks(entry_id, commit, patches.pop("locks", {}))
        rec = write(entry_id, {**rec, "patches": patches, "locks": locks, "at": _now()})
        upgraded = _with(entry, {**rec, "state": "ready"})
        if upgraded is None:
            raise ValueError("its release's source or manifest was refused")
        install.install(upgraded)
        _seen_to_start(upgraded)
        rec = write(entry_id, {**rec, "state": "ready", "error": "", "at": _now()})
    except Exception as exc:  # noqa: BLE001 - kept as its error; the shipped pin stays
        rec = write(entry_id, {**(read(entry_id) or rec), "state": "failed",
                               "error": f"{type(exc).__name__}: {exc}"[:2000], "at": _now()})
    finally:
        with contextlib.suppress(OSError):
            file_lock.flock(fd, file_lock.LOCK_UN)
        os.close(fd)
    return rec


# Goes back to the pin this Haskap ships for entry ``entry_id``: its record and the release's
# source are removed (its installation is left to the installer's own clean-up).
# Errors: ValueError while its upgrade is being installed.
def forget(entry_id: str) -> None:
    if _locked(entry_id):
        raise ValueError("its upgrade is being installed")
    record_path(entry_id).unlink(missing_ok=True)
    shutil.rmtree(root() / entry_id, ignore_errors=True)


# Returns: What entry ``entry`` shows of its version: {"shipped": {"tag", "commit"}, "local":
#   its record without its patches, or None}.
def view(entry) -> dict:
    rec = read(entry.id)
    return {"shipped": shipped_pin(entry),
            "local": ({k: v for k, v in rec.items() if k not in ("patches", "locks")}
                      | {"busy": _locked(entry.id)}) if rec else None}


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        print(json.dumps({k: v for k, v in install_upgrade(sys.argv[1]).items() if k != "patches"}))
