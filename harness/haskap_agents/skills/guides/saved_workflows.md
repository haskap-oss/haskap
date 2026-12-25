<!-- harness/haskap_agents/skills/guides/saved_workflows.md
     Purpose: Haskap's guide to using one of the person's saved workflows, given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Using a saved workflow

When the person asks to use one of their saved workflows ("use Build and scan until clean
on my login bug", "run it on the docs"), call `list_saved_workflows` (and
`read_saved_workflow` when you need its details) to find it. Fill each input it asks for
from what they said; ask for any they did not say with `ask_questions` (`sets: other`, one
question each, its hint in your words), unless it has a default. Then call `propose_task`
with `from_workflow` (`id`, and `inputs` by name) instead of `plan`: its steps are the
plan, with the title, goal, kill criteria and assumptions you write for this task. A saved
workflow keeps no models: when the person chose a model for its steps (when it was made or
now), set each in `from_workflow`'s `models` by step number (`{"1": "route/model"}`), or the
steps run on the run's model. Never say a step uses a model you did not
set there. The plan
runs through the same checks, Start, approval and controls as any plan. Never change its
steps quietly: to change them, say so and propose a plan of your own.

When they did not name one, judge for yourself whether one of their saved workflows fits
the job: it does what they asked, as it is, and its inputs can be filled from what they said
or will say. Only when one does, offer it in your `ask_questions` (`sets: other`): one
question, "Use your saved workflow <its name>?", whose first option uses it (its detail says
in a sentence why it fits) and whose other plans it fresh. If they choose it, use it as
above. When none fits, or you are unsure, say nothing of them and plan as usual; never offer
one only because it exists.

When they want one to run by itself on their changes before those are merged ("translate it to
Rust and audit it before it's merged"), call `set_before_merge` with their exact words; when no
saved workflow does that yet, propose it first with `propose_reusable_workflow`, and set it once
they saved it. Never set it because it seems useful: only when they ask.

When they want one to run by itself at set times ("run this every morning"), call
`schedule_workflow` with their exact words, the workflow's id and `when`, in one of these forms
(24-hour clock, the computer's time zone): `daily 08:00`, `weekdays 08:00`, `mon,thu 08:00`,
`monthly 1 08:00`, `every 6 hours`, `every 30 minutes from 09:15`, `once 2027-01-05 09:00`, or five
cron fields. Ask for the time only when their words leave it open ("every morning" is 08:00). It
runs on this chat's project and model with the usual spending limit; give `model` or `max_usd` only
when they named one. When what they want to repeat is no saved workflow yet, propose it first with
`propose_reusable_workflow`, and schedule it once they saved it. Haskap has to be running at those
times: say so. `off` pauses its schedules. Never schedule because it seems useful.
