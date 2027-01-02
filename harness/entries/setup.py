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
#   and the model cache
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
#   (any key left out is empty; a schedule may also name the run it goes on from and its task,
#   "run": {"from", "task"}: harness.entries.schedules, which also reads home_jobs(home), the
#   jobs with "schedule", "next_run_at" and "created_at", where there is no cron/jobs.json);
#   without it, the home's Markdown files are its memory. It may also define home_items(home) -> [{"kind", "id", "name", "detail", "size", "changed",
#   "needs_idle", "use"}], home_item_text(home, id) -> Markdown, home_forget(home, id) (kept) and
#   home_use(home, id), for an item its "use" (a button's words) waits for the person's yes. A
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

import copy
import os
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from adapters._shared.injail import plain_file
from harness.platform import native
from harness.runtime import anchored
from harness.ui.words import Said

# The Markdown files of a home the page may show: only these folders, only .md, at most this big.
SHOWN_FOLDERS = ("memories", "skills")
MAX_FILE = 512 * 1024
# How many names are shown of what an entry kept before each project had its own.
SHOWN_NAMES = 300
# The signs that turn the writing direction of what follows.
_BIDI = frozenset("\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
# The entry point that installs one Python extra into an entry's home (its task: the request).
EXTRAS_POINT = "extras"


# A refusal of an entry's Setup, kept as its saying (harness.ui.words.Said): str() of one is its
#   English (what a log or a test reads); the page is shown it in the person's language
#   (harness.ui.words.said_error_text in harness.ui.entry_setup_routes).
class SetupRefused(Said, ValueError):
    pass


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


# Returns: The home's path when the entry keeps one and it exists, or something of it does beside it (an earlier
#   version deleted its home alone, or the disk the person moved it to is not there now), else None. Nothing is made.
def home_path(entry) -> Path | None:
    if not entry.manifest.sandbox.home:
        return None
    from harness import paths
    from harness.entries import homes

    p = paths.data_dir() / homes.FOLDER / entry.id
    return p if p.is_dir() or _beside(entry) is not None else None


# Returns: What Haskap put beside that home for entry ``entry`` (harness.entries.homes.programs), None for nothing.
def _beside(entry) -> Path | None:
    from harness import paths
    from harness.entries import homes

    p = homes.programs(paths.data_dir() / homes.FOLDER / entry.id)
    return p if p.is_dir() else None


_MODULES: dict[str, object] = {}


# Returns: The entry's adapter runner module (adapters/<id>_adapter/runner.py), loaded once; for
#   one of the person's custom entries, its hooks, each called in a sandbox of its own.
def _adapter_module(entry):
    import importlib.util

    if entry.custom:
        from harness.custom_entries import confined

        return confined.Hooks(entry)
    if entry.id not in _MODULES:
        path = entry.adapter_dir / "runner.py"
        spec = importlib.util.spec_from_file_location(
            f"haskap_setup_{entry.id.replace('-', '_')}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MODULES[entry.id] = module
    return _MODULES[entry.id]


# What a custom entry keeps apart for each project (harness.entries.project_homes) is listed together, each thing's id
#   and path after its project's name and a colon; such an entry's hooks are called for each project by itself, a few at
#   once, and again for one only when something in its folder changed (or, for its jobs' times, a minute went by).
#   A project that began with nothing of what was kept before (project_homes.waits) has an item of Haskap's own, BEFORE,
#   whose Use is the person's yes to it, and whose Forget is their no.
_AT_ONCE, _LISTING_S, BEFORE = 4, 50.0, "haskap-before"
_LISTED: dict[tuple, tuple] = {}


# Returns: [(the name before the colon, "" for an entry that keeps nothing apart; the folder its hooks are asked about)].
def _views(entry, home: Path) -> list[tuple[str, Path]]:
    from harness.entries import project_homes

    return project_homes.views(entry, home)


# Returns: What ``ask`` answers for each of ``views`` of entry ``entry``, in their order.
def _for_each(entry, views: list, what: str, ask) -> list:
    if len(views) == 1 and not views[0][0]:
        return [ask(views[0][1])]

    def one(at: Path):
        key, stamp, now = (entry.id, what, str(at)), (entry.digest, *_tree_size(at)), time.monotonic()
        had = _LISTED.get(key)
        if had is None or had[0] != stamp or now - had[1] > _LISTING_S and had[2]:
            got = ask(at)
            # (Kept until the folder changes, when no time in it changes by itself.)
            timed = not isinstance(got, dict) or bool(got.get("schedules"))
            had = _LISTED[key] = (stamp, now, timed, got)
        return copy.deepcopy(had[3])

    with ThreadPoolExecutor(_AT_ONCE) as pool:
        return list(pool.map(one, [at for _name, at in views]))


# Returns: (the folder that ``item``, an id or a path of a listing of entry ``entry``'s, is about; the item's own id).
# Errors: SetupRefused when it keeps no such thing.
def _place_of(entry, item: str) -> tuple[Path, str]:
    from harness.entries import project_homes

    home = home_path(entry)
    if home is None:
        raise SetupRefused("It keeps no home here.")
    if not project_homes.apart(entry):
        return home, BEFORE if item.endswith(f":{BEFORE}") else item
    name, _, own = item.partition(":")
    at = next((at for n, at in _views(entry, home) if n == name), None)
    if at is None or not own:
        raise SetupRefused("It keeps no such thing now.")
    return at, own


# Returns: What view ``name`` of an entry's home is called on the page; ``names``: all of them.
def _view_words(name: str, names: list[str]) -> str:
    from harness.entries import project_homes, project_names
    from harness.ui.words import tr

    if name == project_homes.EARLIER:
        return tr("Kept before each project had its own")
    if name == project_names.NONE:
        return tr("Runs on no project")
    return tr("Project {name}", name=project_names.shown({name, *names} - {project_homes.EARLIER})[name])


# Returns: The adapter's home listing of ``home`` (home_listing, see the header), each key there.
def listing(entry, home: Path | None) -> dict:
    if home is None:
        return _listing_of(entry, None)
    views = _views(entry, home)
    if len(views) == 1 and not views[0][0]:
        return _listing_of(entry, home)
    out, extras = _listing_of(entry, None), []
    for name, got in _jobs_once(entry, views, _for_each(entry, views, "listing", lambda at: _listing_of(entry, at))):
        out["memory"] += [f"{name}:{rel}" for rel in got["memory"]]
        out["skills"] += [f"{name}:{rel}" for rel in got["skills"]]
        out["schedules"] += [{**j, "id": f"{name}:{j.get('id') or ''}", "kept_for": name} for j in got["schedules"]]
        out["packages"] += [p for p in got["packages"] if p not in out["packages"]]
        extras.append(got["extras"])
    for key in ("available", "installed", "refused"):
        rows: list = []
        for one in extras:
            found = one.get(key) if isinstance(one.get(key), list) else []
            rows += [x for x in found if x not in rows]
        if rows:
            out["extras"][key] = rows
    return out


# Returns: [(a view's name, its listing)] of entry ``entry``'s ``views`` with their ``listings``. A job that was there
#   before the projects were apart was copied to each of them: it goes on once, where the run it goes on from worked, and
#   one that goes on from none where the runs on no project are, as it did then (project_names.of_run). While the runs
#   there wait for the person's yes to what was kept before, it is listed there, off ("before": whether it was on).
def _jobs_once(entry, views: list, listings: list) -> list[tuple[str, dict]]:
    from harness.entries import project_homes

    rows = [(name, got) for (name, _at), got in zip(views, listings, strict=True)]
    old = next((got["schedules"] for name, got in rows if name == project_homes.EARLIER), [])
    place = _set_on(entry, old)
    out = [(name, {**got, "schedules": [j for j in got["schedules"] if name != project_homes.EARLIER
                                        and place.get(str(j.get("id") or ""), name) == name]}) for name, got in rows]
    for where in sorted(set(place.values())):
        if not project_homes.waits(entry, where):
            continue
        there = {str(j.get("id") or "") for name, got in out if name == where for j in got["schedules"]}
        late = [{**j, "enabled": False, "before": j.get("enabled", True) is not False}
                for j in old if place[jid := str(j.get("id") or "")] == where and jid not in there]
        out.append((where, {"memory": [], "skills": [], "packages": [], "extras": {}, "schedules": late}))
    return out


# Returns: {the id of each of ``jobs``, entry ``entry``'s: the name of the project that the run it goes on from worked on}.
def _set_on(entry, jobs: list) -> dict[str, str]:
    from harness.entries import project_names

    runs = {str(j.get("id") or ""): str(j["run"].get("from") or "") if isinstance(j.get("run"), dict) else "" for j in jobs}
    places = {run: project_names.of_run(run, entry.id) for run in set(runs.values())}
    return {i: places[run] for i, run in runs.items()}


# What Haskap itself says of a job, and what is said of one that waits for the person: by an adapter that is told what they
#   saw of it as they turned it on (its home_turn_job takes "seen"), and by no other.
_OURS, _WAITING = ("before", "kept_for"), ("waits", "held", "why", "shows", "does", "unknown")


# Returns: ``jobs`` as entry ``entry``'s adapter, or the file its runs write, lists them, without what neither may say.
def plain_jobs(entry, jobs) -> list[dict]:
    import inspect

    found = [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else []
    if not any(k in j for j in found for k in (*_OURS, *_WAITING)):
        return found
    fn = getattr(_adapter_module(entry), "home_turn_job", None)
    told = fn is not None and "seen" in inspect.signature(fn).parameters
    no = _OURS if told else (*_OURS, *_WAITING)
    return [{k: v for k, v in j.items() if k not in no} for j in found]


# Returns: The listing (as above) of one folder, ``home``.
def _listing_of(entry, home: Path | None) -> dict:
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
        got = {"memory": native.part("sizes").ending_in(home, ".md")}
    for k, default in out.items():
        if isinstance(got.get(k), type(default)):
            out[k] = got[k]
    out["schedules"] = plain_jobs(entry, out["schedules"])
    files = [rel for rel in out["memory"] if isinstance(rel, str)]
    out["memory"] = _listed(home, files)
    out["memory_more"] = len(files) - len(out["memory"])
    return out


# So many of a home's memory files are listed.
MEMORY_FILES = 200


# Returns: Those of ``rels``, files of ``home``, that are listed, in their order: all, or where there are more, half of them
#   the longest unchanged and the last changed ones of the home, and then the first few of each folder, by the same, and
#   folders further up before those further in. (A run can write thousands, in as many folders: they do not hide those
#   that were there long before. How many are not listed is said.)
def _listed(home: Path, rels: list[str]) -> list[str]:
    if len(rels) <= MEMORY_FILES:
        return rels

    def changed(rel: str) -> int:
        try:
            return (home / rel).lstat().st_ctime_ns
        except OSError:
            return 0

    folders: dict[str, list[tuple[int, str]]] = {}
    every = sorted((changed(rel), rel) for rel in rels)
    for at, rel in every:
        folders.setdefault(rel.rpartition("/")[0], []).append((at, rel))
    order = sorted((min(n, len(files) - 1 - n), rel.count("/"), rel)
                   for files in folders.values() for n, (_at, rel) in enumerate(files))
    some = MEMORY_FILES // 4
    first = dict.fromkeys(rel for _at, rel in (*every[:some], *every[-some:]))
    for _turn, _deep, rel in order:
        if len(first) >= MEMORY_FILES:
            break
        first[rel] = None
    return [rel for rel in rels if rel in first]


# Returns: Whether entry can be upgraded on this computer (harness.entries.local_pins).
def _upgradable(entry) -> bool:
    from harness.entries import local_pins

    return local_pins.upgradable(entry)


# Returns: Its version as its Setup shows it (harness.entries.local_pins.view).
def _version(entry) -> dict:
    from harness.entries import local_pins

    return local_pins.view(entry)


# The sign-ins of sites the person chose from a browser on this computer for a pack that reads
#   them (manifest pack.browser_signins; its adapter folder's browser_signins.py).
# Returns: The module of entry's adapter that keeps them (for a custom entry, whose code never
#   runs here, Haskap's own for the same: gstack's, which keeps each entry's choice by its id).
def signins_module(entry):
    import importlib

    if entry.custom:
        return importlib.import_module("adapters.gstack_adapter.browser_signins")
    return importlib.import_module(f"adapters.{entry.adapter_dir.name}.browser_signins")


# Returns: What entry's Setup shows of them: {"chosen": {"browser", "profile", "label", "sites"}
#   or None, "here": whether this computer has a browser it reads}.
def browser_signins(entry) -> dict:
    mod = signins_module(entry)
    return {"chosen": mod.chosen(entry.id), "here": bool(mod.platform())}


# Returns: Entry ``entry``'s Setup (every entry has one: its page shows its size in it):
#   {"accounts": [status with "required" and "why": harness.entries.accounts.uses, its words in
#   the person's language: accounts.shown], "services": [{"id", "summary"}], "home": bool (it keeps one),
#   "has_data": bool (its home holds something), "memory", "skills", "schedules", "packages",
#   "extras", "licence" (a licence it asks the person to accept:
#   harness.entries.licence_accept.status; left out when none), "cache" (the model cache it
#   keeps between runs: harness.entries.entry_cache.view; left out when none), "gpu" (it has
#   GPU environments, install.environments gpu: nvidia, whose size its page shows beside its
#   own), "optional" (its optional downloads that wait for the person's yes, each with its
#   answer kept: harness.entries.optional_terms.status; left out when none), "desktop" (what it offers
#   on the person's own desktop: harness.entries.desktop_helpers.view; left out when none), "installed": True}.
#   An entry that is not installed has {"installed": False, "accounts", "services", "home"}, with
#   "licence" when it asks for one to be accepted first (its Install is refused until it is): its
#   accounts can be connected before it is installed too, the same as after.
def setup_of(entry) -> dict | None:
    m = entry.manifest
    from harness.entries import licence_accept

    licence = licence_accept.status(entry)
    if not _installed(entry):
        from harness.entries import accounts

        # Before it is installed its Setup says its size (drawn from its card), the licence it
        # asks accepted first, if any (install.accept), and its accounts, with Connect: an
        # account is connected whenever, before the entry is installed as well as after, because
        # connecting one only saves a key (accounts.save), which needs no install (the Hermes
        # precedent: you can connect whenever). Its services are listed too, so a service's
        # accounts are grouped the same way once it runs. A sandbox sign-in still waits for
        # install (it runs the vendor's sign-in in the entry's own sandbox).
        services = [{"id": p.id, "summary": " ".join(p.summary.split())}
                    for p in m.entry_points if getattr(p, "service", False)]
        return {"installed": False, "accounts": accounts.shown(accounts.uses(m)),
                "services": services, "home": bool(m.sandbox.home),
                **({"licence": licence} if licence is not None else {})}
    services = [{"id": p.id, "summary": " ".join(p.summary.split())}
                for p in m.entry_points if getattr(p, "service", False)]
    from harness.entries import install

    gpu = bool(install.gpu_environments(entry))
    optional = _optional(entry)
    from harness.entries import desktop_helpers

    desktop = desktop_helpers.view(entry)
    # (Every entry has a Setup: its size at least.)
    from harness.entries import accounts, entry_cache

    home = home_path(entry)
    got = listing(entry, home)
    # (Its accounts' words in the person's language: accounts.shown; what they are stays.)
    return {"accounts": accounts.shown(accounts.uses(m)),
            "services": services, "home": bool(m.sandbox.home),
            "has_data": bool((home is not None and home.is_dir() and any(home.iterdir())) or _beside(entry)),
            **got,
            **({"licence": licence} if licence else {}),
            **({"cache": entry_cache.view(entry)} if m.cache is not None else {}),
            **({"optional": optional} if optional else {}),
            **({"browser_signins": browser_signins(entry)}
               if m.pack is not None and m.pack.browser_signins else {}),
            **({"desktop": desktop} if desktop else {}),
            **({"version": _version(entry)} if _upgradable(entry) else {}),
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
        raise SetupRefused("{entry} has no optional download {download} to turn on.",
                           entry=entry.manifest.name, download=repr(name))
    if sha256 != shown[name]["sha256"]:
        raise SetupRefused("That is not what it offers now: reopen its Setup and read it again.")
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


# Returns: The catalog's entries, then the person's own custom ones that can be used now; with ``hidden``
#   also those that the Experiments, being off, hide (harness.custom_entries.registry.entries), and with
#   ``naming`` only those of the catalog whose manifest gives one of these fields (registry.naming).
def every_entry(hidden: bool = False, naming: tuple[str, ...] = ()) -> list:
    from harness.custom_entries import registry as custom
    from harness.entries import registry

    listed = registry.naming(*naming) if naming else registry.entries()
    return [*listed.values(), *custom.entries(usable=True, hidden=hidden).values()]


# Returns: The installed entries with something to set up, in the catalog's order: [{"id",
#   "name", "parts": [what: "accounts", "services", "memory", "schedules", "packages",
#   "cache"],
#   "missing": [names of the accounts it needs for its main work, not connected: never an
#   optional one, a billed extra or a service's], "optional": [names of the others not
#   connected, for one quiet line]}]; [] when there is none.
def installed_with_setup() -> list[dict]:
    out = []
    for e in every_entry():
        # (Asked before the rest is read: most entries are not installed.)
        s = setup_of(e) if _installed(e) else None
        if s is None or not s.get("installed"):
            continue
        parts = [k for k in ("accounts", "services") if s[k]]
        if s["home"]:
            parts.append("memory")
        parts += [k for k in ("schedules", "packages") if s[k]]
        if s.get("cache"):
            parts.append("cache")
        if not parts and not s.get("licence") and not s.get("optional"):
            # Only its size to show (and its GPU layer's beside it): nothing to set up.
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
    out = []
    for e in every_entry():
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


# Returns: (how long the files below ``path`` are together, when the newest was changed, 0 for none).
def _tree_size(path: Path) -> tuple[int, float]:
    return native.part("sizes").files(path)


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


# One Markdown file each that a home keeps, though it may lie there more than once: what a project has of its own
#   (adapters/_shared/own_sessions.py) is there still under the names it had in earlier versions, or where every
#   project's was together.
# Returns: {the file: (its project's name, "" for none, and the files it lies in, it first)}.
def _once(home: Path, rels: list[str]) -> dict[str, tuple[str, list[str]]]:
    from adapters._shared import own_sessions
    from harness.entries import project_names

    def spelled(name: str) -> str:
        return re.sub(r"[^a-z0-9]", "-", name.lower())

    had = {n: {spelled(x) for x in names} for n, names in project_names.noted().items()}
    things: dict[tuple, list[str]] = {}
    rest = []
    for rel in sorted(rels, key=lambda r: not r.startswith(own_sessions.APART + "/")):
        parts, name = rel.split("/"), ""
        if parts[0] == own_sessions.APART and len(parts) > 2:
            name, parts = parts[1], parts[2:]
        if name.startswith(own_sessions.MAKING):
            continue
        if not name and not any(spelled(p) in names for names in had.values() for p in parts):
            name = next(filter(None, map(project_names.spelled_in, parts)), "")
        if not name:
            rest.append(rel)
            continue
        things.setdefault((name, *("" if spelled(p) == spelled(name) or spelled(p) in had.get(name, ()) else p
                                   for p in parts)), []).append(rel)
    for rel in rest:
        parts = rel.split("/")
        whose = [n for n, names in had.items() if any(spelled(p) in names for p in parts)]
        keys = [(n, *("" if spelled(p) in had[n] else p for p in parts)) for n in whose]
        same = [k for k in keys if k in things]
        if not whose:
            # (Not said to be a project's: it is one's when it is what that project has in the same place.)
            same = [k for k, files in things.items() if k[0] and list(k[1:]) == parts and _same(home, files[0], rel)]
        for k in same:
            things[k].append(rel)
        if not same:
            things.setdefault(keys[0] if keys else ("", rel), []).append(rel)
    return {files[0]: (k[0], files) for k, files in things.items()}


# Returns: Whether ``rel`` of a home is in the folder of one project. What is not is every project's, and what its path says
#   is no more than a name: a run on any of them may have written it there.
def _apart(rel: str) -> bool:
    from adapters._shared import own_sessions

    return rel.startswith(own_sessions.APART + "/")


# Returns: What the person is told of whose the ``files`` of one thing are (_once) that is said to be of ``project``.
def _whose(project: str, files: list[str]) -> str:
    if not _apart(files[0]):
        from harness.runtime import text_words

        return f"every project's, under the name {text_words.named(project)}"
    return project if all(map(_apart, files)) else f"{project}, also every project's"


def _same(home: Path, one: str, other: str) -> bool:
    try:
        return plain_file.read_bytes(home / one, home, MAX_FILE) == plain_file.read_bytes(home / other, home, MAX_FILE)
    except OSError:
        return False


# Returns: The items of a home whose adapter gives none of its own (home_items): its memory
#   and skill files (from its listing) and its scheduled jobs.
def _plain_items(entry, home: Path) -> list[dict]:
    from harness.entries import project_names

    got = _listing_of(entry, home)
    out = []
    for rel in got["skills"]:
        p = home / rel
        try:
            text = plain_file.read_bytes(p, home, 262144).decode("utf-8", "replace")[:65536]
        except OSError:
            text = ""
        size, at = _stat(p)
        out.append({"kind": "skills", "id": "file:" + rel, "detail": "",
                    "name": readable_skill_name(text, p.parent.name), "size": size,
                    "changed": at})
    things = _once(home, got["memory"])
    words = project_names.shown({project for project, _files in things.values() if project})
    for rel, (project, files) in things.items():
        size, at = _stat(home / rel)
        out.append({"kind": "memory", "id": "file:" + rel, "name": Path(rel).stem,
                    "detail": _whose(words[project], files) if project else "", "size": size, "changed": at})
    if more := got["memory_more"]:
        out.append({"kind": "memory", "id": "", "name": f"{more:,} more {'file' if more == 1 else 'files'}", "more": more,
                    "detail": "not listed here: there are too many", "size": 0, "changed": 0.0})
    for j in got["schedules"]:
        out.append({"kind": "jobs", "id": "", "name": j.get("name") or j.get("id"),
                    "detail": j.get("schedule") or "", "size": 0, "changed": 0.0})
    return out


# Returns: What entry ``entry`` keeps, as Settings > Memory and its Setup show it: {"id",
#   "name", "size" (its whole home, bytes), "changed" (its newest file's time, or 0),
#   "summary" ("44 skills, 2 memory files"), "groups": [{"kind", "name", "count", "size",
#   "items": [{"id" (what Open and Forget name; "" for one that cannot be opened), "name"
#   (readable), "detail", "size", "changed", "needs_idle" (Forget only while none of its runs
#   is running), "use" (the words of the button that says yes to one that waits for it, else
#   absent)}]}], "moved" (the folder the person moved its home to, else absent)}, the groups in
#   KINDS order, a kind with nothing left out. An adapter's runner may give the items itself
#   (home_items(home)), with home_item_text(home, id) and home_forget(home, id); without them,
#   its listing's files.
def kept(entry) -> dict:
    from harness.entries import pack_kept, project_homes

    home = home_path(entry)
    out = {"id": entry.id, "name": entry.manifest.name, "size": 0, "changed": 0.0,
           "summary": "", "groups": []}
    if home is None:
        return out
    if home.is_symlink():
        out["moved"] = os.path.realpath(home)      # (Also of a link that leads to itself.)
    items, views = [], _views(entry, home)
    for (name, _at), found in zip(views, _for_each(entry, views, "items", lambda at: _items_of(entry, at)), strict=True):
        if not name:
            items = found
            continue
        # (Each with whose it is.)
        whose = _view_words(name, [n for n, _a in views])
        items += [{**i, "id": f"{name}:{i['id']}" if i.get("id") else "",
                   "detail": " · ".join(x for x in (whose, str(i.get("detail") or "")) if x)}
                  for i in found if isinstance(i, dict) and i.get("id") != BEFORE]
        if project_homes.waits(entry, name):
            items.append(_before_item(name, whose, *_tree_size(home)))
    if not project_homes.apart(entry):
        # (One whose home is every project's, but for some of its folders.)
        found = [_tree_size(p) for p in _before_folders(entry, home)] or [(0, 0.0)]
        late = pack_kept.waiting_ones(entry, home)
        items = [*items, *(_before_item(name, _view_words(name, late), sum(s for s, _ in found), max(t for _, t in found))
                           for name in late)]
    # (A run may have chosen it.)
    items = [{**i, "name": _plain(str(i.get("name") or "")), "detail": _plain(str(i.get("detail") or ""))}
             for i in items if isinstance(i, dict)]
    # (With what Haskap put beside it: harness.entries.homes.programs.)
    sizes = [_tree_size(p) for p in (home, _beside(entry)) if p is not None and p.is_dir()] or [(0, 0.0)]
    out["size"], out["changed"] = sum(s for s, _ in sizes), max(at for _, at in sizes)
    for kind, name in KINDS.items():
        mine = [i for i in items if i.get("kind") == kind]
        if mine:
            out["groups"].append({"kind": kind, "name": name, "count": sum(i.get("more") or 1 for i in mine),
                                  "size": sum(int(i.get("size") or 0) for i in mine),
                                  "items": mine})
    out["summary"] = ", ".join(f"{g['count']} {_KIND_WORDS[g['kind']][g['count'] != 1]}"
                               for g in out["groups"])
    return out


# Returns: The item (as kept gives them) BEFORE of project ``name``, called ``whose`` on the page.
def _before_item(name: str, whose: str, size: int, changed: float) -> dict:
    from harness.ui.words import tr

    return {"kind": "other", "id": f"{name}:{BEFORE}", "detail": whose, "size": size, "changed": changed,
            "name": tr("What it kept before each project had its own"), "use": tr("Use it here"), "needs_idle": True}


# Returns: The folders with what entry ``entry`` kept in ``home`` before each project had its own.
def _before_folders(entry, home: Path) -> list[Path]:
    from harness.entries import pack_kept, project_homes

    return [home] if project_homes.apart(entry) else [home / p for p in pack_kept.apart(entry) if (home / p).is_dir()]


# Returns: The items (as kept gives them) of one folder ``home`` of what entry ``entry`` keeps.
def _items_of(entry, home: Path) -> list[dict]:
    try:
        fn = getattr(_adapter_module(entry), "home_items", None)
        items = fn(home) if fn is not None else None
    except Exception:  # noqa: BLE001 - a listing that fails shows the plain files
        items = None
    return items if items is not None else _plain_items(entry, home)


# Returns: ``text`` on one line, with a sign in place of each character that only changes how the ones around it are shown.
def _plain(text: str) -> str:
    return "".join("\ufffd" if unicodedata.category(c) in ("Cc", "Cs") or c in _BIDI else c for c in " ".join(text.split()))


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
        raise SetupRefused("It keeps no such thing now.")
    home, own = _place_of(entry, item)
    if own == BEFORE:
        return found["name"], _before_words(entry)
    if own.startswith("file:"):
        text = _markdown(home, own[5:])
        # (What lies elsewhere too, and says something else, is not passed over: an agent may read that one.)
        files = _once(home, _listing_of(entry, home)["memory"]).get(own[5:], ("", []))[1][1:]
        for file in files:
            other = _markdown(home, file)
            if other != text:
                text += f"\n\n---\n\nAlso kept in `{_plain(file).replace('`', '')}`:\n\n{other}"
        return found["name"], text
    fn = getattr(_adapter_module(entry), "home_item_text", None)
    if fn is None:
        raise SetupRefused("This cannot be shown.")
    return found["name"], str(fn(home, own) or "")[:MAX_FILE]


# Forgets what entry ``entry`` keeps as ``item``; ``running``: one of its runs is running now
# (an item that needs it idle is then refused, saying why).
# Returns: Its readable name.  Errors: ValueError saying why it was not forgotten.
def forget_item(entry, item: str, *, running: bool = False) -> str:
    found = _item(entry, item)
    if found is None:
        raise SetupRefused("It keeps no such thing now.")
    if found.get("needs_idle") and running:
        raise SetupRefused("{name} is running now: turn off its services and let its runs end "
                           "first.", name=entry.manifest.name)
    home, own = _place_of(entry, item)
    if own == BEFORE:
        from harness.entries import project_homes

        project_homes.stays(entry, item.partition(":")[0])
    elif own.startswith("file:"):
        rel = own[5:]
        _markdown(home, rel)
        # (Everywhere it lies, but where another project's is kept there too: else it would be listed again.)
        things = _once(home, _listing_of(entry, home)["memory"])
        others = {f for of, (_p, files) in things.items() if of != rel for f in files}
        # (Its memory folder may be a link into the home: the file is deleted where it is, through no other link.)
        real = home.resolve()
        try:
            for file in (rel, *(f for f in things.get(rel, ("", ()))[1] if f != rel and f not in others)):
                anchored.unlink(real, (home / file).resolve().relative_to(real).as_posix())
        except (OSError, ValueError):
            raise SetupRefused("There is no such file.") from None
    else:
        fn = getattr(_adapter_module(entry), "home_forget", None)
        if fn is None:
            raise SetupRefused("This cannot be forgotten here.")
        fn(home, own)
    return found["name"]


# Lets entry ``entry`` use what it keeps as ``item``, which waited for the person's yes (its "use"); ``running``: as
#   forget_item's.
# Returns: Its readable name.  Errors: ValueError saying why it cannot be used.
def use_item(entry, item: str, *, running: bool = False) -> str:
    found = _item(entry, item)
    if found is None or not found.get("use"):
        raise SetupRefused("It keeps no such thing now.")
    home, own = _place_of(entry, item)
    if own == BEFORE:
        from harness.entries import project_homes

        if running:
            raise SetupRefused("{name} is running now: turn off its services and let its runs end "
                               "first.", name=entry.manifest.name)
        project_homes.use(entry, item.partition(":")[0])
    else:
        _adapter_module(entry).home_use(home, own)
    return found["name"]


# Returns: What the page says, as Markdown, of what entry ``entry`` kept before each project had its own: where it is, whose
#   it may be, and the names of its files.
def _before_words(entry) -> str:
    from harness.entries import homes, pack_kept
    from harness.ui.words import tr

    home, found = homes.home(entry.id), []
    for at, folders, files in (x for top in _before_folders(entry, home) for x in os.walk(top)):
        # (What the projects have by now is theirs.)
        folders[:] = sorted(f for f in folders if (Path(at, f) != home / pack_kept.FOLDER))
        found += [Path(at, f).relative_to(home).as_posix() for f in sorted(files)]
        if len(found) > SHOWN_NAMES:
            break
    names = "".join("- `" + "".join(c if c.isprintable() and c != "`" else "?" for c in f) + "`\n" for f in found[:SHOWN_NAMES])
    more = "\n" + tr("And more.") + "\n" if len(found) > SHOWN_NAMES else ""
    return tr("A run on any of your projects may have written this. It can say where {name} sends your keys and what it "
              "starts. Use it here only if you trust every project {name} worked on. It is in {folder}.",
              name=entry.manifest.name, folder=str(home)) + "\n\n" + names + more


# Returns: Where adding a Python extra stands, from its setup step ``job`` (a run Haskap
#   started for it, under every control of a run, never shown as one): {"job", "request",
#   "state": adding | added | failed, "words"}.
# Errors: ValueError for a job that is not one of its setup steps.
def extra_job(state, entry, job: str) -> dict:
    from harness.ui import host_runs

    ui = host_runs._ui_dir(state, job)
    started = host_runs._read(ui / "started.json") or {}
    if not isinstance(started, dict) or started.get("entry") != entry.id \
            or started.get("purpose") != "setup":
        raise SetupRefused("There is no such install.")
    wf = host_runs._read(ui / "workflow.json") or {}
    task = str(((wf.get("nodes") or [{}])[0] if isinstance(wf, dict) else {}).get("task") or "")
    d = host_runs._describe(host_runs.root_of(state) / job)
    st = str((d or {}).get("state") or "")
    status = (d or {}).get("status") or {}
    from harness.ui.words import tr

    # (Its words are the person's, in their language: Setup shows them as they are.)
    if d is None or st == "running" or (st == "interrupted" and host_runs._busy(job)):
        return {"job": job, "request": task, "state": "adding",
                "words": tr("Adding {task}: each file is checked against its lock's sha256, and "
                            "what its lock pins only as source is built here…", task=task)}
    if st == "ended" and status.get("outcome") == "completed":
        words = tr("Added {task}. Each file was checked against its lock's sha256.", task=task)
        return {"job": job, "request": task, "state": "added", "words": words}
    why = _step_failure(host_runs.root_of(state) / job) or str(
        status.get("detail") or tr("it stopped before it finished"))
    words = tr("Could not add {task}: {why}", task=task, why=why)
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
    return _file_in(*_place_of(entry, rel))


# Returns: The text of Markdown file ``rel`` of folder ``home``, one an entry keeps things in. Errors: as home_file's.
def _file_in(home: Path, rel: str) -> str:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] not in SHOWN_FOLDERS \
            or p.suffix.lower() != ".md":
        raise SetupRefused("Only its memory and skill files can be shown.")
    return _markdown(home, rel)


# Returns: The text of file ``rel`` of ``home``, one of its memory and skill files as they are listed.
# Errors: ValueError for a link, one that is not there or too big.
def _markdown(home: Path, rel: str) -> str:
    f = home / rel
    # Its memory folders may be links into the home itself; never a file outside it.
    real = f.resolve()
    if home.resolve() not in real.parents or f.is_symlink() or not real.is_file():
        raise SetupRefused("There is no such file.")
    if real.stat().st_size > MAX_FILE:
        raise SetupRefused("The file is too big to show.")
    try:
        return plain_file.read_text(real, errors="replace", within=home)
    except OSError:
        raise SetupRefused("There is no such file.") from None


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
        raise SetupRefused("{name} takes no Python extras here.", name=entry.manifest.name)
    from harness.entries import homes, project_homes

    # (Setup's own steps are on no project.)
    home = project_homes.given(entry, "").mine if project_homes.apart(entry) else homes.home(entry.id)
    return fn(entry, home, str(request or "").strip())


# Deletes everything the entry's home holds (its memory, skills, jobs, history, packages).
# ``running``: one of its runs is running now (its service among them), which would lose what
# it is doing: refused then, saying why.
# Returns: Whether there was anything.  Errors: ValueError while it is running.
def delete_home(entry, *, running: bool = False) -> bool:
    home = home_path(entry)
    if home is None:
        return False
    if running:
        raise SetupRefused("{name} is running now: turn off its services and let its runs end "
                           "first.", name=entry.manifest.name)
    from harness.entries import homes, kept_later

    # (First: what a run that was cut off left is else put in the new home by the next one.)
    kept_later.all_deleted(entry.id)
    beside = homes.programs(home)
    homes.there(home, entry.manifest.name)
    # (Wherever it is cut off: first what waits to be put in the home, or it would bring back what was deleted; then
    # the home; then what is beside it, which says which of the home's things may be trusted.)
    if not beside.is_symlink():
        anchored.remove(beside, homes.READY)
        anchored.remove(beside, homes.WAITING)
    if home.is_dir():
        # (One the person moved, with a link in its place, is emptied: the link is theirs.)
        anchored.delete_tree(home.resolve(), keep=home.is_symlink())
    if beside.is_symlink():
        beside.unlink()       # (Haskap makes no link there: what it leads to is the person's.)
    elif beside.is_dir():
        anchored.delete_tree(beside)
    return True


# Clears entry ``entry``'s model cache (Clear on its Setup: harness.entries.entry_cache.clear),
# refused while one of its runs is running (``running``) or
# holds the cache.
# Returns: Its cache's view after (entry_cache.view), with "freed": the space freed.
# Errors: ValueError saying why it was not cleared.
def clear_cache(entry, *, running: bool = False) -> dict:
    from harness.entries import entry_cache

    if entry.manifest.cache is None:
        raise SetupRefused("{name} keeps no model cache.", name=entry.manifest.name)
    if running:
        raise SetupRefused("A run of it is using its model cache now: clear it once that run "
                           "ends.")
    freed = entry_cache.clear(entry)
    return {**entry_cache.view(entry), "freed": freed}
