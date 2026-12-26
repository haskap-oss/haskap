# adapters/_shared/terminal.py
# Purpose: Opens a project's own interactive terminal program for the person: an entry point
#   marked ``terminal`` in its manifest starts it here, and the person sees it and types in it
#   from the run's page (Haskap's live preview), in the same jail, with the same command check
#   and limits as any other run of the entry. What the program is, and its own options, stay in
#   the entry's adapter; this gives it a terminal (injail/terminal_program.py) and a page (the
#   pinned ttyd of the entry's installation, install.extra, at bin/ttyd). Linux only: the
#   program is kept in a pseudo-terminal, which Windows' Python cannot open, and a Mac's jail
#   shows no live preview.
# Used by: adapters/goose_adapter/runner.py; tests/entries/test_terminal_program.py.

from __future__ import annotations

from pathlib import Path

from adapters._shared import ttyd

INJAIL = Path(__file__).resolve().parent / "injail"
SCRIPT = INJAIL / "terminal_program.py"
# The page's port on the jail's loopback (ttyd's own default).
PORT = 7681


# Returns: ``argv`` (the project's program) started in a terminal whose page is served on PORT,
#   titled ``title``. The launch plan needs INJAIL read-only besides what the program needs.
# Errors: ValueError off Linux, or when the entry's installation has no ttyd.
def command(ctx, argv, title: str) -> tuple[str, ...]:
    from harness.entries import install

    pinned = ctx.install_dir / "bin" / "ttyd"
    if not install.platform_key().startswith("linux") or not pinned.is_file():
        raise ValueError(f"{title}'s terminal opens on Linux only")
    served = ttyd.runnable(pinned, ctx.scratch / "bin" / "ttyd")
    return ("/usr/bin/python3", "-I", str(SCRIPT), "--ttyd", str(served), "--port", str(PORT),
            "--title", title, "--", *(str(a) for a in argv))
