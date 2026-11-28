# TO-DO

What is left before every catalog entry works on Haskap exactly as it does without it, on
every connection and every compute. Listed by priority: finish Haskap's features on Linux
first (sections 0 to 4), then native macOS and Windows support (section 5). Each item says
what is missing, why it is not done yet, and what finishing it needs. `audit.md` holds the
full record behind each one (search for the entry's name); size marks are the audit's: (S)
small, (M) medium, (L) large.

Last full run 2026-11-27: the whole suite passed (`scripts/run_tests.py`: 19349 passed, 0
failed), `tests/entries/test_contract.py` had no exceptions left, and every entry's upstream
tree matched its pin. Commit 33091e24 (one Setup per entry, Ubuntu package addresses) passed
its own tests but came after that run.

## 0. Open now

- [ ] **Run the whole suite** (S): `scripts/run_tests.py`, to confirm it still passes after
      commit 33091e24.
- [ ] **Real installs of entries with Ubuntu packages** (S): godogen, gamedev-skills and
      scientific-skills pin Ubuntu packages whose download addresses moved (archive.ubuntu.com
      drops old versions, so they now come from launchpadlibrarian.net and
      snapshot.ubuntu.com). Their real install has not run from the new addresses: install
      each (`./setup.sh install entry:<id>`) and run the tests that skip while it is not
      installed. Launchpad sometimes answers 502/503 for a while; trying again later works.
      Tried 2026-11-28 in a fresh Ubuntu 24.04 container in the cloud: the Launchpad files
      download and match their sha256, and the tests that run without an install pass, but
      each install stopped on a download the cloud's network refuses (GitHub source archives
      for godogen and scientific-skills, go.dev for gamedev-skills). Run them on a computer
      with open network.
- [ ] **Real installs of non-free entries** (S): Unity CLI, Unreal Engine, MotherDuck,
      opengrep-rules and Paper2All install only after their terms are accepted on the entry's
      catalog page (`#catalog/<id>`); Haskap never accepts terms for anyone. None has had a
      real install and test run since its terms step was added: accept, install, and run its
      tests.
- [x] **One Setup layout for every entry** (M), done 2026-11-28: every entry's page has its
      Setup, installed or not (`drawEntrySetup` in `harness/ui/page/entry_setup.js`), in five
      groups in one order, each left out when empty except Storage: Before it can run (the
      needs its card's badge comes from, each once with its action; the "Needs from you" box is
      gone), Optional features (optional downloads, "Works best with" and companions, optional
      accounts, Python extras by what each adds and grouped), Runs by itself (services, scheduled
      jobs; not "Runs on", which the catalog never says), Usage and billing (requests per run,
      moved from the facts; pictures; paid features) and Storage (size, what it keeps, packages,
      cache). Decided: connecting one of Hermes Agent's messaging accounts does not install its
      Python extra; the account's row offers it with Add once connected (an install stays the
      person's choice).

## 1. Code work that can be done now

### Orchestrators' agents (Bernstein, Ralph, Spec Kit, Gas City, AI-Scientist-v3)

- [x] **Copilot CLI in an orchestrator: plugins** (M), done 2026-11-28: each marketplace the
      working copy names is pinned and fetched before the orchestrator starts (outside its
      jail, the entry's pinning and tree sha256 rules), and each session's plugins are given
      by --plugin-dir as Haskap's sealed copy, rewritten outside the jail (hooks by the checked
      shell, servers by the checked server). One of a marketplace the working copy did not
      name as the run started is named.
- [ ] **Copilot CLI in an orchestrator: project language servers** (M), blocked upstream: the
      lsp tool stays off, named. No file can be bound over another inside the orchestrator's
      jail (Landlock forbids mounts there), and the pinned Copilot CLI 1.0.112 reads only
      `.github/lsp.json` (checked in its binary: no option or variable points it at another
      file), so the project's raw file would be read. Disabling its servers by name would not
      hold: a session can add one between Haskap's read and Copilot CLI's. Revisit when Copilot
      CLI takes a project LSP configuration path, or when hosted sessions get a jail of their
      own (where the standalone entry's bind works).
- [x] **OpenCode in an orchestrator on a machine** (S), done 2026-11-28: a hosted session's
      plugins and plugin packages are given on a machine too. What a machine run brings back
      leaves out each place the jail binds read-only over one it writes (`remote._map_mounts`
      "covered"), so Haskap's configuration folder's links to /proc/self/cwd are never brought
      back; absolute links in what comes back stay refused. Real-machine run not done (tested
      in pieces: the mounts, the fetch and the mirror).
- [ ] **OpenCode's plugin packages, what stays named** (S): their folders are the run's to
      write (an installed folder cannot be made read-only once the jail has started: the run
      could undo a chmod, and a bind cannot be added inside the jail; each load is checked
      again instead), and Haskap's preload is loaded by `BUN_INSPECT_PRELOAD`, Bun's
      undocumented variable (the pinned compiled OpenCode has its own bunfig and `BUN_OPTIONS`
      off, so no documented way reaches it). A package by http, or by ssh or git:// on a host
      other than github.com, gitlab.com and bitbucket.org, is named (those three are fetched
      over https instead).
- [x] **pi in an orchestrator** (S), done 2026-11-28: a package entry with filters is given file
      by file, exactly the files its filters leave (`-e`, `--skill`, `--prompt-template`,
      `--theme`), computed by Haskap with pi's own matching rules (injail/pi_filter.py; pi has no
      setting for another settings file, and its agent folder is the orchestrator's, shared by
      its sessions). Still named: a filter with brace, bracket or extglob patterns, a manifest
      glob entry, or an ignore file in a folder pi would read it from.
- [x] **Copilot CLI's session home** (S), done 2026-11-28: a hosted session's own Copilot home
      is written by Haskap outside the jail, into a folder the jail sees read-only
      (`harness/entries/copilot_sessions.py`, over the skill service's socket), so no other
      session's agent can change it before Copilot CLI reads it. Was: written by the session's
      start step inside the jail, where every program is the same user. On a machine, which
      Haskap cannot write into, the session's hooks, repository settings and plugins are not
      given, named (section 2).

### Installs

- [x] **Pin installs by content, not by address** (M), done 2026-11-28: a download's `url` is left
      out of the pin when its `sha256` (or a Hub file's object id) is there (`install._by_content`).
      Every installed entry reinstalls once after this change. Was: an installation's folder name and marker
      (`install.lock_sha256`) cover each download's URL as well as its sha256, so moving a file
      to another address forces every entry that pins it to install again, though its bytes are
      the same (seen when Ubuntu's archive.ubuntu.com and ports.ubuntu.com URLs, which break when
      Ubuntu supersedes a package, were moved to Launchpad's librarian and snapshot.ubuntu.com:
      ten entries had to reinstall). Leave URLs out of the pin, keeping sha256 and size; doing
      so changes every pin once, so every installed entry reinstalls once.

### Agents' own project configuration

- [ ] **Copilot CLI** (S), kept on purpose: a plugin's copy is read-only, where upstream's
      install folder is writable (its data folder, `plugin-data`, is writable). A writable copy
      would let a session change a file of it that starts programs before Copilot CLI next
      reads it, and the pinned binary reloads language server configuration from disk
      (`/lsp reload`, its file watcher), so not every load could be kept checked. Revisit if
      Copilot CLI reads a plugin's configuration only once, at start.
- [ ] **OpenCode** (S): plugin packages by ssh, `git://` or http are named, not given; installed
      package folders are the run's to write (each load is checked again instead); its plugins'
      checks rely on `BUN_INSPECT_PRELOAD`, Bun's undocumented variable (pinned by a jailed test).
- [ ] **Claude Code** (S): a project's commands and skills appear as `/project:<name>`; no flag
      of the pinned Claude Code gives them without the plugin's prefix (upstream's limit:
      revisit when Claude Code changes).

## 2. Remote machines, including rented ones

Today a step can run on any Linux machine the person can log in to over SSH, or one they are
creating (a cloud-init snippet for its user-data): Haskap sets Incus up there (pinned Ansible,
`adapters/_shared/machines/prepare_incus.sh`) and runs each step in an unprivileged Incus
container of its own. A machine can also be added without Incus (`harness machines add
--without-incus`, or "Computer over SSH, without Incus" on the Machines page:
`harness/machines/ssh_machine.py`): Haskap sets up bubblewrap and an unprivileged
`haskap-steps` user with lingering there (`adapters/_shared/machines/prepare_ssh.sh`), probes it
as that user, and runs each step in its bubblewrap sandbox as on this PC. Haskap never calls a
cloud provider and never holds a cloud sign-in or key; the person rents or creates the machine.
Machine runs are tested through LocalTransport
(the same pipeline on this computer) and on a real QEMU/KVM Debian 13 VM over SSH
(`tests/machines/test_real_vm.py`, opt-in with `HASKAP_REAL_VM=1`), never on a real Incus
server or a rented machine.

- [ ] **A real Incus server** (M): Haskap's own machine path (`harness/machines/placement.py`,
      `IncusTransport`) has never run against a real Incus: the setup script, the `haskap-base`
      image (now rebuilt when its package list changes), a step in an instance, Gas City, live
      previews and ZAP's proxy through the tunnel with a real browser.
- [ ] **Rented machines from third-party providers** (M): add and run on a rented VM or bare
      metal machine (Lambda, Hetzner, DigitalOcean, AWS, GCP, Azure, OVH): anything with root,
      systemd and Debian 13 or Ubuntu 24.04 or later (older Ubuntu takes Incus from Zabbly's
      repository) should work as "a machine you can log in to". Unprivileged containers need no
      nested virtualization. To do: run it on at least one of them, write a short guide per
      provider kind (its image, its SSH user, its user-data field), and say plainly which kinds
      cannot work (below).
- [ ] **GPU machines** (M): a rented NVIDIA machine (Lambda's GPU instances, a cloud's GPU VMs)
      giving its GPU to a step's Incus container. Done in code, offline: the machine setup
      (`prepare_incus.sh`) installs NVIDIA's container toolkit from NVIDIA's apt repository only
      when the host has an NVIDIA GPU and driver (`nvidia-smi` or `/proc/driver/nvidia`), its
      signing key checked against a pinned fingerprint and the packages pinned by version
      (`config/toolchains.yaml` `incus: nvidia_toolkit:`); the join file and a machine check say
      whether it is there (`nvidia_runtime`); and an instance that asks for a GPU on such a
      machine gets `nvidia.runtime=true` and the NVIDIA card (`vendorid=10de`). Hosts without a
      GPU are untouched. The key's fingerprint and the version (1.20.2-1, amd64 and arm64) were
      read from NVIDIA's published repository on 2026-11-28. Still needed: a real run on a
      rented NVIDIA machine, to see that the restricted project accepts `nvidia.runtime` and
      that a CUDA program runs in the container. Doing this also opens
      section 3's GPU checks on a rented machine.
- [ ] **Container-style GPU rentals** (L): RunPod pods, Vast.ai, Modal and similar give a Docker
      container, not a machine: no systemd, so no Incus, and bubblewrap's user namespaces are
      usually refused there. They are not supported, and the machine setup says so: every kind
      of machine refuses one whose systemd did not boot it, before anything is installed, and a
      machine without Incus is also refused when bubblewrap cannot start a sandbox there or no
      memory limit can be set, each naming why (`ssh_machine.problem`); the Machines page and
      `harness machines add --help` say it too. Left: a sandbox that works inside such a
      container, if one can (never by loosening the sandbox), and seeing the refusal on a real
      RunPod pod or Vast.ai instance (tested only with fakes and in Haskap's own test container).
- [ ] **A machine reached by SSH alone, without Incus, on a real machine** (S): the machine kind
      is in (`harness/machines/ssh_machine.py`: its setup, its probe, its host key pinned from the
      person's known-hosts file, its own `SSHTransport`, placement, check and removal; tested
      with fakes in `tests/machines/test_ssh_machine.py`). Never run for real: add a rented VM
      (or the real-VM test's Debian 13 VM, with a key in an SSH agent) with `harness machines add
      --without-incus`, which runs the playbook and `prepare_ssh.sh` there, then run a step on
      it. The real-VM test still uses its own test transport. Not given on such a machine: a
      measurement (it runs in an Incus instance) and a paused step's snapshot; a new machine's
      cloud-init snippet is for Incus only.
- [ ] **A hosted Copilot CLI session's home and plugins on a machine** (S): an orchestrator's
      Copilot CLI session on a machine gets its folder's MCP servers but not its hooks,
      repository settings or plugins, named. Haskap writes those outside the jail into a folder
      the jail sees read-only (`harness/entries/copilot_sessions.py`), and on a machine it has no
      such folder. Doing it would need the same service, writing a folder the step's container
      sees read-only, inside the machine.
- [ ] **A local VM on a Linux PC** (M): the Mac has its own Linux VM; a Linux PC has none, so a
      step in a VM of its own on this computer (for a kernel or distribution an entry needs)
      means setting one up by hand as the tests do.

## 3. Checks on hardware this computer does not have

Built, pinned and tested as far as this computer allows; never run for real. A rented machine
(section 2) can do each.

### An NVIDIA GPU

- [ ] **godogen's local generators** (L): a real run of `gen3d` (TRELLIS.2), `gen-moves`
      (Kimodo), `qwen-image` and `qwen-tts`, Kimodo's basic move-set bake and its text encoder
      setup. Their CUDA environments build and import here; the kernels never ran. Blackwell
      cards (sm_120) are not built for, as upstream's README says (S).
- [ ] **DiffDock's ESMFold path** in Scientific Skills (L): a real fold. OpenFold's CUDA
      extension compiles on the pinned CUDA 11.7 toolchain and everything imports.
- [ ] **Paper2Video** in Paper2All (L): untested end to end (its cursor step hard-codes
      `device="cuda"`). Its talking head (`pipeline.py` with Hallo2) is not wired: it needs an
      environment of its own (PyTorch 2.2.2 for CUDA 11.8), its weights and a 48 GB GPU.
- [ ] **Kokoro TTS, Docling and AIDE on the GPU** (L each): their CUDA layers install only on a
      computer with an NVIDIA GPU and fall back to the CPU here; a real CUDA run is unchecked.

### A real arm64 Linux computer

Each is built from pinned parts and checked under arm64 emulation only (S each):

- [ ] VideoLingo (its sphn built from source), Penpot and Strix: Haskap's own install and a
      real run.
- [ ] MLT: the arm64 image Haskap assembles from Debian's packages, run for real.
- [ ] Android SDK and Android Skills: Google's x86-64 tools through the pinned qemu-x86_64.

## 4. Live checks on the person's own accounts

Each works against stand-ins in its tests; only a real sign-in can settle it.

- [ ] **Claude Code on a remote machine on the Claude plan** (S): relayed through Haskap's proxy
      here (the sign-in never leaves this computer). Not yet run against Anthropic's real
      service; doing so uses a little plan usage.
- [ ] **Codex Security Cloud** (M): whether chatgpt.com accepts Haskap's ChatGPT sign-in token
      for its Cloud API and its findings connector, and the real connector's tool list.
- [ ] **Stable Audio 3** in godogen (M): the gated download with a real Hugging Face token.
- [ ] **Unity and Unreal** (S): a real serial activation (to confirm where Unity's licence file
      is written), and a real Unity or Unreal project build.

## 5. Native macOS and Windows support

Only once Haskap's features are final on Linux (sections 1 to 4). Linux is the only target
until then.

### macOS (L)

Haskap runs on a Mac today partly: some entries natively (Seatbelt sandbox), the rest in the
Mac's own Linux VM (`harness/machines/local_vm.py`, vfkit, arm64), none of it run here. To do:

- [ ] Native macOS support for every entry that can run natively, and the Mac's Linux VM for
      the rest, tested on a real Mac.
- [x] The Mac's Linux VM: the Claude plan's own client is relayed there as on a machine (its
      sign-in stays on the Mac), and a live preview or exposed port (ZAP's proxy) is served on
      the Mac through the bridge's way home over the VM's SSH session. Tested with stand-ins;
      a real run is part of the real-Mac test above. Other plans' sign-ins in a sandbox and
      agents in jails of their own are still refused there.
- [ ] Per entry on macOS, each done as far as it can be without a Mac (a Mac still has to run
      them):
  - rea: Node 22.23.4 pinned for all four platforms (it was linux-x64's only) and the Macs
    listed; a real `npm ci` and `npm run compile` on a Mac, and a run, are not done.
  - gpt-researcher: Linux only (also in the Mac's VM): its sgmllib3k, langdetect and docopt
    are published only as source and Haskap builds nothing from source on a Mac. Needs a
    sandbox for builds on the Mac, or those three as wheels.
  - zaproxy: runs from ZAP's Docker image, so on a Mac only in the Mac's VM (Haskap says so);
    its proxy is served on the Mac from the VM; a native ZAP (its Java build on a
    pinned JRE) is not written.
  - pandoc: TinyTeX's macOS build is pinned but never run on a Mac; its hyphenation beyond
    English and French and its Type 1 fonts (S) are configured by a build Haskap runs on
    Linux only, so a Mac PDF of other languages says what its TeX lacks. Needs a Mac build
    sandbox.
  - Vale's Typst files (M): typst2vast is published only as a crate (no release build), so
    Typst files are not checked on a Mac, and the run now says how many were left out.
  - lychee's mail checks (L): lychee runs in the Mac's VM (public web); that port 25 gets out
    through the VM's network card is not checked.
  - Hermes Agent's webhooks (M): a Mac's sandbox lets a program listen on no port (Haskap
    does not loosen it), so they are not carried in and the run says so. Would need the
    parent to listen and hand its socket over, as `kimi web` does, and Hermes's servers to
    accept it.
  - Codex Security's Sonar import on an Intel Mac: SonarSource publishes no Intel build of its
    CLI; Haskap says so, naming the machines that have it. Nothing to do until it does.
  - Codex's Mac app (no checked server there).

### Windows (L)

Not supported natively. To do:

- [ ] Native Windows support: a sandbox for Windows (or WSL 2 as Windows' Linux, as the Mac has
      its VM), Haskap's controls there, every entry's Windows parts.
- [ ] Per entry: goose's data folder (L): its run is given its own GOOSE_PATH_ROOT in its home
      (Windows ignores XDG_DATA_HOME), checked only with a faked platform, not on Windows;
      syft's `attest` (L): not offered on Windows (Haskap says so first); needs cosign's
      windows-amd64 build pinned, a launcher without `/bin/sh` and the system Python, and the
      shim's question to the person without a Unix socket.
