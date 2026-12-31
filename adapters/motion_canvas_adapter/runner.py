# adapters/motion_canvas_adapter/runner.py
# Purpose: How Haskap starts Motion Canvas's own editor for the person (entry point "editor"): the
#   project in the working copy open in the run's live preview (its Vite dev server), with its
#   timeline, playback, time events, the inspector, its project's settings, and its own Render
#   button, whose video lands among the run's outputs. What is set there (time events, sizes, frame
#   rates) Motion Canvas writes to the project's .meta files; its scenes' code is edited beside it
#   ("Edit files", adapters/_shared/page.py) and shown at once.
#   The project is the one the task names ("project: src/project.ts", more than one, or with a
#   pattern, as Motion Canvas's own option takes), else the one found (src/project.ts here or in a
#   folder of the working copy); with none, the starter project of Motion Canvas's own
#   `npm init @motion-canvas`, from its pinned source, in motion/.
#   A project with a vite.config of its own keeps it (its plugins and options), but one that names
#   a folder of an earlier run to write to, as this entry's agent writes it; Vite's cache is in the
#   run's scratch either way, and the installed packages stand at the project's node_modules, when
#   it has none, while it runs. Its video-making entry point runs on a host agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER);
#   tests/entries/test_motion_canvas_pack.py.

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import page
from adapters._shared.injail import plain_file
from harness.runtime import anchored

# Motion Canvas's editor's usual port.
PORT = 9000
EDIT = ("*.ts", "*.tsx", "*.js", "*.jsx", "*.css", "*.glsl", "*.meta", "*.json", "*.md", "*.svg",
        "*.txt", "*.srt", "*.csv")
CONFIGS = tuple(f"vite.config.{e}" for e in ("ts", "mts", "js", "mjs"))
# Vite's configuration for the editor: the project's own (OWN), when it is kept, else Motion
# Canvas's plugin with its FFmpeg exporter; and where this run lets it write and read.
CONFIG = """import {createRequire} from 'node:module';
import {loadConfigFromFile, mergeConfig} from '%(modules)s/vite/dist/node/index.js';
const at = %(at)s;
export default async env => {
  let config;
  if (at.own) {
    config = (await loadConfigFromFile(env, at.own, at.root))?.config ?? {};
  } else {
    const find = createRequire('%(modules)s/');
    const plugin = async name => {
      const got = (await import(find.resolve(`@motion-canvas/${name}`))).default;
      return got.default ?? got;
    };
    const motionCanvas = await plugin('vite-plugin');
    const ffmpeg = await plugin('ffmpeg');
    config = {plugins: [motionCanvas({project: at.projects, output: at.output}), ffmpeg()]};
  }
  return mergeConfig(config, {cacheDir: at.cache,
    server: {fs: {allow: [at.root, '%(modules)s']}, port: at.port, strictPort: true}});
};
"""


# Returns: (the project's folder, its project files or patterns relative to it) for working copy
#   ``ws`` and the task's words ``text``; ("motion", its starter's) when there is none.
# Errors: ValueError when the task names one that is not there, or several could be meant.
def project(ws: Path, text: str) -> tuple[str, list[str]]:
    # Returns: The folder a project file belongs to: the one that holds its src.
    def root(rel: str) -> Path:
        parts = Path(rel).parts
        return Path(*parts[:parts.index("src")]) if "src" in parts else Path(rel).parent

    named = re.findall(r"^\s*project\s*:\s*(\S.*?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if named:
        for n in named:
            if Path(n).is_absolute() or ".." in Path(n).parts or not any(ws.glob(n)):
                raise ValueError(f"there is no project {n} in the working copy")
        at = root(named[0])
        if any(root(n) != at for n in named):
            raise ValueError("the projects it opens together are in one project's folder")
        return at.as_posix(), [f"./{Path(n).relative_to(at).as_posix()}" for n in named]
    found = [p.relative_to(ws).as_posix() for d in ("", "*/", "*/*/")
             for e in ("ts", "tsx", "js", "jsx") for p in sorted(ws.glob(f"{d}src/project.{e}"))
             if "node_modules" not in p.parts]
    if len(found) > 1:
        raise ValueError("the working copy has several Motion Canvas projects: name one on a line "
                         f"of its own, such as project: {found[0]} (there are {', '.join(found)})")
    if found:
        at = root(found[0])
        return at.as_posix(), [f"./{Path(found[0]).relative_to(at).as_posix()}"]
    return "motion", ["./src/project.ts"]


# Puts Motion Canvas's starter project ``starter`` in folder ``at`` of the working copy ``ws``, both without a link
#   on their way. (A link in the place of one of its files is replaced, never written through.)
# Errors: OSError.
def begin(starter: Path, ws: Path, at: Path) -> None:
    to = at.relative_to(ws)
    for p in sorted(starter.rglob("*")):
        rel = p.relative_to(starter)
        if p.is_dir():
            anchored.folder(ws, (to / rel).as_posix())
        elif p.name not in ("gitignore", ".gitkeep"):
            anchored.put_file(starter, rel.as_posix(), ws, (to / rel).as_posix())


# Returns: The project's own Vite configuration in folder ``at`` of ``workspace``, when it is to be kept: None when it
#   has none, or one that writes to a folder outside the project (an earlier run's outputs).
def own_config(at: Path, workspace: Path) -> Path | None:
    for name in CONFIGS:
        p = at / name
        if p.is_file():
            text = plain_file.read_text(p, errors="replace", within=workspace)
            return None if re.search(r"output\s*:\s*['\"`](/|[A-Za-z]:)", text) else p
    return None


class _Runner:

    # Returns: The launch of the editor on the project, its page in front of it.
    # Errors: ValueError off Linux, or for a project that is not there.
    def prepare(self, ctx):
        page.ready()
        port = page.free(PORT)
        env = page.own_env(ctx)
        modules = ctx.install_dir.resolve() / "node_modules"
        task = ctx.inputs.get("task")
        where, projects = project(ctx.workspace,
                                  Path(task).read_text(encoding="utf-8") if task else "")
        at = ctx.workspace / where
        if not page.is_inside(ctx.workspace, at):
            raise ValueError(f"the project's folder {where} is a link out of the working copy")
        if where == "motion" and not (at / "src").exists():
            begin(ctx.entry.source_dir / "packages" / "create" / "template-2d-ts", ctx.workspace.resolve(),
                  at.resolve())
        installed = at / "node_modules"
        if installed.is_symlink() and not installed.exists():
            # (A link an earlier run of it left, to an installation that is gone.)
            installed.unlink()
        page.make(ctx, installed, to=modules)
        own = own_config(at, ctx.workspace)
        config = ctx.scratch / "vite.config.mjs"
        config.write_text(CONFIG % {"modules": modules.as_posix(), "at": json.dumps({
            "own": str(own) if own else "", "root": str(at), "projects": projects,
            "output": str(ctx.outputs_dir), "cache": str(ctx.scratch / "vite"),
            "port": page.behind(port)})}, encoding="utf-8")
        argv = [ctx.scratch / "tools" / "vite", at, "--config", config, "--port",
                page.behind(port), "--strictPort", "--host", "127.0.0.1"]
        return page.plan(ctx, page.command(ctx, argv, port=port, name="Motion Canvas",
                                           edit=EDIT), env, hidden=(page.behind(port),), at=at)

    # Returns: Complete when the person pressed Done.
    def interpret(self, ctx, returncode, outputs, problems):
        return page.interpret(returncode, outputs, problems, "Motion Canvas")

    # Takes away the link to the installed packages.
    def ended(self, ctx):
        page.ended(ctx)


RUNNER = _Runner()
