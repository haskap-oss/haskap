<!-- adapters/pm_skills_adapter/brief.md
Purpose: What PM Skills' host is told before the task: where its skills are, and that it asks
  the person through Haskap's ask_person tool where a skill asks. {source} is filled in per
  run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How PM Skills runs here

Its skills are in `{source}/<plugin>/skills/<skill>/` (for example
`{source}/pm-execution/skills/`), read-only; follow each as it is written.

- **Ask the person where a skill asks.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and
  waits for the answer, the run held meanwhile. Where a skill asks about the product, its
  users, its goals or its constraints before it fills in its framework, put that question to
  the person, with its options as the choices. Ask what the task and the working copy do not
  already answer, one question at a time; if no answer comes, decide from the task and say
  what you assumed in your summary.
- **Work in the working copy.** Write the PRD, stories, strategy or plan there, and mark every
  assumption you had to make where neither the task nor the person said.

## The task
