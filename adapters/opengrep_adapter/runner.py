# adapters/opengrep_adapter/runner.py
# Purpose: How Haskap starts opengrep as a catalog entry (its project's own pinned, signed
#   release build, unmodified) and reads how it ended. Everything is set through its
#   documented options: `opengrep scan` over the working copy with the rule set this adapter
#   bundles (nothing fetched from a registry), no version check, findings as SARIF. When the
#   person has installed opengrep-rules (its own entry, non-free: the Commons Clause on the
#   LGPL 2.1, accepted in its Setup), its rule folders for the languages the bundled set
#   lacks (Go, Java, C#, PHP, Ruby, Terraform, Dockerfile, YAML...) are given too, each as its
#   own --config, as opengrep's users run them; without it, the bundled set alone. In a
#   person's own run the task's "opengrep:" lines give its other options: rule files of the
#   working copy (--config rules/, which then replace the rules Haskap gives), a pattern (-e
#   'eval(...)' --lang python), --taint-intrafile, --severity, --exclude-rule, --include,
#   --max-target-bytes, --baseline-commit...; its .semgrepignore files, .gitignore and
#   nosemgrep comments are honoured as it honours them; and its "fix" entry point applies the
#   rules' fixes to a copy of the working copy (--autofix). Acting as a check
#   (RunContext.as_check) the scanned repository cannot hide code from it: its
#   .semgrepignore files, .gitignore and nosemgrep comments are not honoured.
#   The task's "formats:" line adds its other reports beside the SARIF findings, in reports/:
#   json, text, gitlab-sast, gitlab-secrets, junit-xml, emacs and vim, each written by the
#   same scan through its own --<format>-output option (it writes several at once).
# Used by: harness.entries.run (loaded from this file as RUNNER),
#   adapters/opengrep_rules_adapter/runner.py (the same run with opengrep-rules' whole set).

from __future__ import annotations

import shutil
from pathlib import Path

from adapters._shared import scanner
from adapters.gitleaks_adapter.runner import asked_formats

RULES = Path(__file__).resolve().parent / "rules"
RULE_SET = RULES / "haskap-security.yaml"

# The companion entry whose rules its runs are given once it is installed and accepted.
COMPANION = "opengrep-rules"
# opengrep-rules' folders (its installation's rules/) for the languages and formats the
# bundled set (Python, JavaScript, TypeScript) lacks: every language folder but those three,
# with the generic and regex rules (nginx, CI files, secrets...), and of its mixed folders
# (ai/, problem-based-packs/) the parts for those languages.
OTHER_LANGUAGES = (
    "apex", "bash", "c", "clojure", "csharp", "dockerfile", "elixir", "generic", "go", "html",
    "java", "json", "kotlin", "ocaml", "php", "ruby", "rust", "scala", "solidity", "swift",
    "terraform", "yaml", "ai/csharp", "ai/dart", "ai/generic", "ai/go", "ai/kotlin", "ai/swift",
    "problem-based-packs/insecure-transport/go-stdlib",
    "problem-based-packs/insecure-transport/java-spring",
    "problem-based-packs/insecure-transport/java-stdlib",
    "problem-based-packs/insecure-transport/ruby-stdlib")

# Its other reports a formats: line may ask for, in the outputs' reports/ folder:
# {name: (its option that writes a copy of that output to a file, the file's extension)}.
REPORTS = "reports"
FORMATS = {"json": ("--json-output", "json"), "text": ("--text-output", "txt"),
           "gitlab-sast": ("--gitlab-sast-output", "gitlab-sast.json"),
           "gitlab-secrets": ("--gitlab-secrets-output", "gitlab-secrets.json"),
           "junit-xml": ("--junit-xml-output", "junit.xml"),
           "emacs": ("--emacs-output", "emacs.txt"), "vim": ("--vim-output", "vim.txt")}

# opengrep's own exit codes for a scan that could not run.
FAILED = {2: "a fatal error", 3: "a file could not be parsed", 4: "an invalid rule pattern",
          5: "an unparsable rule file", 7: "an invalid rule set", 8: "an unknown language"}


# Its options the task may not give: the run's report; a registry or URL rule set (it reaches
# no network); and, acting as a check, what would leave code or findings out.
REFUSED = ("--sarif-output", "--json-output", "--text-output", "--gitlab-sast-output",
           "--gitlab-secrets-output", "--junit-xml-output", "--emacs-output", "--vim-output",
           "-o", "--output", "--sarif", "--json", "--metrics", "--enable-version-check")
CHECK_REFUSED = ("--exclude-rule", "--exclude", "--include", "--severity", "--baseline-commit",
                 "--max-target-bytes", "--timeout", "--disable-nosem", "--no-git-ignore",
                 "--autofix", "--config", "-f", "-c", "-e", "--pattern")


# Returns: Whether ``name`` is a rule file as opengrep reads a --config folder (a YAML file,
#   not one of its tests' targets, *.test.yaml, nor a fix's expected output, *.fixed.*).
def _rule_file(name: str) -> bool:
    return name.endswith((".yaml", ".yml")) and ".test." not in name and ".fixed." not in name


# Returns: The installed opengrep-rules folder ``ctx``'s run may use: installed as pinned, its
#   licence accepted as pinned (harness.entries.licence_accept) and its source the pinned one;
#   None otherwise, and the run uses the bundled set alone, as without it.
def companion_rules(ctx) -> Path | None:
    from harness.entries import install, licence_accept, registry
    from harness.paths import harness_root

    base = Path(ctx.entry.adapter_dir).resolve().parents[1]
    try:
        other = registry.get(COMPANION, None if base == harness_root().resolve() else base)
        if other is None or not licence_accept.accepted(other) or other.source_refusal():
            return None
        found = install.installed(other)
    except (ValueError, OSError):
        return None
    root = found / "rules" if found is not None else None
    return root if root is not None and root.is_dir() else None


# Returns: The --config arguments of opengrep-rules' folders for the other languages, copied
#   (their rule files) into ``ctx``'s scratch, which its jail reads (another entry's
#   installation is not); [] when it is not there to use (companion_rules).
def other_languages(ctx) -> list[str]:
    src = companion_rules(ctx)
    if src is None:
        return []
    dest = Path(ctx.scratch) / COMPANION
    shutil.rmtree(dest, ignore_errors=True)
    out: list[str] = []
    for folder in OTHER_LANGUAGES:
        here = src / folder
        if not here.is_dir():
            continue
        for f in sorted(here.rglob("*")):
            if f.is_file() and not f.is_symlink() and _rule_file(f.name):
                to = dest / f.relative_to(src)
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, to)
        if (dest / folder).is_dir():
            out += ["--config", str(dest / folder)]
    return out


class _Runner:

    # Returns: (the --config arguments of the rules it runs when the person names none, the
    #   folders they are in that its jail reads): the bundled set, and opengrep-rules' for the
    #   other languages where the person has it (other_languages: in its scratch).
    def rule_configs(self, ctx) -> tuple[list[str], tuple[Path, ...]]:
        if not RULE_SET.is_file():
            raise ValueError(f"{RULE_SET} is missing from the opengrep adapter")
        return ["--config", str(RULE_SET), *other_languages(ctx)], (RULES,)

    def prepare(self, ctx):
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "opengrep", REFUSED + (() if own else CHECK_REFUSED))
        for i, a in enumerate(options):
            value = a.split("=", 1)[1] if "=" in a else (
                options[i + 1] if a in ("--config", "-f", "-c") and i + 1 < len(options) else "")
            if a.split("=", 1)[0] in ("--config", "-f", "-c") and (
                    value.startswith(("p/", "r/", "s/", "http://", "https://")) or value == "auto"):
                raise ValueError("a registry or URL rule set is not reached from its sandbox: "
                                 "name rule files of the working copy (--config rules/)")
        # The person's own rules or pattern replace the rules Haskap gives, as opengrep runs
        # only the rules it is given.
        theirs = any(a.split("=", 1)[0] in ("--config", "-f", "-c", "-e", "--pattern")
                     for a in options)
        rules, ro = ([], ()) if theirs else self.rule_configs(ctx)
        controls = [] if own else ["--disable-nosem", "--x-ignore-semgrepignore-files",
                                   "--no-git-ignore"]
        fix = getattr(getattr(ctx, "entry_point", None), "id", "") == "fix"
        asked = asked_formats(ctx, FORMATS, name="opengrep")
        if asked:
            (ctx.outputs_dir / REPORTS).mkdir(parents=True, exist_ok=True)
        reports = [f"{FORMATS[n][0]}={ctx.outputs_dir / REPORTS / f'opengrep.{FORMATS[n][1]}'}"
                   for n in asked]
        argv = [scanner.program(ctx), "scan", *rules,
                "--sarif-output", str(ctx.outputs_dir / scanner.FINDINGS), *reports,
                "--disable-version-check", *controls, *(["--autofix"] if fix else []),
                "--jobs", "2", "--quiet", *options,
                *(scanner.targets(ctx)[:1] if fix else scanner.targets(ctx))]
        return scanner.plan(ctx, argv, scanner.env(ctx), ro=ro, writes=fix)

    def interpret(self, ctx, returncode, outputs, problems):
        return scanner.interpret(ctx, returncode, outputs, problems, name=ctx.entry.manifest.name,
                                 noun="rule matches", failed_why=FAILED)


RUNNER = _Runner()
