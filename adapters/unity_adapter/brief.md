<!-- adapters/unity_adapter/brief.md
Purpose: What Unity's host is told before the task: the Unity editor this sandbox gives it, its
  build support, the person's licence, and how the unity-* skills' editor commands run here.
  {install} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Unity here

The unity-* skills are offered to you; pick the ones that fit the task by their descriptions.
**Unity 6000.3.29f1** (Unity 6.3 LTS, the version the skills target) is `Unity` on your PATH,
with its build support for Linux (Mono and IL2CPP, Dedicated Server), Windows, macOS, Web,
Android (with its own JDK, SDK and NDK), iOS and visionOS. It runs on the person's own Unity
licence, which they activated themselves; the person was asked before this run whether their
Unity plan covers the work.

1. **Run the editor in batch mode only**, under `timeout`, with its log on your terminal:
   `timeout 1800 Unity -batchmode -nographics -quit -projectPath . -logFile - ...`
   (add `-executeMethod <Class.Method>` for a build script, or `-runTests -testPlatform
   EditMode -testResults {outputs}/tests.xml` for tests; leave out `-quit` with `-runTests`).
2. **If the log says no valid licence was found**, stop and say so in your report: the person
   activates their licence in Unity Hub from this entry's page. Do not try to sign in yourself.
3. **Builds go to the folder the task names**, or `{outputs}/builds/<platform>/`. An Android
   build uses the editor's own JDK, SDK and NDK; do not download others.
4. **Packages** the project names come from Unity's registry through Haskap's one way out; the
   first open of a project resolves them, so allow it time.

Do not change the editor or its folders; write only in the working copy and `{outputs}`.

## The task
