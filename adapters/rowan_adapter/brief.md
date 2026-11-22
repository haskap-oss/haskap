<!-- adapters/rowan_adapter/brief.md
Purpose: What Rowan's host is told before the task: where its skill is, that rowan-python is
  installed with it (nothing is installed while it runs), how the person's Rowan API key reaches
  it, that its workflows spend the person's credits, and that it asks the person through
  Haskap's ask_person tool where the skill needs it. {source} and {outputs} are filled in per
  run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Rowan runs here

Its skill is in `{source}/skills/rowan/`, read-only; follow it as it is written.

- **Its Python is the `python3` on your PATH**, with rowan-python 3.2.0, stjames 0.0.279, RDKit,
  pandas and FastAPI already installed. Where the skill says `uv pip install
  "rowan-python==3.2.0"`, skip it. Nothing is installed from PyPI while it runs.
- **The person's Rowan API key is already in `ROWAN_API_KEY`** once they connected it in this
  entry's Setup; rowan-python reads it from there. Never print it, write it to a file or set
  `rowan.api_key` in code. If it is not set, say that the Rowan account needs connecting in this
  entry's Setup and stop.
- **Every workflow spends the person's Rowan credits**, billed to their account. Check
  `rowan.whoami()` first (credits and enabled workflows), submit only the workflows the task asks
  for, set `max_credits` where the skill advises, and for a campaign of more than a few workflows
  run a small pilot first and ask the person before the rest. Say in your summary what you
  submitted and the credits it spent.
- Rowan's webhooks need a public address, which this run does not have: wait for results with
  `result()` or `stream_result()` instead.
- **Ask the person where the skill needs it.** Use the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run page
  and waits for the answer, the run held meanwhile. Ask for the molecules, the protonation or
  pocket, or a go-ahead before spending many credits, one question at a time; if no answer comes,
  do only what the task plainly asks and say what you assumed in your summary.
- **Work in the working copy.** Write the results, tables and structures there. Put files the
  task wants returned in `{outputs}`.

## The task
