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
- Split a step that would take long (roughly half an hour or more) into routes when it falls into
  parts that change different files. Settle what the parts share, such as an interface or a data
  format, in a step before the routes, and say in each part's `does` which files are its own.
- Keep in one route, or in order, what changes the same files or needs what the other makes. A step
  of a few minutes is not worth a route.
- Work that joins the parts up (wiring them together, a test of the whole) is a step after the
  routes, with no `route`.
- A step's `uses` may name steps before the routes and earlier steps of its own route, never one of
  a route beside it.
- Between 2 and 8 routes run beside each other. They may use the same entry, model and
  subscription. Together they stay within the run's one spending limit.
- Each route may run on a machine of its own: give all its steps that `machine` (the guide
  `machines`).

A route inside a route needs your own workflow (`propose_workflow`): a node of type `routes`,
`{"id", "type": "routes", "routes": [{"id", "title", "start": the route's first node, "machine"}]}`.
The routes' own nodes stand in `nodes` beside all others, the last of each with an edge to `"join"`,
and the edges from the `routes` node (completed, failed) say where the run goes once their work is
together.
