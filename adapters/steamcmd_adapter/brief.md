<!-- adapters/steamcmd_adapter/brief.md
Purpose: What SteamCMD's host is told before the task: which steamcmd to use, that it is
  signed in with the person's own Steam account (or not), and what an upload does. {install}
  and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# SteamCMD here

The `steam-publish` skill is offered to you. **SteamCMD** is `steamcmd` on your PATH: Valve's
own program, in a folder of its own that it updates itself in (its first run downloads the rest
of it from Valve). Use this `steamcmd`, not a copy in the project's Steamworks SDK
(`tools/ContentBuilder/builder_linux/steamcmd.sh`): only this one is signed in.

- **The person's Steam account**: they signed in to it in their own terminal, Steam Guard
  included, and SteamCMD saved its login token. Sign in with their account name and no password
  (`steamcmd +login <account> ...`); if SteamCMD asks for a password or a Steam Guard code, stop
  and say they need to sign in again from this entry's Setup. Never ask for, type or write a
  password, and never copy `config/config.vdf` anywhere.
- **Check the build scripts first** with the skill's `check_steam_build.py`, read-only.
- **An upload acts in the world**: uploading to a beta branch makes the build available to that
  branch's testers; setting a build live on the default branch reaches every player. Upload only
  what the task asks for, to the branch it names, and leave `setlive` out unless the task says to
  set it live.
- Steamworks partner pages (store, review, pricing) need the person's own browser.

Write what you checked and uploaded (the BuildID SteamCMD printed, the branch) in
`{outputs}/steam-report.md`.

## The task
