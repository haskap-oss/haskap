# adapters/markdownlint_cli2_adapter/runner.py
# Purpose: How Haskap starts markdownlint-cli2 (its pinned npm release, unmodified, on the
#   pinned Node) and reads how it ended. Everything is set through its documented options: the
#   working copy's Markdown files linted with markdownlint's default rules, and its findings
#   written as SARIF 2.1.0 by its own SARIF formatter. The checked project cannot switch its
#   rules off: its Markdown files are copied into the scratch (and only they), where Haskap's
#   own configuration is the only one, so its .markdownlint* and .markdownlint-cli2* files and
#   .gitignore are not read, and its inline `<!-- markdownlint-disable -->` comments are not
#   honoured (noInlineConfig).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import shutil
from pathlib import Path

from adapters._shared import scanner

NODE = "node/bin/node"
CLI = "node_modules/markdownlint-cli2/markdownlint-cli2-bin.mjs"
SARIF = "node_modules/markdownlint-cli2-formatter-sarif/markdownlint-cli2-formatter-sarif.js"
SUFFIXES = (".md", ".markdown")
# Folders that are not the project's own writing.
SKIPPED = {".git", "node_modules", ".venv", "venv", "site-packages", ".tox", "dist", "build"}
# The most it copies: a project of documents, not an archive of them.
MAX_BYTES = 64 * 1024 * 1024
# Its own exit codes: 0 no findings, 1 findings (the lint ran either way); 2 a failure.
RAN = frozenset({0, 1})
FAILED = {2: "it could not run (a bad option, configuration or file)"}


# Copies the Markdown files of ``workspace`` (no links, nothing in SKIPPED) into ``dest``,
#   at the same paths.
# Returns: How many it copied.
# Errors: ValueError past MAX_BYTES.
def copy_markdown(workspace: Path, dest: Path) -> int:
    n = size = 0
    for p in sorted(workspace.rglob("*")):
        rel = p.relative_to(workspace)
        if (p.suffix.lower() not in SUFFIXES or p.is_symlink() or not p.is_file()
                or SKIPPED.intersection(rel.parts[:-1])):
            continue
        size += p.stat().st_size
        if size > MAX_BYTES:
            raise ValueError(f"the working copy's Markdown is over {MAX_BYTES >> 20} MB")
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dest / rel)
        n += 1
    return n


class _Runner:

    def prepare(self, ctx):
        inst = ctx.install_dir
        docs = ctx.scratch / "markdown"
        if docs.exists():
            shutil.rmtree(docs)
        docs.mkdir(parents=True)
        copy_markdown(ctx.workspace, docs)
        options = {"config": {"default": True}, "noInlineConfig": True, "gitignore": False,
                   "noProgress": True,
                   "outputFormatters": [[str(inst / SARIF),
                                         {"name": str(ctx.outputs_dir / scanner.FINDINGS)}]]}
        (docs / ".markdownlint-cli2.jsonc").write_text(json.dumps(options, indent=1),
                                                      encoding="utf-8")
        argv = [inst / NODE, inst / CLI, "**/*.{md,markdown}"]
        return scanner.plan(ctx, argv, scanner.env(ctx), chdir=docs)

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name="markdownlint-cli2",
                                 noun="Markdown findings", ran=RAN, failed_why=FAILED)


RUNNER = _Runner()
