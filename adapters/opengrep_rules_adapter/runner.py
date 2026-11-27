# adapters/opengrep_rules_adapter/runner.py
# Purpose: How Haskap starts opengrep-rules: opengrep's own pinned, signed release build,
#   unmodified, run exactly as the opengrep entry runs it (adapters/opengrep_adapter/runner.py:
#   `opengrep scan` over the working copy read-only, no version check, findings as SARIF; the
#   task's "opengrep:" lines; the repository's ignore files and nosemgrep comments honoured in
#   a person's own run and not acting as a check; its "fix" entry point), with opengrep-rules'
#   whole rule set from its installation instead of the bundled one: each of its rule folders
#   as its own --config (opengrep reads the rule files of a folder, leaving out its tests'
#   targets), as opengrep's users run that repository. The person's own --config or pattern
#   replaces them, as it replaces the bundled set.
# Used by: harness.entries.run (loaded from this file as RUNNER),
#   tests/entries/test_opengrep_rules.py.

from __future__ import annotations

from pathlib import Path

from adapters.opengrep_adapter.runner import _Runner

# opengrep-rules' rule folders, as its installation's rules/ holds them (manifest install.data):
# every language's, the generic and regex rules (generic/), the AI SDKs' (ai/) and the
# insecure-transport pack (problem-based-packs/). Its other top folders are not rules
# (scripts/, stats/, libsonnet/ metadata, trusted_python/'s one script).
FOLDERS = ("ai", "apex", "bash", "c", "clojure", "csharp", "dockerfile", "elixir", "generic",
           "go", "html", "java", "javascript", "json", "kotlin", "ocaml", "php",
           "problem-based-packs", "python", "ruby", "rust", "scala", "solidity", "swift",
           "terraform", "typescript", "yaml")


class _Rules(_Runner):

    def rule_configs(self, ctx) -> tuple[list[str], tuple[Path, ...]]:
        root = Path(ctx.install_dir) / "rules"
        missing = [f for f in FOLDERS if not (root / f).is_dir()]
        if missing:
            raise ValueError(f"opengrep-rules' installation lacks its rule folders {missing}")
        # Its installation is read-only in its jail already.
        return [a for f in FOLDERS for a in ("--config", str(root / f))], ()


RUNNER = _Rules()
