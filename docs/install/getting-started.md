# Getting started

This page tells you how to install Haskap, start it and do your first
task. The [README](../../README.md) gives the short version. To install the
desktop app instead of the source checkout, see [desktop-app.md](desktop-app.md).

## Requirements

- Linux on x86-64, kernel 6.12 or later (Landlock ABI 6). ARM64 (aarch64) is
  covered by the pinned downloads but not verified.
- bubblewrap with unprivileged user namespaces allowed.
- Your own user account with sudo (not root), and an internet connection.
- Debian or Ubuntu, for the automatic installation of system packages and
  Google Chrome. On other distributions, `./setup.sh` names the packages to
  install first.
- Incus is optional: only machines need it ([machines.md](../guides/machines.md)).

Installation and operation are verified on Ubuntu 26.04 (x86-64) only. macOS,
Windows, WSL, Nix and Guix, other processor architectures and kernels without
Landlock ABI 6 are not supported. On Ubuntu 24.04, AppArmor blocks the sandbox
until you allow it: see [Troubleshooting](troubleshooting.md#installation).

`./setup.sh check` checks this computer (Linux and its machine, Landlock and
bubblewrap, the system packages, Google Chrome, memory, free disk space,
Incus) without installing anything or asking for sudo.

## Install and start

1. Get the Haskap source: a git clone of the repository, or an unpacked
   release archive.
2. In that folder, run `./setup.sh`.

`./setup.sh` is the only installation step. It does these steps, and each
download is checked against a pinned digest or signature:

1. It checks the computer (Linux, not root, Landlock ABI 6, bubblewrap).
2. It installs missing system packages with apt (`git`, `curl`, `tar`,
   `coreutils`, `iproute2`, `bubblewrap`, `gpgv`, `ca-certificates`) and, where
   apt has it, Incus. sudo asks for your password.
3. It installs the pinned uv, makes `.venv` with Python 3.12, and installs the
   Python packages from `requirements.lock`, each checked against its hash.
4. If the computer's git is older than 2.45.1 (Ubuntu 24.04 has 2.43), it
   installs the build packages with apt and builds git 2.53.0 for Haskap from
   its checked source. A git that is new enough is used as it is.
5. It installs the model clients (Node, Codex, the Kimi Code CLI, Claude Code,
   the GitHub Copilot CLI, the Antigravity CLI), Google Chrome, voice input (the speech engine with
   its lightest model, about 150 MB), the map of your machines and the other tools. Installing them
   signs in to nothing and sends no model request.
6. It starts Haskap in the background on port 8765 (or the port used before)
   and opens it in the browser. Without a browser, it prints the address.

Of the catalog's entries (the open-source projects Haskap plans with), it
installs Medium's ([Install sizes](sizes.md)) and those Haskap's own agents need by default, saying
how many and their total size first (entries already installed are kept; `--required-only` installs none).
`--size light|medium|full` installs exactly one size instead
(`./setup.sh --help` says what each holds). Install other entries from the
Catalog's **Install**, say yes when Haskap asks to install one a plan needs, or
run `./setup.sh install entry:<id>` (`./setup.sh install entries:all` for every
one). Each is checked against its pinned hashes
([Installing entries](../guides/entries.md#installing-entries)).

Run `./setup.sh` again at any time: finished steps are kept, and a part that is
missing or damaged is installed again. Other commands:

```bash
./setup.sh status      # what is installed and set up, and whether Haskap runs
./setup.sh check       # check this computer only; installs nothing
./setup.sh stop        # stop Haskap (runs keep going)
./setup.sh --restart   # after an update: restart Haskap when it is idle
./setup.sh install entry:<id>   # install one catalog entry (entries:all: every one)
./setup.sh --help      # every command and option
```

To run the UI in a terminal instead, run `./setup.sh stop`, then `make ui`.

Haskap keeps all its data (settings, credentials, conversations, runs) in
`haskap-data/` in the checkout. git ignores it: to back it up, copy the whole
checkout folder while Haskap is stopped.

## First use

1. On the page that `./setup.sh` opens, press **Start on this computer**. No
   account, email address or password is needed, and Haskap opens only on
   this computer. You can add sign-in later in **Settings > Access & devices**:
   a Gmail address, a Haskap password and an emailed code
   ([Access](access.md)). Opening Haskap from another device is not ready yet
   ([Remote access](remote.md#https-gateway)).
2. Connect at least one model provider in **Settings > Models**: a
   subscription sign-in, an API key or a local model
   ([Model providers](../models/providers.md)). Connecting sends no model request. A
   paid API is used only within the spending limit you approve
   ([Billing and limits](../models/billing-and-limits.md)).
3. Describe the task in the conversation. Haskap's planner proposes a workflow
   built from catalog entries; each entry runs through its adapter with the
   same controls (sandbox, spending limit, risky-command check, result checks).
   Nothing is pushed to GitHub without your approval
   ([Catalog entries](../guides/entries.md)).

## Try it without keys

Run `make demo-empty`: the real UI with scripted agents and local stand-ins for the
providers and GitHub. No model is called and nothing leaves the computer. It
prints the address, the demo sign-in and where to try each feature.

To see what a catalog entry's jail can reach, and whether Haskap's own checks can be confined here, run `make sandbox-check`.
