# harness/access/commands.py
# Purpose: `harness access`: the owner's sign-in commands, run in the terminal of the computer that runs Haskap.
# Used by: harness.cli.
#
# Shows what is set up, lists or signs out browsers, sets how long a session
# lasts, and lists, makes or revokes the HTTPS gateway's device certificates
# (harness.access.device_certs). Each subcommand is a local operation: whoever
# can use this terminal decides which browsers stay signed in and which devices
# may reach the gateway. Nothing here takes a password, a mail credential or a
# code on the command line. ./setup.sh makes the setup and recovery links
# itself (harness.access.setup).

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from harness.access import config, device_certs, owner, sessions
from harness.access import setup as access_setup
from harness.runtime import file_lock


# Adds the access subcommand and its subcommands to harness's argparse
# subparsers; each sets func to its cmd_* handler.
def register(subparsers) -> None:
    p = subparsers.add_parser(
        "access", help="the owner's sign-in for the browser UI: status, browsers, device "
                       "certificates",
        description="The owner's sign-in for the browser UI (email address, password and a "
                    "code emailed to the owner), from a terminal on the computer that runs "
                    "Haskap. ./setup.sh sets up the owner itself on the page it opens (a Gmail "
                    "address, a Haskap password and a Gmail app password; ./setup.sh "
                    "recover-owner makes a recovery link); these commands show the state, "
                    "list or sign out browsers, and list, make or revoke the HTTPS gateway's "
                    "device certificates.")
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

    dc = sub.add_parser("certs", help="device certificates for the HTTPS gateway",
                        description="Device certificates: the HTTPS gateway lets in only a device "
                                    "with one of these (mutual TLS); the sign-in still applies.")
    dsub = dc.add_subparsers(dest="certs_command", required=True)
    dl = dsub.add_parser("list", help="every device certificate")
    dl.set_defaults(func=cmd_certs_list)
    dm = dsub.add_parser("make", help="make a certificate for a device, as a .p12 file")
    dm.add_argument("name", help="the device's name, for example \"Alex's phone\"")
    dm.add_argument("--out", required=True,
                    help="where to write the .p12 file (it must not exist yet)")
    dm.add_argument("--legacy", action="store_true",
                    help="the older .p12 encryption, for an iPhone or iPad before iOS 18 or a "
                         "Mac before macOS 15")
    dm.set_defaults(func=cmd_certs_make)
    dr = dsub.add_parser("revoke", help="revoke one device's certificate")
    dr.add_argument("id", help="the id `certs list` shows")
    dr.set_defaults(func=cmd_certs_revoke)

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


# Prints every device certificate: id, name, state, when made, when it expires, last seen.
# Returns: 0.
def cmd_certs_list(args: argparse.Namespace) -> int:
    certs = device_certs.listing()
    if not certs:
        print("No device certificate yet. Make one with `harness access certs make NAME "
              "--out FILE.p12`.")
        return 0
    for c in certs:
        state = (f"revoked {_when(c['revoked_at'])}" if c["state"] == "revoked"
                 else f"{c['state']}, expires {_when(c['expires'])}")
        print(f"{c['id']}  {c['name']}  {state}  made {_when(c['made'])}  last seen "
              f"{_when(c['last_seen'])}")
    return 0


# Makes a certificate for the device NAME and writes it, as a .p12 file, to --out (0600, never
# over an existing file); prints its one-time password once, then writes the gateway's trust
# files again and restarts the gateway (harness.runtime.remote_access.apply_device_change).
# Returns: 0; 2 while other devices cannot open Haskap yet, when the name is refused or the file exists or cannot be written.
def cmd_certs_make(args: argparse.Namespace) -> int:
    from harness.runtime import remote_access

    if not remote_access.offered():
        return _fail(remote_access.not_ready())
    out = Path(args.out).expanduser()
    if out.exists():
        return _fail(f"{out} already exists; give another --out")
    try:
        made = device_certs.make(args.name, legacy=args.legacy)
    except device_certs.DeviceCertError as exc:
        return _fail(f"not made: {exc}")
    try:
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | file_lock.BINARY, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(made.p12)
    except OSError as exc:
        device_certs.revoke(made.record["id"])
        remote_access.apply_device_change()
        return _fail(f"{out} could not be written ({exc}); the certificate was revoked")
    print(f"Made a certificate for {made.record['name']} (id {made.record['id']}), valid until "
          f"{_when(made.record['expires'])}, in {out}.")
    print(f"Its password, shown only now: {made.password}")
    print("Copy the file to the device, import it with that password, then delete the file.")
    gateway = remote_access.apply_device_change()
    if gateway["detail"]:
        print(gateway["detail"])
    return 0


# Revokes one device certificate by its id; the gateway refuses it from now on.
# Returns: 0; 2 for an unknown or already revoked id.
def cmd_certs_revoke(args: argparse.Namespace) -> int:
    from harness.runtime import remote_access

    try:
        cert = device_certs.revoke(args.id)
    except device_certs.DeviceCertError as exc:
        return _fail(f"{exc} See `harness access certs list`.")
    print(f"Revoked the certificate for {cert['name']}. Haskap refuses it from now on.")
    gateway = remote_access.apply_device_change()
    if gateway["detail"]:
        print(gateway["detail"])
    return 0
