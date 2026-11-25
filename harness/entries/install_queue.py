# harness/entries/install_queue.py
# Purpose: Installing catalog entries while Haskap runs, one at a time, in the order asked: the
#   Catalog's Install and Haskap's "Install it" answer queue an entry here, and one worker thread
#   installs each with the one installer (harness.entries.install.install: pinned, every download
#   hash-checked), saying its phase and how far it is, and, when it fails, why in plain words.
# Used by: harness.ui.entries_routes (POST /api/catalog/<id>/install, GET /api/catalog/installs,
#   each card's install state), harness.haskap_agents.planner (the install question's answer),
#   harness.ui.plan_runs (the plan card's steps), tests/entries/test_install_queue.py,
#   tests/entries/test_entry_uninstall.py, tests/support/install_standin.py.
#
# Before an entry is queued, and again when its turn comes, this computer's free space is checked
# against its size (harness.entries.sizes; the entries waiting before it counted first): without
# room it is refused with the numbers. How far it is comes from the size of the installation
# being made (its temporary folder under toolchains/entries/<id>/) against its measured size, and
# from a download's own bytes when its size is known; the phase from the installer
# (install.reporting). A finished job is kept for this process's life, so a card can say
# "Installed" or show its error with Try again; asking again after a failure queues it anew.
# Uninstall (uninstall) removes one through the installer (install.uninstall), never while it is
# being installed or a run uses it; its job is then dropped, so Install queues it anew. What is
# left installed of an entry the catalog no longer has is removed by remove_leftover
# (harness.entries.leftovers).

from __future__ import annotations

import threading
import time
import urllib.error

QUEUED, INSTALLING, INSTALLED, FAILED = "queued", "installing", "installed", "failed"
ACTIVE = (QUEUED, INSTALLING)
# How often the worker measures the installation being made, in seconds.
POLL = 1.5


# Returns: Why ``exc`` stopped the installation of ``name``, in plain words.
def plain_error(name: str, exc: BaseException) -> str:
    from harness.runtime.toolchain_install import InstallError

    if isinstance(exc, InstallError):
        text = str(exc).strip().removeprefix("refused: ").strip()
        return f"{name} could not be installed: {text[:1].lower()}{text[1:]}".rstrip(".") + "."
    if isinstance(exc, (OSError, urllib.error.URLError)):
        return (f"{name} could not be installed: the download or installation was interrupted "
                f"({str(exc)[:200] or type(exc).__name__}). Check the connection and free space, "
                "then try again.")
    return f"{name} could not be installed: {type(exc).__name__}: {str(exc)[:200]}."


class Installs:
    # An empty queue; its worker starts with the first entry queued.
    def __init__(self):
        self.mu = threading.Lock()
        self.wake = threading.Condition(self.mu)
        self.jobs: dict[str, dict] = {}
        self.order: list[str] = []
        # The entries being uninstalled now (none of them is installed meanwhile).
        self.removing: set[str] = set()
        self.worker: threading.Thread | None = None

    # Returns: The job of ``entry_id`` as the page shows it, or None: {"entry", "name", "state"
    #   (queued, installing, installed, failed), "phase", "percent" (None when not known),
    #   "error", "position" (its place in the queue, 1 next), "size" (sizes.estimate's words)}.
    def view(self, entry_id: str) -> dict | None:
        with self.mu:
            j = self.jobs.get(entry_id)
            if j is None:
                return None
            out = {k: j[k] for k in ("entry", "name", "state", "phase", "percent", "error",
                                     "size", "line")}
            waiting = [i for i in self.order if self.jobs[i]["state"] == QUEUED]
            out["position"] = waiting.index(entry_id) + 1 if entry_id in waiting else 0
            return out

    # Returns: Every job, by entry.
    def views(self) -> dict[str, dict]:
        with self.mu:
            ids = list(self.jobs)
        return {i: v for i in ids if (v := self.view(i)) is not None}

    # Returns: Whether any entry is queued or installing.
    def busy(self) -> bool:
        with self.mu:
            return any(j["state"] in ACTIVE for j in self.jobs.values())

    # Queues ``entry_id`` for installation, unless it is installed, queued or installing.
    # Returns: (status, body): 202 and its job when queued; 200 and its job (or {"entry", "state":
    #   "installed"}) when there is nothing to queue; 404 for an entry not in the catalog; 409
    #   {"error"} when this computer has no room for it (said with the numbers).
    def request(self, entry_id: str) -> tuple[int, dict]:
        from harness.entries import install, registry, sizes

        try:
            entry_id = registry.current(entry_id)
            e = registry.get(entry_id)
        except ValueError as exc:
            return 409, {"error": f"The catalog could not be read: {str(exc)[:300]}"}
        if e is None:
            return 404, {"error": "There is no such entry in the catalog."}
        with self.mu:
            active = (self.jobs.get(entry_id) or {}).get("state") in ACTIVE
            removing = entry_id in self.removing
        if removing:
            return 409, {"error": f"{e.manifest.name} is being uninstalled. Install it again "
                                  "once that is done.", "entry": entry_id}
        if active:
            return 200, self.view(entry_id)
        try:
            done = install.installed(e) is not None
        except Exception:  # noqa: BLE001 - an installation that cannot be read is not one
            done = False
        if done:
            return 200, {"entry": entry_id, "name": e.manifest.name, "state": INSTALLED}
        with self.mu:
            ahead = [i for i in self.order if self.jobs[i]["state"] in ACTIVE]
        why = sizes.room_problem([entry_id], [e.manifest.name], ahead=ahead)
        if why:
            return 409, {"error": why, "entry": entry_id}
        with self.mu:
            self.jobs[entry_id] = {"entry": entry_id, "name": e.manifest.name, "state": QUEUED,
                                   "phase": "Waiting for the install before it"
                                   if ahead else "Starting", "percent": None, "error": "",
                                   "size": sizes.estimate(entry_id, here=True)["words"],
                                   "line": "",
                                   "at": time.time()}
            if entry_id in self.order:
                self.order.remove(entry_id)
            self.order.append(entry_id)
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._work, name="entry-installs",
                                               daemon=True)
                self.worker.start()
            self.wake.notify_all()
        return 202, self.view(entry_id)

    # Uninstalls ``entry_id`` (Uninstall on its card or in View workflow): refused while it is
    #   queued, installing or already being uninstalled, and while a run uses it (``in_use``:
    #   [{"run_id", "title"}], the running runs that use it, found by the caller); otherwise its
    #   installation is removed by the installer (install.uninstall) and its job is dropped, so
    #   its card says Not installed and Install queues it anew.
    # Returns: (status, body): 200 {"entry", "name", "state": "not_installed", "size"
    #   (sizes.estimate), "removed" (whether anything was there)}; 404 for an entry not in the
    #   catalog; 409 {"error"} when refused or it could not be removed, in plain words.
    def uninstall(self, entry_id: str, in_use=()) -> tuple[int, dict]:
        from harness.entries import install, registry, sizes
        from harness.runtime.toolchain_install import InstallError

        try:
            entry_id = registry.current(entry_id)
            e = registry.get(entry_id)
        except ValueError as exc:
            return 409, {"error": f"The catalog could not be read: {str(exc)[:300]}"}
        if e is None:
            return 404, {"error": "There is no such entry in the catalog."}
        name = e.manifest.name
        if not install.removable(e):
            why = ("is one of Haskap's own tools" if e.manifest.install.method == "binary"
                   else "has nothing installed of its own to remove")
            return 409, {"error": f"{name} {why}, so it can't be uninstalled here.",
                         "entry": entry_id}
        runs = [r for r in in_use if isinstance(r, dict)]
        if runs:
            said = " and ".join(f"\u201c{r.get('title') or r.get('run_id')}\u201d"
                                for r in runs[:2])
            more = f" and {len(runs) - 2} more" if len(runs) > 2 else ""
            which = f"the run {said}" if len(runs) == 1 else f"the runs {said}{more}"
            return 409, {"error": f"{name} can't be uninstalled while {which} "
                                  f"{'uses' if len(runs) == 1 else 'use'} it. Uninstall it "
                                  f"once {'that run ends' if len(runs) == 1 else 'they end'}.",
                         "entry": entry_id, "runs": runs}
        with self.mu:
            if (self.jobs.get(entry_id) or {}).get("state") in ACTIVE:
                return 409, {"error": f"{name} is being installed now. Uninstall it once that "
                                      "is done.", "entry": entry_id}
            if entry_id in self.removing:
                return 409, {"error": f"{name} is being uninstalled already.",
                             "entry": entry_id}
            self.removing.add(entry_id)
        gone = False
        try:
            removed = install.uninstall(e)
        except InstallError as exc:
            text = str(exc).strip().removeprefix("refused: ").strip()
            return 409, {"error": f"{name} could not be uninstalled: {text.rstrip('.')}.",
                         "entry": entry_id}
        except OSError as exc:
            why = str(exc)[:200] or type(exc).__name__
            return 409, {"error": f"{name} could not be uninstalled: {why}. Check the folder's "
                                  "permissions, then try again.",
                         "entry": entry_id}
        finally:
            with self.mu:
                self.removing.discard(entry_id)
                try:
                    gone = install.installed(e) is None
                except Exception:  # noqa: BLE001 - an installation that cannot be read is not one
                    gone = True
                if gone and (self.jobs.get(entry_id) or {}).get("state") not in ACTIVE:
                    self.jobs.pop(entry_id, None)
                    if entry_id in self.order:
                        self.order.remove(entry_id)
        if not gone:
            return 409, {"error": f"{name} is still installed: its installation is not where "
                                  "Haskap keeps it, so it was left as it is.", "entry": entry_id}
        try:
            from harness.haskap_agents import tool_search

            # Its skills leave Haskap's tool library with it.
            tool_search._LIB.clear()
        except Exception:  # noqa: BLE001, S110 - search reads the library afresh anyway
            pass
        return 200, {"entry": entry_id, "name": name, "state": "not_installed",
                     "size": sizes.estimate(entry_id), "removed": removed is not None}

    # The worker: installs each queued entry in turn, then waits for more.
    def _work(self) -> None:
        while True:
            with self.mu:
                nxt = next((i for i in self.order if self.jobs[i]["state"] == QUEUED), None)
                if nxt is None:
                    self.worker = None
                    return
                self.jobs[nxt].update(state=INSTALLING, phase="Starting", percent=0)
                for i in self.order:
                    if self.jobs[i]["state"] == QUEUED:
                        self.jobs[i]["phase"] = "Waiting for the install before it"
            try:
                self._install(nxt)
            except Exception as exc:  # noqa: BLE001 - a job must never stay installing
                self._set(nxt, state=FAILED, error=plain_error(nxt, exc), phase="")

    # Sets the job of ``entry_id`` (fields), under the lock.
    def _set(self, entry_id: str, **fields) -> None:
        with self.mu:
            self.jobs[entry_id].update(fields)

    # Installs ``entry_id`` (its turn has come): its room checked again, then the installer run,
    #   its progress followed; the job ends installed or failed.
    def _install(self, entry_id: str) -> None:
        from harness.entries import install, registry, sizes

        e = registry.get(entry_id)
        name = e.manifest.name if e is not None else entry_id
        if e is None:
            self._set(entry_id, state=FAILED, error=f"{name} is no longer in the catalog.")
            return
        why = sizes.room_problem([entry_id], [name])
        if why:
            self._set(entry_id, state=FAILED, error=why, phase="")
            return
        # Its own part and that of each vendor program it needs that is not here yet
        # (pack.requires), each made in a folder of its own.
        parts = [*install.missing_requirements(e), e]
        rows = sizes.data().get("entries") or {}
        expect = sum((rows.get(x.id) or {}).get("install") or 0 for x in parts)
        folders = [install.install_dir(x).parent for x in parts]
        before = {p for f in folders if f.is_dir() for p in f.iterdir()}
        stop = threading.Event()
        seen = {"download": 0.0}

        # The installer's progress: its phase, and a download's share when its size is known.
        def told(phase: str, done: int, total: int) -> None:
            if phase:
                self._set(entry_id, phase=phase)
            if total:
                seen["download"] = min(1.0, done / total)

        # Measures the installation being made against its measured size, until stopped.
        def follow() -> None:
            while not stop.wait(POLL):
                # What is being made, and what of it this job has made already.
                new = [p for f in folders if f.is_dir() for p in f.iterdir() if p not in before]
                made = [p / "env" if p.name.startswith("tmp") else p for p in new
                        if not p.name.startswith(".")]
                share = (sizes.usage(made) / expect) if expect and made else 0.0
                share = max(share, seen["download"] if not expect else 0.0)
                pct = int(min(share, 0.99) * 100)
                with self.mu:
                    j = self.jobs[entry_id]
                    if j["state"] == INSTALLING and pct > (j["percent"] or 0):
                        j["percent"] = pct

        watcher = threading.Thread(target=follow, name=f"install-{entry_id}", daemon=True)
        watcher.start()
        try:
            with install.reporting(told):
                line = install.install(e)
        except Exception as exc:  # noqa: BLE001 - any failure is said on the card
            stop.set()
            self._set(entry_id, state=FAILED, error=plain_error(name, exc), phase="")
            return
        finally:
            stop.set()
            watcher.join(timeout=5)
        self._set(entry_id, state=INSTALLED, percent=100, phase="", line=str(line)[:2000])
        try:
            from harness.haskap_agents import tool_search

            # Its skills (its source is fetched now) join Haskap's tool library.
            tool_search._LIB.clear()
        except Exception:  # noqa: BLE001, S110 - search reads the library afresh anyway
            pass

    # Waits until no entry is queued or installing, at most ``timeout`` seconds (tests).
    # Returns: Whether it is idle.
    def wait(self, timeout: float = 30) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self.busy():
                return True
            time.sleep(0.05)
        return not self.busy()


# This process's queue.
INSTALLS = Installs()


# Returns: INSTALLS.request(entry_id).
def request(entry_id: str) -> tuple[int, dict]:
    return INSTALLS.request(entry_id)


# Returns: INSTALLS.uninstall(entry_id, in_use).
def uninstall(entry_id: str, in_use=()) -> tuple[int, dict]:
    return INSTALLS.uninstall(entry_id, in_use)


# Removes what is left installed of entry ``entry_id`` that the catalog no longer has
#   (harness.entries.leftovers.remove: its folder alone, and its data files nothing else needs).
# Returns: (200, {"removed": its id}), or (409, {"error"}) said plainly when it is refused or
#   could not be removed.
def remove_leftover(entry_id: str) -> tuple[int, dict]:
    from harness.entries import leftovers

    try:
        removed = leftovers.remove(entry_id)
    except ValueError as exc:
        return 409, {"error": str(exc)}
    except OSError as exc:
        return 409, {"error": f"It could not be removed: {exc.strerror or exc}."}
    return 200, {"removed": removed.name}


# Returns: INSTALLS.view(entry_id).
def view(entry_id: str) -> dict | None:
    return INSTALLS.view(entry_id)


# Returns: INSTALLS.views().
def views() -> dict[str, dict]:
    return INSTALLS.views()


# Returns: Entry ``e``'s state on this computer as the Catalog and Haskap say it: {"installed",
#   "state" ("installed", "not_installed", or its job's: queued, installing, failed), "size"
#   (sizes.estimate), "job" (its job, or None)}.
def state_of(e) -> dict:
    from harness.entries import install, sizes

    try:
        done = install.installed(e) is not None
    except Exception:  # noqa: BLE001 - an installation that cannot be read is not one
        done = False
    job = INSTALLS.view(e.id)
    state = "installed" if done else (job["state"] if job and job["state"] != INSTALLED
                                      else "not_installed")
    return {"installed": done, "state": state,
            "size": sizes.estimate(e.id, here=not done), "job": job}


# Clears the queue (tests): no job is kept.
def reset() -> None:
    global INSTALLS
    INSTALLS = Installs()
