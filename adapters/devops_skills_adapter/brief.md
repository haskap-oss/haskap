<!-- adapters/devops_skills_adapter/brief.md
Purpose: What Cloud and DevOps Skills' host is told before the task: where its skills are, and
  that it asks the person through Haskap's ask_person tool where a skill asks. {source} is
  filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Cloud and DevOps Skills runs here

Its skills are in `{source}/plugins/<plugin>/skills/<skill>/`, read-only; follow each as it
is written.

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
