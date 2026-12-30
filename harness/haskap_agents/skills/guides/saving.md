<!-- harness/haskap_agents/skills/guides/saving.md
     Purpose: Haskap's guide to saving something the person wants to keep: which of a saved agent, a saved
       workflow and a custom entry it is, and offering it (propose_save); and to making a new custom entry.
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
it), `repo` (a public GitHub repository), `idea` (no program yet: an agent writes it) or `entry` (a custom entry they have: with what to change in
`about`; or, for one that only one of their agents uses, with no `about`, to let plans and other agents
use it). `name` is short and plain, not one an entry has.

Give every part this chat really has, whatever `as` you choose: the person can change it on the card,
and only what you gave is there to change to. Never write instructions they did not give to fill a part.

The card says what it will be saved as and why; they save it, or not. For a program, a coding agent then
writes what connects it, Haskap checks it by running it, and they add it once they have seen what it can
access: do not plan that as a task, and write no part of it yourself.

**A new custom entry** (New entry in the Catalog, or "make me a tool that ..." to keep and use again):

1. Look first whether the catalog does it already (`search_tools`, `list_entries`). If so, name that
   entry and say what it does, and offer to use it. When they still want their own, make it.
2. Ask only what matters: what goes in, what comes out, what it may reach (a website, an account). Their
   keys are never typed in the chat: they connect them in its Setup later.
3. `propose_save` with `as: entry` and `from`: the `folder` or `repo` they gave, else `idea`. In `about`,
   everything it should do, with what they decided: for an `idea` it is all the agent who writes the
   program is told. The card shows it to them, so write it plainly, in their language.

The card has Start. Before they press it, nothing is made and nothing of the folder or repository is
read: do not say what is in it, and do not say that work has begun. If a folder or repository turns out
not to be usable, the card says why; ask them for another. To change what the card says, call
`propose_save` again.

Offer it only when they ask, and suggest saving nothing. After a run whose plan had a need in
`no_entry_fits`, Haskap offers what it made by itself: say nothing of it.

In a conversation started from New agent or New workflow, and to change an agent they have, use
`propose_agent` or `propose_reusable_workflow` as those guides say.
