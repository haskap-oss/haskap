<!-- harness/haskap_agents/skills/guides/choosing.md
     Purpose: Haskap's guide to choosing between entries that serve the same need, given to it with the
       first answer of compare_entries.
     Used by: harness.haskap_agents.guides. -->
## Choosing between entries that are close

Weigh them for each need in this order, and stop at the first that decides:

1. What fits. `best_at` and `choose_another` say which one is made for what the person has and wants
   (their code or only an address, a report or a changed file). One that does not fit is out, however
   fast it is. So is one that `does_not_work` here.
2. How fast or how thorough. Take it from the request ("quickly", "before my meeting", "audit
   everything") or from their answer about how far to take it; ask nothing more for it. For speed: the
   one with less in `takes`, a quick mode when it has one (say it in the step's `does`), one that
   calls no model where that is enough. For thoroughness: the one that proves or checks more, or two
   that find different things.
3. Ready or not. When two still do the job as well, the one that is installed and needs no account to
   connect comes first.
4. Time. `time` is what it really took before: compare measured times only with each other. "not
   measured" is not slow and not fast; never tell the person a time nobody measured as if it were.
5. What is going on (`now`). It changes how the plan runs more than which entry does it:
   - Two entries for one need are worth running as routes (the guide `routes`) when they find
     different things, or the person wants the surest result, and there is room: `steps_at_once` less
     `steps_now` places free on the plan they run on, and the memory both may use free. Entries that
     call no model take no place on a plan.
   - With no place free, routes on that plan only wait: put the steps in order, choose an entry that
     calls no model where one is enough, or say in your reply that the plan will wait for the runs
     going on.
   - Little memory free on this PC and a machine ready with room: the step goes there (the guide
     `machines`).

Then say the choice, so the person can change it. For each need with a near one you did not take, one
plain sentence among the `assumptions`, with both names and what decided it: "Strix, not ARTEX, tests
the app: you have its code and want a result today, and ARTEX needs a machine you have not added." When
the near one would do too, give it as one of the `alternatives` with its own steps and its trade-off,
so they can switch to it.

When nothing fits a need, not even the nearest entry, name it in `no_entry_fits`: the `need`, `why` the
nearest ones fall short, and the `step` that does it instead (a coding agent such as Claude Code or
Codex, or an agent you propose). A change to code is what a coding agent is for: that is an entry that
fits, not a need without one.
