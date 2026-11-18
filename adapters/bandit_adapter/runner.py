# adapters/bandit_adapter/runner.py
# Purpose: How Haskap starts Bandit (unmodified, from its pinned source with its locked
#   dependencies) and reads how it ended. Everything is set through its documented options:
#   every Python file of the working copy (read-only) checked with all its plugins, its
#   findings written as SARIF 2.1.0 by its own SARIF formatter. The scanned repository
#   cannot hide code from it: its `# nosec` comments are not honoured (--ignore-nosec), and a
#   .bandit file it holds is not read (Haskap's own, empty one is given instead); its
#   pyproject settings are read only when named, and never are.
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# Bandit finds its plugins, formatters and blacklists through its package's entry points.
# It runs from its source, which is not installed, so its runner writes those entry points
# into a metadata folder in its scratch, copied from its own setup.cfg, and puts that folder
# on its path: the same declarations an installed Bandit would have
# (adapters/_shared/source_metadata.py).

from __future__ import annotations

from adapters._shared import scanner, source_metadata
from harness.entries.contract import LaunchPlan

# Folders that are not the project's own code: environments, installed packages, version
# control and caches, at any depth of the working copy; and, at its top level only, an
# environment named env and the build tools' output (build, dist), whose names a package
# of the project's own may also have deeper down.
# Bandit drops a file when an --exclude pattern matches its whole path (fnmatch) OR is a
# substring of it (bandit/core/manager.py, _is_file_included): a bare name such as "env"
# would drop envelope.py, and the whole scan when the working copy's own path holds it. So
# each pattern is a glob anchored on the working copy's path and matching whole folder
# names only (excluded()).
ANYWHERE = (".venv", "venv", "site-packages", "node_modules", ".tox", ".nox", ".eggs", ".git",
            ".hg", ".svn", "__pycache__")
TOP_LEVEL = ("env", "build", "dist")


# Returns: Bandit's --exclude patterns for a scan of ``workspace``: the folders above, and the
#   run's own outputs and scratch if they are inside it; each matches only the paths below
#   that folder.
def excluded(workspace, *own) -> list[str]:
    import glob
    from pathlib import Path

    # Bandit splits its --exclude on commas; "?" stands for one in a path.
    def esc(p) -> str:
        return glob.escape(str(p).rstrip("/")).replace(",", "?")

    ws = esc(workspace)
    out = [f"{ws}/{name}/*" for name in (*ANYWHERE, *TOP_LEVEL)]
    out += [f"{ws}/*/{name}/*" for name in ANYWHERE]
    for d in own:
        if Path(d).resolve().is_relative_to(Path(workspace).resolve()):
            out.append(f"{esc(d)}/*")
    return out

# Bandit's own exit codes: 0 no findings, 1 findings (the scan ran either way); 2 an error.
RAN = frozenset({0, 1})
FAILED = {2: "it could not run (a bad option, target or configuration)"}


class _Runner:

    def prepare(self, ctx):
        m = ctx.entry.manifest
        source = ctx.entry.source_dir
        meta = source_metadata.dist_info(
            ctx.scratch, "bandit", m.upstream.tag,
            source_metadata.setup_cfg_entry_points(source / "setup.cfg"))
        ini = ctx.scratch / "haskap.bandit"
        ini.write_text("[bandit]\n", encoding="utf-8")
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = [str(python), "-m", "bandit", "--recursive", "--ignore-nosec", "--quiet",
                "--ini", str(ini), "--exclude",
                ",".join(excluded(ctx.workspace, ctx.outputs_dir, ctx.scratch)),
                "--format", "sarif", "--output", str(ctx.outputs_dir / scanner.FINDINGS),
                str(ctx.workspace)]
        env = scanner.env(ctx, PYTHONPATH=f"{source}:{meta}", PYTHONDONTWRITEBYTECODE="1",
                          PYTHONSAFEPATH="1")
        from harness.entries import install

        root = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=(ctx.install_dir, ctx.workspace, source,
                              *((root,) if root else ())),
                          rw=(ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="Bandit",
                                 noun="security findings", ran=RAN, failed_why=FAILED)


RUNNER = _Runner()
