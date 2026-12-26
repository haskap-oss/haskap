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
#   working copy (--config rules/, which then replace the rules Haskap gives), a rule set at an
#   https:// URL (--config https://example.com/rules.yaml, its host added to the plan for that
#   run alone, as GuardDog's archive URLs are; a registry pack p/ or auto comes from
#   semgrep.dev under the Semgrep Rules License, non-free, and is refused), a pattern (-e
#   'eval(...)' --lang python), --taint-intrafile, --severity, --exclude-rule, --include,
#   --max-target-bytes, --baseline-commit...; its .semgrepignore files, .gitignore and
#   nosemgrep comments are honoured as it honours them; and its "fix" entry point applies the
#   rules' fixes to a copy of the working copy (--autofix). --baseline-commit (report only
#   findings new since a commit) runs opengrep on a copy of the working copy with its .git in
#   the scratch, since it writes a git worktree and the working copy is read-only. Acting as a
#   check (RunContext.as_check) the scanned repository cannot hide code from it: its
#   .semgrepignore files, .gitignore and nosemgrep comments are not honoured.
#   Its "test" entry point runs opengrep's own rule tests and validation (opengrep scan --test,
#   --validate) on the working copy's rule folders, its output kept as a report, not findings.
#   The task's "formats:" line adds its other reports beside the SARIF findings, in reports/:
#   json, text, gitlab-sast, gitlab-secrets, junit-xml, emacs and vim, each written by the
#   same scan through its own --<format>-output option (it writes several at once).
# Used by: harness.entries.run (loaded from this file as RUNNER),
#   adapters/opengrep_rules_adapter/runner.py (the same run with opengrep-rules' whole set).

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from adapters._shared import said, scanner
from adapters._shared.jail_path import jail_path
from adapters.gitleaks_adapter.runner import asked_formats

RULES = Path(__file__).resolve().parent / "rules"
RULE_SET = RULES / "haskap-security.yaml"
# Its "test" entry point keeps opengrep's own rule-test output as a report, not findings.
TEST_REPORT = "opengrep-test.txt"
# Its --baseline-commit (report only findings new since a commit) runs `git worktree add`,
# which writes to .git; the working copy is read-only, so it runs on a copy of it (with its
# .git) in the scratch, as Bandit's baseline does. What that copy leaves out (its .git is
# kept, for the baseline commit).
BASELINE_COPY = "repo"
BASELINE_SKIP = ("venv", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".tox",
                 ".nox", ".mypy_cache", ".ruff_cache")
BASELINE_MAX = 512 * 1024 * 1024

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


# What its jail says of its steps, for its graph (adapters/_shared/said.py; its manifest's
# signals), beside the line opengrep prints once it knows its files.
FINDS = "opengrep finds the files its rules cover"
CHECKED = ("opengrep parsed each file", "opengrep ran its rules on each file",
           "opengrep wrote its findings")

# Its options the task may not give: the run's report; and, acting as a check, what would leave
# code or findings out. (A --config rule set may be an https:// URL, whose host is added to
# the plan; a registry pack is refused: config_hosts.)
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


# Returns: The hosts of the https:// rule-set URLs the task's --config/-f/-c options name
#   (added to the plan for that run alone, so opengrep downloads them through the jail's one
#   way out).
# Errors: ValueError for a registry pack (p/, r/, s/, auto: semgrep.dev, the Semgrep Rules
#   License, non-free), an http:// (not TLS) URL, or an https:// URL that is not a plain host
#   on port 443.
def config_hosts(options: list[str]) -> list[str]:
    hosts: list[str] = []
    for i, a in enumerate(options):
        if a.split("=", 1)[0] not in ("--config", "-f", "-c"):
            continue
        value = a.split("=", 1)[1] if "=" in a else (
            options[i + 1] if i + 1 < len(options) else "")
        if value.startswith("https://"):
            u = urlsplit(value)
            if not u.hostname or u.username or u.password or (u.port or 443) != 443:
                raise ValueError(f"the rule-set URL {value!r} is not an https://host/path "
                                 "address on port 443")
            hosts.append(u.hostname.lower())
        elif value.startswith(("p/", "r/", "s/", "http://")) or value == "auto":
            raise ValueError("a registry or URL shorthand (p/, r/, s/, auto) comes from "
                             "semgrep.dev under the Semgrep Rules License (non-free) and is "
                             "not reached; name rule files of the working copy (--config "
                             "rules/), or give a rule set's full https:// URL")
    return list(dict.fromkeys(hosts))


# Returns: ``plan`` with ``hosts`` added as the hosts its run's inputs name (the manifest's
#   network.input_hosts lets its way out reach them), or ``plan`` as it is for none.
def _with_hosts(plan, hosts: list[str]):
    return dataclasses.replace(plan, hosts=tuple(hosts)) if hosts else plan


# Returns: A copy of the working copy ``ws`` (with its .git, for --baseline-commit) at
#   ``dest`` in the scratch, environments and caches left out.
# Errors: ValueError past BASELINE_MAX.
def copy_with_git(ws: Path, dest: Path) -> Path:
    total = 0

    def ignore(folder, names):
        nonlocal total
        skip = {n for n in names if n in BASELINE_SKIP or (Path(folder) / n).is_symlink()}
        for n in names:
            p = Path(folder) / n
            if n not in skip and p.is_file():
                total += p.stat().st_size
        if total > BASELINE_MAX:
            raise ValueError(f"the working copy is over {BASELINE_MAX >> 20} MB")
        return skip

    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(ws, dest, ignore=ignore, symlinks=True)
    return dest


class _Runner:

    # Returns: (the --config arguments of the rules it runs when the person names none, the
    #   folders they are in that its jail reads): the bundled set, and opengrep-rules' for the
    #   other languages where the person has it (other_languages: in its scratch).
    def rule_configs(self, ctx) -> tuple[list[str], tuple[Path, ...]]:
        if not RULE_SET.is_file():
            raise ValueError(f"{RULE_SET} is missing from the opengrep adapter")
        return ["--config", str(RULE_SET), *other_languages(ctx)], (RULES,)

    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "scan")
        own = scanner.honours_project(ctx)
        options = scanner.task_options(ctx, "opengrep", REFUSED + (() if own else CHECK_REFUSED))
        # A --config may name an https:// rule-set URL (its host added to the plan); a registry
        # pack is refused (semgrep.dev, non-free).
        url_hosts = config_hosts(options)
        if point == "test":
            return self._test_plan(ctx, options, url_hosts)
        # The person's own rules or pattern replace the rules Haskap gives, as opengrep runs
        # only the rules it is given.
        theirs = any(a.split("=", 1)[0] in ("--config", "-f", "-c", "-e", "--pattern")
                     for a in options)
        rules, ro = ([], ()) if theirs else self.rule_configs(ctx)
        controls = [] if own else ["--disable-nosem", "--x-ignore-semgrepignore-files",
                                   "--no-git-ignore"]
        fix = point == "fix"
        asked = asked_formats(ctx, FORMATS, name="opengrep")
        if asked:
            (ctx.outputs_dir / REPORTS).mkdir(parents=True, exist_ok=True)
        reports = [f"{FORMATS[n][0]}={ctx.outputs_dir / REPORTS / f'opengrep.{FORMATS[n][1]}'}"
                   for n in asked]
        head = [str(scanner.program(ctx)), "scan", *rules,
                "--sarif-output", str(ctx.outputs_dir / scanner.FINDINGS), *reports,
                "--disable-version-check", *controls, *(["--autofix"] if fix else []),
                "--jobs", "2", *options]
        # It prints the scan's size once its files are found, but not for a pattern of the
        # task's own (its minimal output: scan_report.py print_scan_status).
        pattern = any(a.split("=", 1)[0] in ("-e", "--pattern", "--quiet", "-q")
                      for a in options)
        told = CHECKED if pattern else CHECKED[1:]
        # --baseline-commit writes a git worktree, so it runs on a writable copy of the working
        # copy (with its .git) in the scratch; its SARIF paths, relative to that copy, are the
        # working copy's own.
        if own and any(a.split("=", 1)[0] == "--baseline-commit" for a in options):
            return self._baseline_plan(ctx, head, ro, url_hosts, told)
        argv = [*head, *(scanner.targets(ctx)[:1] if fix else scanner.targets(ctx))]
        return _with_hosts(said.plan(scanner.plan(ctx, argv, scanner.env(ctx), ro=ro,
                                                  writes=fix), [FINDS], told), url_hosts)

    # Returns: The launch plan of its "test" entry point: opengrep's own rule tests (--test, or
    #   --validate when the task's opengrep: line asks), on the working copy's rule folders
    #   (the person's --config, else the working copy itself), its output kept as a report
    #   (reports/opengrep-test.txt), not findings (--test writes no output file).
    def _test_plan(self, ctx, options: list[str], url_hosts: list[str]):
        validate = any(a.split("=", 1)[0] == "--validate" for a in options)
        mode = [] if validate or any(a.split("=", 1)[0] == "--test" for a in options) \
            else ["--test"]
        has_config = any(a.split("=", 1)[0] in ("--config", "-f", "-c", "-e", "--pattern")
                         for a in options)
        config = [] if has_config else ["--config", "."]
        folder = ctx.outputs_dir / REPORTS
        folder.mkdir(parents=True, exist_ok=True)
        inner = [str(scanner.program(ctx)), "scan", *mode, *config,
                 "--disable-version-check", *options,
                 *([] if validate else scanner.targets(ctx)[:1])]
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_OPENGREP_TEST"', "sh", *inner]
        env = scanner.env(ctx, HASKAP_OPENGREP_TEST=str(folder / TEST_REPORT))
        plan = said.plan(scanner.plan(ctx, argv, env), ["opengrep runs the rules on their tests"],
                         ["opengrep compared the matches with what the tests expect"], (0, 1))
        return _with_hosts(plan, url_hosts)

    # Returns: The launch plan of a scan with --baseline-commit: opengrep on a copy of the
    #   working copy (with its .git) in the scratch, with Haskap's git on its PATH, so its
    #   `git worktree add` writes there and not the read-only working copy.
    def _baseline_plan(self, ctx, head: list[str], ro: tuple, url_hosts: list[str],
                       told: tuple[str, ...]):
        from harness.runtime import host_git, own_git

        ws = Path(ctx.workspace)
        if not (ws / ".git").is_dir():
            raise ValueError("--baseline-commit reports findings new since a commit, so the "
                             "working copy must be a git repository")
        copy = copy_with_git(ws, ctx.scratch / BASELINE_COPY)
        git = host_git.git_binary()
        env = scanner.env(ctx, PATH=jail_path(Path(git).parent))
        argv = [*head, "."]
        plan = scanner.plan(ctx, argv, env,
                            ro=(*ro, *(Path(r) for r in own_git.read_roots())), chdir=copy)
        return _with_hosts(said.plan(plan, [FINDS], told), url_hosts)

    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "test":
            return self._test_outcome(ctx, returncode, outputs, problems)
        return scanner.interpret(ctx, returncode, outputs, problems, name=ctx.entry.manifest.name,
                                 noun="rule matches", failed_why=FAILED)

    # Returns: How its "test" entry point ended: completed when opengrep ran its rule tests or
    #   validation and kept a report (exit 0 all passed or valid, 1 some did not), failed when
    #   it could not run (a bad rule file, an unknown language).
    def _test_outcome(self, ctx, returncode, outputs, problems):
        from harness.entries.contract import Outcome

        report = ctx.outputs_dir / REPORTS / TEST_REPORT
        if returncode in (0, 1) and report.is_file() and not problems:
            return Outcome(status="completed", outputs=outputs, problems=problems,
                           detail=("opengrep's rule tests and validation passed "
                                   f"({TEST_REPORT})." if returncode == 0 else
                                   "opengrep ran its rule tests and validation; some did not "
                                   f"pass ({TEST_REPORT})."))
        why = FAILED.get(returncode, "")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"opengrep's rule tests could not run (status {returncode})"
                       + (f": {why}." if why else "."))


RUNNER = _Runner()
