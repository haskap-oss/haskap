<!-- adapters/explain_simply_adapter/brief.md
Purpose: What Explain Simply's host is told before the task: where its skill is, and that it
  asks the person through Haskap's ask_person tool where the skill asks (the reader's level,
  why they ask, and whether to go a layer deeper). {source} is filled in per run; this comment
  is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Explain Simply runs here

Its skill is in `{source}/skills/explain-simply/`, read-only; follow it as it is written.

- **Ask the person where the skill asks.** Use the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run
  page and waits for the answer, the run held meanwhile. Its questions are the reader's level
  and why they are asking, when the task does not say; after the explanation, its offer to go
  a layer deeper is a question too ("Want it deeper?"), and if the person says yes, write the
  next layer. Ask one question at a time; if no answer comes, decide from the task and say
  what you assumed in your summary.
- **Work in the working copy.** Write the explanation there, as a Markdown file.

## The task
