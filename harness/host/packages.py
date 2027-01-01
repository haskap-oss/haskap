# harness/host/packages.py
# Purpose: The packages a host run's change adds, checked with the catalog's own scanners: their releases
#   (harness.checks.packages works out which) are given to OSV-Scanner, for known vulnerabilities, and to
#   GuardDog, for malware, each run as any catalog entry is; and the person is asked about what Haskap
#   could not clear.
# Used by: harness.host.checks.
#
# OSV-Scanner reads a list of the exact releases rather than the project: with no lockfile (Haskap keeps
# those out of a change) it leaves out package.json and Cargo.toml without a word, and a project's older
# packages are not this change's. A release missing from its report was not scanned, and is held.
# GuardDog's single findings are common in good packages (flask reads .env), so its own rating of the
# whole package decides: high risk holds it, suspicious is a note. It does not run on every computer and
# does not read Maven's packages; both are said in the notes, and OSV-Scanner still knows the malware
# reported to OSV.
# A scanner that is not installed is installed first, from its pin, as `harness entries install` does.
#
# The person is asked once about each package that is held, on the run's page as a step's question, and
# the run waits for the answer. A refusal is asked about only when the workflow would not have a step
# fix it first. The answers are kept in the run (ANSWERS) and are for this run alone.

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from harness.checks import packages
from harness.checks.packages import GEMS, GO, NPM, PYPI, Held, Release, Scanned
from harness.runtime import anchored
from harness.ui.words import N_

OSV_SCANNER, GUARDDOG = "osv-scanner", "guarddog"
# What GuardDog calls each registry it scans packages of.
_GUARDDOG = {PYPI: "pypi", NPM: "npm", packages.CRATES: "crates", GO: "go", GEMS: "rubygems"}
ANSWERS = "package-answers.json"
# The answers offered, the first allowing it. Kept in English, and shown in the person's language
# (harness.ui.host_runs.asking_of).
CHOICES = ((N_("Allow it"), N_("For this run only.")),
           (N_("Leave it out"), N_("Haskap’s checks do not pass while the change needs it.")))
_POLL = 0.5

# Runs entry (its id) on a task with files ({name: text}) in a folder of its own.
# Returns: (its step's result, the folder of its outputs).
RunEntry = Callable[[str, str, dict[str, str]], tuple[dict, Path]]


# Returns: Why entry ``entry_id`` cannot run on this computer, "" once it is installed (installed here
#   when it was not).
def _ready(entry_id: str) -> str:
    from harness.entries import install, registry

    e = registry.get(entry_id)
    if e is None:
        return f"{entry_id} is not in the catalog"
    if install.ready_in_linux_vm(e):
        # Installed in this computer's Linux VM at its first run there.
        return ""
    if install.platform_key() not in e.manifest.platforms:
        return f"{e.manifest.name} does not run on this computer"
    try:
        if install.installed(e) is None:
            install.install(e)
    except install.InstallError as exc:
        return f"{e.manifest.name} could not be installed: {str(exc)[:300]}"
    return ""


# Returns: ``version`` as OSV has it (Go's without its v).
def _plain(r: Release) -> str:
    return r.version.removeprefix("v") if r.system == GO else r.version


# Has OSV-Scanner look at ``releases``, and puts what it found into ``out``.
def _vulnerabilities(releases: list[Release], run_entry: RunEntry, out: Scanned) -> None:
    listed = {"results": [{"packages": [{"package": {
        "name": r.name, "version": _plain(r), "ecosystem": r.system}} for r in releases]}]}
    why, found = _ready(OSV_SCANNER), {}
    if not why:
        res, folder = run_entry(OSV_SCANNER, (
            "Check these packages for known vulnerabilities.\n"
            "osv-scanner: --lockfile osv-scanner:packages.json --all-packages\nformats: json\n"),
            {"packages.json": json.dumps(listed)})
        why = "" if res.get("status") == "completed" else \
            f"OSV-Scanner did not finish: {str(res.get('detail') or 'no reason given')[:300]}"
        try:
            doc = _report(folder, "reports/osv-scanner.json")
            for p in (p for x in doc.get("results") or [] for p in x["packages"]):
                k = p["package"]
                found.setdefault((k["ecosystem"], k["name"], k["version"]), []).extend(
                    p.get("vulnerabilities") or [])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            why = why or "OSV-Scanner's report could not be read"
    for r in releases:
        got = found.get((r.system, r.name, _plain(r)))
        if got is None or why:
            out.unscanned[r] = why or "OSV-Scanner's report leaves it out"
        else:
            out.advisories[r] = got


# Returns: What a scanner's report ``rel`` in its outputs ``folder`` holds. (It wrote it in its jail, as it looked at packages
#   nobody knows: no link is followed, and nothing else that is no file is waited for.)
# Errors: OSError, ValueError.
def _report(folder: Path, rel: str) -> dict:
    data = anchored.read_bytes(folder, rel)
    if data is None:
        raise FileNotFoundError(rel)
    return json.loads(data.decode("utf-8"))


# Has GuardDog look at ``releases``, and puts what it found into ``out``.
def _malware(releases: list[Release], run_entry: RunEntry, out: Scanned) -> None:
    from harness.entries import install, registry

    e = registry.get(GUARDDOG)
    asked = {f"{_GUARDDOG[r.system]}:{r.name}@{r.version}": r for r in releases if r.system in _GUARDDOG}
    if left := [r.name for r in releases if r.system not in _GUARDDOG]:
        out.notes.append(f"GuardDog does not read Maven packages: {', '.join(left)[:200]}")
    if not asked:
        return
    if e is not None and install.platform_key() not in e.manifest.platforms \
            and not install.ready_in_linux_vm(e):
        out.notes.append("GuardDog does not run on this computer, so only malware known to OSV was looked for")
        return
    why, rated = _ready(GUARDDOG), {}
    if not why:
        res, folder = run_entry(GUARDDOG, "Check these packages for malware.\n" + "".join(
            f"package: {_GUARDDOG[r.system]} {r.name} {r.version}\n" for r in asked.values()), {})
        why = "" if res.get("status") == "completed" else \
            f"GuardDog did not finish: {str(res.get('detail') or 'no reason given')[:300]}"
        try:
            doc = _report(folder, "guarddog.json")
            rated = {p["uri"]: p.get("result") or {} for p in doc["packages"]}
        except (OSError, ValueError, KeyError, TypeError):
            why = why or "GuardDog's report could not be read"
    for uri, r in asked.items():
        got = rated.get(uri) or {}
        label = str((got.get("risk_score") or {}).get("label") or "")
        if why or not label:
            out.unscanned.setdefault(r, why or f"GuardDog did not scan it: {str(got.get('errors') or '')[:200]}")
        elif label == "high_risk":
            kinds = sorted({str(x.get("category")) for x in got.get("risks") or [] if x.get("category")})
            out.risky[r] = f"GuardDog rates it high risk ({', '.join(kinds)[:200] or 'malware rules'})"
        elif label == "suspicious":
            out.notes.append(f"{r.name} {r.version}: GuardDog rates it suspicious, not high risk")


# Returns: What the scanners found in ``releases``, each run with ``run_entry``.
def scan(releases: list[Release], run_entry: RunEntry) -> Scanned:
    out = Scanned()
    _vulnerabilities(releases, run_entry, out)
    _malware(releases, run_entry, out)
    return out


# Asks the person whether run ``run``, whose check is step ``step``, may take the packages ``held``, and
# waits for the answer. Returns: whether they allowed them.
def _asked(run, step: str, held: list[Held]) -> bool:
    from harness.entries import ask_person
    from harness.host.needs_you import tr
    from harness.record import events

    question = "\n".join([tr("The change brings in something Haskap could not clear. Allow it?"), "",
                          *(f"• {h.words}" for h in held)])[:ask_person.MAX_QUESTION]
    # (One left by a process of this run that ended while it waited.)
    for q in ask_person.pending(run.run_dir):
        if not q.get("entry_id") and q.get("step") == step:
            ask_person.finish(run.run_dir, q["id"], "withdrawn", why="asked again")
    run.safe()
    q = ask_person.ask(run.run_dir, question, [{"label": a, "detail": b} for a, b in CHOICES], False, step=step)

    # Records how the question stands.
    def told(status: str, **more) -> None:
        run.record(events.AdapterQuestion(
            ticket_id=run.run_id, state=step, entry_id="", question_id=q["id"], status=status,
            question=question, choices=[a for a, _ in CHOICES], **more))

    told("asked")
    end = time.monotonic() + q["max_s"]
    while (got := ask_person.take(run.run_dir, q["id"])) is None and time.monotonic() < end \
            and not run.stopped():
        time.sleep(_POLL)
    if got is None:
        why = "the run was stopped" if run.stopped() else "no answer came in time"
        ask_person.finish(run.run_dir, q["id"], "unanswered", why=why)
        told("unanswered", why=why)
        return False
    ask_person.finish(run.run_dir, q["id"], "answered", got=got)
    told("answered", answer=got["answer"], choice=got["choice"], by=got["by"])
    return got["choice"] == 0


# Returns: Those of the packages ``held`` the person allows in run ``run``: as they answered before in
#   it, else asked now (never, when one is refused and a step is to fix it first: ``fixed_first``).
def allowed(run, step: str, held: list[Held], *, fixed_first: bool) -> list[Held]:
    from harness.host import run_files

    path = Path(run.host_dir) / ANSWERS
    said = run_files.read_json(path)
    said = said if isinstance(said, dict) else {}
    new = [h for h in held if h.words not in said]
    if new and not (fixed_first and any(h.refused for h in held)):
        yes = _asked(run, step, new)
        said.update({h.words: yes for h in new})
        run_files.write_json(path, said)
    return [h for h in held if said.get(h.words)]
