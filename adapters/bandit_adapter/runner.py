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

# Folders that are not the project's own code: environments and installed packages.
EXCLUDED = (".venv", "venv", "env", "node_modules", "site-packages", ".tox", ".nox", ".git",
            "__pycache__", "build", "dist")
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
                "--ini", str(ini), "--exclude", ",".join(EXCLUDED),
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
