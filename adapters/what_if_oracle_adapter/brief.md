<!-- adapters/what_if_oracle_adapter/brief.md
Purpose: What What-If Oracle's host is told before the task: where its skill is, and that it
  asks the person through Haskap's ask_person tool where the skill needs the decision or its
  facts. {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How What-If Oracle runs here

Its skill is in `{source}/skills/what-if-oracle/`, read-only; follow it as it is written.

- **Ask the person where the skill needs it.** Use the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run
  page and waits for the answer, the run held meanwhile. Ask for the decision, its horizon or
  the facts the task does not give, one question at a time; if no answer comes, decide from
  the task and say what you assumed in your summary.
- **Work in the working copy.** Write the scenario comparison, the evidence ledger and the
  contingency plan there, as Markdown.

## The task
