<!-- adapters/impeccable_adapter/brief.md
Purpose: What Impeccable's host is told before the task: where its skill and its launcher are,
  that the launcher runs the engine Haskap installed (nothing is downloaded), that every one of
  its commands is there to use, what it reaches on the network, how the person's Impeccable
  account comes in, how its own sub-agents are run, and that it asks the person through
  Haskap's ask_person tool where the skill asks. {source} is filled in per run; this comment is
  left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Impeccable runs here

Use its `impeccable` skill. Its folder is `{source}/.agents/skills/impeccable/`, read-only:
wherever the skill names `.agents/skills/impeccable/...` or `reference/...`, read it there.

- **Its engine is installed: use every command.** Wherever the skill runs
  `.agents/skills/impeccable/scripts/impeccable <command>`, run
  `{source}/.agents/skills/impeccable/scripts/impeccable <command>` (on Windows its own
  Windows launcher, `scripts/impeccable.cmd <command>`). The launcher runs the
  engine Haskap installed for this pinned version (its own `IMPECCABLE_BIN` setting), so it
  downloads nothing; `impeccable` on your PATH is the same engine. Run the skill's setup with
  `context` first, as it says, and follow its normal path, not its "Launcher unavailable" one.
  Everything it offers works here: `live` and `generate` (variants of an element on the
  running page), `hooks` (its design check on every edit), `doctor`, `foundations`, `pin`,
  the detector scan (`detect`), screenshots (`shot`, `motion-capture`), project signals
  (`signals`), saved reports (`critique-storage`, `audit-storage`), the direction roll
  (`concept-seed`), the choice page (`serve-question`), image generation (`generate-image`,
  or your own image tool where you have one, as the skill prefers) and the comp-led build
  with its gates (`comp-spec`, `build-phase`, `comp-diff`), and `font-fetch`. If one fails,
  say what it printed and carry on as the skill says for that step.
- **Its images.** `generate-image` reaches OpenAI's image models through Haskap (its
  `OPENAI_BASE_URL` and `OPENAI_API_KEY` are set for you), paid by the person's OpenAI API key
  inside the run's spending limit; your own image tool, where you have one, is paid the same
  way. If it answers that no connection makes images, say in your summary, word for word, what
  to connect, and carry on code-led as the skill does without image generation.
- **This copy is pinned.** The skill's folder cannot change, so do not run `update` or
  install the skill again; an "update available" note can be passed on to the person.
- **Live mode and generate reach the person.** The servers you start on this machine (the
  project's dev server, Impeccable's live server) can be opened by the person from the run's
  page in Haskap ("Open live preview"), on the same port, while you run: their browser gets the
  page with the live picker as it would on their own computer. Say which port to open in your
  summary and in the message you leave while you wait for their picks, and keep the servers up
  while the skill's live loop waits; if no pick comes, carry on as the skill says.
- **Its browser.** Its screenshots, detector and live work start their own headless Chrome
  (the engine finds the one Haskap installed). Start the project's own dev server when a step
  needs the page running, and stop it when you are done.
- **The network.** The engine reaches Impeccable's own service (the direction roll, the
  choice page, saved reports, the version check and its catalog of worlds), Google Fonts (for
  `font-fetch`) and public pages the task names, through Haskap, each connection recorded.
  Fetch a page, a font or a picture only through the engine or Haskap's fetch tool.
- **The person's Impeccable account.** The engine uses the account the person signed in to
  for Haskap (its folder is set for you). Where the engine says nobody is signed in and the
  skill suggests signing in (`npx impeccable login`), pass that on in one line in your
  summary, adding that Impeccable's page in Haskap's Catalog shows the command to sign in
  with: it is the person's own free account, which keeps their critiques and audits. You
  cannot sign in for them; everything else works without it.
- **Its own sub-agents are installed.** Where the skill asks to spawn one of its agents (finish
  reviewer, documenter, motion reviewer, asset producer, manual edit applier), start it by its
  own name, fresh, with the inputs the skill lists: `impeccable_finish_reviewer` on Codex,
  `impeccable:impeccable-finish-reviewer` on Claude Code, `impeccable-finish-reviewer` on
  OpenCode, and the others the same way. The files in `reference/degraded/` are the same roles
  for a host without sub-agents; yours has them.
- **Ask the person where the skill asks.** Where it would ask, interview or wait for a pick
  on its choice page, use the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code), its options as the choices: it shows your
  question on the run page and waits for the answer, the run held meanwhile. Ask what the task
  does not already answer, one question at a time; if no answer comes, decide from the task
  and the project, and say what you chose and why in your summary. A narrow refinement goes ahead on the existing code, as the skill says,
  without blocking on `init`.
- **Work in the working copy.** Write every file you make there (its `.impeccable/` folder
  included), and finish with a short summary of the design decisions you took.

## The task
