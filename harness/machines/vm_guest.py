# harness/machines/vm_guest.py
# Purpose: Haskap's Linux side in this Mac's or PC's Linux VM (harness.machines.local_vm,
#   windows_vm): the things a run of a catalog entry has done there, each one command over SSH
#   run with the guest's own Haskap environment, speaking JSON:
#   * ``installed ENTRY [--install]``: where the entry is installed there as pinned (installed
#     first with --install), or null;
#   * ``accept``: keeps the licences the person accepted (read on standard input: harness.entries
#     .licence_accept's records), so what asks for one is installed and used there too; only one
#     that is for the text the entry pins;
#   * ``optional PACK [SET]``: which optional data sets of a skill pack are there, SET fetched
#     first (the run asks the person, on their own computer);
#   * ``pack``: what a skill pack gives its host for a run, made there: its working copy of its
#     source, its checkout, its later environments, and the brief before the task, each naming
#     the guest's own folders;
#   * ``prepare``: the entry's adapter says what to start (its Runner.prepare, the same code as
#     on a Linux PC), from the run's context read on standard input; answers its LaunchPlan. Where the
#     entry keeps anything here for its next run, it then waits for a second line, which says how the run
#     ended (or for the end of standard input), and does what Haskap does on a Linux PC once a run is over:
#     what the run kept is put in the entry's home here, and no other run is given it before that. It is done when
#     nothing of the run is at work here any more, whatever ended it (still_running.py);
#   * ``broker``: Haskap's own entry broker (harness.entries.broker, unchanged) for one run,
#     listening on the socket named on standard input until standard input closes: it checks
#     every launch and builds its bubblewrap jail exactly as on a Linux PC.
#   Each takes ``--custom SLUG HASH FOLDER`` for a run of a custom entry, whose version of that hash
#   the session shipped there: this Haskap has none of the person's records, and checks the folder
#   against the hash before anything of it is used (harness.custom_entries.registry.why_not).
#   Nothing here holds a provider key or a sign-in: the run's services (its model proxy relay,
#   the command check, the person's answers) stay on the Mac and are reached through the Unix
#   sockets the SSH session forwards. The run's connected accounts are read from the run's own store the session sent (``accounts_store``: each key a
#   placeholder, accounts.use_store), and its jails trust the run's KeyGate's authority
#   (``keys_ca``), the gate itself staying on the computer the run belongs to; and an entry's
#   appliance runs on the machine's own Docker (``own_docker``: the machine is the sandbox
#   boundary, as for a machine's remote launch; broker.Broker._appliance_here).
# Used by: harness.machines.vm_session (over SSH), tests/machines/test_local_vm.py.

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sys
from pathlib import Path


# Makes the custom entry at ``where`` (version ``digest`` of ``slug``) the one this process finds.
# Errors: SystemExit when what is there is not that version.
def _custom(slug: str, digest: str, where: str) -> None:
    from harness.custom_entries import folder, registry

    if folder.digest(Path(where)) != digest:
        raise SystemExit("what is there is not the version of the custom entry that was sent")
    registry.known_here(registry.made(slug, digest, Path(where), trying=True))


def _entry(entry_id: str):
    from harness.entries import registry

    entry = registry.get(entry_id)
    if entry is None:
        raise SystemExit(f"no catalog entry {entry_id!r}")
    return entry


# Returns: A LaunchPlan as JSON-ready data (paths as text).
def plan_data(plan) -> dict:
    def conv(v):
        if isinstance(v, Path):
            return str(v)
        if dataclasses.is_dataclass(v) and not isinstance(v, type):
            return {f.name: conv(getattr(v, f.name)) for f in dataclasses.fields(v)}
        if isinstance(v, (tuple, list, frozenset, set)):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {str(k): conv(x) for k, x in v.items()}
        return v

    return conv(plan)


# Returns: The LaunchPlan ``data`` (plan_data's) describes.
def plan_from(data: dict):
    from harness.entries.contract import AgentJail, LaunchPlan

    paths = lambda xs: tuple(Path(x) for x in xs or ())
    # (Agents in jails of their own are refused in the VM; the plan still says it has them.)
    places = ("ro", "rw", "hidden", "sealed", "workdirs")
    jails = tuple(AgentJail(**{
        k: (Path(v) if k == "binary" or (k == "login_shell" and v) else
            tuple(Path(x) if k in places else x for x in v) if isinstance(v, list) else v)
        for k, v in j.items()}) for j in data.get("agent_jails") or ())
    known = {f.name for f in dataclasses.fields(LaunchPlan)}
    kw = {k: v for k, v in data.items() if k in known}
    kw.update(argv=tuple(data["argv"]), env=dict(data.get("env") or {}),
              chdir=Path(data["chdir"]), ro=paths(data.get("ro")), rw=paths(data.get("rw")),
              hidden=paths(data.get("hidden")), sealed=paths(data.get("sealed")),
              agent_jails=jails, browser_uploads=paths(data.get("browser_uploads")),
              offered_skills=Path(data["offered_skills"]) if data.get("offered_skills") else None,
              login_shell=Path(data["login_shell"]) if data.get("login_shell") else None,
              hosts=tuple(data.get("hosts") or ()),
              mac_grants=tuple(data.get("mac_grants") or ()),
              preview_exclude=tuple(int(x) for x in data.get("preview_exclude") or ()))
    # (Any other field that is a tuple in the plan comes as a list: http_hosts, host_patterns.)
    kw = {k: tuple(v) if isinstance(v, list) else v for k, v in kw.items()}
    return LaunchPlan(**kw)


# Returns: A RunContext as JSON-ready data, without its entry and installation (the guest has
#   its own).
def context_data(ctx) -> dict:
    return {"entry": ctx.entry.id, "entry_point": ctx.entry_point.id,
            "workspace": str(ctx.workspace), "outputs_dir": str(ctx.outputs_dir),
            "scratch": str(ctx.scratch), "inputs": {k: str(v) for k, v in ctx.inputs.items()},
            "connection": ctx.connection, "model": ctx.model, "proxy_port": ctx.proxy_port,
            "proxy_token": ctx.proxy_token, "risk_socket": ctx.risk_socket,
            "skills": [[n, str(p)] for n, p in ctx.skills], "pack": ctx.pack,
            "more": [[c.connection, c.model, c.proxy_token] for c in ctx.more],
            "search_token": ctx.search_token, "search_refusal": ctx.search_refusal,
            "asks": ctx.asks, "team": bool(getattr(ctx, "team", False)),
            "entry_tools": list(getattr(ctx, "entry_tools", ())),
            "request_limit": ctx.request_limit,
            "compute": getattr(ctx, "compute", "local"),
            "as_check": bool(getattr(ctx, "as_check", False)),
            "project": str(getattr(ctx, "project", "")),
            "project_before": list(getattr(ctx, "project_before", ())),
            "capabilities": sorted(ctx.capabilities) if ctx.capabilities is not None else None}


# Returns: The RunContext ``data`` describes, for the entry as installed on this computer (or for
#   ``entry`` as installed in ``installed``: a custom entry's, in its adapter's sandbox).
# Errors: SystemExit when the entry is not listed or not installed here.
def context_from(data: dict, entry=None, installed: Path | None = None):
    from harness.entries.contract import Connection, RunContext

    entry = entry if entry is not None else _entry(str(data["entry"]))
    if installed is None:
        from harness.entries import install

        installed = install.installed(entry)
    if installed is None:
        raise SystemExit(f"{entry.manifest.name} is not installed in the Linux VM")
    point = next((p for p in entry.manifest.entry_points if p.id == data["entry_point"]), None)
    if point is None:
        raise SystemExit(f"{entry.manifest.name} has no entry point {data['entry_point']!r}")
    caps = data.get("capabilities")
    return RunContext(
        entry=entry, entry_point=point, install_dir=installed,
        workspace=Path(data["workspace"]), outputs_dir=Path(data["outputs_dir"]),
        scratch=Path(data["scratch"]),
        inputs={k: Path(v) for k, v in (data.get("inputs") or {}).items()},
        connection=data["connection"], model=data["model"], proxy_port=int(data["proxy_port"]),
        proxy_token=data.get("proxy_token") or "", risk_socket=data.get("risk_socket") or "",
        # (A skill pack's skills are the guest's own copy of it, never the other computer's
        # folders; skills from the working copy were sent with it.)
        skills=(_pack_skills(str(data["pack"])) if data.get("pack") else
                tuple((n, Path(p)) for n, p in data.get("skills") or ())),
        pack=data.get("pack") or "",
        more=tuple(Connection(connection=c, model=m, proxy_token=t)
                   for c, m, t in data.get("more") or ()),
        search_token=data.get("search_token") or "",
        search_refusal=data.get("search_refusal") or "", asks=bool(data.get("asks")),
        team=bool(data.get("team")), entry_tools=tuple(data.get("entry_tools") or ()),
        capabilities=frozenset(caps) if caps is not None else None,
        request_limit=data.get("request_limit") or "recommended",
        compute=data.get("compute") or "local", as_check=bool(data.get("as_check")),
        project=str(data.get("project") or ""),
        project_before=tuple(str(n) for n in data.get("project_before") or ()))


# Returns: The skills of skill pack ``pack_id`` as this guest holds them (packs.skills: its
#   pinned source fetched when it is not here).
def _pack_skills(pack_id: str) -> tuple:
    from harness.entries import packs

    return packs.skills(_entry(pack_id))


# Keeps each licence acceptance ``{entry id: record}`` read on standard input that is for exactly
# the text its entry pins (its sha256), as if accepted here.
def _accept() -> int:
    from harness.entries import licence_accept

    asked = json.loads(sys.stdin.readline())
    print(json.dumps({"accepted": [i for i, record in asked.items()
                                   if licence_accept.carry(_entry(str(i)), record)]}))
    return 0


# Says which optional data sets of skill pack ``pack_id`` are here, ``name`` fetched first when
# it is given ("error": why it could not be).
def _optional(pack_id: str, name: str = "") -> int:
    from harness.entries import install

    entry, error = _entry(pack_id), ""
    if name:
        try:
            install.fetch_optional(entry, name)
        except install.InstallError as exc:
            error = str(exc)
    print(json.dumps({"error": error, "ready": [
        n for n in sorted(entry.manifest.install.optional_data)
        if install.optional_ready(entry, n) is not None]}))
    return 0


# Makes what a skill pack gives its host for one run (the request on standard input: {"pack",
# "entry_point", "outputs_dir", "scratch", "checkout", "project", and
# "here" (pack_kept.given_there), and "accounts_store" when the run has accounts}), as
# harness.entries.run does on a Linux PC; its later environments and its checkout only with
# "checkout" (none on a saved machine).
def _pack() -> int:
    from harness.entries import pack_kept, packs
    from harness.entries.run import _pack_later_environments

    ask, said, kept = json.loads(sys.stdin.readline()), [], []
    _use_accounts(ask.get("accounts_store") or "")
    pack = _entry(str(ask["pack"]))
    point = next((p for p in pack.manifest.entry_points if p.id == ask["entry_point"]), None)
    try:
        packs.skills(pack)
        packs.tools(pack)
        workdir = packs.prepare_workdir(pack, Path(ask["scratch"]))
        brief = packs.brief(pack, Path(ask["outputs_dir"]), workdir, point)
        if ask.get("checkout"):
            _pack_later_environments(pack, said.append)
            packs.prepare_checkout(pack)
        project = str(ask.get("project") or "")
        pack_kept.given_there(pack, project, ask.get("here") or {})
        kept = pack_kept.before(pack, project, None)
    except (ValueError, OSError) as exc:
        print(json.dumps({"refused": str(exc)}))
        return 0
    print(json.dumps({"brief": brief, "workdir": str(workdir) if workdir else "",
                      "events": said, "kept": kept}))
    return 0


def _installed(entry_id: str, do_install: bool) -> int:
    from harness.entries import install

    entry = _entry(entry_id)
    found = install.installed(entry)
    if found is None and do_install:
        from harness.entries import needs

        install.install(entry)
        needs.install_for(entry)
        found = install.installed(entry)
    print(json.dumps({"installed": str(found) if found else None}))
    return 0


# Has this process read the run's accounts from ``store`` (a file the session sent: each key a
# placeholder) in place of the guest's own, when one is given.
def _use_accounts(store: str) -> None:
    if store:
        from harness.entries import accounts

        accounts.use_store(Path(store))


# The runner of ``ctx``'s entry; that of a custom entry is asked in its own sandbox here, by a broker that is there as long
#   as it may be asked (``held``).
def _runner(ctx, held: contextlib.ExitStack):
    from harness.custom_entries import confined
    from harness.entries.run import load_runner

    if not ctx.entry.custom or ctx.pack:
        return load_runner(ctx.entry)
    # (Its task, its other inputs and the skills it offers may be beside the run's own folders.)
    places = [p for p in (ctx.workspace, ctx.outputs_dir, ctx.scratch, *ctx.inputs.values(), *(p for _n, p in ctx.skills)) if p]
    return confined.ConfinedRunner(ctx.entry, held.enter_context(confined._own_broker(places))[0])


# Makes what ``ctx``'s entry keeps here ready for its project, as harness.entries.run does on a Linux PC (a skill pack's:
#   _pack). Returns: What the person is told of it. Errors: ValueError, OSError.
def _ready(ctx) -> list[str]:
    from harness.entries import pack_kept, project_homes

    if ctx.pack:
        return []
    return project_homes.before(ctx.entry, ctx.project) if ctx.entry.custom else pack_kept.before(ctx.entry, ctx.project, None)


# Gives what answers are written to. What an adapter prints meanwhile, or a program it starts, is none: it goes where errors go.
@contextlib.contextmanager
def _answers():
    sys.stdout.flush()
    with os.fdopen(os.dup(1), "w", encoding="utf-8") as own:
        os.dup2(2, 1)
        try:
            yield own
        finally:
            sys.stdout.flush()
            own.flush()
            os.dup2(own.fileno(), 1)


def _prepare() -> int:
    from harness.entries import install
    from harness.entries.run import _runner_ended
    from harness.machines import still_running

    # (An orchestrator's agent it starts is installed here when its adapter first asks for it.)
    install.install_at_need()
    data = json.loads(sys.stdin.readline())
    _use_accounts(data.pop("accounts_store", ""))
    lock = data.pop("lock", "")
    ctx = context_from(data)
    with contextlib.ExitStack() as held:
        answers = held.enter_context(_answers())
        runner = _runner(ctx, held)
        try:
            kept = _ready(ctx)
            plan = runner.prepare(ctx)
        except (ValueError, OSError, install.InstallError) as exc:
            _runner_ended(runner, ctx)
            print(json.dumps({"refused": str(exc)}), file=answers, flush=True)
            return 0
        # (It is what the run is once it is over that is kept: a run that never started ends here as well.)
        stays = bool(ctx.entry.manifest.sandbox.home) or getattr(runner, "ends", callable(getattr(runner, "ended", None))) \
            or bool(ctx.pack and _keeps(ctx.pack))
        try:
            print(json.dumps({"plan": plan_data(plan), "install_dir": str(ctx.install_dir), "kept": kept, "stays": stays}),
                  file=answers, flush=True)
            if not stays:
                return 0
            over = json.loads(sys.stdin.readline() or "null")
        except BaseException:
            _runner_ended(runner, ctx)
            raise
        try:
            if over is None and lock:
                # (Nobody says how it ended: its broker may be ending it only now, or not have started it yet.)
                still_running.over(Path(lock))
            still_running.none_in([ctx.scratch, ctx.outputs_dir])
        except OSError as exc:
            said = {"problem": f"what this run left for the next one may not be kept: {exc}"}
        else:
            said = _over(runner, ctx, (over or {}).get("returncode"), bool(over is None or over.get("began", True)))
        print(json.dumps(said), file=answers, flush=True)
    return 0


# Has ``runner`` keep what ``ctx``'s run left here, as harness.entries.run does on a Linux PC; ``returncode``: how its
#   program ended, None when it was stopped or never started; ``began``: whether it may have started.
# Returns: {"status", "detail"} of what its adapter makes of a run that ended by itself; "keeps": what it says it kept;
#   "problem": why what it left may not be kept; "passed_on": what it left for the person's other projects; "kept" and
#   "here": of what its skill pack keeps, what the person is told and what goes back to their computer (pack_kept.after,
#   back_there).
def _over(runner, ctx, returncode: int | None, began: bool = True) -> dict:
    from adapters._shared import outputs
    from harness.entries import run_links
    from harness.entries.run import (
        _interpreted,
        _kept_for_next,
        _passed_on,
        _runner_ended,
    )

    said, late = {}, False
    try:
        # (No link of its program's leads what is read by name here out of its own folders.)
        run_links.take(ctx.scratch, ctx.outputs_dir, [ctx.scratch, ctx.outputs_dir])
        run_links.record(ctx.scratch).unlink(missing_ok=True)
        if began:
            words, late = _kept_for_next(runner, ctx)
            said["keeps"] = words
        if returncode is not None:
            got = _interpreted(runner, ctx, returncode, *outputs.collect(ctx))
            said |= {"status": got.status, "detail": got.detail}
    finally:
        lost = _runner_ended(runner, ctx, wait=not late)
    return {**said, **({"problem": lost} if lost else {}), "passed_on": _passed_on(runner, ctx),
            **(_pack_over(ctx.pack, ctx.project) if ctx.pack else {})}


def _keeps(pack_id: str) -> bool:
    from harness.entries import pack_kept

    return bool(pack_kept.apart(_entry(pack_id)))


def _pack_over(pack_id: str, project: str) -> dict:
    from harness.entries import pack_kept

    pack = _entry(pack_id)
    try:
        return {"kept": pack_kept.after(pack, project, None), "here": pack_kept.back_there(pack, project)}
    except (ValueError, OSError) as exc:
        return {"kept": [f"what {pack.manifest.name} keeps cannot be looked at: {exc}"]}


def _broker() -> int:
    from harness.entries import broker
    from harness.machines import still_running

    conf = json.loads(sys.stdin.readline())
    _use_accounts(conf.get("accounts_store") or "")
    sock = Path(conf["socket"])
    sock.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as held:
        if conf.get("lock"):
            held.enter_context(still_running.held(Path(conf["lock"])))
        b = broker.Broker(sock, private_tmp=Path(conf["private_tmp"]),
                          writable=[Path(w) for w in conf["writable"]], dials_home=True,
                          keys_ca=str(conf.get("keys_ca") or ""),
                          own_docker=bool(conf.get("own_docker"))).start()
        held.callback(b.stop)
        print("ready", flush=True)
        # Until the Mac's side closes the session.
        for _line in sys.stdin:
            pass
    return 0


def main(argv: list[str]) -> int:
    if "--custom" in argv:
        at = argv.index("--custom")
        _custom(*argv[at + 1:at + 4])
        argv = [*argv[:at], *argv[at + 4:]]
    if argv[:1] == ["installed"] and len(argv) >= 2:
        return _installed(argv[1], "--install" in argv[2:])
    if argv == ["accept"]:
        return _accept()
    if argv[:1] == ["optional"] and len(argv) in (2, 3):
        return _optional(*argv[1:])
    if argv == ["pack"]:
        return _pack()
    if argv == ["prepare"]:
        return _prepare()
    if argv == ["broker"]:
        return _broker()
    print("usage: vm_guest installed ENTRY [--install] | accept | optional PACK [SET] | pack | "
          "prepare | broker", file=sys.stderr)
    return 2


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        sys.exit(main(sys.argv[1:]))
