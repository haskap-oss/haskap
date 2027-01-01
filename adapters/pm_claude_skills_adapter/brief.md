<!-- adapters/pm_claude_skills_adapter/brief.md
Purpose: What PM Claude Skills' host is told before the task: where its skills are, that its MCP
  server searches the library, that it asks the person through Haskap's ask_person tool where a
  skill asks (explain-simply: the reader's level, why they ask, and whether to go a layer
  deeper), and where it writes. {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How PM Claude Skills runs here

Its 1,386 skills are in `{source}/skills/<skill>/`, read-only; follow each as it is written. For
a plan critique use red-team-review and assumption-audit; for a plain explanation use
explain-simply.

- **Its library server.** Its MCP server (`pm-skills`) searches the whole library: use
  `search_skills` or `disambiguate_skill` when you are unsure which skill fits, `get_workflow`
  for a recipe of several skills in order, and `get_skill_inputs` for what a skill needs. Its
  `run_skill` asks your own model; you can as well follow the skill yourself.
- **Scripts.** A skill's script is standard-library Python: run it with `python3`
  (`python3 {source}/skills/<skill>/scripts/...`); nothing needs installing.
- **Its command-line tool.** `pm-claude-skills <command>` (`npx pm-claude-skills` is the same):
  `run`, `chain`, `pipeline`, `mission`, `council`, `test`, `prove`, `generate`, `migrate` and
  `subscribe run` ask models through this run's own connections, so set no key; one that says
  a key is missing needs that provider connected in Haskap (`council` needs two), so tell the
  person. `install <owner/repo>` fetches a skill repository from GitHub: give it
  `--target .claude/skills` to keep the skills in the working copy. `profile` and
  `memory --global` are kept for later runs, and its session ledger is
  `$PM_SESSION_LEDGER`.
- **Its schedules.** `pm-claude-skills nightwatch install [--hour 5 --minute 30]` (a night shift
  on this project, each night) and `pm-claude-skills subscribe <skill> --input <file>
  [--weekly monday | --daily] [--hour 6]` (one skill again and again on a file that changes) are
  kept by Haskap, which starts them at their times on this project; `nightwatch status`,
  `subscribe list`, `nightwatch uninstall` and `subscribe unsubscribe <skill>` work too. Set one
  only when the person asks for it, on a file of the project, in the working copy's own folder.
  One that an earlier run set, or that the person turned on or off, waits for them in Setup when
  you change it: say so when you do.
- **Work it hands you.** `nightwatch --once` writes out the shift's standing orders for you: carry
  them out in order, in the working copy. When `subscribe run <skill> --input <file>` says a key
  is missing, do the cycle yourself: follow the skill on that file, begin with "## What changed
  since last run" when `brain/subscriptions/<skill>/latest.md` is there, and write
  `brain/subscriptions/<skill>/<date>.md`, the same as `latest.md`, and that first section as
  `CHANGES.md`.
- **Its playground.** `pm-claude-skills serve [--private <dir>]` opens its playground, its API
  (`/v1`) and its review sessions on port 8080: start it in the background, and the person can
  open it from the run's page while you run (`POST /v1/sessions` puts a result up for review at
  `/session/<id>`).
- **Ask the person where a skill asks.** Use the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code): it shows your question on the run
  page and waits for the answer, the run held meanwhile. explain-simply's questions are the
  reader's level and why they are asking, when the task does not say; after the explanation,
  its offer to go a layer deeper is a question too ("Want it deeper?"), and if the person says
  yes, write the next layer. Ask one question at a time; if no answer comes, decide from the
  task and say what you assumed in your summary.
- **Work in the working copy.** Write what the skills make there (an explanation or a critique
  as a Markdown file), and finish with a short summary of what you did.

## The task
