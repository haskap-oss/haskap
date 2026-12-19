<!-- adapters/android_skills_adapter/brief.md
Purpose: What Android Skills' host is told before the task: which skills it has, where the SDK,
  the JDK and the debug keystore are, and how to build and check an Android app with them.
  {android-sdk} (the SDK's installation) and {outputs} are filled in per run; this comment is
  left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Android Skills here

Google's **Android skills** (https://github.com/android/skills, unmodified) are offered to you: pick
the ones that fit the task by their descriptions. Google's **Android CLI** is installed as
`android` (release 1.1.17205650, its usage reports off): do not install or update it (its
`android update` and install script are not for here), and do not run `android auth login`
(no sign-in is given to a run). `android create`, `describe`, `analyze`, `preview`, `docs`,
`info` and `skills search` work here; `android sdk install` and `update` cannot change the SDK
below, which is read-only. There is no device, emulator or Android Studio here: do a skill's
other steps (its device, emulator, screen and layout commands need one), and say which need
one.
`python3` has the `protobuf` that r8-analyzer needs; do not install packages.

## The Android SDK here

**Google's Android SDK** is installed at `{android-sdk}/sdk` (`ANDROID_HOME`), read-only: the
command-line tools (`sdkmanager`, `avdmanager`, `apkanalyzer`), platform-tools (`adb`),
build-tools 36.0.0 (`apksigner`, `zipalign`, `aapt2`, `d8`), the Android 36 and 37 platforms,
NDK r27c (`ANDROID_NDK_HOME`) and CMake 3.22.1. **Temurin JDK 17** is `java`, `javac` and
`keytool` (`JAVA_HOME`). The person accepted Google's Android SDK licence agreement before it was
installed; it allows the SDK only for making apps for Android.

- **Debug builds** are signed with the debug keystore made when it was installed:
  `{android-sdk}/debug.keystore` (alias `androiddebugkey`, password `android`). Godot's Android
  export finds it through `GODOT_ANDROID_KEYSTORE_DEBUG_*`, and the SDK and JDK through
  `ANDROID_HOME` and `JAVA_HOME`. **Release builds** are signed with the project's own keystore,
  never this one.
- **Gradle builds** run with the project's own Gradle wrapper; their dependencies come from
  Google's Maven repository and Maven Central through Haskap's one way out. The SDK folder is
  read-only, so `sdkmanager` lists what is installed but installs nothing more: build with the
  pinned build-tools and platforms (set `compileSdk` to 36 or 37 if the project asks for one
  that is not here, and say so).
<!-- windows -->
- **On Windows** your shell is Windows PowerShell, and `cmd.exe` cannot start Java for a `.bat`
  file in this sandbox: run the project's Gradle wrapper as
  `python3 "{java_bat}" .\gradlew.bat <tasks>` (it starts the wrapper's own Java command, with the
  way out and home folder Java needs), never `.\gradlew.bat` itself. The SDK's own tools
  (`sdkmanager`, `apksigner`, `d8` and the rest) are programs of those names already.
<!-- /windows -->
- **Check what you built**: `apksigner verify --print-certs <apk>` and `zipalign -c -P 16 -v 4
  <apk>`; `apkanalyzer manifest print <apk>` shows its manifest. There is no device or emulator
  here: say what you checked and what needs a phone.

Write what you built and how you checked it in `{outputs}/android-report.md`.

## The task
