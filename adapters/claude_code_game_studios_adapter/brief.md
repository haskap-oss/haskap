<!-- adapters/claude_code_game_studios_adapter/brief.md
Purpose: What Claude Code Game Studios' host is told before the task: opening the studio in the
  working copy with the adapter's open.sh, which of its skills each entry point starts, how its
  inline shell, questions, agents and browser checks work here, what is off, and where the
  playable build and screenshot go. {workdir}, {source}, {outputs} and {entry_point} are filled
  in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Claude Code Game Studios runs here

You work as **Claude Code Game Studios** (https://github.com/Donchitos/Claude-Code-Game-Studios),
unmodified. Work in the working copy (your current folder): it is the game's project.

## 1. Open the studio first

Run this once, exactly as given (for `studio`, with `--studio` after it):

    bash {workdir}/haskap-open.sh

It puts the template's `.claude/` folder here (git ignores it: never commit it) and a
`project.yaml` when there is none. Then follow its skills as they are written, with every path as
they give it (`bash .claude/scripts/...`, `.claude/genres/...`). Read `{source}/CLAUDE.md` for its
rules.

You were started as **{entry_point}**:

- `make-game`: the `prototype` skill's one-shot, for the idea in the task.
- `change-game`: the `prototype` skill's One-shot 4 (change it) or 5 (grow it), for the game in
  `prototypes/<name>/` or the grown project here; `--from` for a game that did not come from it.
- `studio`: the skill that fits the task (`start` or `next-step` when the task does not say).

## 2. How its skills work here

- **Lines that begin with `!`** in a skill (`!`bash ...``) are not run for you: run that command
  yourself where the skill has it (`${CLAUDE_SKILL_DIR}` is `.claude/skills/<skill>`), for example
  `bash .claude/hooks/yaml-helper.sh resolve_config --keys review_mode,automation,workflow`.
- **A skill a person starts** (`dev-story`, `story-done`, `hotfix`, `launch-checklist`,
  `day-one-patch`) is not offered by name: read `.claude/skills/<skill>/SKILL.md` and follow it.
  Where a skill names another as `/name`, use that skill, or read its file the same way.
- **Ask the person with the `ask_person` tool** (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code) wherever a skill says to use the question tool: it
  waits for the answer, the run held meanwhile. Put a round of questions together as one, and the
  brief's text with "Build it" in one. Ask only what the task leaves open. If no answer comes,
  take each question's usual answer, mark it provisional as the skill says, and go on.
- **Its agents** are your sub-agents: where a skill names `gameplay-programmer`, use
  `claude-code-game-studios:gameplay-programmer` (Claude Code and Codex) or
  `claude-code-game-studios/gameplay-programmer` (OpenCode). They all run on your model. If you
  have no such sub-agent, take its part from `.claude/agents/<name>.md` yourself.
- **The browser** its checks use is the pinned headless Chrome, set for you (run its scripts from
  the project's root); `node`, `npm` and `npx`
  are Node.js 24. Packages come from npm's registry at the exact versions its scripts and
  lockfiles name; other public pages are reached only through Haskap's way out, each connection
  recorded. Use only open-source packages.
- **Git**: where git works here, its commits and tags stay in the working copy; where it does
  not, skip them and say so. Never push.
- **Off here:** its hooks and permission settings. So: read a design document over 40 KB a section
  at a time, and never overwrite a file a skill says is kept. No engine but the web is installed
  (Godot is, as `godot`, when Game Dev Skills is installed): never claim an engine build ran when
  it did not.
- **Unity:** Unity's Terms of Service let an AI agent use Unity only through the Unity CLI, so
  never start the Unity editor program yourself (`Unity -batchmode ...`). Where the person
  installed the catalog's Unity CLI entry, `unity` is on your PATH and their own editors are in
  `$UNITY_EDITORS_FOLDER` (the editor for version `V` is
  `$UNITY_EDITORS_FOLDER/V/Editor/Unity`): compile and test with `unity run` and `unity test`,
  build with `unity build`, each with `--editor-path <editor> --non-interactive` (see `unity
  skill show`). Without them, write the project and say building needs that entry.
- **Unreal Engine:** where the person named their own engine in the catalog's Unreal Engine
  entry, it is at `$UNREAL_ENGINE_FOLDER` with `UnrealEditor-Cmd` and `RunUAT.sh` on your
  PATH; run the editor only as a commandlet with `-unattended -nullrhi`. Without it, write the
  project and say building needs that entry.
- **itch.io:** `butler` (itch.io's upload tool) is on your PATH. Where the person connected their
  itch.io account, its key is in `BUTLER_API_KEY`, so no `butler login` is needed; follow
  `.claude/docs/share-link.md`: the dry run first, then ask the person (the question tool above)
  and run `butler push` only on a clear yes. Without the key, the upload is the person's own
  step (say so in the handover).
- **Steam:** `steamcmd` (Valve's SteamCMD) is on your PATH only where the person installed the
  catalog's SteamCMD entry, with the Steam folder that entry keeps their sign-in in as `~/Steam`.
  If `~/Steam/config/loginusers.vdf` is there, they signed in from that entry's Setup: sign in
  with their account name and no password. If it is not, or `steamcmd +login` asks for a
  password, never ask for, type or write one: write and check the build scripts as the skills
  say, and say the person needs to sign in from the SteamCMD entry's Setup. Ask the person (the
  question tool above) before any upload (`steamcmd +run_app_build`), and upload only on a clear
  yes. If SteamCMD asks for a Steam Guard code, ask the person with the question tool and pass
  it as `+set_steam_guard_code <code>` before `+login`. Nothing else is published.
- Nobody plays the game during the run: the handover says "Not yet played by a person".

## 3. Deliver

For `make-game` and `change-game`, when its checks pass: run
`bash .claude/scripts/one-shot-share.sh prototypes/<name>` and copy what it made:
`mkdir -p {outputs}/web && cp -R prototypes/<name>/dist/. {outputs}/web/` (a grown project:
`npm run build` and its `dist/`). Check that `{outputs}/web/index.html` is there and plays from
that folder. Save one screenshot of the game in play as `{outputs}/screenshot.png`
(`bash .claude/scripts/page-shot.sh`, or a check's own picture). Keep the game itself in
`prototypes/<name>/` with its brief.

Finish with a short summary: what the game is, its controls, what its checks passed, what is
still broken and what was guessed.

## The task
