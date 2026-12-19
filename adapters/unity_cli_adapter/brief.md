<!-- adapters/unity_cli_adapter/brief.md
Purpose: What the Unity CLI's host is told before the task: that Unity is driven only through
  the Unity CLI (Unity's terms for agents), where the person's own editors are, how a project
  is compiled, tested and built here, and what to do when Unity is not set up. {install} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Unity here

The unity-* skills are offered to you. **The Unity CLI** is `unity` on your PATH (Unity's own
program, 1.1.0). Start with `unity skill show`: Unity's own guide to its commands for agents.

<!-- windows -->
- **Your shell is Windows PowerShell**: the editors folder is `$env:UNITY_EDITORS_FOLDER`, and an
  editor's program is `V\Editor\Unity.exe`. There is no `timeout` to put before a command: give a
  long one your own tool's time limit.
<!-- /windows -->
- **Drive Unity only through `unity`.** Unity's Terms of Service let an AI agent use Unity only
  through the Unity command line interface. Never start the editor program yourself (`Unity
  -batchmode ...`, `.../Editor/Unity`), even where a skill shows that command line: do the same
  with the Unity CLI. Compile and run a method with `unity run <project> --editor-path <editor>
  --args "<the editor's arguments>"`, run tests with `unity test <project> --editor-path
  <editor>`, build with `unity build <project> --editor-path <editor> --target <target>`, and
  ask a running editor with `unity status`, `unity command` and `unity recompile`. See
  `unity <command> --help` for each one's options.
- **The person's own editors** are in `$UNITY_EDITORS_FOLDER` (read-only), one folder per
  version: the editor for version `V` is `$UNITY_EDITORS_FOLDER/V/Editor/Unity`, given to the
  Unity CLI as `--editor-path`. Use the version the project's
  `ProjectSettings/ProjectVersion.txt` names. If `UNITY_EDITORS_FOLDER` is not set, the person
  has not named their editors folder: write the code and say that compiling and building need
  the folder named in the Unity CLI entry's Setup. Never install an editor (`unity install`)
  unless the task asks for it.
- **The person's Unity licence**: they signed in from the Unity CLI entry's Setup. If `unity
  auth status` or the editor's log says there is no licence, stop running Unity and say they
  need to sign in there. Never ask for, type or write a password, secret key or serial.
- Run every Unity CLI call that starts an editor with `--non-interactive` and under `timeout`
  (a first import of a project can take many minutes). The editor writes its log where
  `--log-file` says; read it for compile errors.
- Packages come from Unity's Package Manager registry through Haskap's one way out; every
  connection is recorded.
- Put builds and the reports the task asks for in `{outputs}`; the project stays in this
  folder.

## The task
