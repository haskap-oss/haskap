# harness/entries/setup.py
# Purpose: What an installed catalog entry has to set up, shown in its page's Setup (only once it
#   is installed; an uninstalled entry shows its facts, Risk and Install alone, and the licence
#   it asks to be accepted before it is installed, if any: harness.entries.licence_accept,
#   which an installed one shows too, with who accepted it and when): its own accounts
#   (harness.entries.accounts), its long-lived services (entry points with `service: true`, a
#   messaging gateway, which Haskap runs on its own: harness.entries.services), what it keeps in
#   the home Haskap holds for it (harness.entries.homes) as a person reads it (kept: each thing
#   by kind, Skills, Memory, Sessions, Scheduled jobs and Other, with a readable name, its text
#   for the page's viewer and Forget one at a time), the packages it installed, the Python
#   extras added to it on demand (an install its page shows inline, made by a setup step under
#   every control of a run and never shown as a run: extra_job), with what was refused and why,
#   and what was set up on its page (its setup activity: record, activity), and the model cache
#   it keeps between runs (harness.entries.entry_cache: what it holds and its size, with Clear:
#   clear_cache, never while a run of it uses it). Where it runs is
#   not listed (adapters are to make entries work on every major system). Uninstalling hides
#   all of it; what the home holds stays until the person deletes it from the entry's page
#   (delete_home), never while one of its runs is running.
# Used by: harness.ui.entry_setup_routes, tests/entries/test_entry_setup.py,
#   tests/ui/test_entry_setup_ui.py.
#
# What a home holds is the adapter's to say: its runner module may define
#   home_listing(home: Path) -> {"memory": [rel .md], "skills": [rel SKILL.md],
#                                "schedules": [{"id", "name", "schedule", "next", "enabled"}],
#                                "packages": [{"name", "version", "sha256"}],
#                                "extras": {"available": [extra names], "installed": [{"name",
#                                           "version", "sha256", "for"}], "refused": [{"request",
#                                           "why", "where", "when"}]}}
#   (any key left out is empty); without it, the home's Markdown files are its memory. It may
#   also define home_items(home) -> [{"kind", "id", "name", "detail", "size", "changed",
#   "needs_idle"}], home_item_text(home, id) -> Markdown and home_forget(home, id) (kept). A
#   runner that adds extras on demand also defines check_extra(entry, home, request) ->
#   {"packages", "source"}, raising ValueError with the reason for a refusal, and an entry point
#   "extras" (a task: the request) that installs one in its jail; Setup checks, then Haskap
#   runs that step as an install (extra_job says where it stands).
#   A runner whose task can ask for one of its accounts (GPT Researcher's "images: modelslab")
#   defines accounts_needed(task) -> [(account id, what for)], read through _adapter_module by
#   harness.ui.plan_runs.task_accounts_missing, so a plan waits for it before Start.
# Used by: harness.ui.entry_setup_routes (an entry's Setup, Settings' Installed entries row,
#   Settings > Memory), harness.entries.schedules (the jobs Haskap fires),
#   tests/entries/test_entry_setup.py, tests/ui/test_entry_setup_ui.py.

from __future__ import annotations

import shutil
from pathlib import Path

# The Markdown files of a home the page may show: only these folders, only .md, at most this big.
SHOWN_FOLDERS = ("memories", "skills")
MAX_FILE = 512 * 1024
# The entry point that installs one Python extra into an entry's home (its task: the request).
EXTRAS_POINT = "extras"


# Returns: Whether entry point ``p`` is one only Haskap starts, in the background: a long-lived
#   service (harness.entries.services), a scheduled entry point (harness.entries.schedules), or
#   its setup step (EXTRAS_POINT). Never a plan's step, a guest's suggestion or a person's start.
def background_point(p) -> bool:
    return bool(getattr(p, "service", False) or getattr(p, "scheduled", False)
                or getattr(p, "id", "") == EXTRAS_POINT)


def _installed(entry) -> bool:
    from harness.entries import install

    try:
        return install.installed(entry) is not None
    except Exception:  # noqa: BLE001 - an installation that cannot be read is not installed
        return False


# Returns: The home's path when the entry keeps one and it exists, else None (nothing is made).
def home_path(entry) -> Path | None:
    if not entry.manifest.sandbox.home:
        return None
    from harness import paths
    from harness.entries import homes

    p = paths.data_dir() / homes.FOLDER / entry.id
    return p if p.is_dir() else None


_MODULES: dict[str, object] = {}


# Returns: The entry's adapter runner module (adapters/<id>_adapter/runner.py), loaded once.
def _adapter_module(entry):
    import importlib.util

    if entry.id not in _MODULES:
        path = entry.adapter_dir / "runner.py"
        spec = importlib.util.spec_from_file_location(
            f"haskap_setup_{entry.id.replace('-', '_')}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MODULES[entry.id] = module
    return _MODULES[entry.id]


# Returns: The adapter's home listing of ``home`` (home_listing, see the header), each key there.
def listing(entry, home: Path | None) -> dict:
    out = {"memory": [], "skills": [], "schedules": [], "packages": [], "extras": {}}
    if home is None:
        return out
    got = None
    try:
        fn = getattr(_adapter_module(entry), "home_listing", None)
        got = fn(home) if fn else None
    except Exception:  # noqa: BLE001 - a listing that fails shows the plain files
        got = None
    if got is None:
        got = {"memory": sorted(str(p.relative_to(home)) for p in home.rglob("*.md")
                                if p.is_file() and not p.is_symlink())[:200]}
    for k, default in out.items():
        if isinstance(got.get(k), type(default)):
            out[k] = got[k]
    return out


# Returns: Entry ``entry``'s Setup, or None when it is not installed or has nothing to set up:
#   {"accounts": [status with "required" and "why": harness.entries.accounts.uses], "services": [{"id", "summary"}], "home": bool (it keeps one),
#   "has_data": bool (its home holds something), "memory", "skills", "schedules", "packages",
#   "extras", "licence" (a licence it asks the person to accept:
#   harness.entries.licence_accept.status; left out when none), "cache" (the model cache it
#   keeps between runs: harness.entries.entry_cache.view; left out when none), "gpu" (it has
#   GPU environments, install.environments gpu: nvidia, whose size its page shows beside its
#   own), "optional" (its optional downloads that wait for the person's yes, each with its
#   answer kept: harness.entries.optional_terms.status; left out when none), "installed": True}.
#   An entry
#   that is not installed but asks for a licence to be accepted first has {"licence",
#   "installed": False}: its Install is refused until it is accepted.
def setup_of(entry) -> dict | None:
    m = entry.manifest
    from harness.entries import licence_accept

    licence = licence_accept.status(entry)
    if not _installed(entry):
        # A licence to accept before it is installed (install.accept) is the one thing its
        # Setup shows before then.
        return None if licence is None else {"licence": licence, "installed": False}
    services = [{"id": p.id, "summary": " ".join(p.summary.split())}
                for p in m.entry_points if getattr(p, "service", False)]
    from harness.entries import install

    gpu = bool(install.gpu_environments(entry))
    optional = _optional(entry)
    if not (m.accounts or services or m.sandbox.home or licence or m.cache or gpu or optional):
        return None
    from harness.entries import accounts, entry_cache

    home = home_path(entry)
    got = listing(entry, home)
    return {"accounts": accounts.uses(m),
            "services": services, "home": bool(m.sandbox.home),
            "has_data": bool(home is not None and any(home.iterdir())),
            **got,
            **({"licence": licence} if licence else {}),
            **({"cache": entry_cache.view(entry)} if m.cache is not None else {}),
            **({"optional": optional} if optional else {}),
            "gpu": gpu, "installed": True}


# Returns: ``entry``'s optional downloads that wait for the person's yes, with their answers
#   (harness.entries.optional_terms.status), [] for none.
def _optional(entry) -> list[dict]:
    from harness.entries import optional_terms
    from harness.entries.run import FIRST_USE_ASK_BYTES

    sets = getattr(getattr(entry.manifest, "install", None), "optional_data", None) or {}
    return optional_terms.status(entry, FIRST_USE_ASK_BYTES) if sets else []


# Records the person's Turn on (``on``) or Turn off of ``entry``'s optional download ``name`` in
# its Setup, for the text the Setup showed (``sha256``): turned on, the next run that can use it
# downloads it; turned off, no run asks about it again.
# Returns: Its optional downloads after.
# Errors: ValueError for a download it does not offer this way, or another text than its own now.
def answer_optional(entry, name: str, on: bool, sha256: str) -> list[dict]:
    from harness.entries import optional_terms

    shown = {o["set"]: o for o in _optional(entry)}
    if name not in shown:
        raise ValueError(f"{entry.manifest.name} has no optional download {name!r} to turn on")
    if sha256 != shown[name]["sha256"]:
        raise ValueError("That is not what it offers now: reopen its Setup and read it again.")
    optional_terms.decide(entry, name, "on" if on else "off", where="setup")
    return _optional(entry)


# Records that the person accepted ``entry``'s licence (the text whose sha256 the Setup showed:
# harness.entries.licence_accept), whether or not it is installed yet.
# Returns: Its licence status after.
# Errors: ValueError (licence_accept.NotAccepted) saying why it was not recorded.
def accept_licence(entry, sha256: str) -> dict:
    from harness.entries import licence_accept

    licence_accept.accept(entry, str(sha256 or ""))
    return licence_accept.status(entry)


# Returns: The installed entries with something to set up, in the catalog's order: [{"id",
#   "name", "parts": [what: "accounts", "services", "memory", "schedules", "packages",
#   "cache"],
#   "missing": [names of the accounts it needs for its main work, not connected: never an
#   optional one, a billed extra or a service's], "optional": [names of the others not
#   connected, for one quiet line]}]; [] when there is none.
def installed_with_setup() -> list[dict]:
    from harness.entries import registry

    out = []
    for e in registry.entries().values():
        s = setup_of(e)
        if s is None or not s.get("installed"):
            continue
        parts = [k for k in ("accounts", "services") if s[k]]
        if s["home"]:
            parts.append("memory")
        parts += [k for k in ("schedules", "packages") if s[k]]
        if s.get("cache"):
            parts.append("cache")
        if s["gpu"] and not parts and not s.get("licence"):
            # Only its size to show (its GPU layer's beside its own): nothing to set up.
            continue
        # Optional accounts are not "to connect": one billed to the person's own account (an
        # extra it can use), and a service's (which runs once any one of them is connected).
        optional = {a for p in e.manifest.entry_points for a in getattr(p, "service_accounts", ())}
        out.append({"id": e.id, "name": e.manifest.name, "parts": parts,
                    "missing": [a["name"] for a in s["accounts"]
                                if not a["connected"] and a.get("required")
                                and not a.get("billed") and a["id"] not in optional],
                    "optional": [a["name"] for a in s["accounts"] if not a["connected"]
                                 and not (a.get("required") and not a.get("billed")
                                          and a["id"] not in optional)]})
    return out


# Returns: The installed entries whose home holds something, for Settings > Memory, each as
#   kept() gives it.
def memories() -> list[dict]:
    from harness.entries import registry

    out = []
    for e in registry.entries().values():
        if not e.manifest.sandbox.home or not _installed(e):
            continue
        k = kept(e)
        if k["groups"]:
            out.append(k)
    return out


# What a home keeps, by kind, in the order the page lists them.
KINDS = {"skills": "Skills", "memory": "Memory", "sessions": "Sessions",
         "jobs": "Scheduled jobs", "other": "Other"}
_KIND_WORDS = {"skills": ("skill", "skills"), "memory": ("memory file", "memory files"),
               "sessions": ("session", "sessions"),
               "jobs": ("scheduled job", "scheduled jobs"),
               "other": ("other thing", "other things")}


def _tree_size(path: Path) -> tuple[int, float]:
    import os

    total, newest = 0, 0.0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for f in files:
            p = Path(root) / f
            try:
                if not p.is_symlink():
                    st = p.stat()
                    total += st.st_size
                    newest = max(newest, st.st_mtime)
            except OSError:
                continue
    return total, newest


# Returns: The readable name of a skill file's text ``text`` in folder ``slug``: its first
#   heading (up to a dash, a colon or a bracket), or its folder in words ("apple-notes" ->
#   "Apple Notes").
def readable_skill_name(text: str, slug: str) -> str:
    import re

    head = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    if head:
        return re.split(r"\s+[—–-]\s+|:\s|\s+\(", head.group(1).strip(), maxsplit=1)[0][:80]
    return " ".join(w[:1].upper() + w[1:] for w in re.split(r"[-_\s]+", slug) if w)[:80]


def _stat(p: Path) -> tuple[int, float]:
    try:
        st = p.stat()
        return st.st_size, st.st_mtime
    except OSError:
        return 0, 0.0


# Returns: The items of a home whose adapter gives none of its own (home_items): its memory
#   and skill files (from its listing) and its scheduled jobs.
def _plain_items(entry, home: Path) -> list[dict]:
    got = listing(entry, home)
    out = []
    for rel in got["skills"]:
        p = home / rel
        try:
            text = p.read_text(encoding="utf-8", errors="replace")[:65536]
        except OSError:
            text = ""
        size, at = _stat(p)
        out.append({"kind": "skills", "id": "file:" + rel, "detail": "",
                    "name": readable_skill_name(text, p.parent.name), "size": size,
                    "changed": at})
    for rel in got["memory"]:
        size, at = _stat(home / rel)
        out.append({"kind": "memory", "id": "file:" + rel, "name": Path(rel).stem,
                    "detail": "", "size": size, "changed": at})
    for j in got["schedules"]:
        out.append({"kind": "jobs", "id": "", "name": j.get("name") or j.get("id"),
                    "detail": j.get("schedule") or "", "size": 0, "changed": 0.0})
    return out


# Returns: What entry ``entry`` keeps, as Settings > Memory and its Setup show it: {"id",
#   "name", "size" (its whole home, bytes), "changed" (its newest file's time, or 0),
#   "summary" ("44 skills, 2 memory files"), "groups": [{"kind", "name", "count", "size",
#   "items": [{"id" (what Open and Forget name; "" for one that cannot be opened), "name"
#   (readable), "detail", "size", "changed", "needs_idle" (Forget only while none of its runs
#   is running)}]}]} in KINDS order, a kind with nothing left out. An adapter's runner may give
#   the items itself (home_items(home)), with home_item_text(home, id) and home_forget(home,
#   id); without them, its listing's files.
def kept(entry) -> dict:
    home = home_path(entry)
    out = {"id": entry.id, "name": entry.manifest.name, "size": 0, "changed": 0.0,
           "summary": "", "groups": []}
    if home is None:
        return out
    items = None
    try:
        fn = getattr(_adapter_module(entry), "home_items", None)
        items = fn(home) if fn is not None else None
    except Exception:  # noqa: BLE001 - a listing that fails shows the plain files
        items = None
    if items is None:
        items = _plain_items(entry, home)
    out["size"], out["changed"] = _tree_size(home)
    for kind, name in KINDS.items():
        mine = [i for i in items if i.get("kind") == kind]
        if mine:
            out["groups"].append({"kind": kind, "name": name, "count": len(mine),
                                  "size": sum(int(i.get("size") or 0) for i in mine),
                                  "items": mine})
    out["summary"] = ", ".join(f"{g['count']} {_KIND_WORDS[g['kind']][g['count'] != 1]}"
                               for g in out["groups"])
    return out


def _item(entry, item: str) -> dict | None:
    if not item:
        return None
    return next((i for g in kept(entry)["groups"] for i in g["items"] if i.get("id") == item),
                None)


# Returns: (its readable name, its text as Markdown) of what entry ``entry`` keeps as ``item``.
# Errors: ValueError for an item it does not keep.
def item_text(entry, item: str) -> tuple[str, str]:
    found = _item(entry, item)
    if found is None:
        raise ValueError("it keeps no such thing now")
    home = home_path(entry)
    if item.startswith("file:"):
        return found["name"], home_file(entry, item[5:])
    fn = getattr(_adapter_module(entry), "home_item_text", None)
    if fn is None:
        raise ValueError("this cannot be shown")
    return found["name"], str(fn(home, item) or "")[:MAX_FILE]


# Forgets what entry ``entry`` keeps as ``item``; ``running``: one of its runs is running now
# (an item that needs it idle is then refused, saying why).
# Returns: Its readable name.  Errors: ValueError saying why it was not forgotten.
def forget_item(entry, item: str, *, running: bool = False) -> str:
    found = _item(entry, item)
    if found is None:
        raise ValueError("it keeps no such thing now")
    if found.get("needs_idle") and running:
        raise ValueError(f"{entry.manifest.name} is running now: turn off its services and "
                         "let its runs end first")
    home = home_path(entry)
    if item.startswith("file:"):
        rel = item[5:]
        home_file(entry, rel)          # (checks it is one of its shown Markdown files)
        (home / rel).unlink()
    else:
        fn = getattr(_adapter_module(entry), "home_forget", None)
        if fn is None:
            raise ValueError("this cannot be forgotten here")
        fn(home, item)
    record(entry.id, f"You forgot {found['name']} "
                     f"({KINDS.get(str(found.get('kind')), 'kept').lower()}).")
    return found["name"]


# ------------------------------------------------------------------ its setup's activity

ACTIVITY = "entry-setup-activity"
MAX_ACTIVITY = 50


def _activity_path(entry_id: str) -> Path:
    from harness import paths

    return paths.state_dir() / ACTIVITY / f"{entry_id}.jsonl"


# Records ``words`` in entry ``entry_id``'s setup activity (what was added, refused or forgotten
# on its page, and its services turned on or off), once per ``key`` when one is given.
def record(entry_id: str, words: str, key: str = "") -> None:
    import json
    import time

    from harness.paths import guard_write

    path = _activity_path(entry_id)
    rows = list(reversed(activity(entry_id, MAX_ACTIVITY)))
    if key and any(r.get("key") == key for r in rows):
        return
    rows.append({"at": time.time(), "words": str(words)[:500], "key": key})
    guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows[-MAX_ACTIVITY:]),
                   encoding="utf-8")
    tmp.replace(path)


# Returns: Entry ``entry_id``'s setup activity, newest first (at most ``limit``).
def activity(entry_id: str, limit: int = 10) -> list[dict]:
    import json

    try:
        lines = _activity_path(entry_id).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return list(reversed(out))[:limit]


# Returns: Where adding a Python extra stands, from its setup step ``job`` (a run Haskap
#   started for it, under every control of a run, never shown as one): {"job", "request",
#   "state": adding | added | failed, "words"}; recorded in its setup activity once it ends.
# Errors: ValueError for a job that is not one of its setup steps.
def extra_job(state, entry, job: str) -> dict:
    from harness.ui import host_runs

    ui = host_runs._ui_dir(state, job)
    started = host_runs._read(ui / "started.json") or {}
    if not isinstance(started, dict) or started.get("entry") != entry.id \
            or started.get("purpose") != "setup":
        raise ValueError("no such install")
    wf = host_runs._read(ui / "workflow.json") or {}
    task = str(((wf.get("nodes") or [{}])[0] if isinstance(wf, dict) else {}).get("task") or "")
    d = host_runs._describe(host_runs.root_of(state) / job)
    st = str((d or {}).get("state") or "")
    status = (d or {}).get("status") or {}
    if d is None or st == "running" or (st == "interrupted" and host_runs._busy(job)):
        return {"job": job, "request": task, "state": "adding",
                "words": f"Adding {task}: each file is checked against its lock's sha256, and "
                         "what its lock pins only as source is built here…"}
    if st == "ended" and status.get("outcome") == "completed":
        words = f"Added {task}. Each file was checked against its lock's sha256."
        record(entry.id, words, key=f"extra:{job}")
        return {"job": job, "request": task, "state": "added", "words": words}
    why = _step_failure(host_runs.root_of(state) / job) or str(
        status.get("detail") or "it stopped before it finished")
    words = f"Could not add {task}: {why}"
    record(entry.id, words, key=f"extra:{job}")
    return {"job": job, "request": task, "state": "failed", "words": words}


# Returns: Why the setup step in ``folder`` failed, from its entry's outcome ("" when not said).
def _step_failure(folder: Path) -> str:
    import json

    try:
        lines = (folder / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("event") == "adapter_finished" and r.get("detail"):
            return str(r["detail"])[:400]
    return ""


# Returns: The text of Markdown file ``rel`` of the entry's home, for its pop-up.
# Errors: ValueError for a file outside its shown folders, not Markdown, a link or too big.
def home_file(entry, rel: str) -> str:
    home = home_path(entry)
    if home is None:
        raise ValueError("it keeps no home here")
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] not in SHOWN_FOLDERS \
            or p.suffix.lower() != ".md":
        raise ValueError("only its memory and skill files can be shown")
    f = home / p
    # Its memory folders may be links into the home itself; never a file outside it.
    real = f.resolve()
    if home.resolve() not in real.parents or f.is_symlink() or not real.is_file():
        raise ValueError("no such file")
    if real.stat().st_size > MAX_FILE:
        raise ValueError("the file is too big to show")
    return real.read_text(encoding="utf-8", errors="replace")


# Checks Python extra ``request`` for the entry's home through its adapter's check_extra (its
# own lock's packages only), before Setup starts the run of its extras entry point that
# installs it (each wheel checked against its lock's sha256, a source-only one built there).
# Returns: {"packages": [names it brings], "source": [those built from source]}.
# Errors: ValueError, saying why, when it adds no extras on demand or refused the request (the
#   refusal is also recorded in its home, so Setup lists it).
def add_extra(entry, request: str) -> dict:
    fn = getattr(_adapter_module(entry), "check_extra", None)
    if fn is None or not entry.manifest.sandbox.home or not any(
            p.id == EXTRAS_POINT for p in entry.manifest.entry_points):
        raise ValueError(f"{entry.manifest.name} takes no Python extras here")
    from harness.entries import homes

    return fn(entry, homes.home(entry.id), str(request or "").strip())


# Deletes everything the entry's home holds (its memory, skills, jobs, history, packages).
# ``running``: one of its runs is running now (its service among them), which would lose what
# it is doing: refused then, saying why.
# Returns: Whether there was anything.  Errors: ValueError while it is running.
def delete_home(entry, *, running: bool = False) -> bool:
    home = home_path(entry)
    if home is None:
        return False
    if running:
        raise ValueError(f"{entry.manifest.name} is running now: turn off its services and let "
                         "its runs end first")
    shutil.rmtree(home)
    record(entry.id, "You forgot everything it kept.")
    return True


# Clears entry ``entry``'s model cache (Clear on its Setup: harness.entries.entry_cache.clear),
# recorded in its setup activity; refused while one of its runs is running (``running``) or
# holds the cache.
# Returns: Its cache's view after (entry_cache.view), with "freed": the space freed.
# Errors: ValueError saying why it was not cleared.
def clear_cache(entry, *, running: bool = False) -> dict:
    from harness.entries import entry_cache, sizes

    if entry.manifest.cache is None:
        raise ValueError(f"{entry.manifest.name} keeps no model cache")
    if running:
        raise ValueError("a run of it is using its model cache now: clear it once that run ends")
    freed = entry_cache.clear(entry)
    record(entry.id, f"You cleared its model cache ({entry.manifest.cache.what}"
                     + (f", {sizes.words(freed)}" if freed else "") + "): its next run downloads "
                     "them again.")
    return {**entry_cache.view(entry), "freed": freed}
