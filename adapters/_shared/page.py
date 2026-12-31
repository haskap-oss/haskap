# adapters/_shared/page.py
# Purpose: Opens the page a project serves for a person at work (Slidev's live editing, Motion
#   Canvas's editor, HyperFrames' studio, Marp's server, D2's watch mode) as an entry point of its
#   own: the person works in it from the run's page (Haskap's live preview), in the same jail, with
#   the same command check and limits as any other run of the entry; "Done", on the page, ends the
#   run as complete, and what they changed in the working copy waits for their decision, as the
#   change of any other run does. What the server is, its options and which files are the person's
#   to edit stay in the entry's adapter; this puts the bar in front of it
#   (injail/live_page.py). Also what a skill pack's own entry point needs that its hosts give it
#   otherwise: its programs on its PATH and its settings (own_env). Linux only: a Mac's jail shows
#   no live preview, and Windows is not built yet.
# Used by: the runner.py of adapters/marp_adapter, slidev_adapter, strudel_adapter,
#   motion_canvas_adapter, hyperframes_adapter, d2_adapter and vhs_adapter;
#   bernstein_adapter (is_inside);
#   tests/entries/test_live_page.py.

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
from collections.abc import Iterable
from pathlib import Path

from adapters._shared.jail_path import jail_path
from harness.entries.contract import LaunchPlan, Outcome, RunContext
from harness.runtime import anchored

INJAIL = Path(__file__).resolve().parent / "injail"
SCRIPT = INJAIL / "live_page.py"
# How the project's server stands behind the page: on its usual port and this many more.
BEHIND = 20000


# Refuses where the page cannot be shown.
# Errors: ValueError off Linux.
def ready() -> None:
    from harness.entries import install

    if not install.platform_key().startswith("linux"):
        raise ValueError("a page of its own opens on Linux only")


# Returns: The words of the bar and of "Edit files", in the person's language.
def words() -> dict[str, str]:
    from harness.runtime import language
    from harness.ui.words import tr

    code = language.current()
    return {
        "lang": code, "dir": "rtl" if code in ("ar", "he") else "ltr",
        "done": tr("Done"),
        "edit": tr("Edit files"),
        "ask": tr("End here? What you changed goes to Haskap, where you decide on it."),
        "end": tr("Yes, I am done"),
        "stay": tr("Go on working"),
        "fold": tr("Fold this away"),
        "unfold": tr("Show the buttons"),
        "ended": tr("Finished. You can close this page: what you changed waits for you in Haskap."),
        "gone": tr("This run has ended. What you changed is in Haskap."),
        "save": tr("Save"),
        "saved": tr("Saved"),
        "unsaved": tr("Not saved yet"),
        "fresh": tr("New file"),
        "naming": tr("The new file’s name"),
        "there": tr("A file of that name is there already."),
        "changed": tr("This file changed since you opened it."),
        "again": tr("Load it again"),
        "mine": tr("Save mine over it"),
        "none": tr("There is no file to edit here yet: make one with New file."),
        "not_here": tr("That is not a file that can be edited here."),
        "not_saved": tr("It could not be saved:"),
    }


# Returns: The port to show a project's page on: ``usual``, its project's own, or the next one nothing
#   on this computer uses (the page is opened on the same port here: harness.ui.previews).
def free(usual: int) -> int:
    for port in range(usual, usual + 100):
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return usual


# Returns: The port the project's own server is started on, behind the page on ``port``.
def behind(port: int) -> int:
    return port + BEHIND


# Returns: The command that starts ``argv`` (the project's server, told to listen on
#   behind(port)) with its page on ``port``: ``name`` the project's, ``opens`` the address "Edit
#   files" shows beside the text, ``edit`` the names (patterns) of the files the person may edit
#   there (none: the page has no "Edit files").
# Errors: ValueError off Linux.
def command(ctx: RunContext, argv: Iterable[object], *, port: int, name: str, opens: str = "/",
            edit: Iterable[str] = ()) -> tuple[str, ...]:
    ready()
    said = ctx.scratch / "page-words.json"
    said.write_text(json.dumps(words()), encoding="utf-8")
    return ("/usr/bin/python3", "-I", str(SCRIPT), "--port", str(port),
            "--inner", str(behind(port)), "--name", name, "--words", str(said), "--open", opens,
            *(a for p in edit for a in ("--edit", p)), "--", *(str(a) for a in argv))


# Returns: Whether ``path`` of the working copy ``ws`` is really in it: a link the project carries, or an earlier
#   step left there, may lead to a folder of the person's, where Haskap writes and reads nothing for a run.
def is_inside(ws: Path, path: Path) -> bool:
    return Path(ws).resolve() in (real := Path(path).resolve(), *real.parents)


# Makes the file ``rel`` a project without one starts with, holding ``data``, in working copy ``ws``.
# Errors: ValueError when something is there after all (a link to a file that is not there).
def first(ws: Path, rel: str, data: bytes) -> None:
    try:
        with anchored.parent_of(ws, rel) as (d, name), \
                os.fdopen(anchored.create_at(d, name, 0o666), "wb") as f:
            f.write(data)
    except FileExistsError:
        raise ValueError(f"{rel} in the working copy is a link, or no file: take it away, or name "
                         "another on a line of its own") from None


# What make() put in each run's working copy, by the run's scratch folder: (path, what it was).
_MADE: dict[Path, list[tuple[Path, str]]] = {}


# Returns: What stands at ``path``: "-> " and what a link leads to, or a file's sha256.
# Errors: OSError when neither is there.
def _what(path: Path) -> str:
    if path.is_symlink():
        return f"-> {os.readlink(path)}"
    if not path.is_file():
        # (A pipe the run left in its place would hold whoever reads it.)
        raise FileNotFoundError(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Puts in the working copy, where nothing is yet, what a project's server needs beside the person's
#   files only to run here: ``path`` with ``text`` in it, or as a link to ``to``. ended() takes it
#   away again.
# Errors: ValueError when its folder is not in the working copy.
def make(ctx: RunContext, path: Path, text: str = "", to: Path | None = None) -> None:
    if os.path.lexists(path):
        return
    if not is_inside(ctx.workspace, path.parent):
        raise ValueError(f"{path.parent.relative_to(ctx.workspace)} is a link out of the working copy")
    if to is not None:
        path.symlink_to(to)
    else:
        path.write_text(text, encoding="utf-8")
    _MADE.setdefault(ctx.scratch, []).append((path.parent.resolve() / path.name, _what(path)))


# Says that folder ``path`` of the working copy, when it is not there yet, holds only what a project's
#   server makes for itself as it runs (pictures it can draw again): ended() takes it away.
def passing(ctx: RunContext, path: Path) -> None:
    if not os.path.lexists(path) and is_inside(ctx.workspace, path.parent):
        _MADE.setdefault(ctx.scratch, []).append((path.parent.resolve() / path.name, ""))


# Takes away what make() put in the working copy, however the run ended, so its change is the
#   person's own: each that is still as it was made, where it was made; and each folder passing()
#   named.
def ended(ctx: RunContext) -> None:
    for path, was in _MADE.pop(ctx.scratch, []):
        try:
            if path.parent.resolve() != path.parent:
                continue
            if not was:
                shutil.rmtree(path)
            elif _what(path) == was:
                path.unlink()
        except OSError:
            pass


# Returns: What a skill pack's own entry point runs with: a home and a cache of its own in the
#   scratch, the pack's programs by their names first on its PATH (its folder "tools"), the
#   settings its manifest gives them (pack.env), and ``extra``; no key and no token.
# Errors: ValueError when its installation is not the pinned one.
def own_env(ctx: RunContext, **extra: str) -> dict[str, str]:
    from harness.entries import packs

    root, found = packs.tools(ctx.entry)
    links = ctx.scratch / "tools"
    home = ctx.scratch / "home"
    for d in (links, home, ctx.scratch / "cache"):
        d.mkdir(parents=True, exist_ok=True)
    for name, program in found:
        at = links / name
        at.unlink(missing_ok=True)
        at.symlink_to(program)
    env = {"HOME": str(home), "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
           "XDG_CONFIG_HOME": str(home / ".config"), "TMPDIR": str(ctx.scratch),
           "LANG": "C.UTF-8", "PATH": jail_path(links, git=True)}
    for k, v in packs.settings(ctx.entry.manifest).items():
        v = v.replace("{install}", str(root))
        if not v.startswith(str(root)) or os.path.exists(v):
            env[k] = v
    return {**env, **extra}


# Returns: The launch of ``argv`` in the working copy (or its folder ``at``), which it may write, with
#   ``env``; ``ro`` added read-only; ``hidden`` the ports of its own plumbing, no page for the person.
def plan(ctx: RunContext, argv: Iterable[object], env: dict[str, str], *,
         ro: Iterable[Path] = (), hidden: Iterable[int] = (), at: Path | None = None) -> LaunchPlan:
    return LaunchPlan(argv=tuple(str(a) for a in argv), env=env,
                      chdir=at or ctx.workspace,
                      ro=(*dict.fromkeys((ctx.install_dir, ctx.install_dir.resolve())), INJAIL,
                          *ro),
                      rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                      preview_exclude=tuple(hidden))


# Returns: How the person's work in ``name`` ended: complete when they pressed Done (or its
#   program ended by itself with 0), what they changed being the result; failed otherwise.
def interpret(returncode: int, outputs, problems, name: str) -> Outcome:
    if returncode == 0 and not problems:
        return Outcome(status="completed", outputs=outputs,
                       detail=f"You finished in {name}; what you changed is the result.")
    return Outcome(status="failed", outputs=outputs, problems=problems,
                   detail=f"{name} exited with status {returncode}.")
