# macOS

The Haskap Mac app runs Haskap as a native macOS process. It does not use Docker, Homebrew
or administrator rights, and it starts no virtual machine unless you set up the optional
[Linux VM](#linux-vm-optional). Agent commands and catalog entries run inside a macOS
sandbox. If the sandbox checks fail on your Mac, agent commands stay off and
chat still works.

The Mac app is alpha, like the rest of Haskap.

## Requirements

* macOS 13 or later. This is the minimum set in the app's package configuration.
* Apple's `sandbox-exec` tool at `/usr/bin/sandbox-exec`. It is part of macOS. Haskap
  checks it at startup.
* Apple silicon or Intel. The release build runs on Apple silicon runners. The release
  does not include an Intel download. An Intel Mac can [build its own app](#building-the-app)
  from the source checkout. That build is not part of the release.

Haskap's sandbox checks were measured on macOS 27 on Apple silicon. On other versions,
the app runs the same checks at startup and reports the result.

## Install

1. Download the `.dmg` (or the `.zip`) from [Releases](https://github.com/haskap-oss/haskap/releases).
   The file name has the form `Haskap-<version>-mac-<arch>`.
2. Open the `.dmg` and drag **Haskap OSS** to Applications.
3. Open **Haskap OSS**. The current builds are signed with an ad-hoc signature, not
   with an Apple Developer ID. macOS may refuse to open the app the first time. Then open
   **System Settings > Privacy & Security**, find the message about Haskap OSS, and click
   **Open Anyway**.

The install needs no administrator password. Haskap writes only to your home folder.

On first start, the app starts the local Haskap API. Press **Start on this
Mac** in the page it opens; no account is needed ([Access](access.md)). Connect a model in **Settings, Models**
([Model providers](../models/providers.md)).

## How runs are confined

Each agent command and each catalog entry starts inside a Seatbelt sandbox. The sandbox
profile denies everything that it does not name. Haskap applies the profile with
`sandbox-exec` before the program starts. The program runs as your own user.

* **Files.** A run can read and write only the paths its profile grants. These are its
  workspace and its own folders. Other paths are denied. A folder that is covered and
  read-only is denied outright.
* **Private home and temporary folders.** Each run has its own empty home folder and its
  own temporary folders. They are not shared with other runs.
* **Network.** A run has no network access of its own. The profile allows one outbound
  connection: a port on `127.0.0.1` that Haskap listens on for that run. Haskap forwards
  the connection to the same proxy that Linux runs use. The port is chosen free for each
  run. The profile allows no DNS, no other ports and no local network. A program that
  ignores the proxy settings cannot reach the internet.
* **Other processes.** A run cannot read the arguments, environment or process table of
  other processes. A run cannot call `setsid` or `setpgid`. A program can still start a
  child in a new session or process group with `posix_spawn`, which the sandbox cannot
  refuse. So each run's sandbox profile carries a random mark of its own, which the child
  inherits and cannot remove. Haskap asks macOS which of your processes carry the mark.
  Pausing, resuming or stopping a run reaches all of its processes, including those. When
  a run ends, Haskap kills every process that still carries its mark before it reports the
  run as ended. A process that left the run's process tree cannot use the run's proxy
  port. Haskap refuses its connections.
* **Limits.** macOS has no network namespace. Haskap does not isolate network traffic
  per process on the Mac. Apple has deprecated `sandbox-exec`. Haskap tests it at startup
  and refuses to run without it. It never runs a command without a sandbox.

If one of the checks fails, agent commands stay off on the Mac. Nothing runs without a sandbox:
only the catalog entries the optional [Linux VM](#linux-vm-optional) can hold still run, inside it,
once it is set up.

## What does not run on a Mac

Some catalog entries need a Linux feature that macOS does not have. Haskap does not give
these a weaker form. Natively, each entry that needs one of these is refused on the Mac,
with the reason shown. With the optional [Linux VM](#linux-vm-optional) set up, an entry
that needs a virtual display, Linux containers, commands checked before each one runs, the
public web or interception, or that is built only for Linux, runs in the VM instead. A live
preview, a GPU and a plan's own sign-in stay refused.

* **A virtual display** (Xvfb). It needs XQuartz, and XQuartz needs an administrator to
  install.
* **Linux containers**, a container engine, or a container daemon (Podman). macOS runs
  Linux containers only in a virtual machine. The native sandbox does not use one.
* **A server stack** on Linux container images.
* **A GPU** passed into the sandbox. A sandboxed process gets no GPU device on macOS.
* **Public web pages read by the entry's own tools** (`network.web: public`). These tools
  would need a network namespace to send all traffic through Haskap's checks.
* **Interception.** The entry's tools would send their model calls to Haskap instead of
  the model hosts they use. This needs a network namespace too.
* **Commands checked before each one runs.** Linux checks each command at exec. macOS has
  no way to do this without root.
* **A live preview** and **a login shell** for an entry.
* **Webhooks** an entry runs for your own services to call into (Hermes Agent's webhook
  platforms: BlueBubbles, LINE, Teams, WhatsApp Cloud, SMS, A2A). The Mac sandbox lets a
  program listen on no port that your services could reach, and Haskap does not loosen it for
  this. The run still starts, and says in its record that these webhooks are not carried in
  and so receive nothing; run it on Linux to receive them.
* **Vale's Typst files** and **pandoc's hyphenation and Type 1 fonts** beyond English and
  French: both are configured by a build, which Haskap runs on Linux only. A Mac run says
  which Typst files Vale left unchecked, and what a pandoc PDF of other languages lacks.
* **Source builds.** Haskap does not build packages from source on a Mac, because it has no
  sandbox for the build. An entry that builds from source needs a prebuilt macOS download.
  Nothing is downloaded for a refused entry.

An entry that does not list macOS in its platforms is not offered on the Mac. The app
names the platforms the entry runs on.

**Codex CLI** (the `codex` entry) runs on the Mac as the verified native Codex that
ChatGPT workflows use, in the same sandbox. Install it in **Settings > System > Tools**.
Its commands run without a terminal and without a login shell. These are refused on the
Mac, with the reason shown: a skill pack whose scripts start a nested Codex, an extracted
Codex agent, and Haskap's agents through Codex on a connection that goes through Haskap's
proxy.

## Checks

The app runs the sandbox checks when it starts. You can run them again from the app
with **Backend > Check backend sandbox**.

From a source checkout, the same checks run in a terminal:

```bash
python3 desktop/macos/runtime/launcher.py --doctor
```

The check is read-only. It starts no backend, no agent and no command. It prints a
**READINESS** list. Each row shows `ok`, `missing` or a warning, with an action when one
is needed:

* **Seatbelt.** `sandbox-exec` is present.
* **Same-user controls.** Files, secrets, signals, process groups, network and process
  information are protected from other processes of your user.
* **Process arguments and environment.** Other processes' arguments and environment are
  unreadable. If this row is missing, agent runs stay off on this Mac.
* **Agent execution.** `available` when every control passed. `blocked` otherwise.
* **ChatGPT plan connection.** A warning only. It checks a secure connection to
  `chatgpt.com` from inside the Codex sandbox. If it fails, ChatGPT turns fail to connect.
  It does not turn agent runs on or off.

The check exits with 0 when it runs, whether the result is ready or not. It exits with 2
when it cannot run.

Haskap never needs or asks for administrator rights. The sandbox is the same-user
Seatbelt policy every tool runs under; nothing else can make a missing row pass.

## Where data lives

* **App data:** `~/Library/Application Support/Haskap/backend-data`. The app uses this
  folder for its data.
* **Runtime from a source checkout:** `~/Library/Application Support/Haskap Native`. The
  Python runtime and the pinned source of catalog entries are kept here.

## Uninstall

In the app, choose **Settings > System > Remove Haskap**. Then choose one of:

* **Remove app · keep data.** Removes the app. Your data stays.
* **Remove app and local data.** Removes the app and its data. You must type
  `REMOVE HASKAP DATA` to confirm.

You can also quit Haskap and move **Haskap OSS** to the Trash. This leaves your data in
place.

## Building the app

From a checkout, on a Mac, one command builds the app for that Mac's processor and prints where
the `.dmg` is:

```bash
make dmg
```

It needs Node 22.18 or later, Rust's `cargo` ([rustup.rs](https://rustup.rs)) and Apple's Command
Line Tools (`xcode-select --install`), and stops and says so when one is missing. What else the
build needs it sets up itself: `.venv` with Python 3.12 and the logo renderer the icons are drawn
with (with the uv that `config/toolchains.yaml` pins, each download checked against its hash), and
the build's pinned npm packages (`npm ci`). `desktop/macos/build_dmg.sh --no-install` lists what is
missing and installs nothing. The app you build has no Apple Developer ID, so macOS may refuse to
open it the first time, as with the download.

## Linux VM (optional)

What macOS cannot hold natively can run in a small Linux VM on the Mac (vfkit on Apple's
Virtualization.framework, with Debian 13). It needs no password and installs nothing on the
Mac. It is never started with the app: it starts when a step needs it, stops by itself five
minutes after its last step and when you quit Haskap. Set it up, stop it, remove it, and set
its memory and CPU cores in **Settings > Machines & keys**. Until it is set up, an entry that needs
it says so instead of running. Once it is set up it also runs an entry whose version Haskap has not
checked on macOS yet; without it that entry runs on the Mac as before, and its card says so. [Machines](../guides/machines.md#this-macs-linux-vm) describes what it
pins, how Haskap reaches it, how a step runs there, and what it cannot run.
