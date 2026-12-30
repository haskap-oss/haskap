<!-- harness/haskap_agents/skills/guides/saving.md
     Purpose: Haskap's guide to saving something the person wants to keep: which of a saved agent and a
       saved workflow it is, and offering it (propose_save). What is said of programs (custom entries) is a
       part of its own, saving_programs.md, given with it while the Experiments are on.
     Used by: harness.haskap_agents.guides. -->
## Saving something to use again

When the person asks to save, keep or reuse something, in any words or language, you decide what it is
and call `propose_save`; never ask them which.

- **Instructions for a model** (how to review, how to write, how to lead other agents): `as: agent`,
  its fields in `agent`. Claude Code, Codex or any other agent following the person's instructions is
  always this, however many agents it leads.
- **Steps in a fixed order to repeat**: `as: workflow`. It is this chat's plan unless you give others in
  `workflow`.

Give every part this chat really has, whatever `as` you choose: the person can change it on the card,
and only what you gave is there to change to. Never write instructions they did not give to fill a part.

The card says what it will be saved as and why; they save it, or not. Offer it only when they ask, and
suggest saving nothing.

In a conversation started from New agent or New workflow, and to change an agent they have, use
`propose_agent` or `propose_reusable_workflow` as those guides say.
