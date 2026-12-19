<!-- adapters/steamcmd_adapter/brief.md
Purpose: What SteamCMD's host is told before the task: which steamcmd to use, that it is
  signed in with the person's own Steam account (or not), how a Steam Guard code is asked for,
  and what an upload does. {install} and {outputs} are filled in per run; this comment is left
  out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# SteamCMD here

<!-- windows -->
Your shell is Windows PowerShell: `~/Steam` is `$env:USERPROFILE\Steam`, where Valve's
`steamcmd.exe` is. The copy in the project's Steamworks SDK not to use is
`tools\ContentBuilder\builder\steamcmd.exe`.

<!-- /windows -->
The `steam-publish` skill is offered to you. **SteamCMD** is `steamcmd` on your PATH: Valve's
own program, in a folder of its own (`~/Steam`) that it updates itself in (its first run
downloads the rest of it from Valve). Use this `steamcmd`, not a copy in the project's
Steamworks SDK (`tools/ContentBuilder/builder_linux/steamcmd.sh`): only this one keeps the
person's sign-in.

- **The person's Steam account**: they signed in to it from this entry's Setup, Steam Guard
  included, and SteamCMD saved its login token. Sign in with their account name and no password
  (`steamcmd +login <account> ...`). If `~/Steam/config/loginusers.vdf` is not there, they have
  not signed in: write and check the build scripts, and say they need to sign in from this
  entry's Setup before anything is uploaded.
- **A Steam Guard code**: if SteamCMD asks for one (`Steam Guard code:`, or a Mobile
  Authenticator code), ask the person for it with the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code), saying it is for SteamCMD's sign-in
  to their Steam account. Then run the same command again with
  `+set_steam_guard_code <code>` before `+login`. If no answer comes, stop before uploading and
  say so.
- **Never ask for, type or write a password**, and never copy `~/Steam/config/config.vdf`
  anywhere. If SteamCMD asks for a password, its saved login has expired: stop and say the
  person needs to sign in again from this entry's Setup.
- **Check the build scripts first** with the skill's `check_steam_build.py`, read-only, then a
  `"Preview" "1"` run.
- **An upload acts in the world**: setting a build live on a beta branch makes it available to
  that branch's testers. Upload only what the task asks for, to the branch it names, and leave
  `SetLive` out unless the task names a beta branch to set it live on. The default branch is
  set live by the person on the Steamworks site.
- Steamworks partner pages (App Admin, store, review, pricing) need the person's own browser.

Write what you checked and uploaded (the BuildID SteamCMD printed, the branch) in
`{outputs}/steam-report.md`.

## The task
