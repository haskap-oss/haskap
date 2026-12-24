<!-- harness/haskap_agents/skills/guides/own_workflow.md
     Purpose: Haskap's guide to a workflow of its own for a plan (propose_workflow), given to it when that
       job starts.
     Used by: harness.haskap_agents.guides. -->
## Your own workflow

`propose_workflow` takes the workflow in the `haskap-host/1` format, and `notes`: one or
two sentences on why the steps in order were not enough.

- `{"format": "haskap-host/1", "name", "description", "start", "max_steps",
  "nodes": [...], "edges": [...]}`;
- node types: `entry` (`entry`, `entry_point`, `task`, `inputs`: earlier node ids; with
  `check`, `{"of": [node ids], "fail_at": "error" | "warning" | "note"}`, it runs as a
  check of those nodes' results, or of the working copy when `of` is empty: only an entry
  point whose `acts_as_check` is true; its outcome is passed or failed),
  `agent` (a host agent's turn: `agent` is `claude-code` or `codex`, `task`, optional
  `verdict_file` for a reviewing turn; a turn done by one of the person's saved agents is
  `agent` `claude-code` with `saved_agent`: `{"id", "version", "name"}` as
  `list_saved_agents` gives them, and it must be a step of the plan too), `extracted` (an agent from `list_agents` whose
  `runs_on_host` is yes: `entry`, `agent` (its id), `task`, `inputs`, optional `settings`
  such as `{"step_limit": 30}`), `person` (`question`, `of`: node ids), `check` (Haskap's
  own checks of what nodes made: `of`: node ids, `kinds`, `kill_criteria`; optional
  `measure` to measure a claimed number again with the person's evaluator: `{"of",
  "evaluator": path in the repository, "sha256", "command", "claim": a number or
  {"output", "key" | "pattern"}, "tolerance"}`), `end` (`outcome`: completed, target_unmet
  or external_blocker), `routes` (parts that run at the same time: the guide `routes`);
  an `agent` node can lead a team (the guide `teams`);
- edges: `{"from", "to", "when": [outcomes], "max": n}`. Outcomes: completed, failed,
  stopped, accept, revise, reject, cannot_verify, passed. Every loop needs an edge with a
  `max`. Ids are lower-case letters, digits, `-` and `_`;
- put a `check` node, then a `person` node, before the end when the result is something the
  person keeps. Anything specialist (links, secrets, security, dependencies) is an entry run
  as a check, never a check node's job;
- every entry it uses (a host agent's turn too: `claude-code`, `codex`) must be a step of
  the plan. If it is refused, fix exactly what it says and call it again.
