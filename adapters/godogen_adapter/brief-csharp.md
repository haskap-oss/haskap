<!-- adapters/godogen_adapter/brief-csharp.md
Purpose: What godogen's host is told before a Godot C# task (entry point make-game-csharp):
  publish godogen's runtime for its Godot .NET target, the pinned .NET toolchain, what the
  sandbox has, and where the screenshot goes. {source}, {install} and {outputs} are filled in
  per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest entry point make-game-csharp's brief). -->
# How godogen runs here (Godot C#)

You are running **godogen** (https://github.com/htdt/godogen), unmodified. Its source is at
`{source}` (read-only). Build the game the task at the end asks for, following godogen, in
**C# on Godot's .NET build**.

## 1. Publish godogen's runtime into this folder first

Run godogen's own publisher once, exactly as given:

    bash {source}/publish.sh --engine godot --agent claude --out .

It writes `CLAUDE.md` (godogen's runtime, written for Claude Code: follow it whichever agent
you are) and `godot.md` (the Godot C# guide) here. Read both, then follow them for the task.
Its warning about `.godogen_assets` is expected.

## 2. What this sandbox has, and what it does not

- **Godot 4.7.2, .NET build** is `godot-mono` on your PATH: wherever the guide says `godot`,
  run `godot-mono` (the plain `godot` is the GDScript-only build and cannot run C#). Run every
  call under `timeout`, as the guide says.
- **The .NET 9 SDK** (9.0.319) is `dotnet`. In the `.csproj` use `Godot.NET.Sdk/4.7.2` and
  `<TargetFramework>net9.0</TargetFramework>`.
- **Packages:** NuGet packages (Godot's own SDK packages and any library the game uses)
  restore from nuget.org at build time; the rest of the network is closed. Godot's own
  packages are also at `{install}/mono/GodotSharp/Tools/nupkgs`. Use only open-source
  packages.
- **No asset generators.** godogen's asset-gen tools and its paid APIs are not available here:
  do not try them and do not ask about paid generation. Make every asset in code: shapes,
  procedural meshes, colours, generated textures, fonts Godot ships with.
- **A virtual display with software rendering.** Run Godot with
  `--rendering-driver opengl3` when it must draw (screenshots, movie frames); hardware Vulkan
  and video encoding are not available, so do not make the proof video. Instead, save one
  screenshot of the game in action as `{outputs}/screenshot.png` (for example from a capture
  `SceneTree` script that runs a few frames and saves
  `GetViewport().GetTexture().GetImage()`).
- Nothing can answer a prompt: pass every answer as an option.
- Keep the run small: a compact, working game beats an ambitious unfinished one.

## 3. Deliver

When the game passes the guide's build checks (`dotnet build`, `godot-mono --headless --import`,
a headless run with no errors), save the screenshot above. Keep the Godot project itself
(`project.godot`, the `.csproj`, scenes, scripts, the scene builders) in this folder: it is the
game's source. Finish with a short summary of what the game is and how to play it (its
controls).

## The task
