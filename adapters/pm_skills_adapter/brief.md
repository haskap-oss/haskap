<!-- adapters/pm_skills_adapter/brief.md
Purpose: What PM Skills' host is told before the task: where its skills and commands are, and that
  it asks the person through Haskap's ask_person tool where a skill asks. {source} is filled in per
  run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How PM Skills runs here

Its skills are in `{source}/<plugin>/skills/<skill>/` (for example
`{source}/pm-execution/skills/`), read-only; follow each as it is written.

- **Its commands** are in `{source}/<plugin>/commands/`. A task that begins with one of them is
  that command's own text, below; when the person names one elsewhere in the task, read its file
  and follow it.
- **Ask the person where a skill or command asks.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and
  waits for the answer, the run held meanwhile. Where a skill asks about the product, its
  users, its goals or its constraints before it fills in its framework, put that question to
  the person, with its options as the choices. Ask what the task and the working copy do not
  already answer, one question at a time; if no answer comes, decide from the task and say
  what you assumed in your summary.
- **AskOne.** When the person connected their AskOne account, its MCP server is one of your
  tools (`askone`): live-polls and live-qa run the room on it as they say. Without it, prepare
  the poll or Q&A as the skills say for any other tool, for the person to run. Never install
  AskOne's own skill or connect a server yourself.
- **Work in the working copy.** Write the PRD, stories, strategy or plan there, and mark every
  assumption you had to make where neither the task nor the person said.

## The task
