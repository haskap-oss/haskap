<!-- adapters/unreal_engine_adapter/brief.md
Purpose: What the Unreal Engine entry's host is told before the task: where the person's own
  engine is, which of its programs are on the PATH, how its commands run here, and what to do
  when it is not set up. {install} and {outputs} are filled in per run; this comment is left
  out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Unreal Engine here

The unreal-* skills are offered to you, with the person's own **Unreal Engine** at
`$UNREAL_ENGINE_FOLDER` (read-only; its own `Engine/Saved`, `Engine/Intermediate` and
`Engine/DerivedDataCache` writable where it has them). Its programs are on your PATH:
`UnrealEditor-Cmd` and `UnrealEditor` (Engine/Binaries/Linux) and `RunUAT.sh`
(Engine/Build/BatchFiles; where a skill says `RunUAT`, run `RunUAT.sh`). On Windows they are
`UnrealEditor-Cmd.exe` and `UnrealEditor.exe` (Engine/Binaries/Win64) and `RunUAT.bat`, a
batch file: run it as `cmd /c RunUAT.bat ...`, and build with `Engine\Build\BatchFiles\Build.bat`
the same way.

- If `UNREAL_ENGINE_FOLDER` is not set, the person has not named their engine's folder: write
  the C++ and the project files and say that building and checking need the folder named in the
  Unreal Engine entry's Setup.
- Run the editor only as a commandlet with `-unattended -nullrhi` (no display here), and every
  call under `timeout`: a first build of a project's C++ or a first cook can take a long time.
  Build the project's C++ with `RunUAT.sh BuildCookRun -build -noP4 ...` or the engine's
  `Engine/Build/BatchFiles/Linux/Build.sh`.
- Package for **Linux** (`-platform=Linux`; on Windows **Win64**, `-platform=Win64`) unless the
  task names another platform and the engine has its SDK.
- The engine and Epic's content are Epic's under its Unreal Engine EULA: never copy the
  engine's files into the project or the outputs, beyond what a packaged build carries.
- Put packaged builds and the reports the task asks for in `{outputs}`; the project stays in
  this folder.

## The task
