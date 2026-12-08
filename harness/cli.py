# harness/cli.py
# Purpose: The ``harness`` command: parses its subcommands and runs each one.
# Used by: the ``harness`` command (pyproject.toml [project.scripts]); ``python -m harness.cli`` from setup.sh, the Makefile,
#   harness.install and harness.ui.server; scripts.dev_ui.
#
# main() builds the parser (build_parser()) and dispatches to the cmd_* handlers.

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import NoReturn

from harness.config import load_config
from harness.record import reclaim
from harness.runtime import greenfield
from harness.runtime.credentials import (
    apply_saved_provider_keys,
    credential_names,
    harden_environment,
    moved_note,
)


# Decides what to work on: --repo, --self, or neither (a new project created
# under the project root and treated as any other target). The default
# repo_path "." is never used as a target by accident.
# Inputs: create False (preflight) names the project root without creating
#   anything.
# Returns: The project's path, or None when the operator named a target.
def _greenfield_target(args: argparse.Namespace, config, *,
                       create: bool = True) -> Path | None:
    if getattr(args, "repo", None) or getattr(args, "self_target", False):
        return None
    if not create:
        # `preflight` says what a run would do; it does not do it. Creating a
        # project from a command documented as validating the wiring would
        # leave a directory behind every time someone checked their setup.
        return config.resolved_project_root
    objective = getattr(args, "objective", "") or ""
    if not objective and getattr(args, "ticket", None):
        objective = Path(args.ticket).stem
    return greenfield.ensure(
        objective=objective, root=config.resolved_project_root)


# Loads the configuration with --repo, --test-command and --mode applied and
# validated, in one place for every command; a greenfield project is created
# (when args._greenfield_create) and the configuration re-loaded for it.
# Returns: The PipelineConfig.
# Side effects: Registers the config for record reclaim.
# Errors: SystemExit(2) with a plain sentence on stderr when the configuration
#   cannot be used (for example started in a folder that holds the temporary folder).
def _config_for(args: argparse.Namespace):
    import pydantic

    try:
        config = load_config(
            args.config,
            repo_path=getattr(args, "repo", None),
            test_command=getattr(args, "test_command", None),
            mode=getattr(args, "mode", None),
        )
    except pydantic.ValidationError as exc:
        _config_refused(args, exc)
    # Resolved after the first load because creating the project needs to know
    # where projects go, which is configuration. Re-loaded afterwards so the
    # containment validators run against the project rather than against
    # whatever `repo_path: "."` happened to mean.
    project = _greenfield_target(
        args, config, create=getattr(args, "_greenfield_create", False))
    if project is not None:
        config = load_config(
            args.config, repo_path=project,
            test_command=getattr(args, "test_command", None),
            mode=getattr(args, "mode", None),
        )
    # Where this process may restore access to what the harness wrote, once.
    reclaim.register_config(config)
    return config


# Says on stderr why the configuration was refused, without a traceback, and exits 2. With the
# default repository (the folder Haskap was started in) the usual cause is that folder: the
# filesystem root, or one that holds the temporary folder where reviewer snapshots go.
# Errors: SystemExit(2), always.
def _config_refused(args: argparse.Namespace, exc: Exception) -> NoReturn:
    import tempfile

    errors = (exc.errors() if hasattr(exc, "errors") else []) or [{"msg": str(exc)}]
    why = str(errors[0].get("msg") or exc).removeprefix("Value error, ")
    here = Path.cwd()
    if not getattr(args, "repo", None) and "inside repo_path" in why:
        print(f"Haskap cannot start in {here}: Haskap works on the folder it is started in, and "
              f"this folder holds the temporary folder ({tempfile.gettempdir()}) where reviewers' "
              "copies go, which must stay outside the repository they review. Start Haskap in "
              "your project's folder, or name it: harness --repo <folder> ui.", file=sys.stderr)
    else:
        print(f"Haskap cannot start in {here}: its settings cannot be used. {why} "
              "Name the repository with harness --repo <folder>, or correct the setting named.",
              file=sys.stderr)
    raise SystemExit(2)


# Returns: The global flags that chose the UI's target (--repo resolved,
#   --self, --test-command), only those given, for the runs it starts.
def ui_target_args(args: argparse.Namespace) -> list[str]:
    out: list[str] = []
    if getattr(args, "repo", None):
        out += ["--repo", str(Path(args.repo).expanduser().resolve())]
    if getattr(args, "self_target", False):
        out.append("--self")
    if getattr(args, "test_command", None):
        out += ["--test-command", args.test_command]
    return out


# `harness ui`: serves the browser UI on 127.0.0.1 (the port given), printing
# how to sign in, or, when no owner exists, a setup link (a new setup grant)
# to a terminal only; --open opens it without putting the token on a command
# line (setup_cli.open_browser). Moves exported provider keys out of the
# environment; --sign-out-browsers
# revokes every session first.
# Returns: 0 after the server stops (Ctrl+C).
def cmd_ui(args: argparse.Namespace) -> int:
    from harness.ui.server import serve

    config = _config_for(args)

    from harness.access import owner as access_owner
    from harness.access import sessions as access_sessions
    if getattr(args, "sign_out_browsers", False):
        n = access_sessions.default_store().revoke_all()
        print(f"signed out {n} browser{'s' if n != 1 else ''}")
    httpd = serve(
        config=config, config_path=Path(args.config).resolve(),
        tickets_root=Path(args.tickets_root), port=args.port,
        target_args=ui_target_args(args),
    )
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}"
    print(f"Haskap UI on {url}  (loopback only)")
    from harness.access import setup as access_setup

    if not access_setup.needed():
        own = access_owner.load()
        print(f"  sign in   open {url} with the owner's email address and password, then the "
              "code emailed to it")
        print("            the same on this computer, through the HTTPS gateway or an SSH tunnel")
        if own is not None and not own.has_password:
            print("  password  the owner has none: run ./setup.sh recover-owner")
    elif sys.stdout.isatty() or args.open:
        # No owner yet: a setup link, which only this terminal sees, opens
        # the owner's setup in a browser on this computer. Printed only to a
        # terminal, never into a log (./setup.sh starts this with its output
        # in ui-<port>.log and makes the link itself).
        grant = access_setup.begin()
        url = f"{url}/#setup={grant.token}"
        if sys.stdout.isatty():
            print("  set up    open this link in a browser on this computer to set up the "
                  "owner (it works for two hours):")
            print(f"            {url}")
    else:
        print("  set up    no owner yet: run ./setup.sh link in a terminal on this computer for "
              "the setup link")
    print(f"  reading   {Path(config.runs_root).resolve()}")
    print(f"  and       {config.resolved_archive_root}")
    print("  ctrl-c to stop; runs you start keep going without it")
    if args.open:
        from harness import setup_cli

        opened = setup_cli.open_browser(url)
        if "#setup=" in url and not sys.stdout.isatty():
            print("  set up    " + ("the owner's setup page was opened in a browser on this "
                                    "computer" if opened else
                                    "no browser could be opened: run ./setup.sh link in a "
                                    "terminal on this computer for the setup link"))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
    return 0


# `harness sandbox-check`: what the boundaries in use reach on this computer. (a) A probe in
# a jail built as a catalog entry's is (confine_check.jail_probe): each secret path
# (sandbox.secret_paths: the GitHub token, saved keys, sign-ins, SSH, git, gh, netrc, Docker,
# GnuPG, keyrings) and each daemon socket this computer has, as the jail finds it. (b) A
# probe through each confinement of Haskap's own checks (confine_check.probe). (c) This
# machine against the one Haskap was verified on (confine_check.platform_report).
# Returns: 0 when nothing is reachable in the jail and every confinement probe passed, 7
#   otherwise (also when no jail can be made here).
def cmd_sandbox_check(args: argparse.Namespace) -> int:
    from harness.runtime import confine_check

    problems: list[str] = []
    found = confine_check.jail_probe()
    print("entry jail (harness/runtime/jail.py): " + ("probed" if found.paths
                                                      else "NOT AVAILABLE"))
    if not found.paths:
        # It did not run: why.
        for p in found.problems:
            print(f"  REFUSED    {p}")
    for p, state in found.paths.items():
        # hidden: not there; masked: an empty file or folder in its place; denied: refused.
        print(f"  {'REACHABLE' if state == 'reachable' else state:9}  {p}")
    # Only the daemon sockets this computer has: the rest cannot be reached anywhere.
    for s, state in found.sockets.items():
        if os.path.exists(s) or state == "reachable":
            print(f"  {'REACHABLE' if state == 'reachable' else state:9}  {s}")
    if found.processes >= 0:
        print(f"  processes it can see: {found.processes}")
    problems += [f"entry jail: {p}" for p in found.problems]
    # The confinement of Haskap's own checks, and where this machine stands against the
    # one it was verified on.
    summary, refused = confine_check.probe()
    print(f"confinement of Haskap's checks: {summary or 'NOT AVAILABLE'}")
    for p in refused:
        print(f"  REFUSED    {p}")
    problems += [f"confinement: {p}" for p in refused]
    for line in confine_check.platform_report():
        print(line)
    print("contained" if not problems else "NOT CONTAINED: " + "; ".join(problems))
    return 0 if not problems else 7


# Returns: The names to strip from os.environ before any command is dispatched: every
#   registered credential name (credential_names()).
def _credential_names_for(args: argparse.Namespace) -> list[str]:
    return sorted(credential_names())


# Returns: The argparse parser with every command and flag (separate from
#   main() so what the command line accepts can be checked without running
#   anything).
def build_parser() -> argparse.ArgumentParser:
    from harness import VERSION_LABEL, paths

    parser = argparse.ArgumentParser(prog="harness")
    parser.add_argument("--version", action="version", version=f"Haskap {VERSION_LABEL}")
    # Never the working directory's: Haskap started from anywhere reads the
    # checkout's configuration and keeps its tickets under the data root
    # (harness.paths.resolve). A path given here is relative to where the
    # command runs, as any command-line path is.
    parser.add_argument(
        "--config", default=str(paths.harness_root() / "config" / "pipeline.yaml"),
        metavar="PATH", help="the pipeline configuration (default: the checkout's "
                             "config/pipeline.yaml).")
    parser.add_argument(
        "--tickets-root", default=str(paths.resolve("tickets")), metavar="PATH",
        help="where tickets and spec sessions live (default: the data root's tickets/).")
    parser.add_argument(
        "--repo", default=None, metavar="PATH",
        help="repository to work on, overriding repo_path in the config. "
             "Validated at preflight and before any run.")
    parser.add_argument(
        "--test-command", default=None, metavar="CMD",
        help="how to run the target's suite, overriding test_command. "
             "Its runner is executed in the target at preflight.")
    parser.add_argument(
        "--mode", default=None, metavar="NAME",
        help="a budget overlay from config/modes/ (trial): it changes the "
             "allowance ceiling, stage ceilings and rounds, never a model, and "
             "containment, separation, approval and the gate are the same in "
             "every mode.")
    parser.add_argument(
        "--self", dest="self_target", action="store_true",
        help="allow this harness's own repository as the target. Required to "
             "work on the harness with the harness, so that doing so is a "
             "decision rather than a forgotten flag.")
    sub = parser.add_subparsers(dest="command", required=True)

    # The owner's sign-in for the browser UI.
    from harness.access import commands as access_commands

    access_commands.register(sub)

    # Install, start and set up Haskap on this computer (./setup.sh).
    from harness import setup_cli

    setup_cli.register(sub)

    # Each model's status per provider route.
    from harness.providers import check_command

    check_command.register(sub)

    # Agent profiles: apply the recommended setup, restore a backup.
    from harness.runtime import profile_defaults

    profile_defaults.register(sub)

    # Each subscription's plan tier and quota, read through metadata only.
    from harness.providers import usage_command

    usage_command.register(sub)

    from harness import install

    u = sub.add_parser("ui", help="serve the browser UI on 127.0.0.1, in this terminal "
                                  "(./setup.sh starts it in the background); prints a setup "
                                  "link to become the owner while no owner is enrolled",
                       description="Serve the browser UI on 127.0.0.1, in this terminal. While no "
                                   "owner is enrolled it prints a setup link: open it in a "
                                   "browser on this computer (or through an SSH tunnel) to "
                                   "set up the owner: a Gmail address, a Haskap password and "
                                   "a Gmail app password (so Haskap can send sign-in codes from "
                                   "that Gmail account), confirmed by a code emailed to that "
                                   "address. Afterwards every browser, on this "
                                   "computer, through an SSH tunnel or through the HTTPS "
                                   "gateway, signs in with the owner's email address, password "
                                   "and an emailed code. ./setup.sh does this for you.")
    u.add_argument("--port", type=int, default=install.default_port(),
                   help="default: the port ./setup.sh chose, else 8765")
    u.add_argument("--open", action="store_true", help="open a browser")
    u.add_argument("--sign-out-browsers", action="store_true",
                   help="sign out every browser before starting (as `harness access "
                        "sessions revoke --all`)")
    u.set_defaults(func=cmd_ui)

    sc = sub.add_parser("sandbox-check", help="show what a catalog entry's jail can reach, "
                                               "probe the confinement of Haskap's own checks, "
                                               "and compare this computer with the verified one")
    sc.set_defaults(func=cmd_sandbox_check)

    en = sub.add_parser("entries", help="the catalog's entries: list them with where they "
                                        "work, check their pinned sources, install one")
    en.add_argument("action", choices=("list", "check", "install", "leftovers", "remove"))
    en.add_argument("entry", nargs="?", default="",
                    help="install: the entry to install; remove: the leftover installation "
                         "of an entry the catalog no longer has")
    en.set_defaults(func=cmd_entries)
    # `harness host`: workflows on the LangGraph host (harness.host.cli).
    from harness.host import cli as host_cli

    host_cli.add_parser(sub)
    # `harness machines`: this PC and the machines steps can run on (harness.machines.cli).
    from harness.machines import cli as machines_cli

    machines_cli.add_parser(sub)
    return parser


# `harness entries`: list prints each listed entry with its pinned upstream (repository,
# version, licence), its area (main, contrib or non-free: harness.entries.areas), whether it
# is installed as pinned, and each connection on this
# computer as supported or why not; check verifies every entry's upstream copy is the pinned
# commit unchanged (and each fetched system_upstream/ copy too); install installs one exactly
# as pinned; leftovers lists what is left installed of entries the catalog no longer has, and
# remove removes one of those (harness.entries.leftovers).
# Returns: 0, or 1 when a check fails or an install is refused; 2 for an unknown entry.
def cmd_entries(args: argparse.Namespace) -> int:
    from harness.entries import areas, install, registry, support, upstream
    from harness.entries.manifest import CONNECTIONS
    from harness.runtime.toolchain_install import InstallError

    try:
        entries = registry.entries()
    except ValueError as exc:
        print(f"the catalog cannot be read: {exc}", file=sys.stderr)
        return 1
    if args.action == "list":
        for e in entries.values():
            m = e.manifest
            print(f"{m.id}: {m.name} -- {m.outcome}")
            print(f"  from {m.upstream.repo} {m.upstream.tag or m.upstream.commit[:12]} "
                  f"({areas.licence_line(m)})")
            # Its area, by Debian's model (harness.entries.areas): main, contrib or non-free.
            print(f"  area: {areas.area(m)}")
            print(f"  installed: {'yes' if install.installed(e) else 'no'}")
            for c in CONNECTIONS:
                why = support.refusal(m, c, "local")
                print(f"  {c}: {'supported' if not why else why}")
        return 0
    if args.action == "check":
        bad = 0
        for e in entries.values():
            why = e.source_refusal()
            print(f"{e.id}: {'unchanged at ' + e.manifest.upstream.commit[:12] if not why else why}")
            bad += bool(why)
        for line, ok in upstream.system_check(registry.root()):
            print(line)
            bad += not ok
        return 1 if bad else 0
    if args.action in ("leftovers", "remove"):
        # What is left installed of entries the catalog no longer has (harness.entries.leftovers).
        from harness.entries import leftovers

        if args.action == "leftovers":
            for x in leftovers.found():
                print(f"{x['id']}: {x['name']}, {x['bytes'] / 1e6:.0f} MB at {x['path']}")
                print(f"  {x['why']} Remove it: harness entries remove {x['id']}")
            return 0
        try:
            print(f"removed {leftovers.remove(args.entry)}")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"it could not be removed: {exc}", file=sys.stderr)
            return 1
        return 0
    e = entries.get(args.entry)
    if e is None:
        print(f"no catalog entry {args.entry!r}", file=sys.stderr)
        return 2
    try:
        print(install.install(e))
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


# Loads this process's keys saved from Settings, Models; exported
# keys are moved in over them afterwards (harden_environment()).
def load_credentials() -> None:
    apply_saved_provider_keys()


# The harness command: parses argv; unless running `setup`, refuses an empty
# HASKAP_HOME while the checkout's folder holds the data and makes the data
# folder; installs the loopback-only socket guard in a local-only process;
# loads saved credentials; moves exported credentials out of os.environ;
# dispatches to args.func.
# Returns: The exit status.
def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not getattr(args, "setup_command", ""):
        # Never on an empty folder named by HASKAP_HOME while this checkout's
        # holds the data (harness.runtime.root_move). Then the folder made
        # (0700) and found again if the checkout moved.
        from harness.runtime import root_move

        problem = root_move.startup_problem()
        if problem:
            print(problem, file=sys.stderr)
            return 1
        root_move.ensure_home()
    from harness.paths import local_only

    if local_only():
        # A demo, isolated development state or a stand-in: nothing in this
        # process may connect beyond loopback, whichever client tries.
        from harness.runtime import egress_guard

        egress_guard.install_socket_guard()
    # Before any command runs, and so before preflight's key check. Hardening
    # below moves exported keys in over the saved ones
    # (harness.runtime.provider_keys).
    load_credentials()
    note = moved_note(harden_environment(_credential_names_for(args)))
    if note:
        print(note)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
