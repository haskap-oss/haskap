# harness/runtime/netjail.py
# Purpose: Standalone launcher (standard library only, run by the system Python with -I) that
#   gives a jail a network namespace with no way out but its gate, for an entry whose tools
#   reach the public web without honouring a proxy setting (manifest network.web: public): it
#   makes a user and network namespace of its own (rootless: this user is root only inside
#   it), and in it
#   * brings up loopback and routes every address to it, so the namespace has no other
#     interface and no packet can leave it;
#   * redirects every TCP connection to ports 80 and 443 of an address outside loopback to
#     the in-jail relay on 127.0.0.1:TCP_PORT, and every DNS query (port 53) to the in-jail
#     resolver on 127.0.0.1:DNS_PORT (harness.runtime.netjail_forward), which take them to
#     the run's gate over the jail's one bound socket; every other connection is refused;
#   then replaces itself with the jail's bubblewrap command. bubblewrap makes a user
#   namespace of its own inside this one (--unshare-user), so the program in the jail holds no
#   capability over this namespace: it cannot change its routes or its redirections.
# Used by: harness.runtime.jail (JailSpec with a transparent Forward; the argv starts with
#   this script), harness.runtime.confine_check.jailed (checks what follows it).
#
#   python3 -I netjail.py TCP_PORT DNS_PORT [--whois] [--ports P,P...] -- BWRAP [ARGS...]
#   (--whois: TCP to port 43 is redirected to the relay too, for an entry's WHOIS look-ups,
#   manifest network.whois; --ports: TCP to those ports too, for the person's own service
#   hosts its accounts name, manifest network.account_ports.)

import os
import subprocess
import sys

IP = "/usr/sbin/ip"
NFT = "/usr/sbin/nft"
# The redirections: TCP to ports 80 and 443 of any address but loopback, to the relay; DNS
# (UDP and TCP, port 53, any address) to the resolver. Anything else meant for an address
# outside loopback is refused at once (a TCP reset, or an ICMP error), rather than left to
# time out; it could not leave the namespace either way.
RULES = """table ip haskap {{
 chain out {{
  type nat hook output priority -100;
  ip daddr != 127.0.0.0/8 tcp dport {{ {ports} }} redirect to :{tcp};
  udp dport 53 redirect to :{dns};
  tcp dport 53 redirect to :{dns};
 }}
 chain refuse {{
  type filter hook output priority 0;
  ip daddr != 127.0.0.0/8 meta l4proto tcp reject with tcp reset;
  ip daddr != 127.0.0.0/8 reject;
 }}
}}
"""


def _fail(why: str) -> None:
    sys.stderr.write(f"haskap netjail: {why}\n")
    sys.exit(125)


# Makes the namespaces and maps this user to root in them.
def _namespaces() -> None:
    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    except (AttributeError, OSError) as exc:
        _fail(f"a user and network namespace of its own could not be made ({exc})")
    for name, text in (("setgroups", "deny"), ("uid_map", f"0 {uid} 1"),
                       ("gid_map", f"0 {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="utf-8") as f:
            f.write(text)


def _run(*argv: str, stdin: str | None = None) -> None:
    got = subprocess.run(argv, input=stdin, text=True, encoding="utf-8", errors="replace", capture_output=True,
                         env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}, check=False)
    if got.returncode != 0:
        _fail(f"{' '.join(argv[:3])} failed: {(got.stderr or got.stdout).strip()[:300]}")


def main() -> None:
    at, whois, extra = 3, False, []
    while at < len(sys.argv) and sys.argv[at] in ("--whois", "--ports"):
        if sys.argv[at] == "--whois":
            whois, at = True, at + 1
        else:
            try:
                extra = [int(p) for p in sys.argv[at + 1].split(",") if p]
            except (IndexError, ValueError):
                _fail("--ports takes a comma-separated list of ports")
            if any(not 1 <= p <= 65535 or p == 53 for p in extra):
                _fail("--ports takes TCP ports other than 53")
            at += 2
    if len(sys.argv) < at + 2 or sys.argv[at] != "--":
        _fail("usage: netjail.py TCP_PORT DNS_PORT [--whois] [--ports P,...] -- BWRAP [ARGS...]")
    tcp, dns = int(sys.argv[1]), int(sys.argv[2])
    command = sys.argv[at + 1:]
    for tool in (IP, NFT):
        if not os.access(tool, os.X_OK):
            _fail(f"{tool} is not installed here")
    _namespaces()
    _run(IP, "link", "set", "lo", "up")
    _run(IP, "route", "add", "default", "dev", "lo", "src", "127.0.0.1")
    ports = sorted({80, 443, *((43,) if whois else ()), *extra})
    _run(NFT, "-f", "-", stdin=RULES.format(tcp=tcp, dns=dns,
                                           ports=", ".join(str(p) for p in ports)))
    os.execv(command[0], command)


if __name__ == "__main__":
    main()
