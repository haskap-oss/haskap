<!-- adapters/devops_skills_adapter/brief.md
Purpose: What Cloud and DevOps Skills' host is told before the task: where its skills, agents and
  commands are, how plugin-eval and its two policy plugins work here, and that it asks the
  person through Haskap's ask_person tool where a skill asks. {source} is filled in per run;
  this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Cloud and DevOps Skills runs here

Its skills are in `{source}/plugins/<plugin>/skills/<skill>/`, read-only; follow each as it
is written. Each of its 91 plugins is here whole:

- **Its agents** (`{source}/plugins/<plugin>/agents/`) are yours to start as sub-agents, as
  `<plugin>:<agent>` (on OpenCode `<plugin>/<agent>`). Use one where a skill or command names it,
  or where its description fits a part of the task.
- **Its commands** are in `{source}/plugins/<plugin>/commands/`. A task that begins with
  `/<plugin>:<command>` is that command's own text, below; when the person names a command
  elsewhere in the task, read its file and follow it. Where a command says to wait for the
  person, ask with `ask_person`.
- **plugin-eval**: run `plugin-eval score|certify|compare ...` (or `uv run plugin-eval ...`) from
  anywhere. Its deeper levels ask Anthropic's models, on this run's spending limit.
- **protect-mcp and review-agent-governance** check each tool call against the project's Cedar
  policy (`protect.cedar`, `review-governance.cedar`) and sign a receipt of it with the project's
  key, from the next run after the project holds that file. `npx protect-mcp@0.32.4` and
  `npx @veritasacta/verify@0.11.1` are here; other npm packages are not. Never weaken or delete a
  project's policy to get past it: say what it refused.

- **Ask the person where a skill asks.** Use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page and
  waits for the answer, the run held meanwhile. Where a skill asks about the target (the
  cloud, the cluster, the environments, the CI system, the conventions to keep), put that
  question to the person, with the options it names as the choices. Ask what the task and the
  project do not already answer, one question at a time; if no answer comes, decide from the
  task and say what you assumed in your summary.
- **Work in the working copy.** Write the manifests, charts, modules, pipelines and runbooks
  there, and finish with a short summary of what you wrote and every assumption you made.

## The task
