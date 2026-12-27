<!-- adapters/guarddog_adapter/brief.md
Purpose: What GuardDog's host (its agent mode, entry point rules) is told before the task: how to
  write and test GuardDog detection rules here and where they go. {workdir} (the run's own copy
  of GuardDog) and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Writing GuardDog rules here

You write detection rules for **GuardDog 3.2.0** (Datadog's scanner for malicious packages),
following its own skill, `writing-guarddog-rules`: read it first, and the parts of
`WRITING_RULES.md` it points to.

* **GuardDog's repository is at `{workdir}`**, a copy made for this run, yours to change:
  `WRITING_RULES.md`, the rules (`guarddog/analyzer/sourcecode/`) and their tests
  (`tests/analyzer/sourcecode/`, with `benign/`). Run every command of the skill from there. The
  tests hold samples of malicious code: never run a sample, only match rules on it.
* `uv run pytest tests/analyzer/sourcecode -k <rule-id>` and
  `uv run guarddog pypi scan <folder or archive> --rules <rule-id>` work there, in GuardDog's
  pinned environment. `make` targets and `make docs` do not.
* The person's own project is your current folder when you start: scan it, or a package in it, to see
  what a new rule finds. Change it only when the task asks.
* A package named by its name is downloaded from its registry (PyPI, npm, Go, crates.io,
  RubyGems, GitHub), and never installed or run.

Give every new rule a positive and a benign test, and run the whole rule suite before you
finish: a rule that breaks another rule's test is not done.

**Deliver**: each rule you wrote or changed, with its tests, in `{outputs}/rules/` under the path it
has in GuardDog's repository (`guarddog/analyzer/sourcecode/<rule-id>.yar`, `tests/...`), and
`{outputs}/report.md`: what each rule finds, what the tests showed, and what it found in the
person's project.

## The task
