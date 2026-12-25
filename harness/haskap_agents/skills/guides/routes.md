<!-- harness/haskap_agents/skills/guides/routes.md
     Purpose: Haskap's guide to the parts of a plan that run at the same time (routes), given to it when
       that job starts.
     Used by: harness.haskap_agents.guides. -->
## Routes: parts that run at the same time

Give each step of such a part the same `route`: a short name for the part, in the person's
language ("Sign-in page"). Neighbouring steps in different routes run at the same time, each route
on its own copy of the project; the steps of one route run in order. Haskap then brings what the
routes made together, and the next step with no `route` goes on from all of it.

- Use routes whenever parts do not wait on each other: a page beside the API behind it,
  documentation beside code, research beside design, two checks of the same work.
- Give every step its `minutes`: how long you expect its work to take. Haskap corrects that by how
  long the person's earlier steps really took, and a plan with a step of half an hour or more is not
  taken: split that step into routes, by the files its parts change. When it cannot be split (its
  parts change the same files, or each needs the one before), say so in its `whole`.
- Settle what the parts share, such as an interface or a data
  format, in a step before the routes, and say in each part's `does` which files are its own.
- Keep in one route, or in order, what changes the same files or needs what the other makes. A step
  of a few minutes is not worth a route.
- Work that joins the parts up (wiring them together, a new test of the whole) is a step after the
  routes, with no `route`. The project's own tests need none: Haskap runs them on the routes' work
  together, and has what one route broke put right.
- A step's `uses` may name steps before the routes and earlier steps of its own route, never one of
  a route beside it.
- Between 2 and 8 routes run beside each other. They may use the same entry, model and
  subscription. Together they stay within the run's one spending limit.
- Each route may run on a machine of its own: give all its steps that `machine` (the guide
  `machines`). When this PC has too little memory for every route at once, Haskap puts those that
  do not fit on the person's other machines and tells you; the person can move them on the card.

### Two agents on one hard step

A step with `race` is tried by two agents at the same time, each on its own copy from the same point.
Haskap runs its checks on both, has a reviewer that is not told who made which compare them, and the
better change goes on; the other is kept, and the person can take it instead.

- Give it when the person asks ("have two agents try the login fix"), or for a step that is really hard
  or easy to get wrong, where a second try is worth it. Few plans need one: it costs about twice as much
  and takes the same time. When you propose it yourself, say in your reply which step, why, and that it
  costs about twice as much for that step, so they can say no.
- `{}`: the step's own agent again, on a model of another family that Haskap picks. Another agent: its
  `entry` and `entry_point`, or `agent`, or `saved_agent`; a `model` only when they name one.
- To turn it off, propose the plan again without it.
- Not on a check, nor on a step that acts outside the project (sends, publishes, buys): both would do it.

A route inside a route needs your own workflow (`propose_workflow`): a node of type `routes`,
`{"id", "type": "routes", "routes": [{"id", "title", "start": the route's first node, "machine"}]}`.
The routes' own nodes stand in `nodes` beside all others, the last of each with an edge to `"join"`,
and the edges from the `routes` node (completed, failed) say where the run goes once their work is
together.
