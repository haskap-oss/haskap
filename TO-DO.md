# TO-DO

What is left before every catalog entry works on Haskap exactly as it does without it, on
every connection and every compute. Listed by priority: finish Haskap's features on Linux
first (sections 1 to 4), then native macOS and Windows support (section 5). Each item says
what is missing, why it is not done yet, and what finishing it needs. `audit.md` holds the
full record behind each one (search for the entry's name); size marks are the audit's: (S)
small, (M) medium, (L) large.

Last full run 2026-11-27: the whole suite passed (`scripts/run_tests.py`: 19349 passed, 0
failed), `tests/entries/test_contract.py` has no exceptions left, and every entry's upstream
tree matched its pin. The changes committed after it (the one Setup, the Ubuntu package
addresses, typos' summary) passed their own tests; the whole suite has not run since.

## 0. Finish the current batch

- [ ] **Run the whole suite again** (S): `scripts/run_tests.py`. A run of the catalog, entries
      and infra tests was stopped before it finished.
- [ ] **Reinstall what the Ubuntu address move left behind** (S): godogen and gamedev-skills
      failed on Launchpad's own 502/503 errors (try again); scientific-skills was stopped
      mid-install (a `tmp*` folder is left in its toolchains folder). Docling, pandoc, ocrmypdf,
      scientific-writer, anthropic-skills and trail-of-bits-skills are reinstalled. Then run the
      real-install tests that skipped while they were not installed.
- [ ] **Non-free entries** (S): Unity CLI and Unreal Engine have their terms accepted by the
      person and are not installed yet; install them and run their tests. MotherDuck and
      opengrep-rules wait for the person to accept their terms in the catalog
      (`#catalog/<id>`), and Paper2All (installed) for its acceptance before it runs. Haskap
      never accepts terms on the person's behalf.
- [ ] **Finish the one Setup** (M): done so far: every entry has one Setup (its size on every
      card, its sign-in with its vendor and its Images as rows in it, no separate box), every
      section opens and closes with its >, no recent activity, no Connect pills, no "Use it".
      Left, from the agreed standard (the "Entry Setup" design canvas): the same five groups in
      the same order on every entry (Before it can run, Optional features, Runs on its own,
      Usage and billing, Storage), each row name, what it does, what it takes, one action; the
      needs box above Setup becomes Setup's "Before it can run" (one place, the card's badge
      from it alone); optional downloads, Works best with, companions, optional accounts and
      Hermes' Python extras become rows of Optional features (the extras by what each adds,
      grouped, not a dropdown of package names: design A); "Requests per run" moves from the
      facts to Usage and billing. To decide: whether connecting one of Hermes' messaging
      accounts also adds its Python extra.

## 1. Code work that can be done now

### Orchestrators' agents (Bernstein, Ralph, Spec Kit, Gas City, AI-Scientist-v3)

- [ ] **Copilot CLI in an orchestrator** (M): a hosted session's marketplace plugins (Haskap
      fetches a marketplace outside the jail; the orchestrator's jail reaches none) and project
      language servers (a file cannot be bound over another inside the orchestrator's jail, so
      its lsp tool stays off). Both are named in the run's outcome.
- [ ] **OpenCode in an orchestrator on a machine** (S): a hosted session's plugins and plugin
      packages are not given on a remote machine (what a machine run brings back may hold no
      link to an absolute path).
- [ ] **pi in an orchestrator** (S): a package entry with filters (pi's `-e` takes a package
      whole).
- [ ] **Copilot CLI's session home** (S): a hosted session's own Copilot home could be changed
      by another session's agent in the instant before Copilot reads it (one user in the
      orchestrator's jail).

### Installs

- [ ] **Pin installs by content, not by address** (M): an installation's folder name and marker
      (`install.lock_sha256`) cover each download's URL as well as its sha256, so moving a file
      to another address forces every entry that pins it to install again, though its bytes are
      the same (seen when Ubuntu's archive.ubuntu.com and ports.ubuntu.com URLs, which break when
      Ubuntu supersedes a package, were moved to Launchpad's librarian and snapshot.ubuntu.com:
      ten entries had to reinstall). Leave URLs out of the pin, keeping sha256 and size; doing
      so changes every pin once, so every installed entry reinstalls once.

### Agents' own project configuration

- [ ] **Copilot CLI** (S): a plugin's copy is read-only, where upstream's install folder is
      writable (its data folder is writable).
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
container of its own. Haskap never calls a cloud provider and never holds a cloud sign-in or
key; the person rents or creates the machine. Machine runs are tested through LocalTransport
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
      giving its GPU to a step's Incus container. Haskap's Incus project allows GPUs; the setup
      does not yet install NVIDIA's container toolkit (or set `nvidia.runtime`) on the host, so
      the driver's libraries do not reach the container. Doing this also opens section 3's GPU
      checks on a rented machine.
- [ ] **Container-style GPU rentals** (L): RunPod pods, Vast.ai, Modal and similar give a Docker
      container, not a machine: no systemd, so no Incus, and bubblewrap's user namespaces are
      usually refused there. Running on them would need a machine kind without Incus whose
      sandbox works inside such a container, if one can; until then they are not supported, and
      the machine setup should say so.
- [ ] **A machine reached by SSH alone, without Incus** (M): the SSH transport the real-VM tests
      use (`SSHTransport` in `tests/machines/test_real_vm.py`) is test code; a person cannot add a
      plain Linux machine as one. Making it a real machine kind would need its setup (bubblewrap,
      a user, lingering), its probe and its pinned host key in Haskap's machine setup, as Incus
      has. It is the base for container-style rentals above.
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
- [ ] The Mac's Linux VM: a step there refuses the Claude plan's sign-in and gives no live
      preview (`harness/machines/vm_session.py`).
- [ ] Per entry: gpt-researcher, zaproxy and rea on macOS; pandoc's TinyTeX build, hyphenation
      and Type 1 fonts there (S); Vale's Typst files (M); lychee's mail checks (L); Hermes
      Agent's webhooks (M); Codex Security's Sonar import on an Intel Mac (L); Codex's Mac app
      (no checked server there).

### Windows (L)

Not supported natively. To do:

- [ ] Native Windows support: a sandbox for Windows (or WSL 2 as Windows' Linux, as the Mac has
      its VM), Haskap's controls there, every entry's Windows parts.
- [ ] Per entry: goose's data folder (L); syft's `attest` (L).
