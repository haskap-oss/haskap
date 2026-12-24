<!-- harness/haskap_agents/skills/guides/teams.md
     Purpose: Haskap's guide to a step whose agent leads other steps as its team, given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Teams: an agent that leads other steps

A step's agent can lead a team. It works in the project itself, and while it works it starts the
members with a task, waits for them, looks at what they made and brings their changes in, as often as
it needs. You stay above it: you see each member as it ends, and can leave the leader a note.

In `propose_task`, a leader is an ordinary step, and the steps it leads come right after it, each with
`led_by`: the leader's number. `route` names the member ("Database"); steps with the same name are one
member's, in order.

- Use a team when the person asks for one ("have Claude Code run these"), or when who has to do what
  only shows as the work goes: a large change whose parts are found on the way, work that is built,
  tried and sent back several times. When you know the parts now, use routes: they cost less, because
  nobody has to lead them.
- A leader is one of the person's saved agents with Edit files (`saved_agent`) or a host agent:
  `claude-code`, `codex`, `opencode`, `gemini-cli`, `copilot-cli`, `qwen-code`, `kimi-cli`, `roo-cli`.
  Its `does` says what the whole must become and what each member is there for; it words each task.
- Pick each member for what its project is best at, 1 to 8 of them. A member's `does` says what it is
  for in general. It is given nothing from the leader but the task, and takes (`uses`) only steps
  before the leader and earlier steps of its own.
- The leader works on this PC. A member may run on a machine of its own.
- A leader spends its own requests beside its team's, all within the run's one limit. Its `minutes`
  are for the whole of it, its team's work included.
- What was brought in is judged after the leader's step, by you, Haskap's checks and the person.

In your own workflow (`propose_workflow`), an `agent` node leads with `"team": [{"id", "title",
"start": the member's first node, "machine"}]`. The members' nodes stand in `nodes` beside all others,
the last of each with an edge to `"join"`. There a member may hold routes, or lead a team itself, three
deep at most.
