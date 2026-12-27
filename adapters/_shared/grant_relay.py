# adapters/_shared/grant_relay.py
# Purpose: Starts an entry's own program (not a Python one) without the run's grant in it or in
#   anything it starts: behind Haskap's relay in the jail (injail/grant_relay.py), which holds
#   the grant and passes on the program's own requests alone. So programs a project brings or
#   the person adds (an MCP server, a plugin's hook) can run in it with nothing to read.
# Used by: adapters/goose_adapter/runner.py; tests/entries/test_grant_relay.py.

from __future__ import annotations

from pathlib import Path

INJAIL = Path(__file__).resolve().parent / "injail"
SCRIPT = INJAIL / "grant_relay.py"
# The relay's port on the jail's loopback.
PORT = 18090


# Returns: Whether the relay runs here: on Linux (it reads /proc and confines with Landlock).
def available() -> bool:
    from harness.entries import install

    return install.platform_key().startswith("linux")


# Returns: ``argv`` started behind the relay, in front of the proxy on ``proxy_port``: the
#   variables ``grants`` name are held for the program's own requests, and those ``tools`` name
#   for Haskap's tool servers too, the scripts ``scripts``. ``port``: its port there (0: a free
#   one, where several may run in one jail). ``of``: the program whose requests pass, where
#   ``argv`` is another that starts it (a shell). ``mark``: every program its tree starts is
#   checked as it starts (the launch's exec_check_marked).
def command(argv, proxy_port: int, grants=(), tools=(), scripts=(), port: int = PORT,
            of: Path | None = None, mark: bool = False) -> tuple[str, ...]:
    return ("/usr/bin/python3", "-I", str(SCRIPT), "--to", str(proxy_port), "--port", str(port),
            *(x for n in grants for x in ("--hold", n)),
            *(x for n in tools for x in ("--hold-tool", n)),
            *(x for s in scripts for x in ("--script", str(s))),
            *(("--of", str(of)) if of is not None else ()),
            *(("--mark",) if mark else ()), "--", *(str(a) for a in argv))
