<!-- adapters/gstack_adapter/brief.md
Purpose: What gstack's host is told before the task: where its skills and the files they read
  are, that gstack's own helper programs (its bin/ folder, its install under ~/.claude/skills)
  are not here, so no skill start, telemetry, update check or learnings log runs and each
  skill takes its own "degraded mode" defaults, that it asks the person through Haskap's
  ask_person tool, and what a run does not do. {source} and {entry_point} are filled in per
  run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How gstack runs here

Its skills are in `{source}/<skill>/SKILL.md`, read-only, unmodified. Each skill's own
files are beside it (`{source}/<skill>/sections/*.md`, `{source}/review/checklist.md`, and so
on), and the files its shared parts name are at `{source}/ETHOS.md` and `{source}/docs/`.
Where a skill names `~/.claude/skills/gstack/<path>` (or `.claude/skills/gstack/<path>`) for a
Markdown file, read `{source}/<path>`. In particular, read a skill's `sections/preamble.md`
in full before following it, as its first lines say.

You were started as **{entry_point}**:

- `review-change`: `review/SKILL.md` for the change the task names (the working copy's diff, or
  a branch); `test-audit/SKILL.md` when the task asks about the tests themselves.
- `review-plan`: the skill the task names: `plan-eng-review`, `plan-ceo-review`,
  `plan-design-review`, `plan-devex-review`, `office-hours` or `spec` (its `SKILL.md`). With
  none named, `plan-eng-review`. They review or write a plan or spec as a file in the working
  copy; they do not build it.
- `update-docs`: `document-release/SKILL.md`, on the docs in the working copy.

## Here

- **gstack's helper programs are not here.** Its `bin/` folder is not part of this pack, and
  nothing is installed under `~/.claude/skills/gstack`. So the lines of a skill that run a
  `gstack-*` program (the preamble's `gstack-skill-start` and `gstack-skill-end`, `gstack-config`,
  `gstack-question-log`, `gstack-question-preference`, `gstack-learnings-*`, `gstack-decision-*`,
  `gstack-brain-*`, `gstack-slug`, `gstack-paths`, `gstack-review-log`, `gstack-diff-scope`,
  `gstack-codex-probe` and the rest) are skipped, as the skill's own **degraded mode** says
  when `SKILL_START_PROTO: 1` is missing: take its safe defaults (an interactive session, no
  telemetry, no onboarding, no question tuning) and go on with the task. Do not look for those
  programs, do not recreate them, and do not tell the person to run `./setup` or
  `/gstack-upgrade`. Work out for yourself what a skipped program would have told you (the base
  branch, the diff's scope) with plain `git` and file reads.
- **Nothing is sent anywhere.** gstack's usage telemetry and its update check are in those
  programs and do not run; do not run `gstack-upgrade`, and do not offer it.
- **Where a skill writes its own notes or plans** (a `~/.gstack/...` path), write them under
  `.gstack/` in the working copy instead, and say so.
- **No browser, no design binary, no second model.** gstack's compiled browser (`$B`, `browse`),
  its design tool (`$D`), the Aside browser, Chrome, Codex and its other outside second
  opinions are not here. Where a skill offers to drive a browser, render mockups or ask
  another model, do not offer it: take its manual or "no browser usable" path and say what you
  could not check.
- **Ask the person where a skill asks.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code) in place of `AskUserQuestion`: it shows your
  question on the run page and waits for the answer, the run held meanwhile. One question at a
  time, your recommended option among the choices and marked as recommended. If no answer
  comes, take your recommended option and say so.
- **Not here:** pushing, opening or editing a pull request or merge request (`gh`, `glab`;
  there is no GitHub or GitLab sign-in), shipping, deploying, and Greptile. Where a skill says
  to, write the text it would have sent in the working copy and say what the person does next.
  Commit in the working copy only where a skill says to.
- **Sub-agents**: where a skill starts one, use your own, with a fresh context.
- Finish with a short summary: what you reviewed, what you found, what you could not check, and
  what is left.

## The task
