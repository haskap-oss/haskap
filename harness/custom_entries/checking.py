# harness/custom_entries/checking.py
# Purpose: The checks a custom entry passes before it can be used, run by Haskap in the run that
#   makes it (or that checks one received or put there by hand), never told by the agent.
# Used by: harness.host.graph (_check, for a check node with "custom_entry").
#
# In order, stopping where a later one could not mean anything:
#   1  its files: the layout, names and sizes of harness.custom_entries.folder, and no secret
#   2  its manifest: only the fields a custom entry may have, a free name, a sound lock
#   3  its packages install by their hashes
#   4  its own tests pass, in the sandbox with no network
#   5  each entry point runs in its sandbox on its sample (tests/<entry point>/) as a step of a
#      plan would, and makes its declared outputs
#   6  it reached for no host its manifest does not name (with none named it has no network)
# Every entry point is tried through the same code a plan's step uses (harness.entries.step), as an
# entry this process alone can see (harness.custom_entries.registry.trial).
#
# A sample is tests/<entry point>/task.md, tests/<entry point>/workspace/ and
# tests/<entry point>/inputs/<input name>, each only where the entry point takes it.

from __future__ import annotations

import shutil
from pathlib import Path

from harness.custom_entries import folder, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.ui.words import saying, saying_text

# The longest one entry point's sample may take, and its own tests.
SAMPLE_S, TESTS_S = 600, 300
# Where the entry is in the copy a run works in.
IN_RUN = "entry"
# The last check's answer, beside its working folders (host/custom-entry/last.json).
LAST = "last.json"


# Returns: A problem as a check keeps it: its saying (a refusal's own, else the text as it is).
def _said(why) -> dict:
    say = getattr(why, "say", None)
    return say if isinstance(say, dict) else {"t": str(why), "v": {}}


# Returns: The likely secrets in the entry in ``where``, as [(file, line, kind)], by the scanner
#   that checks a code change (harness.checks.secrets), never the text found.
def secrets_in(where: Path) -> list[tuple[str, int, str]]:
    from harness.checks import secrets

    out = []
    for i in folder.files(where):
        text = folder.read(where, i.rel).decode("utf-8", errors="replace")
        lines = text.split("\n")
        patch = (f"--- /dev/null\n+++ b/{i.rel}\n@@ -0,0 +1,{len(lines)} @@\n"
                 + "\n".join("+" + x for x in lines))
        out += [(i.rel, f.line_no, f.kind) for f in secrets.scan_secrets(patch)]
    return out


# Returns: What is wrong with the files, manifest and name of the entry in ``where`` for
#   ``slug``, as sayings, without running anything of it.
def static_problems(where: Path, slug: str) -> list[dict]:
    _digest, a, _packages, why = store.examined(where)
    out = [_said(why)] if why is not None else []
    if a is not None:
        named = store.name_refusal(a.name, slug)
        out += [_said(named)] if named is not None else []
        tests = {i.rel for i in folder.files(where)} if why is None else set()
        for p in a.entry_points if why is None else ():
            if not any(r.startswith(f"{folder.TESTS}/{p.id}/") for r in tests):
                out.append(saying("Entry point “{point}” has no sample to try it on: put one in "
                                  "{folder}.", point=p.id, folder=f"{folder.TESTS}/{p.id}/"))
        if why is None and not any(r.startswith(folder.TESTS + "/test_") and r.endswith(".py")
                                   and r.count("/") == 1 for r in tests):
            out.append(saying("It has no tests of its own: put them in {folder}.",
                              folder=f"{folder.TESTS}/test_*.py"))
    if not out or why is None:
        out += [saying("{file} has what looks like a secret on line {line}. Take it out.",
                       file=f, line=n) for f, n, _k in secrets_in(where)[:5]]
    return out


# Runs check node ``node`` (its "custom_entry") for visit ``visit`` of ``run``: the entry made in
#   the run's working copy, else the version the person approved, is copied, checked as the header
#   says, and what came of it is saved. One that passed and was made in this run is put into the
#   person's folder, waiting for their Add.
# Returns: The node's result, with the reasons as its note for the agent that works again.
def of_run(run, node, visit: int) -> dict:
    from harness.host import graph

    wanted = node.custom_entry
    work = run.host_dir / "custom-entry" / str(visit)
    problems: list[dict] = []
    digest = ""
    # (What is not the entry's fault is not for its agent to correct: the run ends there.)
    failed = "failed"
    try:
        if work.exists():
            shutil.rmtree(work)
        folder.copy(_subject(run, wanted), work / "entry")
        digest = folder.digest(work / "entry")
        problems = static_problems(work / "entry", wanted.slug)
        if not problems:
            problems = _tried(run, node, visit, wanted.slug, digest, work / "entry")
        if wanted.made and not problems:
            if folder.of(wanted.slug).exists() and folder.digest(folder.of(wanted.slug)) != wanted.was:
                failed = "cannot_verify"
                raise CustomRefused("Its folder changed while this version was made, so it was "
                                    "left as it is.")
            store.place_in_folder(wanted.slug, work / "entry")
            if not store.record(wanted.slug).get("origin"):
                store.came_from(wanted.slug, "made", run=run.run_id)
        if digest and (not wanted.made or not problems):
            store.checked(wanted.slug, digest, problems, run.run_id)
    except CustomRefused as exc:
        problems = [_said(exc)]
    except OSError as exc:
        failed = "cannot_verify"
        problems = [saying("Its folder cannot be read: {why}.", why=exc.strerror or "error")]
    words = [saying_text(p, english=True) for p in problems]
    graph.write_json(work.parent / LAST, {"digest": digest, "problems": problems})
    return {"status": "completed", "outcome": failed if words else "passed",
            "detail": "; ".join(words)[:4000] or "it passed every check",
            "problems": words, "problems_say": problems, "outputs": [],
            "note": ("Haskap's checks did not pass. Correct each of these in entry/ and nothing "
                     "else:\n" + "\n".join(f"- {w}" for w in words))[:6000] if words else "",
            "custom_entry": {"slug": wanted.slug, "digest": digest, "made": wanted.made}}


# Returns: The folder of the entry that check ``wanted`` of ``run`` is about.
# Errors: CustomRefused when there is none.
def _subject(run, wanted) -> Path:
    if wanted.made:
        src = Path(run.workspace or run.host_dir / "none") / IN_RUN
        if not src.is_dir() or src.is_symlink():
            raise CustomRefused("There is no folder {folder}: make the entry there.",
                                folder=IN_RUN + "/")
        return src
    return store.version_dir(wanted.slug, str(store.record(wanted.slug).get("approved") or ""))


# Installs the entry in ``where`` and runs its tests and samples. Returns: the problems.
def _tried(run, node, visit: int, slug: str, digest: str, where: Path) -> list[dict]:
    from harness.entries import install
    from harness.runtime.toolchain_install import InstallError

    with registry.trial(slug, digest, where) as entry:
        try:
            install.install(entry)
        except InstallError as exc:
            return [saying("Its Python packages could not be installed: {why}", why=str(exc))]
        problems = _own_tests(entry, where, run.host_dir / "custom-entry" / f"{visit}-tests")
        for point in entry.manifest.entry_points:
            problems += _sample(run, node, visit, entry, point, where / folder.TESTS / point.id)
        return problems


# Runs the entry's own tests/test_*.py with unittest in its sandbox, with tool/ importable and no
#   network. Returns: the problems.
def _own_tests(entry, where: Path, scratch: Path) -> list[dict]:
    import os

    from harness.custom_entries import confined
    from harness.entries import broker, install

    scratch.mkdir(parents=True, exist_ok=True)
    installed = install.installed(entry)
    interpreter = install.interpreter_root(installed)
    code = ("import sys, unittest; sys.path[:0] = sys.argv[1:3]; "
            "found = unittest.defaultTestLoader.discover(sys.argv[2]); "
            "done = unittest.TextTestRunner(stream=sys.stderr).run(found); "
            "sys.exit(0 if done.wasSuccessful() and done.testsRun else 3)")
    try:
        _out, err, returned = confined.run_jailed(
            entry, os.environ.get(broker.SOCKET_ENV, ""),
            [str(install.venv_python(installed / "venv")), "-B", "-c", code,
             str(where / folder.TOOL), str(where / folder.TESTS)],
            env={"HOME": str(scratch), "TMPDIR": str(scratch), "PATH": "/usr/bin:/bin",
                 "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"},
            ro=[where, installed, *([interpreter] if interpreter else [])], rw=[scratch],
            chdir=scratch, seconds=TESTS_S)
    except CustomRefused as exc:
        return [_said(exc)]
    return [] if returned == 0 else [
        saying("Its own tests do not pass: {why}", why=confined.plain(err.strip()[-1500:]
                                                                      or "no test was found", 1500))]


# Runs entry point ``point`` on its sample in folder ``sample``, as a step of a plan.
# Returns: the problems.
def _sample(run, node, visit: int, entry, point, sample: Path) -> list[dict]:
    from harness.entries import step
    from harness.entries.manifest import workspace_of
    from harness.host import graph
    from harness.runtime import proxy as proxy_mod

    at = run.host_dir / "nodes" / f"{node.id}-{point.id}-{visit}"
    workspace = at / "workspace"
    if workspace.exists():
        shutil.rmtree(workspace)
    if (sample / "workspace").is_dir():
        shutil.copytree(sample / "workspace", workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    before = _tree(workspace)
    declared = {p.name for p in point.inputs if p.kind != "task"}
    given = {p.name: p for p in sorted((sample / "inputs").iterdir())} \
        if (sample / "inputs").is_dir() else {}
    given = {name: p for name in declared for p in given.values() if name in (p.name, p.stem)}
    task = sample / "task.md"
    refused: list[str] = []

    def record(event) -> None:
        if getattr(event, "control", "") == "gate_refused" and str(event.reason).partition(
                ":")[0] not in entry.manifest.network.hosts:
            refused.append(str(event.reason))
        run.record(event)

    # (Held while the run is paused and stopped with it, as any step.)
    controls, watching = graph._held_while_paused(Path(run.run_dir), node.id, run.stopped)
    token = proxy_mod._PROXY.set(run.proxy)
    try:
        got = step.run_in(
            run_dir=Path(run.run_dir), folder=at, entry=entry.id, entry_point=point.id,
            workspace=workspace, task_text=task.read_text(encoding="utf-8")
            if task.is_file() else "", route=run.route, model=run.model, config=run.config,
            ticket_id=run.run_id, state=node.id, record=record, goal=run.goal[:500],
            controls=controls, timeout_s=SAMPLE_S, inputs=given or None)
    finally:
        proxy_mod._PROXY.reset(token)
        watching.set()
    problems = []
    if refused:
        problems.append(saying("On its sample, entry point “{point}” tried to reach what its "
                               "manifest does not name: {hosts}", point=point.id,
                               hosts="; ".join(dict.fromkeys(refused))[:300]))
    if got["status"] != "completed":
        why = "; ".join([str(got.get("detail") or ""), *(got.get("problems") or [])]).strip("; ")
        problems.append(saying("On its sample, entry point “{point}” did not finish: {why}",
                               point=point.id, why=why[:1500] or got["status"]))
    elif workspace_of(entry.manifest, point) == "rw" and any(
            p.kind in ("files", "candidate") and p.required for p in point.outputs) \
            and _tree(workspace) == before:
        problems.append(saying("On its sample, entry point “{point}” changed no file, although "
                               "its result is a change to the files.", point=point.id))
    return problems


# Returns: {path: its size and time} of the files under ``where``.
def _tree(where: Path) -> dict:
    return {p.relative_to(where).as_posix(): (p.lstat().st_size, p.lstat().st_mtime_ns)
            for p in where.rglob("*") if p.is_file()}


# Returns: What the page says of the checks of version ``digest`` of record ``rec``: {"ok", "at",
#   "run", "problems" (in the person's language)}, or None when they have not run.
def shown(rec: dict, digest: str) -> dict | None:
    got = (rec.get("checks") or {}).get(digest)
    if not isinstance(got, dict):
        return None
    return {"ok": bool(got.get("ok")), "at": got.get("at"), "run": str(got.get("run") or ""),
            "problems": [saying_text(p) for p in got.get("problems") or ()]}

