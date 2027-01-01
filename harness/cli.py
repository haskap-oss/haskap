# harness/cli.py
# Purpose: The ``harness`` command: parses its subcommands and runs each one.
# Used by: the ``harness`` command (pyproject.toml [project.scripts]); ``python -m harness.cli`` from setup.sh, the Makefile,
#   harness.install and harness.ui.server; scripts.dev_ui.
#
# main() builds the parser (build_parser()) and dispatches to the cmd_* handlers.

from __future__ import annotations

import argparse
import gc
import importlib
import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

if sys.argv[1:2] == ["ui"]:
    # (Before anything else is loaded: harness.host.read_ahead.)
    from harness.host import read_ahead

    read_ahead.ask(read_ahead.WINDOW)

from harness.config import load_config
from harness.record import reclaim
from harness.runtime import greenfield
from harness.runtime.credentials import (
    apply_saved_provider_keys,
    credential_names,
    harden_environment,
    moved_note,
)


# Decides what to work on: a new project created under the project root and treated as any
# other target (the repository is chosen from GitHub in the page). The default repo_path "."
# is never used as a target by accident.
# Inputs: create False (preflight) names the project root without creating
#   anything.
# Returns: The project's path.
def _greenfield_target(args: argparse.Namespace, config, *,
                       create: bool = True) -> Path:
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


# Loads the configuration with --test-command and --mode applied and
# validated, in one place for every command; a greenfield project is created
# (when args._greenfield_create) and the configuration re-loaded for it.
# Returns: The PipelineConfig.
# Side effects: Registers the config for record reclaim.
# Errors: SystemExit(2) with a plain sentence on stderr when the configuration
#   cannot be used (for example started in a folder that holds the temporary folder).
def _config_for(args: argparse.Namespace):
    from harness.runtime.typed import refusals

    try:
        config = load_config(
            args.config,
            test_command=getattr(args, "test_command", None),
            mode=getattr(args, "mode", None),
        )
    except refusals() as exc:
        _config_refused(args, exc)
    # Resolved after the first load because creating the project needs to know
    # where projects go, which is configuration. Re-loaded afterwards so the
    # containment validators run against the project rather than against
    # whatever `repo_path: "."` happened to mean.
    project = _greenfield_target(
        args, config, create=getattr(args, "_greenfield_create", False))
    if project:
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
    if "inside repo_path" in why:
        print(f"Haskap cannot start in {here}: this folder holds the temporary folder "
              f"({tempfile.gettempdir()}) where reviewers' copies go, which must stay outside the "
              "folder Haskap starts in. Start Haskap from another folder.", file=sys.stderr)
    else:
        print(f"Haskap cannot start in {here}: its settings cannot be used. {why} "
              "Correct the setting named.", file=sys.stderr)
    raise SystemExit(2)


# Returns: The global flags for the UI's runs (--test-command), only those given.
def ui_target_args(args: argparse.Namespace) -> list[str]:
    out: list[str] = []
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
    # (Its threads take turns five times as often as Python has them: a page waits for its turn again and again while
    # something else in here calculates.)
    sys.setswitchinterval(0.001)
    # (It is settled while the rest is loaded, before anything is started.)
    from harness.runtime import own_group

    is_settled = own_group.own(anew=True)
    # (All that is made until it serves is kept as long as it runs: Python looks through none of it for
    # what can go, now or later.)
    gc.disable()
    try:
        from harness.ui.server import serve

        config = _config_for(args)

        from harness.access import owner as access_owner
        from harness.access import sessions as access_sessions
        if getattr(args, "sign_out_browsers", False):
            n = access_sessions.default_store().revoke_all()
            print(f"signed out {n} browser{'s' if n != 1 else ''}")
        is_settled()
        httpd = serve(
            config=config, config_path=Path(args.config).resolve(),
            tickets_root=Path(args.tickets_root), port=args.port,
            target_args=ui_target_args(args),
        )
        gc.freeze()
    finally:
        gc.enable()
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}"
    print(f"Haskap UI on {url}  (loopback only)")
    from harness.access import setup as access_setup

    if not access_setup.needed():
        own = access_owner.load()
        print(f"  sign in   open {url} with the owner's email address and password, then the "
              "code emailed to it")
        print("            the same on this computer or through the HTTPS gateway")
        if own is not None and not own.has_password:
            print("  password  the owner has none: run ./setup.sh recover-owner")
    elif sys.stdout.isatty() or args.open:
        # No owner yet, or one without sign-in: a setup link, which only this
        # terminal sees, opens Haskap in a browser on this computer. Printed only to a
        # terminal, never into a log (./setup.sh starts this with its output
        # in ui-<port>.log and makes the link itself).
        grant = access_setup.begin()
        url = f"{url}/#setup={grant.token}"
        if sys.stdout.isatty():
            print("  open      this link in a browser on this computer (it works once, for two "
                  "hours):")
            print(f"            {url}")
    else:
        print("  open      run ./setup.sh link in a terminal on this computer for the link that "
              "opens it")
    print(f"  reading   {Path(config.runs_root).resolve()}")
    print(f"  and       {config.resolved_archive_root}")
    print("  ctrl-c to stop; runs you start keep going without it")
    if args.open:
        from harness import setup_cli

        opened = setup_cli.open_browser(url)
        if "#setup=" in url and not sys.stdout.isatty():
            print("  open      " + ("opened in a browser on this computer" if opened else
                                    "no browser could be opened: run ./setup.sh link in a "
                                    "terminal on this computer for the link that opens it"))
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
    if sys.platform == "win32":
        return _windows_sandbox_check()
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


# `harness sandbox-check` on Windows: each control of the real AppContainer and job probe
#   (harness.platform.windows.windows_sandbox.control_results), what an entry's jail there is checked
#   against before any entry runs natively.
# Returns: 0 when every control passed, 7 otherwise (also when the probe could not run).
def _windows_sandbox_check() -> int:
    from harness.platform.windows import windows_sandbox

    results = windows_sandbox.control_results()
    print("entry jail (Windows AppContainer and job object, harness/platform/windows/windows_sandbox.py):")
    for key, ok, detail in results:
        print(f"  {'ok' if ok else 'FAILED':6}  {key}" + (f": {detail}" if detail else ""))
    failed = [key for key, ok, _ in results if not ok]
    print("contained" if not failed else "NOT CONTAINED: " + ", ".join(failed))
    return 0 if not failed else 7


# Returns: The names to strip from os.environ before any command is dispatched: every
#   registered credential name (credential_names()).
def _credential_names_for(args: argparse.Namespace) -> list[str]:
    return sorted(credential_names())


# The commands kept with what they are about: {name: (module, the function that adds it)}.
_ELSEWHERE = {
    # The owner's sign-in for the browser UI.
    "access": ("harness.access.commands", "register"),
    # Install, start and set up Haskap on this computer (./setup.sh).
    "setup": ("harness.setup_cli", "register"),
    # Each model's status per provider route.
    "models": ("harness.providers.check_command", "register"),
    # Agent profiles: apply the recommended setup, restore a backup.
    "profiles": ("harness.runtime.profile_defaults", "register"),
    # Each subscription's plan tier and quota, read through metadata only.
    "usage": ("harness.providers.usage_command", "register"),
    # Workflows on the LangGraph host.
    "host": ("harness.host.cli", "add_parser"),
    # This PC and the machines steps can run on.
    "machines": ("harness.machines.cli", "add_parser"),
}


# Returns: The argparse parser with every command and flag (separate from
#   main() so what the command line accepts can be checked without running
#   anything); for command line ``argv`` that names a command, with that one's alone: the others'
#   modules, which a window or a run's step has no use for, are not loaded then.
def build_parser(argv: Sequence[str] | None = None) -> argparse.ArgumentParser:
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
        "--test-command", default=None, metavar="CMD",
        help="how to run the target's suite, overriding test_command. "
             "Its runner is executed in the target at preflight.")
    parser.add_argument(
        "--mode", default=None, metavar="NAME",
        help="a budget overlay from config/modes/ (trial): it changes the "
             "allowance ceiling, stage ceilings and rounds, never a model, and "
             "containment, separation, approval and the gate are the same in "
             "every mode.")
    sub = parser.add_subparsers(dest="command", required=True)

    words = set(argv or ())
    alone = words & {*_ELSEWHERE, "ui", "sandbox-check", "entries"} and not words & {"-h", "--help"}
    for name, (module, add) in _ELSEWHERE.items():
        if name in words or not alone:
            getattr(importlib.import_module(module), add)(sub)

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
                                   "computer or through the HTTPS "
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
                                        "work, check their pinned sources, install one, "
                                        "keep the files installations share once, and "
                                        "say that a project's folder was moved")
    en.add_argument("action", choices=("list", "check", "install", "leftovers", "remove",
                                       "share", "moved", "apart"))
    en.add_argument("entry", nargs="?", default="",
                    help="install: the entry to install; remove: the leftover installation "
                         "of an entry the catalog no longer has; moved: where the project's "
                         "folder was (none: what this folder may be); apart: the folder of a "
                         "project that is one of its own after all")
    en.add_argument("folder", nargs="?", default=".",
                    help="moved: where the project's folder is now (default: this one)")
    en.set_defaults(func=cmd_entries)
    return parser


# `harness entries`: list prints each listed entry with its pinned upstream (repository,
# version, licence), its area (main, contrib or non-free: harness.entries.areas), whether it
# is installed as pinned, and each connection on this
# computer as supported or why not; check verifies every entry's upstream copy is the pinned
# commit unchanged (and each fetched system_upstream/ copy too); install installs one exactly
# as pinned; leftovers lists what is left installed of entries the catalog no longer has, and
# remove removes one of those (harness.entries.leftovers); share keeps each file that
# installations hold byte for byte on disk once (harness.entries.shared_files: what was installed
# before it was on, or by a Haskap without it); moved says that the project that was in one folder is in another
# now (with no folder it asks which project this one is), and apart that it is not (harness.entries.project_names:
# whose kept sessions a run is given).
# Returns: 0, or 1 when a check fails or an install is refused; 2 for an unknown entry.
def cmd_entries(args: argparse.Namespace) -> int:
    from harness.entries import areas, install, registry, support, upstream
    from harness.entries.manifest import CONNECTIONS
    from harness.runtime.toolchain_install import InstallError

    if args.action == "install":
        # (What it builds runs in sandboxes too.)
        from harness.runtime import own_group

        own_group.own()()
    if args.action in ("moved", "apart"):
        from harness.entries import project_names

        if not args.entry and args.action == "apart":
            print("say which folder", file=sys.stderr)
            return 2
        if not args.entry:
            from harness.ui.words import saying_text

            here = os.path.realpath(args.folder)
            try:
                places = project_names.gone(here)
            except OSError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            for place, same in places.items():
                print(saying_text(project_names.found(place, same, here), english=True))
                print(f"  if it is that project: {project_names.command(place, here)}")
                if place == here:
                    print(f"  if it is another project: harness entries apart {shlex.quote(here)}")
            if not places:
                print(f"nothing to ask: Haskap knows no other project that {here} may be")
            return 0
        if args.action == "apart":
            try:
                said = project_names.apart(args.entry)
            except OSError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            print(f"{args.entry} is a project of its own" + ("" if said else " already"))
            if said:
                place, since = said
                print(f"the conversations it had are those of the project in {place} again" if place else
                      "the conversations it had are no project's now, as another folder is at the place they were from; if "
                      f"their project is elsewhere: harness entries moved {shlex.quote(args.entry)} <its folder>")
                if since:
                    print(f"what agents kept there since then stays in Haskap's folder, under the name {since}")
            return 0
        try:
            project_names.moved(args.entry, args.folder)
        except (ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        folder = os.path.abspath(args.folder)
        print(f"the project that was in {args.entry} is in {folder} now: what its agents kept goes on there\n"
              f"if it is another project after all: harness entries apart {shlex.quote(folder)}")
        return 0
    try:
        entries = registry.entries()
    except ValueError as exc:
        print(f"the catalog cannot be read: {exc}", file=sys.stderr)
        return 1
    if args.action == "list":
        from harness.custom_entries import registry as own

        for e in (*entries.values(), *own.entries(usable=True).values()):
            m = e.manifest
            if e.custom:
                # One of the person's custom entries, always said to be.
                print(f"{m.id}: {own.named(e)} -- {m.outcome}")
                print(f"  version {m.upstream.tag} ({areas.licence_line(m)})")
            else:
                print(f"{m.id}: {m.name} -- {m.outcome}")
                print(f"  from {m.upstream.repo} {m.upstream.tag or m.upstream.commit[:12]} "
                      f"({areas.licence_line(m)})")
            # Its area, by Debian's model (harness.entries.areas): main, contrib or non-free.
            print(f"  area: {areas.area(m)}")
            print("  installed: " + ("yes" if install.installed(e) else
                                     "in the Linux VM at its first run"
                                     if install.only_in_linux_vm(e) else "no"))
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
    if args.action == "share":
        from harness.entries import shared_files

        if not shared_files.enabled():
            print("files are not shared on this computer (HASKAP_SHARE_FILES, or its system)")
            return 0
        r = shared_files.share_all(say=lambda p: print(f"reading {p}", flush=True))
        print(f"{r.files} files read: {r.linked} linked, {r.cloned} cloned, "
              f"{r.saved / 1e6:.0f} MB kept once")
        return 0
    if args.action in ("leftovers", "remove"):
        # What is left installed of entries the catalog no longer has (harness.entries.leftovers).
        from harness.entries import leftovers

        if args.action == "leftovers":
            for x in leftovers.found():
                print(f"{x['id']}: {x['name']}, {x['bytes'] / 1e6:.0f} MB at {x['path']}")
                print(f"  {x['why']} Remove it: harness entries remove {x['id']}")
            return 0
        try:
            status, body = leftovers.remove(args.entry)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"it could not be removed: {exc}", file=sys.stderr)
            return 1
        if status != 200:
            print(body["error"], file=sys.stderr)
            return 2 if status == 404 else 1
        print(f"removed what {args.entry} left installed")
        return 0
    e = entries.get(args.entry) or registry.get(args.entry)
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
    argv = sys.argv[1:] if argv is None else argv
    args = build_parser(argv).parse_args(argv)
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
        # Before a sign-in command copied earlier is pasted again: the folder it names is no
        # longer one a run could write in.
        import contextlib

        from harness.paths import claude_code_home
        from harness.subscription import signin_home

        with contextlib.suppress(OSError):
            signin_home.arranged(claude_code_home())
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


# The whole program, as the ``harness`` command and ``python -m harness.cli`` run it.
def command() -> None:
    from harness.platform import leaving

    with leaving.process():
        raise SystemExit(main())


if __name__ == "__main__":  # pragma: no cover
    command()
