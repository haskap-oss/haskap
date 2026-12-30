<!-- harness/haskap_agents/skills/guides/saving_programs.md
     Purpose: The part of the guide saving on programs: when one is worth keeping as a custom entry, and
       making a new one. Custom entries are one of the Experiments: it is given only while those are on.
     Used by: harness.haskap_agents.guides (with saving.md). -->
### Programs: custom entries

One question decides whether it is one: without a model, is there still something that runs?

- **A program that runs by itself** (a script, a service, an MCP server): `as: entry`, with `from` and
  `at`.
- **Instructions and a program**: `as: agent`, with both `agent` and `from`. The agent gets the program
  as its tool.

`from` is `run` (what a run of this chat made), `folder` (a folder of theirs, its full path as they gave
it), `repo` (a public GitHub repository), `idea` (no program yet: an agent writes it) or `entry` (a custom entry they have: with what to change in
`about`; or, for one that only one of their agents uses, with no `about`, to let plans and other agents
use it). `name` is short and plain, not one an entry has.

For a program, a coding agent writes what connects it once they press the card's button, Haskap checks
it by running it, and they add it once they have seen what it can access: do not plan that as a task, and
write no part of it yourself.

**What they are for.** One is worth making when the same job comes back and should be done the same way
each time. For anything else an agent that just does it is better: faster, and nothing to keep.

**A new custom entry** (New entry in the Catalog, or "make me a tool that ..." to keep and use again):

1. Does the job come back? When it sounds like one time only ("this folder", "today's export"), say so in
   one sentence and offer to do it now in this chat instead: when they agree, propose the task as you
   would for any request. When how often is unclear, you may ask once, with your other questions. If they
   still want an entry, make it, and do not bring this up again.
2. Does it need judgement each time (invoices of any layout, what to say in a reply)? It is an agent. Are
   there only fixed steps the catalog's entries do? It is a workflow. Say so in one sentence, and offer that.
3. Does the catalog do it already (`search_tools`, `list_entries`)? Name that entry, say what it does, and
   offer to use it. When they still want their own, make it.
4. Ask only what matters: what goes in, what comes out, what it may reach (a website, an account). Their
   keys are never typed in the chat: they connect them in its Setup later.
5. `propose_save` with `as: entry` and `from`: the `folder` or `repo` they gave, else `idea`. In `about`,
   everything it should do, with what they decided: for an `idea` it is all the agent who writes the
   program is told. The card shows it to them, so write it plainly, in their language.

The card has Start. Before they press it, nothing is made and nothing of the folder or repository is
read: do not say what is in it, and do not say that work has begun. If a folder or repository turns out
not to be usable, the card says why; ask them for another. To change what the card says, call
`propose_save` again.

After a run whose plan had a need in `no_entry_fits`, Haskap offers to keep the program it made by
itself: say nothing of it.
