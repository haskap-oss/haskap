# harness/entries/setup.py
# Purpose: What an installed catalog entry has to set up, shown in its page's Setup (only once it
#   is installed; an uninstalled entry shows its facts, Risk and Install alone, and the licence
#   it asks to be accepted before it is installed, if any: harness.entries.licence_accept,
#   which an installed one shows too, with who accepted it and when): its own accounts
#   (harness.entries.accounts), the long-lived services its page starts and stops (entry points
#   with `service: true`, a messaging gateway), what it keeps in the home Haskap holds for it
#   (harness.entries.homes: its memory and skill files, its scheduled jobs, the packages it
#   installed, the Python extras added to it on demand, with what was refused and why), and the
#   platforms it runs on. Uninstalling hides all of it; what the home holds stays until the
#   person deletes it from the entry's page (delete_home).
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
#   (any key left out is empty); without it, the home's Markdown files are its memory. A runner
#   that adds extras on demand also defines check_extra(entry, home, request) -> {"packages",
#   "source"}, raising ValueError with the reason for a refusal, and an entry point "extras"
#   (a task: the request) that installs one in its jail; Setup checks, then starts that run.
#   A runner whose task can ask for one of its accounts (MoneyPrinterTurbo's "footage: pexels")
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
    for k in out:
        if isinstance(got.get(k), type(out[k])):
            out[k] = got[k]
    return out


# Returns: Entry ``entry``'s Setup, or None when it is not installed or has nothing to set up:
#   {"accounts": [status with "required" and "why": harness.entries.accounts.uses], "services": [{"id", "summary"}], "home": bool (it keeps one),
#   "has_data": bool (its home holds something), "memory", "skills", "schedules", "packages",
#   "extras", "platforms": [platform keys], "licence" (a licence it asks the person to accept:
#   harness.entries.licence_accept.status; left out when none), "installed": True}. An entry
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
    if not (m.accounts or services or m.sandbox.home or licence):
        return None
    from harness.entries import accounts

    home = home_path(entry)
    got = listing(entry, home)
    return {"accounts": accounts.uses(m),
            "services": services, "home": bool(m.sandbox.home),
            "has_data": bool(home is not None and any(home.iterdir())),
            **got, "platforms": list(m.platforms),
            **({"licence": licence} if licence else {}), "installed": True}


# Records that the person accepted ``entry``'s licence (the text whose sha256 the Setup showed:
# harness.entries.licence_accept), whether or not it is installed yet.
# Returns: Its licence status after.
# Errors: ValueError (licence_accept.NotAccepted) saying why it was not recorded.
def accept_licence(entry, sha256: str) -> dict:
    from harness.entries import licence_accept

    licence_accept.accept(entry, str(sha256 or ""))
    return licence_accept.status(entry)


# Returns: The installed entries with something to set up, in the catalog's order: [{"id",
#   "name", "parts": [what: "accounts", "services", "memory", "schedules", "packages"],
#   "missing": [names of the accounts it needs for its main work, not connected],
#   "optional": [names of its optional accounts not connected]}]; [] when there is none.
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
        out.append({"id": e.id, "name": e.manifest.name, "parts": parts,
                    "missing": [a["name"] for a in s["accounts"]
                                if not a["connected"] and a["required"]],
                    "optional": [a["name"] for a in s["accounts"]
                                 if not a["connected"] and not a["required"]]})
    return out


# Returns: The installed entries whose home holds memory or skill files, for Settings > Memory:
#   [{"id", "name", "files": [{"path", "kind": "memory" | "skill"}]}].
def memories() -> list[dict]:
    from harness.entries import registry

    out = []
    for e in registry.entries().values():
        if not e.manifest.sandbox.home or not _installed(e):
            continue
        home = home_path(e)
        got = listing(e, home)
        files = [{"path": p, "kind": "memory"} for p in got["memory"]] + \
            [{"path": p, "kind": "skill"} for p in got["skills"]]
        if files:
            out.append({"id": e.id, "name": e.manifest.name, "files": files})
    return out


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
# Returns: Whether there was anything.
def delete_home(entry) -> bool:
    home = home_path(entry)
    if home is None:
        return False
    shutil.rmtree(home)
    return True
