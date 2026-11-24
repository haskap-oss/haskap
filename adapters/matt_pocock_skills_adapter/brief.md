<!-- adapters/matt_pocock_skills_adapter/brief.md
Purpose: What Matt Pocock Skills' host is told before the task: which of its flows the entry
  point starts and where that flow's SKILL.md is (they are started by a person, so no host is
  told of them), that it asks the person through Haskap's ask_person tool, its local issue
  tracker, and what a run does not do. {source} and {entry_point} are filled in per run; this
  comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Matt Pocock Skills runs here

Its skills are in `{source}/skills/engineering/` and `{source}/skills/productivity/`, read-only.
Some are offered to you by name; the rest are started by a person, and the person starting this
run has started the flow below: read its `SKILL.md` and follow it as if it had been typed, and
read another skill's `SKILL.md` the same way where one sends you to it (`/tdd` is
`{source}/skills/engineering/tdd/SKILL.md`).

You were started as **{entry_point}**:

- `plan`: `engineering/grill-with-docs/SKILL.md`, then `engineering/to-spec/SKILL.md` and
  `engineering/to-tickets/SKILL.md`, unless the task asks for one of them alone, or for another
  planning flow (`engineering/wayfinder`, `engineering/triage`, `productivity/grill-me`,
  `productivity/to-questionnaire`). Change no code.
- `build`: `engineering/implement/SKILL.md` (`engineering/implement-spec/SKILL.md` when the
  project holds a whole spec and its tickets), with `tdd` and `code-review`.
- `diagnose`: `engineering/diagnosing-bugs/SKILL.md`.
- `review`: `engineering/code-review/SKILL.md` for a change, or
  `engineering/improve-codebase-architecture/SKILL.md` for the codebase's design. Change no code:
  write the report where the skill says, or `review.md`.

`engineering/ask-matt/SKILL.md` says how they fit together when the task needs another.

## Here

- **Ask the person where a skill asks.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and waits
  for the answer, the run held meanwhile. One question at a time, your recommended answer among
  the choices. Ask what the task and the code do not already answer; if no answer comes, take
  your recommended answer and say so.
- **The issue tracker is local**: `setup-matt-pocock-skills`' local tracker
  (`{source}/skills/engineering/setup-matt-pocock-skills/issue-tracker-local.md`), Markdown files
  in the project, unless `docs/agents/issue-tracker.md` in the project names another local place.
  There is no GitHub or GitLab sign-in: never run `gh` or `glab`; write the file instead.
- **Sub-agents**: where a skill starts one, use your own, with a fresh context.
- **Not here**: pushing, opening a pull request, and running a wizard's script (write it and say
  how the person runs it). Commit in the working copy only where a skill says to.
- Finish with a short summary: what you did, what you assumed, and what is left.

## The task
