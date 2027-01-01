# harness/custom_entries/checking.py
# Purpose: The checks a custom entry passes before it can be used, run by Haskap in the run that
#   makes it (or that checks one received or put there by hand), never told by the agent.
# Used by: harness.host.graph (_check, for a check node with "custom_entry").
#
# In order, stopping where a later one could not mean anything:
#   1  its files: the layout, names and sizes of harness.custom_entries.folder, and no secret
#   2  its manifest: only the fields a custom entry may have, a free name, a sound lock
#   3  its packages install by their hashes
#   4  its own tests pass, in the sandbox with no network: the commands its manifest names
#      (tests), in any language, and tests/test_*.py with unittest
#   5  each MCP server it gives an agent starts in the sandbox and has the tools it says
#   6  each entry point that runs without an agent runs in its sandbox on its sample
#      (tests/<entry point>/) as a step of a plan would, and makes its declared outputs
# A sample that needs an account the person has not connected yet, or a computer this one is not,
# is not tried: that is said beside the result, and it is tried once it can be (making.keep_current).
# Every entry point is tried through the same code a plan's step uses (harness.entries.step), as an
# entry this process alone can see (harness.custom_entries.registry.trial).
#
# A sample is tests/<entry point>/task.md, tests/<entry point>/workspace/ and
# tests/<entry point>/inputs/<input name>, each only where the entry point takes it.

from __future__ import annotations

import shutil
from pathlib import Path

from harness.custom_entries import folder, manifest, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.runtime import file_lock
from harness.ui.words import saying, saying_text

# The longest one of its own tests' commands may take, and an MCP server to say its tools.
TESTS_S, SERVER_S = 1800, 120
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
#   ``slug``, as sayings, without running anything of it. ``made``: by an agent for the person just
#   now, so its own tests are asked for too.
def static_problems(where: Path, slug: str, made: bool = False) -> list[dict]:
    _digest, a, _packages, why = store.examined(where)
    out = [_said(why)] if why is not None else []
    if a is not None:
        named = store.name_refusal(a.name, slug)
        out += [_said(named)] if named is not None else []
        tests = {i.rel for i in folder.files(where)} if why is None else set()
        for p in alone(a.full) if why is None else ():
            if not any(r.startswith(f"{folder.TESTS}/{p.id}/") for r in tests):
                out.append(saying("Entry point “{point}” has no sample to try it on: put one in "
                                  "{folder}.", point=p.id, folder=f"{folder.TESTS}/{p.id}/"))
        if made and why is None and not a.tests and not _python_tests(tests) \
                and any(r.startswith(folder.TOOL + "/") for r in tests):
            out.append(saying("It has no tests of its own: put them in {folder}.",
                              folder=folder.TESTS + "/"))
    if not out or why is None:
        out += [saying("{file} has what looks like a secret on line {line}. Take it out.",
                       file=f, line=n) for f, n, _k in secrets_in(where)[:5]]
    return out


# Returns: The entry points of manifest ``m`` that run by themselves, not by a coding agent (its
#   MCP tools, called alone, are tried by _servers).
def alone(m) -> tuple:
    return tuple(p for p in m.entry_points if not p.uses and not manifest.is_call(m, p))


# Returns: Whether the files ``rows`` of an entry have tests for Python's unittest.
def _python_tests(rows) -> bool:
    return any(r.startswith(folder.TESTS + "/test_") and r.endswith(".py") and r.count("/") == 1
               for r in rows)


# Runs check node ``node`` (its "custom_entry") for visit ``visit`` of ``run``: the entry made in
#   the run's working copy, else the version the person approved, is copied, checked as the header
#   says, and what came of it is saved. One that passed and was made in this run is put into the
#   person's folder, waiting for their Add.
# Returns: The node's result, with the reasons as its note for the agent that works again.
def of_run(run, node, visit: int) -> dict:
    from harness.host import run_files

    wanted = node.custom_entry
    work = run.host_dir / "custom-entry" / str(visit)
    problems: list[dict] = []
    untried: list[dict] = []
    tools: list[dict] = []
    digest = ""
    # (What is not the entry's fault is not for its agent to correct: the run ends there.)
    failed = "failed"
    try:
        if work.exists():
            file_lock.rmtree(work)
        folder.copy(_subject(run, wanted), work / "entry")
        if wanted.made:
            from harness.custom_entries import locks

            locks.write(work / "entry")
        digest = folder.digest(work / "entry")
        problems = static_problems(work / "entry", wanted.slug, wanted.made)
        if not problems:
            problems, untried, tools = _tried(run, node, visit, wanted.slug, digest, work / "entry")
        if wanted.made and not problems:
            if folder.of(wanted.slug).exists() and folder.digest(folder.of(wanted.slug)) != wanted.was:
                failed = "cannot_verify"
                raise CustomRefused("Its folder changed while this version was made, so it was "
                                    "left as it is.")
            store.place_in_folder(wanted.slug, work / "entry")
            if not store.record(wanted.slug).get("origin"):
                store.came_from(wanted.slug, "made", run=run.run_id)
            store.keep_version(wanted.slug, work / "entry")
        if digest and (not wanted.made or not problems):
            store.checked(wanted.slug, digest, problems, run.run_id, untried, tools)
    except CustomRefused as exc:
        problems = [_said(exc)]
    except OSError as exc:
        failed = "cannot_verify"
        problems = [saying("Its folder cannot be read: {why}.", why=exc.strerror or "error")]
    words = [saying_text(p, english=True) for p in problems]
    run_files.write_json(work.parent / LAST, {"digest": digest, "problems": problems})
    return {"status": "completed", "outcome": failed if words else "passed",
            "detail": "; ".join(words)[:4000] or "; ".join(
                ["it passed every check", *(saying_text(u, english=True) for u in untried)])[:4000],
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
    return store.version_dir(wanted.slug, wanted.digest or str(
        store.record(wanted.slug).get("approved") or ""))


# Installs the entry in ``where`` and runs its tests, its MCP servers and its samples.
# Returns: (the problems, what could not be tried here and why, its MCP servers' tools).
def _tried(run, node, visit: int, slug: str, digest: str, where: Path
           ) -> tuple[list[dict], list[dict], list[dict]]:
    from harness.entries import install
    from harness.runtime.toolchain_install import InstallError

    with registry.trial(slug, digest, where) as entry:
        try:
            install.install(entry)
        except InstallError as exc:
            return [saying("What it needs could not be installed: {why}", why=str(exc))], [], []
        problems = _own_tests(entry, where, run.host_dir / "custom-entry" / f"{visit}-tests")
        wrong, tools = _servers(entry, run.host_dir / "custom-entry" / f"{visit}-servers")
        problems += wrong
        untried = []
        for point in alone(entry.manifest):
            why = _not_here(run, entry, point)
            if why is not None:
                untried.append(saying("“{point}” was not tried on its sample: {why}",
                                      point=point.id, why=why))
                continue
            problems += _sample(run, node, visit, entry, point, where / folder.TESTS / point.id)
        return problems, untried, tools


# Returns: Why entry point ``point`` of ``entry`` cannot be tried on this computer now, as a saying
#   (an account it needs is not connected, or it needs another computer), or None.
def _not_here(run, entry, point) -> dict | None:
    from harness.entries import accounts, support
    m = entry.manifest
    missing = [a["name"] for a in accounts.uses(m) if a["required"] and not a["connected"]]
    if missing:
        return saying("connect {accounts} in its Setup first", accounts=", ".join(missing))
    calls = m.models is not None and m.models.protocol != "none"
    why = support.refusal(m, support.connection_of(run.route), "local", point.id) if calls else (
        support.compute_refusal(m, "local") or support.point_refusal(m, point.id)
        or support.here_refusal(m, "api_key", "local", point.id))
    return _said(why) if why else None


# Runs the entry's own tests in its sandbox with no network: each command its manifest names
#   (tests), then tests/test_*.py with unittest, tool/ importable. Returns: the problems.
def _own_tests(entry, where: Path, scratch: Path) -> list[dict]:
    from harness.custom_entries import confined
    from harness.entries import install

    scratch.mkdir(parents=True, exist_ok=True)
    installed = install.installed(entry)
    tool, tests = where / folder.TOOL, where / folder.TESTS
    commands = [[_filled(a, entry, where, scratch) for a in argv] for argv in entry.tests]
    if _python_tests(i.rel for i in folder.files(where)) and (installed / "venv").is_dir():
        code = ("import sys, unittest; sys.path[:0] = sys.argv[1:3]; "
                "found = unittest.defaultTestLoader.discover(sys.argv[2]); "
                "done = unittest.TextTestRunner(stream=sys.stderr).run(found); "
                "sys.exit(0 if done.wasSuccessful() and done.testsRun else 3)")
        commands.append(["python", "-B", "-c", code, str(tool), str(tests)])
    for argv in commands:
        argv[0] = confined.program_of(argv[0], installed)
        try:
            out, err, returned = confined.run_jailed(
                entry, _broker(), argv, env=_environment(scratch, installed),
                ro=_reads(entry, where), rw=[scratch], chdir=scratch, seconds=TESTS_S)
        except CustomRefused as exc:
            return [_said(exc)]
        if returned != 0:
            told = err.strip() or out.strip() or f"exit {returned}"
            return [saying("Its own tests do not pass: {why}",
                           why=confined.plain(told[-1500:], 1500))]
    return []


# Returns: The socket of this run's entry broker ("" for none: nothing starts then).
def _broker() -> str:
    import os

    from harness.entries import broker

    return os.environ.get(broker.SOCKET_ENV, "")


# Returns: What a check of the entry in ``where`` reads in its sandbox: its folder, what it
#   installed, and the Python or Node that runs on.
def _reads(entry, where: Path) -> list[Path]:
    from harness.custom_entries import confined
    from harness.entries import install

    installed = install.installed(entry)
    return [where, installed, *(p for p in (install.interpreter_root(installed),
                                            confined.shared_node(installed)) if p is not None)]


def _environment(scratch: Path, installed: Path) -> dict[str, str]:
    from harness.custom_entries import confined

    node = Path(confined.program_of("node", installed)).parent
    return {"HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "C.UTF-8",
            "PATH": f"{node}:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}


# Returns: Argument ``text`` of one of the entry's own test commands with its folders filled in.
def _filled(text: str, entry, where: Path, scratch: Path) -> str:
    from harness.entries import install

    for name, at in (("tool", where / folder.TOOL), ("adapter", where / folder.ADAPTER),
                     ("tests", where / folder.TESTS), ("scratch", scratch),
                     ("install", install.installed(entry))):
        text = text.replace("{" + name + "}", str(at))
    return text


# Starts each MCP server the entry gives an agent in its sandbox, with no network, and asks it for
#   its tools.
# Returns: (the problems: one that does not start, or has not a tool its manifest names; what each
#   tool says of itself: [{"server", "name", "description", "inputSchema"}]).
def _servers(entry, scratch: Path) -> tuple[list[dict], list[dict]]:
    import json

    from harness.custom_entries import confined
    from harness.entries import install, packs

    pack = entry.manifest.pack
    if pack is None or not pack.mcp:
        return [], []
    scratch.mkdir(parents=True, exist_ok=True)
    out, told = [], []
    try:
        servers = packs.mcp_servers(entry)
    except ValueError as exc:
        return [saying("Its MCP server does not start: {why}", why=str(exc))], []
    first = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "haskap", "version": "1"}}}
    for name in pack.mcp:
        s, tools, rows = servers[name], [], []

        # Answers line ``line`` of the server: its first answer with a request for its tools,
        #   its second with the end. Returns: the next messages, or None when that was all.
        def on_line(line: bytes, rows=rows) -> list[dict] | None:
            try:
                got = json.loads(line)
            except ValueError:
                return []
            if not isinstance(got, dict) or got.get("id") not in (1, 2) or "method" in got:
                return []
            if got["id"] == 1:
                return [{"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
            has = (got.get("result") or {}).get("tools")
            rows.extend(t for t in has or () if isinstance(t, dict))
            return None

        try:
            _out, err, _code = confined.run_jailed(
                entry, _broker(), [s["command"], *s["args"]],
                env={**_environment(scratch, install.installed(entry)), **s["env"]},
                ro=[*([entry.source_dir] if entry.source_dir else []),
                    *_reads(entry, entry.adapter_dir)], rw=[scratch], chdir=scratch,
                seconds=SERVER_S, given=json.dumps(first).encode() + b"\n", on_line=on_line)
        except CustomRefused as exc:
            out.append(_said(exc))
            continue
        tools = [str(t.get("name")) for t in rows]
        told += [{"server": name, "name": str(t["name"]),
                  "description": confined.plain(t.get("description") or "", 1200),
                  "inputSchema": _schema(t.get("inputSchema"))}
                 for t in rows if t.get("name") in s["tools"]]
        lacks = [t for t in s["tools"] if t not in tools]
        if not tools:
            out.append(saying("Its MCP server does not start: {why}", why=confined.plain(
                err.strip()[-1000:] or "it did not say its tools", 1000)))
        elif lacks:
            out.append(saying("Its MCP server “{name}” has no tool “{tool}”, which its manifest "
                              "names. It has: {tools}", name=name, tool=lacks[0],
                              tools=", ".join(tools)[:600]))
    return out, told


# Returns: What a tool says it takes, ``given``, as it is kept: any object when it is none, or huge.
def _schema(given) -> dict:
    import json

    if isinstance(given, dict) and given.get("type") == "object" \
            and len(json.dumps(given)) <= 20_000:
        return given
    return {"type": "object"}


# Runs entry point ``point`` on its sample in folder ``sample``, as a step of a plan, for as long
#   as one may take. Returns: the problems.
def _sample(run, node, visit: int, entry, point, sample: Path) -> list[dict]:
    from harness.entries import step
    from harness.entries.manifest import workspace_of
    from harness.host import graph
    from harness.runtime import proxy as proxy_mod

    at = run.host_dir / "nodes" / f"{node.id}-{point.id}-{visit}"
    workspace = at / "workspace"
    if workspace.exists():
        file_lock.rmtree(workspace)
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
            ticket_id=run.run_id, state=node.id, record=record, goal=run.goal[:500], project=run.project,
            controls=controls, inputs=given or None)
    finally:
        proxy_mod._PROXY.reset(token)
        watching.set()
    problems = []
    if got["status"] != "completed":
        if refused:
            # (What it tried beside what it needs was only refused; here it may be the reason.)
            problems.append(saying("On its sample, entry point “{point}” tried to reach what its "
                                   "manifest does not name: {hosts}", point=point.id,
                                   hosts="; ".join(dict.fromkeys(refused))[:300]))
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
#   "run", "problems", "untried" (in the person's language)}, or None when they have not run.
def shown(rec: dict, digest: str) -> dict | None:
    got = (rec.get("checks") or {}).get(digest)
    if not isinstance(got, dict):
        return None
    return {"ok": bool(got.get("ok")), "at": got.get("at"), "run": str(got.get("run") or ""),
            "untried": [saying_text(p) for p in got.get("untried") or ()],
            "problems": [saying_text(p) for p in got.get("problems") or ()]}

