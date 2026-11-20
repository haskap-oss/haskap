<!-- adapters/impeccable_adapter/brief.md
Purpose: What Impeccable's host is told before the task: where its skill is, that its engine
  (the binary its scripts/impeccable launcher runs or downloads) is not here and must not be
  fetched, so the skill's own "Launcher unavailable" path is taken, which of its commands need
  that engine, that no Impeccable account is suggested, how its own sub-agents are run, and
  that nobody is there to answer questions.
  {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Impeccable runs here

Use its `impeccable` skill. Its folder is `{source}/.agents/skills/impeccable/`, read-only:
wherever the skill names `.agents/skills/impeccable/...` or `reference/...`, read it there.

- **Its engine is not here, and must not be fetched.** Do not run `scripts/impeccable` or
  `scripts/impeccable.cmd` (they run a separate engine binary, or download one), and do not
  download or install that engine any other way. Take the skill's own
  **Launcher unavailable** path from the start: read the project's PRODUCT.md and
  DESIGN.md directly (inventing nothing they lack), then follow its steps 2 and 3, reading
  `reference/craft-floor.md` immediately before any UI edit.
- **What needs the engine does not run here.** Its `live`, `generate`, `hooks`, `doctor`,
  `foundations` and `pin` commands; and, inside the others, its detector scan (`detect`), its
  screenshots (`shot`, `motion-capture`), its project signals (`signals`), its saved reports
  (`critique-storage`, `audit-storage`), its direction roll (`concept-seed`), its choice page
  (`serve-question`), image generation (`generate-image`) and the comp-led build's gates
  (`comp-spec`, `build-phase`, `comp-diff`). Where a playbook calls one of these, say in one
  line that it is unavailable here and continue as the skill does when a step is unavailable:
  a code-led build, a manual review in place of the scan, the report in your reply and the
  working copy rather than its store, the assigned direction stated as an assumption. Asked
  for one of the six commands above, say it needs Impeccable's engine and stop.
- **No account.** Do not suggest signing in to an Impeccable account (`npx impeccable
  login`): its account keeps reports through the engine, which is not here.
- **Its own sub-agents are not installed.** Where the skill asks to spawn one of its agents
  (finish reviewer, documenter, motion reviewer, asset producer, manual edit applier), give a
  fresh sub-agent that role's file in `reference/degraded/` as its instructions, with the
  inputs the skill lists; with no sub-agents, run that file inline, as it says.
- **No network.** Do not fetch pages, fonts or pictures; use the project's own files.
- **Nobody is there to answer questions.** Where the skill would ask or interview, decide from
  the task and the project, and say what you chose and why in your summary. A narrow
  refinement goes ahead on the existing code, as the skill says, without blocking on `init`.
- **Work in the working copy.** Write every file you make there, and finish with a short
  summary of the design decisions you took.

## The task
