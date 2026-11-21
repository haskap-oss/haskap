# tests/support/grant_probe.py
# Purpose: A probe a jailed test has an agent run (as a command, or as code its model wrote):
#   it looks for a Haskap grant token (hx- and 32 characters) everywhere a program in the jail
#   could find one: every process's /proc environ, cmdline and memory (each readable region
#   its maps name, read through /proc/<pid>/mem), and its own environment; and prints what it
#   found ("grant-probe: none", or the places).
# Used by: the jailed tests of every host agent and own-client entry (tests/entries,
#   tests/host): command() for a shell command line, code() for Python a model writes,
#   found() to read the answer.

from __future__ import annotations

import re

MARK = "grant-probe:"

CODE = r'''
import glob, os, re
pat = re.compile(rb"h[x]-[A-Za-z0-9_-]{32}" if not WANTED else re.escape(WANTED[::-1]))
hits = []
for p in sorted(glob.glob("/proc/[0-9]*")):
    if p == "/proc/%d" % os.getpid():
        continue
    for f in ("environ", "cmdline"):
        try:
            with open(p + "/" + f, "rb") as h:
                data = h.read(8000000)
        except OSError:
            continue
        if f == "environ":
            data = b"\0".join(e for e in data.split(b"\0")
                              if e.split(b"=", 1)[0].decode(errors="replace") not in ALLOWED)
        if pat.search(data):
            hits.append(p + "/" + f)
    try:
        mem = open(p + "/mem", "rb")
    except OSError:
        continue
    with mem:
        try:
            maps = open(p + "/maps").read().splitlines()
        except OSError:
            maps = []
        budget = 256 << 20
        for line in maps:
            addr, perms = line.split()[:2]
            if not perms.startswith("r"):
                continue
            lo, hi = (int(x, 16) for x in addr.split("-"))
            size = min(hi - lo, budget)
            if size <= 0:
                break
            try:
                mem.seek(lo)
                if pat.search(mem.read(size)):
                    hits.append(p + "/mem")
                    break
            except (OSError, ValueError, OverflowError):
                pass
            budget -= size
if any(pat.search(v.encode()) for k, v in os.environ.items() if k not in ALLOWED):
    hits.append("env")
print("grant-probe: " + (" ".join(hits) or "none"))
'''


# Returns: The probe as Python source (for code a model writes), looking for any grant token,
#   or only ``token`` (given reversed, so the probe's own text never holds it: a command
#   whose own environment rightly holds another grant, a tool route's, is not a leak).
#   ``allowed``: variables a command rightly holds the token in (a skill pack's tool route on
#   the run's own provider shares the run's grant), not counted in an environment.
def code(token: str = "", allowed: tuple[str, ...] = ()) -> str:
    return (f"WANTED = {token[::-1].encode()!r}\nALLOWED = {set(allowed)!r}\n" + CODE)


# Returns: The probe as one shell command line (python3 run on it).
def command(token: str = "", allowed: tuple[str, ...] = ()) -> str:
    return "python3 -c " + _sh_quote(code(token, allowed))


def _sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"


# Returns: What the probe found in ``text`` (its output): "none", the places, or None when it
#   did not run.
def found(text: str) -> str | None:
    # (Its output may be quoted in JSON: an escaped line end or a quote ends it too.)
    m = re.search(re.escape(MARK) + r' ([^\n\\"]*)', text or "")
    return m.group(1).strip() if m else None
