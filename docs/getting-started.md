# Getting started

This page tells you how to install Haskap, start it and do your first
task. The [README](../README.md) gives the short version.

## Requirements

- Linux on x86_64 or ARM64 (aarch64), kernel 6.12 or later (Landlock ABI 6).
- bubblewrap with unprivileged user namespaces allowed.
- Your own user account with sudo (not root), and an internet connection.
- Debian or Ubuntu, for the automatic installation of system packages and
  Google Chrome. On other distributions, `./setup.sh` names the packages to
  install first.
- A C and C++ compiler (`gcc` and `g++`) and the C headers of Python 3.12, to
  build the CAD tools. `./setup.sh` installs them with apt when they are
  missing.
- About five minutes more on the first run, while setup builds the CAD tools
  from their source.

Installation and operation are verified on Ubuntu 26.04 (x86_64) only. Linux
ARM64 (aarch64) is supported by the pinned downloads but has not been verified.
macOS (except through the Mac app, which runs Haskap in a Linux VM), Windows,
WSL, Nix and Guix, other processor architectures and kernels without Landlock
ABI 6 are not supported. On Ubuntu 24.04, AppArmor blocks the sandbox
until you allow it: see [Troubleshooting](troubleshooting.md#installation).

## Install and start

1. Get the Haskap source: a git clone of the repository, or an unpacked
   release archive.
2. In that folder, run `./setup.sh`.

`./setup.sh` is the only installation step. It does these steps, and each
download is checked against a pinned digest or signature:

1. It checks the computer (Linux x86_64 or ARM64, not root, Landlock ABI 6, bubblewrap).
2. It installs missing system packages with apt (`git`, `curl`, `tar`,
   `coreutils`, `iproute2`, `bubblewrap`, `gpgv`, `ca-certificates`, `gcc`,
   `g++`, and `python3.12-dev` when `.venv` uses the system's Python). sudo asks for your
   password.
3. It installs the pinned uv, makes `.venv` with Python 3.12, and installs the
   Python packages from `requirements.lock`, each checked against its hash.
4. If the computer's git is older than 2.45.1 (Ubuntu 24.04 has 2.43), it
   installs `make`, `libcurl4-gnutls-dev` and `zlib1g-dev` with apt and builds
   git 2.53.0 for Haskap from its checked source, in a minute or two. Haskap
   then uses that git. A git that is new enough is used as it is.
5. It installs the runtimes (Node, Codex, Kimi Code CLI, Claude Code, pnpm),
   Google Chrome, the CAD tools and the document readers (PDF and Excel files,
   for the Documents tools). Installing them signs in to nothing and sends no
   model request. The CAD tools are built from their pinned sources
   into their own folder, which takes a few minutes the first time.
6. It starts Haskap in the background on port 8765 (or the port used before)
   and opens it in the browser. Without a browser, it prints the address.

Of the catalog's entries (the open-source projects Haskap plans with), it installs the most
popular by default, saying how many and their total size first: those with at least 20,000
GitHub stars and the most-starred of each group (entries already installed are kept;
`--required-only` installs none). Install the others from the Catalog's **Install**, say
**Install it** when Haskap asks to install one a plan needs, or run
`./setup.sh install entry:<id>` (`./setup.sh install entries:all` for every one, about 58 GB). Each is checked against its pinned hashes and installed only when
there is room for it ([Installing entries](entries.md#installing-entries)).
`./setup.sh status` shows each part as ready,
missing or broken, and why. When a part is missing or broken, the workflows
that use it say so and do not start: run `./setup.sh` again to repair the
installation. Other workflows are not affected.

Run `./setup.sh` again at any time: finished steps are kept, and an interrupted
run continues where it stopped. Other commands:

```bash
./setup.sh status      # what is installed and set up, and whether Haskap runs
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

1. Become the owner. On the first run, the page that `./setup.sh` opens asks
   for your Gmail address, a Haskap password (at least 12 characters) and a
   Gmail app password. Haskap then emails you a 6-digit code. After that, you
   sign in with your address, your password and a new emailed code
   ([Signing in](access.md)).
2. Connect at least one model provider in **Settings → Models & usage → Model providers**: an
   API key or a subscription sign-in ([Model providers](providers.md)).
   Connecting sends no model request. A paid API is used only within the
   spending limit of the run or conversation
   ([Billing and limits](billing-and-limits.md)).
3. Choose Haskap's model in the model picker under the message box, or an
   agent's model with **Change** in its **View agent** on **Agents and
   workflows** ([Agents](agents.md#agent-profiles)).
4. Connect GitHub or choose a local repository, then describe the change. The
   Haskap writes the task and proposes the task's workflow from the
   **Workflows** page. Review the task and the team, then start the run
   ([Workflows](workflows.md)).
5. When the run is ready, read the **Review** tab, then choose what to do on
   the **Approve** tab: prepare the commit, push it to a branch, or open a
   pull request ([Publishing](workflows.md#publishing)). Publishing needs a
   repository with a GitHub origin. Without one, Approve records your approval,
   publishes nothing and keeps the patch to download.

## Try it without keys

Run `make demo-empty`: the real UI with scripted agents and local stand-ins for the
providers and GitHub. No model is called and nothing leaves the computer. It
prints the address, the demo sign-in and where to try each feature.

To see what an agent inside the sandbox can reach, run `make sandbox-check`.
