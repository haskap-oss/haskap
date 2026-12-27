#!/usr/bin/env python3
# adapters/claude_bughunter_adapter/shim/cbh.py
# Purpose: Claude-BugHunter's own command (`cbh`, cbh/cli.py of its pinned source, unmodified) in a
#   run: recon, surface, classify, triage, report and scope import. Its source is read-only here,
#   so recon writes to ./recon in the working copy, as its installed form does. This sandbox looks
#   no name up and lets the run open its confirmed target alone: recon looks for the names it finds
#   in the certificate logs, takes the one it was asked about as found when the run's way out opens
#   it, and asks none of the others (each would be a site nobody confirmed), saying so.
# Used by: the claude-bughunter pack (manifest pack.adapter_tools),
#   tests/entries/test_claude_bughunter_tools.py. Standard library only.

import os
import socket
import sys
import urllib.parse

SOURCE = os.environ.get("CBH_SOURCE", "")


# Returns: Whether the run's way out opens ``host`` on 443 or 80 (its confirmed target does; it
#   refuses any other).
def opened(host):
    way = urllib.parse.urlsplit(os.environ.get("HTTPS_PROXY", ""))
    if not way.hostname or not way.port:
        return False
    for port in (443, 80):
        try:
            with socket.create_connection((way.hostname, way.port), timeout=20) as s:
                s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
                if b" 200" in s.recv(4096).split(b"\r\n", 1)[0]:
                    return True
        except OSError:
            continue
    return False


# Returns: cbh's recon (``cli.cmd_recon``) as it works here: into ./recon, its look-ups answered by
#   the run's way out for the name it was asked about, and its summary saying which it left.
def recon_here(cli):
    real, summary, recon = cli.recon_resolve, cli.write_recon_summary, cli.cmd_recon

    def here(args):
        target, left = cli._recon_hostname(args.target), []
        args.out = args.out or "recon"

        def resolve(host):
            got = real(host) or (["through Haskap"] if host == target and opened(host) else [])
            if not got and host != target:
                left.append(host)
            return got

        def with_the_rest(target, subs, resolved, live, out):
            summary(target, subs, resolved, live, out)
            if left:
                said = (f"{len(left)} more names were found and not opened: this run opens only "
                        "the target the person confirmed.")
                cli.say(f"  {said}")
                with open(out, "a", encoding="utf-8") as f:
                    f.write(f"\n{said} They are in `subdomains.txt`.\n")

        cli.recon_resolve, cli.write_recon_summary = resolve, with_the_rest
        return recon(args)

    return here


def main():
    if not os.path.isfile(os.path.join(SOURCE, "cbh", "cli.py")):
        print("cbh: Claude-BugHunter's source is not in this run", file=sys.stderr)
        return 127
    sys.dont_write_bytecode = True
    sys.path.insert(0, SOURCE)
    from cbh import cli

    cli.cmd_recon = recon_here(cli)
    sys.argv = ["cbh", *sys.argv[1:]]
    return cli.main()


if __name__ == "__main__":
    raise SystemExit(main())
