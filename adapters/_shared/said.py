# adapters/_shared/said.py
# Purpose: A program that says nothing of its own steps while it runs, started so that its jail
#   says the ones that are certain: lines before it starts (what is done or begins then), and lines
#   once it ended with an exit status that means it did its work (what every such run went
#   through). Each line starts with "Haskap: ", so an adapter's signal rules (its manifest's
#   ``signals``: log) name it exactly. Its output, its arguments and its exit status are its own.
# Used by: the adapters of single programs (ruff, typos, shellcheck, gitleaks, trivy and others:
#   their runner.py), tests/entries/test_seen_own_b.py.

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Iterable

SAYS = "Haskap: "
SYSTEM_PYTHON = "/usr/bin/python3"
# $1 the lines before, $2 the lines after, $3 the statuses the lines after are for, then the
# program. With no line after, it is started in this shell's place.
_SH = ('[ -z "$1" ] || printf "%s\\n" "$1"; after=$2; ran=$3; shift 3; [ -n "$after" ] || exec "$@"; '
       '"$@"; code=$?; case " $ran " in *" $code "*) printf "%s\\n" "$after";; esac; exit "$code"')
# The same for Windows, whose jails have no /bin/sh.
_PY = ("import subprocess, sys\n"
       "before, after, ran = sys.argv[1:4]\n"
       "if before:\n"
       "    print(before, flush=True)\n"
       "code = subprocess.call(sys.argv[4:])\n"
       "if after and str(code) in ran.split():\n"
       "    print(after, flush=True)\n"
       "sys.exit(code)\n")


# Returns: ``argv`` run so that its jail prints each line of ``before`` as it starts and each of
#   ``after`` once it ended with a status of ``ran``.
def say(argv: Iterable[object], before: Iterable[str] = (), after: Iterable[str] = (),
        ran: Iterable[int] = (0,)) -> list[str]:
    head = [SYSTEM_PYTHON, "-I", "-c", _PY] if sys.platform == "win32" \
        else ["/bin/sh", "-c", _SH, "sh"]
    return [*head, "\n".join(SAYS + ln for ln in before), "\n".join(SAYS + ln for ln in after),
            " ".join(str(c) for c in sorted(ran)), *(str(a) for a in argv)]


# Returns: The launch plan ``plan`` with its command run by ``say``.
def plan(plan, before: Iterable[str] = (), after: Iterable[str] = (), ran: Iterable[int] = (0,)):
    return dataclasses.replace(plan, argv=tuple(say(plan.argv, before, after, ran)))


# Returns: The command ``say`` was given, from what it gave (``argv`` as it is when it gave none).
def command(argv: Iterable[str]) -> tuple[str, ...]:
    argv = tuple(argv)
    return argv[7:] if _SH in argv[:4] or _PY in argv[:4] else argv
