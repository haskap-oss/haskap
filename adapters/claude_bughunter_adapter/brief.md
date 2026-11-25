<!-- adapters/claude_bughunter_adapter/brief.md
Purpose: What Claude-BugHunter's host is told before the task: that it runs only against a
  target the person confirms is their own (or one they are authorized to test), where its skills
  are, that it asks the person through Haskap's ask_person tool, and what a run does not do.
  {source} and {entry_point} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Claude-BugHunter runs here

Its skills are in `{source}/skills/`, read-only — one folder per skill, each with a `SKILL.md`.
They are loaded by topic: read the `SKILL.md` for the vulnerability class or phase you are
working on and follow it as if it had been typed, and read another skill's `SKILL.md` the same
way where one sends you to it.

You were started as **{entry_point}**:

- `hunt`: read `{source}/skills/recon-scope-triage/SKILL.md` first to fix the scope, then the
  `hunt-*` skill for each vulnerability class in scope, with `triage-validation/SKILL.md` and
  `evidence-hygiene/SKILL.md` as you confirm findings, and `report-writing/SKILL.md` to write
  them up. Write the report and any evidence into the working copy (`findings.md`, or where a
  skill says); change the target's own code only if the task asks you to.

## Here

- **Only your own target.** Before you send a single request, confirm with the person that the
  target named in the task is their own application, or one they have written authorization to
  test. Ask with the `ask_person` tool (below) if the task does not already make this explicit,
  and stop if it is not confirmed. Haskap allows your requests to reach only that target and the
  model proxy (network target: app); do not attempt any other host.
- **Ask the person where a skill asks, or where scope is unclear.** Use the `ask_person` tool
  (the `haskap-ask` server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question
  on the run page and waits for the answer, the run held meanwhile. One question at a time, your
  recommended answer among the choices.
- **Evidence, not damage.** Prefer the least intrusive proof that a finding is real; follow
  `evidence-hygiene/SKILL.md`. Its exploitation and attack-chain skills act against the target —
  use them only within the confirmed, authorized scope.
- **Sub-agents**: where a skill starts one, use your own, with a fresh context.
- **Not here**: its `cbh` helper CLI and its Burp MCP are not installed; work from the skills and
  your agent's own tools. Reporting to a bug-bounty platform (HackerOne, Bugcrowd) is your own
  step; write the report as a file.
- Finish with a short summary: what you tested, what you found, and what is left.

## The task
