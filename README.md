<p align="center">
  <img src="assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  From a conversation to a reviewed change in your repository, on your own computer.
  Builder agents work in copies of the repository, reviewers from another model
  family check each candidate, and nothing is merged unless you approve it.
</p>

<p align="center">
  <img alt="Version 0.6.0-alpha.1" src="https://img.shields.io/badge/version-0.6.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux x86_64 and ARM64" src="https://img.shields.io/badge/platform-Linux%20x86__64%20%7C%20ARM64-5c6670">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-5c6670">
</p>

## What it does

Connect Claude, ChatGPT, Kimi, GLM Coding Plan or the supported paid APIs in
**Settings → Model providers**. **OpenRouter** supplies 11 curated models through
one API key on every desktop backend. Haskap recommends models by role and
availability, keeps manual choices, and preserves spending approvals and
independent reviews. See [provider setup](docs/providers.md#openrouter).

- **Plan with Haskap.** Describe the change in a conversation. The
  Haskap writes a task with acceptance criteria and shows a short proposed
  plan that you start or adjust.
- **Build and research with agents, sandboxed by default.** Workflows for
  implementation, repair, optimization, browser validation, research and
  computational science, with options such as helpers under a lead or tests
  written first. Agents work in confined copies of the repository
  ([Security](docs/security.md)).
- **Your own agents and workflows.** Make agents with the tools you choose,
  with Haskap, from Agents and workflows. Haskap makes the workflow that runs each plan, in the
  same conversation, and checks it before you see it and approve it
  ([Custom agents](docs/agents.md#custom-agents),
  [Custom workflows](docs/workflows.md#custom-workflows),
  [Glossary](docs/glossary.md)).
- **Design a CAD part.** Describe a part or an assembly; a CAD Builder writes
  parametric source, Haskap's CAD check measures it and a CAD Reviewer looks at
  it in 3D ([Design a CAD part](docs/workflows.md#cad-design)). `./setup.sh` installs
  the CAD tools with the rest of Haskap.
- **Review independently of every change.** Reviewers on other model families and
  deterministic checks (tests, scope, protected files, secrets) judge each
  candidate. Haskap adds them to every workflow that makes a change.
- **You decide what reaches Git.** You read the exact change, request changes
  in your own words, and approve each Git step: a local commit, a branch, a
  pull request or a merge.
- **Your providers, your limits.** API keys or subscription sign-ins, with
  request and spending limits that you set. Recommended models follow the
  connections you have and what Haskap learned from its own runs; your own
  choices are kept ([Recommended setup](docs/agents.md#recommended-setup)).
- **Conversations that stay organized.** Conversations are kept between
  sessions and grouped into projects. Haskap can use relevant work
  from other conversations in the same project, and shows which
  ([Project context](docs/workflows.md#project-context)).

## Desktop apps: macOS, Windows and Linux

The latest Mac rebuild uses **Electron with the exact Linux frontend and all
its existing customization**, rather than a separate SwiftUI design. Its local
API runs without a VM. **Native macOS agent execution is still unfinished**;
The experimental port has passed native planner, editor, terminal and cancellation checks; complete app-level build/review validation is still pending. See the [current Mac Electron guide](docs/macos-electron.md)
for installation, testing and the explicit migration limits. The older AppKit/VM
package has been removed; the Electron app is the only Mac build.

The desktop project uses one canonical Haskap interface and backend. Open it from Applications, the Start Menu or a Linux application launcher; no browser tab or copied IP address is needed.

| System | App package | Execution backend |
| --- | --- | --- |
| macOS (Apple Silicon) | Electron Haskap OSS.app with a Dock icon; [install/build guide](docs/macos-electron.md) | Local Python API, no VM; native agent execution only when every same-user macOS isolation check passes at startup |
| Windows | NSIS installer with Start Menu and desktop shortcuts | Checked local Docker Linux engine; its VM resources are managed in Docker/WSL |
| Linux | AppImage or Debian package with application icon | Native x86-64 Linux, subject to the existing kernel and sandbox checks |

The Mac app needs no Homebrew, VM or apt: it carries its own pinned Python 3.12
(python-build-standalone, checked against the publisher's sha256) with the
hash-locked packages, verified file by file when it is packaged and its
interpreter again before every start. On a Mac, uv, Node, Codex and Claude Code
install from their own `darwin-arm64`/`darwin-x64` pins in
`config/toolchains.yaml`, checked against the publishers' digests as on Linux; the
CAD tools and document readers install from their hash-locked macOS wheels.
Google Chrome for the browser roles installs into the toolchains folder from Google's
universal disk image, only after its Developer ID signature (team EQHXZ8M8AV) and
notarization check out; Tectonic (release digest) and Mermaid CLI (npm lockfile) install for
the writing tools, while Graphviz stays off on macOS (no verifiable Mac build). Build it on a Mac with
`npm ci --prefix desktop/electron && CSC_IDENTITY_AUTO_DISCOVERY=false npm run dist:macos --prefix desktop/electron`.

See the [desktop installation and build guide](docs/desktop-app.md) and [current Mac instructions](docs/macos-electron.md). The shared packager under `desktop/electron` builds macOS, Windows and Linux apps from the same frontend; Windows backend pieces live in `desktop/windows`, the Mac runtime in `desktop/native-macos`. The [desktop build workflow](.github/workflows/desktop-build.yml) produces per-OS artifacts from this branch. Source archives below are different from installed desktop apps. A hosted release is available only when an actual release download is linked.

The native macOS workflow port is probe-gated: its local API works without a
VM, and agent commands turn on only when every startup isolation check passes;
until then chat remains available, and no VM or unconfined fallback runs.
Windows keeps its local Docker Linux backend. No runtime starts at
login or merely because the app opens. Builds are development packages without release notarization.
Windows/Linux packages still require their own OS validation.

Desktop controls include New Conversation (⌘N / Ctrl+N) and Settings (⌘, / Ctrl+,)
through native application menus. **Backend → Open workspace in browser** opens the
same workspace in the default browser (its own sign-in); **Copy workspace address**
is beside it, and Settings → System offers the same opening behind a desktop app.
The Mac Electron app closes its owned local
API process on Quit, without touching a retained leftover VM from an earlier build. Its renderer uses the
canonical Haskap interface and all its existing appearance and layout controls.

## Install the desktop app

No clone, no `setup.sh`, no terminal: download the package for your computer from
the repository's **Releases** page (a draft is prepared automatically for every
`v*` tag by `desktop-release.yml`, with per-file sha256 checksums) and open it.

- **macOS** (Apple Silicon): the `.dmg` — drag Haskap OSS into Applications and
  double-click it. The app carries its own pinned, hash-verified Python 3.12
  runtime; first launch asks you to become the owner, entirely inside the app.
  Alpha builds are not notarized yet, so the first launch is blocked with
  "Apple could not verify…". Open **System Settings → Privacy & Security**, click
  **Open Anyway** next to Haskap OSS, and confirm. You only do this once. Quit any
  older Haskap.app before starting it.
- **Windows**: the NSIS `.exe` (x64 or arm64) — Start Menu and desktop shortcuts
  are created for you. Agents run in your local Docker Linux engine.
- **Linux**: the `.deb` (installs the application-menu entry and icon) or the
  `.AppImage` (mark it executable once, then launch).

Build them yourself on each target OS with
`npm ci --prefix desktop/electron && npm run dist:<windows|linux> -- <x64|arm64>`,
or `npm run dist:macos` on a Mac (it builds for that Mac's own architecture).

## Install (source checkout)

You need Linux on x86_64 or ARM64 (aarch64) with kernel 6.12 or later,
bubblewrap, and a user account with sudo. ARM64 support is new and has not
been verified end to end. In the Haskap folder, run:

```bash
./setup.sh
```

It installs what is missing, checks each download, builds the CAD tools (a few
minutes the first time), and starts Haskap in your browser. Run it again at any
time to continue or repair an installation. The full list of requirements and
steps is in [Getting started](docs/getting-started.md).

Setup installs Haskap and the parts it needs: its Python environment, git where
this computer's is too old, the subscription clients (Claude Code, Codex and the
Kimi Code CLI, with the Node they run on), Google Chrome, pnpm, the document readers,
the CAD and writing tools, and tool search's model. Of the catalog's entries (the
open-source projects Haskap plans with; all of them take about 58 GB), it installs
the most popular ones by default, saying how many and their total size first: an
entry with at least 20,000 GitHub stars, and the most-starred of each group
(config/entry-stars.json, written by scripts/entry_stars.py). Entries already
installed are kept. `./setup.sh --required-only` installs none of them, and
`./setup.sh install entries:all` installs every one. Add the others while you use
Haskap:

* **From the Catalog:** a card for an entry that is not installed says so, with
  its size ("Not installed · about 2.1 GB") and **Install**. The install runs in
  the background, one at a time, with its progress on the card; it starts only
  when the computer has room for it.
* **When Haskap asks:** when the plan that works best uses an entry that is not
  installed, Haskap asks in its questions panel ("Godogen isn't installed yet
  (about 2.1 GB). Install it?"). **Install it** installs it, and the plan's Start
  run waits until it is installed; **Plan with what's installed** has Haskap plan
  without it.
* **In a terminal:** `./setup.sh install entry:<id>` installs one entry
  (`harness entries list` names them), and `./setup.sh install entries:all`
  installs every entry not installed yet.

Each way runs the same installer: exactly the pinned version, every download
checked against its pinned hash. Entries already installed stay installed, and
nothing is removed. Removing an entry is not offered yet.

## First start

1. Become the owner: your email address, a Haskap password and an emailed code
   ([Signing in](docs/access.md)).
2. Connect a model provider in **Settings > Model providers**
   ([Model providers](docs/providers.md)).
3. Connect GitHub or choose a local repository, then describe the change.

To try Haskap without keys, run `make demo-empty`: the real UI with scripted
agents and local stand-ins. Other commands: `make ui` runs the UI in a terminal,
and `make sandbox-check` shows what an agent inside the sandbox can reach.

## Preview and customize the interface

Run `python3 scripts/ui_preview.py` and open `http://127.0.0.1:8870` to
explore the real frontend with fictional records. Use `?preview=working`
for the live-agent pipeline or `?preview=review` for a read-only review
example. This preview does not execute agents, connect accounts, or change
repositories. Export a portable copy with
`python3 scripts/ui_preview.py --export preview/Preview-Haskap.html`;
keep its generated `assets/` directory beside the HTML file.

In **Settings → Voice and look**, every theme is a tile drawn in its own style. A theme is a
whole style, not only colors: light and dark colors, a material (Opal glass, Flat, Solid or
Outlined), corners (Sharp, Slight, Rounded or Pill), borders, shadows, fonts and spacing, and a
background. Every theme has a real light and a real dark mode and follows your choice or the
system's. Opal (pearl glass by day, smoky glass by night) and Opal · Ocean are the glass themes;
Graphite, Parchment, Swiss, Terminal, Paper, Poster, Blueprint and Neon are others. The dots under
a tile are its variants: other accents, or a warmer or cooler base. **Create a theme** opens a
pop-up that walks through six pages with a live preview, all by hand; **Describe a theme** opens
a small pop-up of its own where Haskap's own model (the one chosen for Haskap, through Haskap's
model proxy and its spending limit) makes one from a few words, with a background of its own: a
shader written for the description in the theme's colours, checked on your graphics card first
(a compile error goes back to the model to be fixed, up to three tries) and test-rendered. Ask
for just a new background and Haskap makes a background alone, kept in Yours, with your theme
colours unchanged. Send more to change it, then use it or adjust it in Create a theme; nothing
is remembered once the pop-up closes. Your own themes can be edited, duplicated or deleted.
The background is none by default. **Change background** offers six ready-made animations
(Aurora, Silk, Tide, Fog, Clouds and Northern lights), all drawn by WebGL shaders in your theme's
colours, and your own files: a picture,
a video or GIF, or code (an .html or .js file, or a .glsl shader). A shader's settings are colour
pickers and sliders, and **Every setting** opens its code with a live preview. Code runs only in a
sealed frame with no network and no access to Haskap's page or your session; a shader runs only on
the graphics card. Everything you make or upload is listed in **Yours**, kept in this browser, to
use, rename, duplicate, export, import or delete. Nothing is refused for size: a large file or a
heavy background gets a warning. Text stays readable on its own: a veil set from the background's
brightness, stronger behind the conversation, or one you set yourself. A background never reacts
to the mouse, is still when your system asks for reduced motion and stops while the tab is hidden. Every theme shows the same Haskap logo
and uses the fonts bundled with Haskap. Your choices stay local.

The new-conversation screen uses the existing 350 greetings, selected for your
local time and retained while you work. Setup pills show what is complete and
what comes next. Conversation ideas are editable starting points; they never
send a message or overwrite a draft. Established conversations show their own
content, without a welcome greeting.

**Settings → System** runs offline installation checks for files, dependencies
and Linux sandbox capabilities. A passing check does not verify account sign-in,
model availability or a complete agent run. A full test-suite button is available
in a source installation with the optional developer tools and test dependencies;
it uses one worker, requires the existing test read guard and stops after
30 minutes. Live provider tests are disabled. Results survive leaving the page,
but are cleared when the backend restarts.

Developer implementations live in [`dev/`](dev/README.md), separately from the
desktop runtime. Desktop CI publishes an optional DeveloperTools ZIP with a
checksum and manifest. The test suite remains in every runtime; complete source
tests also require the developer tools they exercise. Legacy `scripts/` commands
continue to work in a source checkout. Do not modify a signed app bundle to add
developer tools.

**Removal is direct inside the app on macOS and Linux**: **Settings → System →
Remove Haskap** (or **Backend → Remove Haskap…**) opens an in-app confirmation —
choose *Remove app · keep data*, or type the shown phrase for *Remove app and local
data*. The app stops its backend, quits and removes itself; no helper is downloaded
and no terminal is needed. A receipt with exactly what was removed is written to
your home folder. On Windows, use Windows Settings → Apps → Installed apps (the
registered native uninstaller). A source checkout keeps the included helper:

```sh
python3 desktop/uninstall.py --mode app  # preview app-only removal; keep data
python3 desktop/uninstall.py --mode all  # preview app and standard local data removal
```

Both commands preview their scope; add `--execute` to proceed with interactive
confirmation. Data removal requires an additional typed confirmation. A Linux VM
left by an earlier Haskap build is kept by default; removing a verified stopped VM
is a separate opt-in. Source repositories, custom data
locations, shared Docker data and installed prerequisites are not silently removed.
On Windows use `py` instead of `python3`; the helper guides native Installed Apps
removal. On Linux, supply `--app /path/to/Haskap.AppImage`, or use your package
manager for a `.deb` installation. See the helper's `--help` for exact options.

To move the actual interface, hold an empty part of a movable region for about
550ms, or press **Control+Shift+Space**. Drag the grips to reorder
welcome or run sections. Sidebar and composer placement updates directly as you drag, without drop-zone overlays.
Arrow Up/Down moves a focused section or composer grip; Arrow Left/Right moves
the sidebar. **Done** or Escape finishes. Layout controls live in the workspace,
rather than in a Settings reorder list.

Preferences save in this browser. **Reset appearance** restores the original
visual design and ambient-effect defaults. These settings never change provider
access, agent execution, review evidence, approval or Git permissions. Code and
diffs retain their dedicated monospace font. Reduced motion and transparency
preferences take priority over jiggle, glass and ambient effects.

Frontend checks: `python3 -m unittest discover -s tests/ui_refresh -v`,
`node tests/ui_refresh/check_ui.js`, `node tests/ui_refresh/check_appearance.js`
and `node tests/ui_refresh/check_backdrop.js`.

## Documentation

- [Getting started](docs/getting-started.md)
- [Model providers](docs/providers.md) and [Billing and limits](docs/billing-and-limits.md)
- [Workflows](docs/workflows.md) and [Publishing to Git](docs/workflows.md#publishing)
- [Projects and conversations](docs/workflows.md#projects-and-the-conversation-list)
- [Security](docs/security.md)
- [Compliance](COMPLIANCE.md): licences, how subscriptions are used, and your data
- [Troubleshooting](docs/troubleshooting.md)
- [All documentation](docs/README.md)

## Alpha limitations

- One owner on one Linux computer. Other devices use it through a browser
  ([Remote access](docs/remote.md)).
- Verification with real providers and with GitHub is partial
  ([Support status](docs/capabilities.md#how-far-it-was-verified)).
- Providers' terms on automated use of a subscription differ. Read
  [Provider rules](docs/providers-policy.md) before you use a subscription.
- The security model has limits ([Security](docs/security.md#limitations)).

## Free and non-free

Haskap, and everything in this repository outside `nonfree_upstream/`, is open source.
Catalog entries whose licence is not free (in `nonfree_upstream/`, such as a project for
non-commercial use only) and binary-only programs such as Claude Code are not part of
Haskap. The ones in `nonfree_upstream/` are carried under their own licences, which allow
redistribution; Claude Code is downloaded from its publisher, never carried. Nothing in
Haskap requires any of them. Every entry ships its licence text word for word. The rules
follow Debian's: [Free and non-free entries](docs/entries.md#free-and-non-free-entries).

Licence: Apache-2.0 ([LICENSE](LICENSE)); [third-party notices](THIRD_PARTY_NOTICES.md)
