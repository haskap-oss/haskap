# harness/setup_cli.py
# Purpose: `harness setup`: installs what Haskap needs here, starts it and opens it in the browser.
# Used by: harness.cli (the `setup` subcommand, which setup.sh runs as `python -m harness.cli setup`;
#   `harness ui` opens its browser through open_browser()).
#
# What ./setup.sh runs once Haskap's own Python environment exists:
#
#     harness setup run [--port N] [--no-browser] [--no-start] [--required-only] [--restart]
#                       [--size light|medium|full] [--experiments]
#     harness setup status [--json]
#     harness setup link            a new setup link for the running Haskap
#     harness setup recover-owner   a recovery link: a new password for the existing owner
#     harness setup stop
#     harness setup install NAME... (node, codex, kimi-code, claude-code, chrome,
#                                     documents, git; a catalog entry as entry:<id>, the
#                                     popular ones: entries:popular, or every entry:
#                                     entries:all)
#
# `run` first builds Haskap's own git when this computer's is too old (harness.runtime.own_git),
# stops, saying what to do, when something required is missing; installs
# the runtimes, Google Chrome, the document readers (harness.install) and the
# popular catalog entries with those Haskap's own agents need (harness.setup_sizes.popular, their
# total size said first), unless --required-only (Haskap starts without them); the other entries are
# installed later, from the Catalog, when Haskap asks to, or with `install entry:<id>` (`install
# entries:all` for every one). With --size (what the desktop app's first start passes) it
# installs exactly that size's parts and entries instead (harness.setup_sizes) and writes its
# progress for the app (harness.setup_progress). Behind the Linux desktop app nothing that needs
# sudo is installed (Google Chrome is a system package): the app has no terminal for a password.
# Nothing installed is ever removed. It then starts Haskap in
# the background or finds the one already running for this checkout; and opens
# the browser at the owner's setup link (printed only in this terminal) while
# no owner exists, else at the sign-in page. Repeating it is safe: finished
# steps are left alone, and an unfinished owner setup continues.

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

from harness import desktop_host, install, setup_progress, setup_sizes


# Adds the setup subcommand and its subcommands to harness's argparse
# subparsers; each sets func to its cmd_* handler.
def register(subparsers) -> None:
    p = subparsers.add_parser("setup", help="install, start and set up Haskap on this computer "
                                            "(what ./setup.sh runs)")
    sub = p.add_subparsers(dest="setup_command", required=True)

    r = sub.add_parser("run", help="install what is missing, start Haskap and open its setup "
                                   "(or, once an owner exists, its sign-in page)")
    r.add_argument("--port", type=int, default=None,
                   help=f"the port to serve on (default: the saved one, else "
                        f"{install.DEFAULT_PORT})")
    r.add_argument("--no-browser", action="store_true", help="print the address; open nothing")
    r.add_argument("--no-start", action="store_true", help="install only; start nothing")
    r.add_argument("--required-only", action="store_true",
                   help="install only what Haskap cannot start without")
    r.add_argument("--restart", action="store_true",
                   help="restart a running Haskap for this checkout when it is idle")
    r.add_argument("--size", choices=setup_sizes.SIZES, default=None,
                   help="install exactly this size: light (the model clients, a hand-picked set "
                        "of catalog entries across the shelves that run on a model connection "
                        "alone, what Haskap's own agents need, and voice input), medium (also the "
                        "everyday entries, the document readers and tool search) or full (every "
                        "entry); what is installed already is kept")
    r.add_argument("--experiments", action="store_true",
                   help="also install the Experiments: Crews, voice calls in a group chat and "
                        "custom entries (the voices and the stage's tools; harness.experiments)")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("status", help="what is installed, what is set up, and whether Haskap "
                                      "is running (never a secret)")
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)

    c = sub.add_parser("check", help="check this computer as ./setup.sh does before it installs "
                                     "anything (installs nothing, never runs sudo)")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_check)

    k = sub.add_parser("link", help="print a new setup link for the running Haskap (first "
                                    "run: the owner's setup)")
    k.add_argument("--port", type=int, default=None)
    k.set_defaults(func=cmd_link, recover=False)

    rc = sub.add_parser("recover-owner",
                        help="print a recovery link for the running Haskap: a new password for "
                             "the existing owner, after a code emailed to the owner's address "
                             "(it can repair the mail settings, another service's included)")
    rc.add_argument("--port", type=int, default=None)
    rc.set_defaults(func=cmd_link, recover=True)

    t = sub.add_parser("stop", help="stop the Haskap ./setup.sh started for this checkout "
                                    "(runs keep going)")
    t.add_argument("--port", type=int, default=None)
    t.set_defaults(func=cmd_stop)

    i = sub.add_parser("install", help="install one part again: "
                                       + ", ".join(install.INSTALLABLE)
                                       + "; or a catalog entry: entry:<id>, the popular ones "
                                         "and those Haskap's own agents need (what setup "
                                         "installs): entries:popular, or every "
                                         "entry: entries:all")
    i.add_argument("names", nargs="+", type=_install_name, metavar="NAME")
    i.add_argument("--wait", type=float, default=0, metavar="SECONDS",
                   help="claude-code: first wait up to SECONDS for the Claude Code sessions "
                        "Haskap started to finish (refused, nothing changed, if one still runs)")
    i.set_defaults(func=cmd_install)


# Returns: ``text`` when it is something `harness setup install` installs: a part
#   (install.INSTALLABLE), a catalog entry (entry:<id>), the popular ones (entries:popular), or
#   every entry (entries:all).
# Errors: argparse.ArgumentTypeError naming what can be installed.
def _install_name(text: str) -> str:
    if text in install.INSTALLABLE or text in (ENTRIES_ALL, ENTRIES_POPULAR) or (
            text.startswith(ENTRY) and len(text) > len(ENTRY)):
        return text
    raise argparse.ArgumentTypeError(
        f"{text!r} is not something setup installs: one of {', '.join(install.INSTALLABLE)}, "
        f"a catalog entry as {ENTRY}<id> (harness entries list names them), {ENTRIES_POPULAR} "
        f"or {ENTRIES_ALL}")


# How a catalog entry, the popular ones (what setup installs by default) and every entry are
# named to `harness setup install`.
ENTRY, ENTRIES_POPULAR, ENTRIES_ALL = "entry:", "entries:popular", "entries:all"


# Installs catalog entries with the one installer (harness.entries.install.install: exactly as
#   pinned, every download checked), each only when this computer has room for it
#   (harness.entries.sizes). ``names``: entry:<id> names, entries:popular for the popular ones
#   with those Haskap's own agents need (harness.setup_sizes.popular: what setup installs by
#   default) or entries:all for every entry. Entries already installed are left as they are;
#   nothing is removed. For a size or entries:popular, an entry with no build for this computer
#   is left out with a line saying so (not a failure: running the command again would not help),
#   and the source of a pack an agent is given a skill of is fetched (_fetch_sources).
#   ``size``: the install size these entries are (harness.setup_sizes), said in the first line,
#   which is printed as for entries:popular; ``progress``: a harness.setup_progress.Progress told
#   of each entry as it starts and ends (its "entries" part).
# Returns: How many failed or were refused.
# Side effects: Prints, for several, how many and their total size first; then one line per
#   entry as it starts ("3 of 45: Godogen (about 2.1 GB) ..."), its installer's own lines and
#   its time; then, for several, a summary.
def install_entries(names: list[str], *, size: str | None = None, progress=None) -> int:
    from harness.entries import install as entry_install
    from harness.entries import registry, sizes
    from harness.runtime.toolchain_install import InstallError

    try:
        listed = registry.entries()
    except ValueError as exc:
        _say(f"  !! the catalog cannot be read: {exc}")
        return 1
    every = ENTRIES_ALL in names
    # The popular ones only when asked for by name; a size passes its own entries (entry:<id>,
    # harness.setup_sizes.entry_ids), and installs exactly those.
    popular = ENTRIES_POPULAR in names and not every
    listing = every or popular or size is not None
    wanted = list(listed) if every else list(dict.fromkeys(
        [*(setup_sizes.popular(listed) if popular else ()),
         *(n.removeprefix(ENTRY) for n in names if n.startswith(ENTRY))]))
    unknown = [i for i in wanted if i not in listed]
    for i in unknown:
        _say(f"  !! {i}: there is no such catalog entry (harness entries list names them)")
    todo = []
    left: list[tuple[str, str]] = []
    for i in wanted:
        if i in unknown:
            continue
        why = _not_for_here(listed[i].manifest) if popular or size is not None else ""
        if why:
            left.append((i, why))
            continue
        try:
            here = entry_install.installed(listed[i]) is not None
        except Exception:  # noqa: BLE001 - an installation that cannot be read is made again
            here = False
        if here:
            if not listing:
                _say(f"  {listed[i].manifest.name}: installed as pinned")
            continue
        todo.append(i)
    if progress is not None:
        # The entries installed already count as done from the start.
        progress.credit("entries", sum(sizes.estimate(i)["bytes"] or 0 for i in wanted
                                       if i not in unknown and i not in todo))
    if listing:
        need = sum(sizes.estimate(i)["bytes"] or 0 for i in todo)
        kept = len(wanted) - len(unknown) - len(left) - len(todo)
        plural = "y" if len(todo) == 1 else "ies"
        which = (f"catalog entr{plural}" if every else
                 f"of {setup_sizes.NAMES[size]}'s catalog entr{plural}" if size else
                 "of the catalog entries setup installs by default and those Haskap's own "
                 "agents need,")
        _say(f"Installing {len(todo)} {which} not installed yet "
             f"({sizes.words(need) or 'size not known'} in all; {kept} already installed "
             f"{'is' if kept == 1 else 'are'} kept"
             + ("; the others install from the Catalog" if not every else "") + "):")
    for i, why in left:
        _say(f"  Not installed: {why}.{_for_agents(i)}")
    failed = len(unknown)
    done = 0
    for n, i in enumerate(todo, 1):
        e = listed[i]
        est = sizes.estimate(i)
        if progress is not None:
            progress.begin_item("entries", est["bytes"] or 0)
        why = sizes.room_problem([i], [e.manifest.name])
        if why:
            _say(f"  !! {why}")
            failed += 1
            if progress is not None:
                progress.end_item("entries", False)
            continue
        words = est["words"]
        count = f"{n} of {len(todo)}: " if len(todo) > 1 else ""
        _say(f"  {count}{e.manifest.name}{f' ({words})' if words else ''} ...")
        started = time.monotonic()
        # Show how far the install has got while it runs, so a large or slow entry is never a
        # silent gap: its phase word (what reporting says) and the bytes it has written, sampled
        # from disk so pip's and npm's own downloads count too.
        phase_word = {"text": ""}

        def _note_phase(phase, _done, _total, _hold=phase_word):
            if phase:
                _hold["text"] = phase

        try:
            with entry_install.reporting(_note_phase), setup_progress.text_meter(
                    _say, e.manifest.name, est["bytes"] or 0,
                    phase=lambda _h=phase_word: _h["text"]):
                line = entry_install.install(e)
        except (InstallError, OSError, subprocess.SubprocessError) as exc:
            from harness.entries.install_queue import plain_error

            _say("    !! " + plain_error(e.manifest.name, exc))
            failed += 1
            if progress is not None:
                progress.end_item("entries", False)
            continue
        if progress is not None:
            progress.end_item("entries", True)
        done += 1
        _say("    " + str(line).replace("\n", "\n    "))
        _say(f"    {e.manifest.name}: completed in {time.monotonic() - started:.1f}s")
    if every or popular or len(todo) > 1:
        _say(f"Installed {done} of {len(todo)}" + (f"; {failed} did not install: run the same "
                                                  "command again to retry them" if failed else "")
             + ".")
    if popular or size is not None:
        # Also for a pack among them that did not install here (no build, no room): its skill
        # is only text.
        from harness.haskap_agents import agent_entries

        failed += _fetch_sources(agent_entries.sources(listed), listed)
    return failed


# Returns: Why manifest ``m``'s entry has no build for this computer ("VHS runs only on Linux on
#   x86-64, and this computer is Linux on ARM64"), or that its Linux VM installs it at its first
#   run there (install.only_in_linux_vm), or "". Any other on a Mac or Windows is left to the
#   installer: the sizes are Linux's.
def _not_for_here(m) -> str:
    from harness.entries import install as entry_install
    from harness.entries import support

    here = entry_install.platform_key()
    if entry_install.only_in_linux_vm(m):
        from harness.machines import vm_session

        return (f"{m.name} has no build for this computer: it is installed in "
                f"{vm_session.name()} at its first run there")
    if not here.startswith("linux-") or here in m.platforms:
        return ""
    return (f"{m.name} runs only on {support.platforms_name(m.platforms)}, and this computer is "
            f"{support.platform_name(here)}")


# Returns: " Used by Haskap's Critic." for an entry one of Haskap's own agents uses, else "".
def _for_agents(entry_id: str) -> str:
    from harness.haskap_agents import agent_entries

    names = agent_entries.users(entry_id)
    if not names:
        return ""
    who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f" Used by Haskap's {who}."


# Fetches the pinned source of each pack of ``ids`` that is not here yet (harness.entries.upstream:
#   the pinned commit, kept only when its tree hash is the record's): an agent of Haskap's is
#   given one of its skills, and nothing else of it is needed.
# Returns: How many could not be fetched.
# Side effects: Network access; prints a line for each.
def _fetch_sources(ids: list[str], listed: dict) -> int:
    from harness.entries import upstream

    failed = 0
    for i in ids:
        e = listed[i]
        if e.source_dir is None or not upstream.missing_source(e.source_dir):
            continue
        name = e.manifest.name
        _say(f"  The source of {name} (a skill of it, for Haskap's own agents) ...")
        try:
            upstream.restore(e.source_dir)
            why = e.source_refusal()
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            why = str(exc)[:300]
        if why:
            _say(f"    !! it could not be fetched ({why}). Haskap fetches it the first time an "
                 "agent uses it, or run the same command again.")
            failed += 1
        else:
            _say("    fetched as pinned")
    return failed


# Returns: What setup says of the catalog's entries: how many are installed, which setup
#   installs (the popular ones, unless --required-only: ``required_only``), and how to add the
#   others (the Catalog's Install, Haskap's question, entry:<id>, entries:all with the space
#   every one takes).
def entries_note(required_only: bool = False, size: str | None = None) -> str:
    from harness.entries import install as entry_install
    from harness.entries import registry, sizes

    try:
        listed = registry.entries()
    except ValueError as exc:
        return f"Catalog entries: the catalog cannot be read ({exc})."
    have = 0
    for e in listed.values():
        try:
            have += entry_install.installed(e) is not None
        except Exception:  # noqa: BLE001, S110 - one that cannot be read is not installed
            pass
    total = sizes.data().get("total_bytes")
    every = f" ({sizes.words(int(total))})" if isinstance(total, int) else ""
    n = len(setup_sizes.popular(listed))
    how = "hand-picked across the catalog's shelves, with those Haskap's own agents need"
    which = (f"With --required-only setup installs none of them (./setup.sh install "
             f"{ENTRIES_POPULAR} installs {n}, {how})" if required_only else
             f"{setup_sizes.NAMES[size]} installs {len(setup_sizes.entry_ids(size, listed))} "
             f"of them ({how})" if size and size != "full" else
             f"{setup_sizes.NAMES[size]} installs every one" if size else
             f"Setup installs {n} of them ({how})")
    return (f"Catalog entries: {have} of {len(listed)} installed. {which}; install the others "
            "from the Catalog (Install on its card), or say yes when Haskap asks to install one "
            f"a plan needs; or run ./setup.sh install {ENTRY}<id>, and ./setup.sh install "
            f"{ENTRIES_ALL} for every one{every}.")


# Returns: The --port value, else install.default_port().
def _port(args) -> int:
    return int(args.port or install.default_port())


# Prints a line and flushes stdout.
def _say(text: str = "") -> None:
    if sys.platform == "win32":
        # A checkout on Windows is installed and run again with setup.ps1 (setup.sh is bash's).
        text = text.replace("./setup.sh", ".\\setup.ps1")
    print(text, flush=True)


# Installs each named component again (passing --wait to claude-code), then each named catalog
# entry (entry:<id>, entries:popular or entries:all: install_entries).
# Returns: Exit status 1 when any installation fails, else 0.
# Side effects: Prints one line per component.
def cmd_install(args: argparse.Namespace) -> int:
    failed = 0
    for name in args.names:
        if name in (ENTRIES_ALL, ENTRIES_POPULAR) or name.startswith(ENTRY):
            continue
        ok, line = (install.install_component(name, wait=args.wait) if name == "claude-code"
                    else install.install_component(name))
        _say(("  " if ok else "  !! ") + line)
        failed += not ok
    entries = [n for n in args.names
               if n in (ENTRIES_ALL, ENTRIES_POPULAR) or n.startswith(ENTRY)]
    if entries:
        failed += install_entries(entries)
    return 1 if failed else 0


# `harness setup check [--json]`: ./setup.sh's own checks of this computer (`./setup.sh check`,
#   which needs nothing installed and is what the desktop app's first start runs), here for an
#   installation that has Haskap's Python. Installs nothing; never runs sudo.
# Returns: ./setup.sh check's exit status; on Windows 1 when a required component is not ready.
def cmd_check(args: argparse.Namespace) -> int:
    if sys.platform == "win32":
        # setup.ps1 has nothing of this computer to check before Haskap's Python (it found or
        # installed Python itself): the checks are Haskap's own, its components. Installs nothing.
        found = install.components()
        if args.json:
            print(json.dumps({"components": [c.view() for c in found]}, indent=1, default=str))
        else:
            _say("This computer:")
            _say(install.report(found))
        return 1 if install.missing_required(found) else 0
    script = install.harness_root() / "setup.sh"
    from harness.runtime.run_env import subprocess_env

    return subprocess.run(["/bin/bash", str(script), "check", *(["--json"] if args.json else [])],
                          check=False, env=subprocess_env(harness_tools=False)).returncode


# Prints the installed components, the owner sign-in steps and whether this
# checkout's UI runs on the port; with --json, one JSON object that also holds
# the setup link status. Never a secret.
# Returns: 0.
def cmd_status(args: argparse.Namespace) -> int:
    from harness.access import setup as access_setup

    port = _port(args)
    found = install.components()
    steps = install.config_steps(port)
    rec = install.running(port)
    if args.json:
        print(json.dumps({"components": [c.view() for c in found], "steps": steps,
                          "port": port, "running": rec,
                          "setup_link": access_setup.status()},
                         indent=1, default=str))
        return 0
    _say("Installed on this computer:")
    _say(install.report(found))
    _say("")
    _say("Owner sign-in:")
    for st in steps:
        mark = {"done": "ok  ", "todo": "--  ", "broken": "!!  "}.get(st["state"], "?   ")
        _say(f"  {mark}{st['title']}" + ("" if st["state"] == "done"
                                         else ": " + " ".join(st["problems"])))
    _say("")
    if rec:
        _say(f"Haskap is running at http://127.0.0.1:{port} (process {rec['pid']}).")
    else:
        _say(desktop_host.say(f"Haskap is not running for this checkout on port {port}. Start it "
                              "with ./setup.sh.", "link", f"Haskap is not running on port {port}"))
    return 0


# Returns: True when DISPLAY or WAYLAND_DISPLAY is set; on macOS, which has neither,
#   True for a local session (webbrowser uses `open`) and False over SSH, where a
#   browser would open on someone else's screen or not at all.
def _display() -> bool:
    if sys.platform == "darwin":
        return not (os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# Opens url in a browser on this computer. A setup or recovery link is opened through
# the page access_setup.open_page writes, so the token is never on the browser's
# command line, which any user of the computer can read.
# Returns: True when a browser was started; False when browser is off, there is no
#   display, or webbrowser fails.
def open_browser(url: str, *, browser: bool = True) -> bool:
    if not browser or not _display():
        return False
    import webbrowser

    from harness.access import setup as access_setup

    target = access_setup.open_page(url) if "#setup=" in url else url
    try:
        if webbrowser.open(target):
            return True
    except webbrowser.Error:
        pass
    if target != url:
        access_setup.forget_page()
    return False


# Builds the address to open.
# Inputs: recover asks for an owner recovery link.
# Returns: (url, mode): a fresh setup or recovery link (#setup=<token>) and its
#   mode while an owner setup is needed or recover is set; else the sign-in page
#   and "" (after forgetting a stale setup grant).
# Errors: harness.access.setup.SetupError through begin().
def _link(port: int, *, recover: bool = False) -> tuple[str, str]:
    from harness.access import setup as access_setup

    base = f"http://127.0.0.1:{port}"
    if not access_setup.needed() and not recover:
        access_setup.forget_stale()
        return base + "/", ""
    grant = access_setup.begin(recover=recover)
    return f"{base}/#setup={grant.token}", grant.mode


# Picks the port to serve on.
# Returns: (port, note): the port this checkout's UI already uses when --port
#   was not given; the wanted port when it is free or this checkout's UI holds
#   it; a free port in PORT_RANGE with a note when another program holds the
#   default; (-1, reason) when --port is held by another program or no port is
#   free.
def _choose_port(args) -> tuple[int, str]:
    wanted = _port(args)
    if not args.port:
        here = install.running_port()
        if here is not None:
            return here, ""
    holder = install.listener(wanted)
    if holder is None or (holder > 0 and install.is_haskap_ui(holder, wanted)):
        return wanted, ""
    by = f" (process {holder})" if holder > 0 else ""
    if args.port:
        return -1, (f"Port {wanted} is in use by another program{by}. Stop it, or choose "
                    "another port with --port N.")
    other = install.free_port(wanted)
    if other is None:
        return -1, "No free port between 8765 and 8799. Free one, or pass --port N."
    return other, f"Port {wanted} is in use by another program, so Haskap uses {other}."


# Returns: True when component ``cid`` is installed with sudo (setup_sizes.SUDO_COMPONENTS) and
#   this backend runs behind the Linux desktop app, which has no terminal to ask for a password:
#   setup leaves it for the person to install.
def _needs_sudo_here(cid: str) -> bool:
    return cid in setup_sizes.SUDO_COMPONENTS and desktop_host.kind() == desktop_host.NATIVE_LINUX


# Prints, behind the Linux desktop app, which system package setup left alone and how to
# install it (Google Chrome, when it is missing).
def _say_sudo_skipped(found: list) -> None:
    for c in found:
        if _needs_sudo_here(c.id) and c.state != "ready":
            _say(f"  {c.name} ({c.feature}): not installed. The app installs no system package; "
                 "install Google Chrome from google.com/chrome to use the browser roles.")


# Installs size ``size`` (harness.setup_sizes): each of its parts in order, then its catalog
#   entries, writing the progress file (harness.setup_progress) as it goes. A part already
#   installed is marked done at once. ``failed`` gets (name, line) for each that did not install.
# Returns: The components as found afterwards.
# Side effects: As install_component and install_entries; writes the progress file, its state
#   "done" at the end, "stopped" when interrupted (re-raised).
# Installs the Experiments (harness.experiments), said as the other parts are; a failure is added
#   to ``failed``. Returns: Whether they installed.
def _install_experiments(failed: list) -> bool:
    from harness import experiments as exp

    _say("")
    _say(f"  {exp.NAME} ({exp.FEATURE}) ...")
    started = time.monotonic()
    ok, line = install.install_component(exp.ID)
    _say(("    " if ok else "    !! ") + line)
    _say(f"    {exp.NAME}: {'completed' if ok else 'failed'} in {time.monotonic() - started:.1f}s")
    if not ok:
        failed.append((exp.NAME, line))
    return ok


def _install_size(size: str, found: list, failed: list, experiments: bool = False) -> list:
    parts = setup_sizes.parts(size, experiments=experiments)
    prog = setup_progress.start(size, parts)
    by_id = {c.id: c for c in found}
    sudo = desktop_host.kind() != desktop_host.NATIVE_LINUX
    wanted = setup_sizes.components(size, sudo=sudo)
    _say(f"Installing {setup_sizes.NAMES[size]} (each download checked against its pinned digest "
         "or signature; what is installed already is kept):")
    _say_sudo_skipped(found)
    try:
        for part in parts:
            pid = part["id"]
            if pid in ("haskap", "entries", "experiments"):
                continue
            mine = [by_id[c] for c in wanted if setup_sizes.part_of(c) == pid and c in by_id]
            for c in mine:
                if c.state == "unavailable":
                    # (It cannot be used on this computer: left out, which is no failure.)
                    _say(f"  {c.name} ({c.feature}): not installed. {c.detail}")
            todo = [c for c in mine if c.installable and c.state != "ready"]
            if not todo:
                prog.done(pid)
                continue
            prog.begin(pid)
            bad = 0
            for c in todo:
                _say(f"  {c.name} ({c.feature}) ...")
                started = time.monotonic()
                ok, line = install.install_component(c.id)
                _say(("    " if ok else "    !! ") + line)
                _say(f"    {c.name}: {'completed' if ok else 'failed'} in "
                     f"{time.monotonic() - started:.1f}s")
                if not ok:
                    failed.append((c.name, line))
                    bad += 1
            prog.finish(pid, ok=bad < len(todo))
        _say("")
        ids = setup_sizes.entry_ids(size)
        prog.begin("entries")
        if install_entries([ENTRY + i for i in ids], size=size, progress=prog):
            failed.append((f"some of {setup_sizes.NAMES[size]}'s catalog entries", ""))
        prog.finish("entries")
        if experiments:
            prog.begin("experiments")
            ok = _install_experiments(failed)
            prog.finish("experiments", ok=ok)
    except BaseException:
        prog.close("stopped")
        raise
    prog.close("done")
    return install.components()


# `harness setup run`: refuses when a required component is missing, installs
# the missing installable ones (unless --required-only), starts Haskap in the
# background or reuses the running one (--restart restarts it when not busy),
# then prints and opens the setup link or the sign-in page.
# Returns: Exit status 130 when interrupted; 1 when a required component is
#   missing, no port can be used, Haskap fails to start, or no setup link can be
#   made; else 0. A component that fails to install does not fail it.
# Side effects: Installs files, saves the port in install.json, starts a
#   background process, creates a setup grant, may open a browser. While it
#   runs, SIGTERM is turned into KeyboardInterrupt, so an interruption (Ctrl+C
#   or SIGTERM) unwinds the downloads' temporary folders and says how to
#   continue (status 130), as setup.sh does before it hands over to this command.
def cmd_run(args: argparse.Namespace) -> int:
    import signal

    # SIGTERM handler: raises KeyboardInterrupt, so it unwinds as Ctrl+C does.
    def _stop(_signum, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, _stop)
    try:
        return _run(args)
    except KeyboardInterrupt:
        _say("")
        _say(desktop_host.say("Interrupted. Run ./setup.sh again: it continues where it stopped.",
                              "link", "Interrupted. Setup continues where it stopped"))
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous)


# The body of cmd_run (same contract, without the interruption handling).
def _run(args: argparse.Namespace) -> int:
    found = install.components()
    # A required component setup can install (Haskap's own git, where this computer's is too
    # old) is installed first, also with --required-only.
    first = [c for c in install.missing_required(found) if c.installable]
    for c in first:
        _say(f"  {c.name} ({c.feature}): {c.detail}")
        started = time.monotonic()
        ok, line = install.install_component(c.id)
        _say(("    " if ok else "    !! ") + line)
        _say(f"    {c.name}: {'completed' if ok else 'failed'} in {time.monotonic() - started:.1f}s")
    if first:
        found = install.components()
    missing = install.missing_required(found)
    if missing:
        if getattr(args, "size", None):
            setup_progress.start(args.size, setup_sizes.parts(args.size), sample=0).close("failed")
        _say("Haskap cannot run on this computer yet:")
        _say(install.report(missing))
        return 1
    failed: list[tuple[str, str]] = []
    size = getattr(args, "size", None)
    experiments = bool(getattr(args, "experiments", False))
    if size:
        found = _install_size(size, found, failed, experiments)
    elif not args.required_only:
        todo = [c for c in found if c.installable and c.state != "ready"
                and not _needs_sudo_here(c.id)]
        _say_sudo_skipped(found)
        if todo:
            _say("Installing what Haskap uses (each download checked against its pinned digest "
                 "or signature):")
        for c in todo:
            _say(f"  {c.name} ({c.feature}) ...")
            started = time.monotonic()
            ok, line = install.install_component(c.id)
            _say(("    " if ok else "    !! ") + line)
            _say(f"    {c.name}: {'completed' if ok else 'failed'} in {time.monotonic() - started:.1f}s")
            if not ok:
                failed.append((c.name, line))
        found = install.components()
        # The popular catalog entries and those Haskap's own agents need
        # (harness.setup_sizes.popular), after the runtimes they install with; those already
        # installed are kept as they are.
        _say("")
        if install_entries([ENTRIES_POPULAR]):
            failed.append(("some of the popular catalog entries", ""))
        if experiments:
            _install_experiments(failed)
    _say("")
    _say("This computer:")
    _say(install.report(found))
    _say("")
    _say(entries_note(required_only=bool(args.required_only), size=size))
    if failed:
        _say("")
        _say(desktop_host.replace("Not installed: " + ", ".join(name for name, _ in failed)
                                  + ". Everything else works; run ./setup.sh again to retry "
                                  "(what finished is kept).", "install"))
    if args.no_start:
        _say("")
        _say(desktop_host.say("Installed. Start Haskap and open its setup with ./setup.sh.",
                              "link", "Installed"))
        return 0
    port, why = _choose_port(args)
    if port < 0:
        _say("")
        _say(why)
        return 1
    if why:
        _say("")
        _say(why)
    rec = install.running(port)
    # The desktop app's earlier version of Haskap (its own folder, this same Haskap home): an
    # upgrade replaces it, once it is idle, rather than starting a second one beside it.
    if rec and not args.restart and desktop_host.kind() == desktop_host.NATIVE_LINUX \
            and install.from_elsewhere(int(rec["pid"])):
        args.restart = True
    if rec and args.restart:
        if install.busy(int(rec["pid"])):
            _say("")
            _say(desktop_host.say("Haskap is busy (a run or a conversation is under way), so it "
                                  "was not restarted. Run ./setup.sh --restart again when it is "
                                  "idle.", "rebuild", "Haskap is busy (a run or a conversation is "
                                  "under way), so it was not restarted"))
        else:
            install.stop(port)
            rec = None
    _say("")
    if rec:
        install.save_port(port)
        here = install._commit(install.harness_root())
        _say(f"Haskap is already running for this checkout at http://127.0.0.1:{port}.")
        if rec.get("commit") and here and rec["commit"] != here:
            _say(desktop_host.say(f"  It runs an earlier version ({rec['commit']}; this checkout "
                                  f"is {here}). Run ./setup.sh --restart to use this one; it "
                                  "waits until Haskap is idle.", "rebuild",
                                  f"  It runs an earlier version ({rec['commit']}; this checkout "
                                  f"is {here})"))
    else:
        # Its folder found again where the checkout is now (harness.runtime.root_move).
        from harness.runtime import login_start, root_move

        root_move.note_location(_say)
        login_start.repair()
        install.save_port(port)
        _say(f"Starting Haskap at http://127.0.0.1:{port} ...")
        try:
            install.start(port)
        except RuntimeError as exc:
            _say(f"  !! {exc}")
            return 1
        _say(desktop_host.say(f"  Started. Its log is {install.log_path(port)}; stop it with "
                              "./setup.sh stop.", "stop",
                              f"  Started. Its log is {install.log_path(port)}"))
    from harness.access import setup as access_setup

    resuming = bool(access_setup.needed()) and access_setup.resumable()
    try:
        url, mode = _link(port)
    except access_setup.SetupError as exc:
        _say(str(exc))
        return 1
    opened = open_browser(url, browser=not args.no_browser)
    _say("")
    if mode == access_setup.OPEN:
        _say(f"Haskap is ready: {'opened' if opened else 'open'} this link in a browser on this "
             "computer. It has no sign-in, so the link is the way in: it works once, for two hours. "
             "To open Haskap from another device, add sign-in in Settings, Access & devices.")
        _say(f"  {url}")
        _tunnel_note(port, opened)
    elif mode:
        if resuming:
            _say("Owner setup was started before and not finished: this link continues it "
                 "with what that page kept (the earlier link no longer works).")
        _say(f"{'Opened' if opened else 'Open'} this link in a browser on this computer, then "
             "choose Start on this computer: no account is needed. Or set up sign-in there, which "
             "another device needs: your Gmail address, a Haskap password, and a Gmail app password "
             "(Google creates it so Haskap can send your sign-in codes from that Gmail account).")
        _say(desktop_host.say("It works for two hours and only here; ./setup.sh makes a new one:",
                              "link", "It works for two hours and only here")
             .removesuffix(".") + (":" if desktop_host.kind() else ""))
        _say(f"  {url}")
        _tunnel_note(port, opened)
    else:
        _say(f"Haskap is ready: {'opened' if opened else 'open'} {url} and sign in with the "
             "owner's email address, password and the code emailed to it.")
        _say("")
        _say("Next, in the app: Settings, Models, to connect Claude, ChatGPT, Kimi, "
             "GLM or an API key.")
    return 0


# When no browser opened, prints how to reach the link through an SSH tunnel.
def _tunnel_note(port: int, opened: bool) -> None:
    if not opened:
        _say("")
        _say("No browser was opened. From another computer, connect first with an SSH "
             f"tunnel (ssh -L {port}:127.0.0.1:{port} <this computer>), then open the "
             "link there.")


# Prints a new setup link, or with recover a recovery link, for the running
# Haskap (or the sign-in address once setup is complete).
# Returns: Exit status 1 when Haskap is not running for this checkout on the
#   port or no link can be made, else 0.
def cmd_link(args: argparse.Namespace) -> int:
    port = _port(args)
    if install.running(port) is None:
        _say(desktop_host.say(f"Haskap is not running for this checkout on port {port}. Run "
                              "./setup.sh.", "link", f"Haskap is not running on port {port}"))
        return 1
    from harness.access import setup as access_setup

    try:
        url, mode = _link(port, recover=bool(getattr(args, "recover", False)))
    except access_setup.SetupError as exc:
        _say(str(exc))
        return 1
    if mode == access_setup.OPEN:
        _say("Open this link in a browser on this computer (or through an SSH tunnel to it). It "
             "opens Haskap there, once, for two hours:")
        _say(f"  {url}")
        return 0
    if mode == access_setup.RECOVER:
        _say("Open this link in a browser on this computer (or through an SSH tunnel to it). "
             "It sets a new password for the owner after a code emailed to the owner's "
             "address, can repair the mail settings, and signs every browser out. It works "
             "for two hours:")
        _say(f"  {url}")
        return 0
    _say(url if mode else f"Setup is complete; sign in at {url}")
    return 0


# Stops this checkout's Haskap on the port (install.stop()), and on Windows, where that ends it at
# once, the Linux VM it would have stopped as it closed (unless a run uses it).
# Returns: 0, also when it was not running.
def cmd_stop(args: argparse.Namespace) -> int:
    port = _port(args)
    if install.running(port) is None:
        _say(f"Haskap is not running for this checkout on port {port}.")
        return 0
    stopped = install.stop(port)
    if stopped:
        from harness.machines import windows_vm

        windows_vm.stop_on_quit()
    _say("Stopped." if stopped else "Asked Haskap to stop; it has not yet.")
    return 0
