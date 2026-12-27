# adapters/_shared/terminal.py
# Purpose: Opens a project's own interactive terminal program for the person: an entry point
#   marked ``terminal`` in its manifest starts it here, and the person sees it and types in it
#   from the run's page (Haskap's live preview), in the same jail, with the same command check
#   and limits as any other run of the entry. What the program is, and its own options, stay in
#   the entry's adapter; this gives it a terminal (injail/terminal_program.py) and a page
#   (Haskap's pinned ttyd, config/toolchains.yaml, fetched by the first such run). Linux only: the
#   program is kept in a pseudo-terminal, which Windows' Python cannot open, and a Mac's jail
#   shows no live preview. Only the person's own page types in it: nothing else in the jail can
#   (harness/entries/terminal_words.py).
# Used by: adapters/goose_adapter/runner.py; adapters/codex_adapter/runner.py;
#   adapters/jcode_adapter/runner.py; harness/entries/run.py (ready);
#   tests/entries/test_goose_adapter.py.

from __future__ import annotations

from pathlib import Path

from adapters._shared import ttyd
from harness.runtime import toolchains

INJAIL = Path(__file__).resolve().parent / "injail"
SCRIPT = INJAIL / "terminal_program.py"
# The page's port on the jail's loopback (ttyd's own default).
PORT = 7681


# Makes the page's program (ttyd) ready: fetched, checked against its pin, by the first run that
# opens a terminal. ``emit`` is told in words the run's page shows.
# Errors: ValueError off Linux, or when it could not be fetched.
def ready(emit=None) -> None:
    from harness.entries import install
    from harness.runtime import toolchain_install

    if not install.platform_key().startswith("linux"):
        raise ValueError("a terminal of its own opens on Linux only")
    if toolchains.ttyd() is not None:
        return
    try:
        toolchain_install.install_ttyd()
    except (toolchain_install.InstallError, OSError) as exc:
        raise ValueError(f"the terminal's page could not be fetched: {exc}") from exc
    if emit is not None:
        emit({"event": "adapter_control", "control": "terminal_page", "fetched": True,
              "reason": "ttyd, which shows the terminal in your browser, was fetched on first "
                        "use and checked against its pinned sha256"})


# Returns: ``argv`` (the project's program) started in a terminal whose page is served on PORT,
#   titled ``title``. The launch plan needs INJAIL read-only besides what the program needs.
# Errors: ValueError off Linux, or when the page's program cannot be had.
def command(ctx, argv, title: str) -> tuple[str, ...]:
    from harness.entries import terminal_words

    ready()
    if not (ctx.scratch / terminal_words.KNOWN).is_file():
        terminal_words.begin(ctx.scratch, PORT)
    served = ttyd.runnable(toolchains.ttyd(), ctx.scratch / "bin" / "ttyd")
    return ("/usr/bin/python3", "-I", str(SCRIPT), "--ttyd", str(served), "--port", str(PORT),
            "--title", title, "--word", terminal_words.known(ctx.scratch), "--", *(str(a) for a in argv))
