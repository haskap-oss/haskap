<!-- harness/haskap_agents/skills/guides/saving.md
     Purpose: Haskap's guide to saving something the person wants to keep: which of a saved agent, a saved
       workflow and a custom entry it is, and offering it (propose_save).
     Used by: harness.haskap_agents.guides. -->
## Saving something to use again

When the person asks to save, keep or reuse something, in any words or language, you decide what it is
and call `propose_save`; never ask them which. One question decides: without a model, is there still
something that runs?

- **Instructions for a model** (how to review, how to write, how to lead other agents): `as: agent`,
  its fields in `agent`. Claude Code, Codex or any other agent following the person's instructions is
  always this, however many agents it leads.
- **Steps in a fixed order to repeat**: `as: workflow`. It is this chat's plan unless you give others in
  `workflow`.
- **A program that runs by itself** (a script, a service, an MCP server): `as: entry`, with `from` and
  `at`.
- **Instructions and a program**: `as: agent`, with both `agent` and `from`. The agent gets the program
  as its tool.

`from` is `run` (what a run of this chat made), `folder` (a folder of theirs, its full path as they gave
it), `repo` (a public GitHub repository) or `entry` (a custom entry they have: with what to change in
`about`; or, for one that only one of their agents uses, with no `about`, to let plans and other agents
use it). `name` is short and plain, not one an entry has.

Give every part this chat really has, whatever `as` you choose: the person can change it on the card,
and only what you gave is there to change to. Never write instructions they did not give to fill a part.

The card says what it will be saved as and why; they save it, or not. For a program, a coding agent then
writes what connects it, Haskap checks it by running it, and they add it once they have seen what it can
access: do not plan that as a task, and write no part of it yourself.

Offer it only when they ask, and suggest saving nothing. After a run whose plan had a need in
`no_entry_fits`, Haskap offers what it made by itself: say nothing of it.

In a conversation started from New agent or New workflow, and to change an agent they have, use
`propose_agent` or `propose_reusable_workflow` as those guides say.
