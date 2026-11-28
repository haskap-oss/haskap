# harness/machines/vm_guest.py
# Purpose: Haskap's Linux side in this Mac's Linux VM (harness.machines.local_vm): the three
#   things a Mac's run of a catalog entry has done there, each one command over SSH run with
#   the guest's own Haskap environment, speaking JSON:
#   * ``installed ENTRY [--install]``: where the entry is installed there as pinned (installed
#     first with --install), or null;
#   * ``prepare``: the entry's adapter says what to start (its Runner.prepare, the same code as
#     on a Linux PC), from the run's context read on standard input; answers its LaunchPlan;
#   * ``broker``: Haskap's own entry broker (harness.entries.broker, unchanged) for one run,
#     listening on the socket named on standard input until standard input closes: it checks
#     every launch and builds its bubblewrap jail exactly as on a Linux PC.
#   Nothing here holds a provider key or a sign-in: the run's services (its model proxy relay,
#   the command check, the person's answers) stay on the Mac and are reached through the Unix
#   sockets the SSH session forwards.
# Used by: harness.machines.vm_session (over SSH), tests/machines/test_vm_session.py.

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path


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
        k: (Path(v) if k == "binary" else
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
            "asks": ctx.asks, "request_limit": ctx.request_limit,
            "compute": getattr(ctx, "compute", "local"),
            "as_check": bool(getattr(ctx, "as_check", False)),
            "capabilities": sorted(ctx.capabilities) if ctx.capabilities is not None else None}


# Returns: The RunContext ``data`` describes, for the entry as installed on this computer.
# Errors: SystemExit when the entry is not listed or not installed here.
def context_from(data: dict):
    from harness.entries import install
    from harness.entries.contract import Connection, RunContext

    entry = _entry(str(data["entry"]))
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
        skills=tuple((n, Path(p)) for n, p in data.get("skills") or ()),
        pack=data.get("pack") or "",
        more=tuple(Connection(connection=c, model=m, proxy_token=t)
                   for c, m, t in data.get("more") or ()),
        search_token=data.get("search_token") or "",
        search_refusal=data.get("search_refusal") or "", asks=bool(data.get("asks")),
        capabilities=frozenset(caps) if caps is not None else None,
        request_limit=data.get("request_limit") or "recommended",
        compute=data.get("compute") or "local", as_check=bool(data.get("as_check")))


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


def _prepare() -> int:
    from harness.entries.run import load_runner

    ctx = context_from(json.loads(sys.stdin.readline()))
    try:
        plan = load_runner(ctx.entry).prepare(ctx)
    except ValueError as exc:
        print(json.dumps({"refused": str(exc)}))
        return 0
    print(json.dumps({"plan": plan_data(plan), "install_dir": str(ctx.install_dir)}))
    return 0


def _broker() -> int:
    from harness.entries import broker

    conf = json.loads(sys.stdin.readline())
    sock = Path(conf["socket"])
    sock.parent.mkdir(parents=True, exist_ok=True)
    b = broker.Broker(sock, private_tmp=Path(conf["private_tmp"]),
                      writable=[Path(w) for w in conf["writable"]], dials_home=True).start()
    try:
        print("ready", flush=True)
        # Until the Mac's side closes the session.
        for _line in sys.stdin:
            pass
    finally:
        b.stop()
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["installed"] and len(argv) >= 2:
        return _installed(argv[1], "--install" in argv[2:])
    if argv == ["prepare"]:
        return _prepare()
    if argv == ["broker"]:
        return _broker()
    print("usage: vm_guest installed ENTRY [--install] | prepare | broker", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
