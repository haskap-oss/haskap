# harness/access/commands.py
# Purpose: `harness access`: the owner's sign-in commands, run in the terminal of the computer that runs Haskap.
# Used by: harness.cli.
#
# Shows what is set up, lists or signs out browsers, and sets how long a
# session lasts. Each subcommand is a local operation: whoever can use this
# terminal decides which browsers stay signed in. Nothing here takes a
# password, a mail credential or a code on the command line. ./setup.sh makes
# the setup and recovery links itself (harness.access.setup).

from __future__ import annotations

import argparse
import json
import sys
import time

from harness.access import config, owner, sessions
from harness.access import setup as access_setup


# Adds the access subcommand and its subcommands to harness's argparse
# subparsers; each sets func to its cmd_* handler.
def register(subparsers) -> None:
    p = subparsers.add_parser(
        "access", help="the owner's sign-in for the browser UI: status, browsers",
        description="The owner's sign-in for the browser UI (email address, password and a "
                    "code emailed to the owner), from a terminal on the computer that runs "
                    "Haskap. ./setup.sh sets up the owner itself on the page it opens (a Gmail "
                    "address, a Haskap password and a Gmail app password; ./setup.sh "
                    "recover-owner makes a recovery link); these commands show the state and "
                    "list or sign out browsers.")
    sub = p.add_subparsers(dest="access_command", required=True)

    s = sub.add_parser("status", help="the owner, the mail settings and the sessions (never a "
                                      "secret)")
    s.set_defaults(func=cmd_status)

    ss = sub.add_parser("sessions", help="signed-in browsers")
    ssub = ss.add_subparsers(dest="sessions_command", required=True)
    sl = ssub.add_parser("list", help="every signed-in browser")
    sl.set_defaults(func=cmd_sessions_list)
    sr = ssub.add_parser("revoke", help="sign out one browser, or all of them")
    sr.add_argument("device", nargs="?", help="the device name `sessions list` shows")
    sr.add_argument("--all", action="store_true", help="sign out every browser")
    sr.set_defaults(func=cmd_sessions_revoke)

    c = sub.add_parser("configure-sessions", help="how long a signed-in browser stays signed in")
    c.add_argument("--idle-days", type=float, default=None,
                   help=f"unused for this long, a session ends (default "
                        f"{config.DEFAULT_IDLE_DAYS:g})")
    c.add_argument("--max-age-days", type=float, default=None,
                   help=f"every session ends after this long (default "
                        f"{config.DEFAULT_MAX_AGE_DAYS:g})")
    c.set_defaults(func=cmd_configure_sessions)


# Prints message to stderr.
# Returns: Exit status 2.
def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


# Prints the owner, sign-in settings, setup link state and session count as
# JSON (status views that hold no secret).
# Returns: 0.
def cmd_status(args: argparse.Namespace) -> int:
    out = {"owner": owner.status(), "settings": config.status(),
           "setup_link": access_setup.status(),
           "sessions": len(sessions.default_store().devices())}
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


# Saves new session lifetimes (idle and maximum age, in days); a running UI
# applies them after a restart.
# Returns: 0, or 2 when config.configure_sessions() refuses the values.
def cmd_configure_sessions(args: argparse.Namespace) -> int:
    try:
        cfg = config.configure_sessions(idle_days=args.idle_days,
                                        max_age_days=args.max_age_days)
    except config.ConfigError as exc:
        return _fail(f"not saved: {exc}")
    print(f"Saved: a session ends after {cfg.idle_days:g} days unused, and after "
          f"{cfg.max_age_days:g} days in any case. Restart Haskap to apply it (./setup.sh "
          "--restart).")
    return 0


# Returns: A local "YYYY-MM-DD HH:MM" time, or "unknown" for 0.
def _when(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "unknown"


# Prints every valid session: public handle, label, times and client address.
# Returns: 0.
def cmd_sessions_list(args: argparse.Namespace) -> int:
    devices = sessions.default_store().devices()
    if not devices:
        print("No browser is signed in.")
        return 0
    for d in devices:
        print(f"{d['device']}  {d['label']}  signed in {_when(d['created'])}  last used "
              f"{_when(d['last_seen'])}  from {d['client'] or 'unknown'}")
    return 0


# Ends one session by its public handle, or every session with --all.
# Returns: 0; 2 when no handle is given or no session has that handle.
# Side effects: Rewrites the sessions file; the UI refuses the session on its
#   next request (it rereads a changed file).
def cmd_sessions_revoke(args: argparse.Namespace) -> int:
    store = sessions.default_store()
    if args.all:
        n = store.revoke_all()
        print(f"Signed out {n} browser{'s' if n != 1 else ''}.")
        return 0
    if not args.device:
        return _fail("name a device from `harness access sessions list`, or use --all")
    if not store.revoke(args.device):
        return _fail(f"no signed-in browser is named {args.device}; see `harness access "
                     "sessions list`")
    print(f"Signed out {args.device}. It is refused on its next request.")
    return 0
