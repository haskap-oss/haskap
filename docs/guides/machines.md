# Machines

**Settings → Machines** lists this PC and every other computer Haskap can run a step on. A step
placed on a machine runs in an [Incus](https://linuxcontainers.org/incus/) instance of its own
there, with the same controls as on this PC, and its results come back here, checked, so the
workflow carries on here.

This PC is always listed. Each row shows the computer's CPUs, memory, GPU and free disk;
this PC's GPU has the name the map gives it, and it is said when steps cannot use it.
**Details** opens its full facts and, for an added machine, **Check now** (checks it again) and
**Remove** (forgets it, see [Removing a machine](#removing-a-machine)). Haskap's agents see only
each machine's name and what it has, never its address or anything to log in with.

**Map.** **Open map**, under the list, shows them all in a pop-up: this PC with its hardware, its
Linux VM and the containers Haskap runs in it, each machine you added with how it is reached, and in
each one the steps at work on it now and how much of Haskap's room there they may take. It is kept
up to date while it is open, and nothing is asked of the machines for it when it is closed. Press a
step to open its run, or a machine for its details; drag to move, and zoom with the wheel or the
buttons (**Fit** shows all of it). The machines are arranged for the window, so that they can be read.
A run with a step on another machine has a link that opens the map at that machine. To see whether a
machine answers, Haskap only opens a connection to its SSH port and closes it again, without logging
in (`harness/ui/machine_map.py`).

As the map opens, what each machine has (CPUs, memory, GPU, free disk) is read again in the
background and appears when it is there: Haskap logs in as **Check now** does, never asking for a
password or about a key. A machine that was checked or tried in the last five minutes, has a step at
work or does not answer is left alone and keeps what was last read of it, and the Linux VM is not
started for it. Of a machine with Incus only its hardware is read; whether its Incus works, and
Haskap's share there, are what **Check now** last found (`harness/machines/fresh.py`). An SSH agent
set to ask you before each use of a key asks then too.

The map is drawn by [Homelab Diagram](https://github.com/Goblinmine/homelab-diagram)'s own editor,
unmodified, in the colours of your theme. It only shows: to draw your network yourself, use the
catalog entry Homelab Diagram. The map, with your machines' names and addresses, stays on this
computer; no model is given it, and it reaches nothing outside. On a phone, for a screen reader, and
in a browser too old for the editor, a list of the machines and what runs on each takes its place.

## What Haskap runs on

| Project | Pin | Licence | How Haskap uses it |
| --- | --- | --- | --- |
| Incus client | 7.0.2 LTS, the release's static binary by size and sha256 (`config/toolchains.yaml` `incus:`) | Apache-2.0 | Run as its own program, with its own client configuration (`<settings>/incus`) |
| Incus on a machine | the distribution's package (Debian 13 or later, Ubuntu 24.04 or later), else Zabbly's LTS 7.0 repository with its signing key pinned | Apache-2.0 | Installed by the machine's owner through the setup below |
| NVIDIA Container Toolkit on a machine | NVIDIA's apt repository, its signing key pinned by fingerprint and the packages by version (`config/toolchains.yaml` `incus: nvidia_toolkit:`) | Apache-2.0 | Installed by the same setup, only on a machine with an NVIDIA GPU and driver, so a step's container gets the driver's libraries (`nvidia.runtime=true`) |
| ansible-core | 2.22.0, every package pinned by sha256 (`config/machines/ansible-requirements.txt`), on uv's pinned CPython 3.13.16 | GPL-3.0-or-later | Run as a separate program from its own folder; never imported |
| cloud-init | the cloud image's own | Apache-2.0 / GPL-3.0 | Runs on the new machine; Haskap only writes the user-data |
| Homelab Diagram | v0.6.1, the release's web build by size and sha256 (`config/toolchains.yaml` `machine_map:`), with every install size | MIT | Its editor draws the map, its files served as they are in a sealed frame (`harness/ui/machine_map_frame.py`) |

The sources are kept, unmodified, in `system_upstream/incus`, `system_upstream/ansible-core` and
`system_upstream/homelab-diagram`.
Install the two programs with `./setup.sh install incus` and `./setup.sh install ansible`.

## Adding a machine

Haskap never stores a private key, a cloud sign-in or a cloud API key, and never calls a cloud
provider. It logs in with your own SSH agent, and pins the machine's host key from your own
`~/.ssh/known_hosts` (so log in once yourself first and check the fingerprint).

* **A machine you can already log in to.** Give its SSH address. Haskap runs its pinned
  Ansible playbook (`adapters/_shared/machines/setup_incus.yml`) on it, which runs
  `adapters/_shared/machines/prepare_incus.sh` as root with that machine's own sudo. If its sudo
  wants a password, run `harness machines add you@host --ask-sudo-password` in a terminal:
  Ansible asks for it there, and Haskap never sees it.
  **From your SSH settings**, under the list and beside the map's title, offers the computers your own
  `~/.ssh/config` names (and the files it includes) that are not added yet; **Add** opens the same
  form filled in, and adds nothing by itself. Haskap reads only each one's name, address, user and
  port, and contacts none of them; the names stay on the page on this PC, and no model is given them.
  Patterns, places that keep code (GitHub, GitLab and the like) and this PC itself are left out. So is
  a computer Haskap could not reach as your ssh does: it logs in by address alone, without your SSH
  settings, so one that needs `ProxyJump`, `ProxyCommand` or `HostKeyAlias`, one with an IPv6 address,
  and one whose address hangs on a `Match` block only ssh can judge (`exec`, `user` and the like) are
  not offered (`harness/machines/ssh_config.py`). A key named only in that file has to be in your SSH
  agent (`ssh-add`).
* **A new machine you are about to create.** Haskap gives you a cloud-init snippet to paste
  into your cloud's user-data field. On first boot it runs the same script and lets the SSH keys
  your agent holds log in as `haskap` (no password, no sudo). Once the machine is up, log in once
  yourself, then give its address to finish adding it.

The script installs Incus, initialises it, has its API listen on `127.0.0.1:8443` only, makes a
restricted `haskap` project (no network device, unprivileged containers only, managed disks only,
no low-level options; proxy devices, GPUs, nesting and snapshots allowed), prepares the image
steps start from (`haskap-base`: Debian 13 with python3, bubblewrap and xvfb, and an
unprivileged `haskap` user), and writes a join file with two one-time codes:

* Haskap's own **join code**, made when you start adding the machine. Haskap keeps only its
  sha256; it is spent when the machine joins and expires after 7 days.
* An **Incus trust token** for Haskap's client certificate, restricted to the `haskap` project.
  It names the server's certificate fingerprint, so Haskap checks the Incus it reaches through
  the tunnel is that one before it sends the token, and Incus spends it.

Haskap reads the join file over SSH once, checks the join code, adds the machine's Incus as a
remote through the tunnel with the token, removes the join file, and spends the join code.

## How Haskap reaches a machine

Only over SSH, so no port is opened there: a tunnel from a port on this PC's loopback to the
machine's Incus on its own loopback. Every SSH connection uses the pinned host keys
(`StrictHostKeyChecking`, Haskap's own known-hosts file, never updated), no configuration file,
no agent or X forwarding, and ends when Haskap does.

## A step on a machine

* **Its instance:** made for the step from `haskap-base` in the `haskap` project, deleted after.
  It has no network device at all. Its memory and process limits are the instance's
  (`limits.memory`, `limits.processes`); a GPU is passed in only when the step asks for one and
  the machine has one.
* **Its sandbox:** inside the instance, the step runs as the unprivileged `haskap` user in the
  same bubblewrap sandbox, built by the same code as here, with its pinned trees shipped and
  checked by digest, the command check at the kernel, and a display of its own when it needs one.
* **What an entry needs there:** Gas City needs git (in haskap-base) and memory for its 8 GB
  scope; its tmux, jq and lsof are the machine's own when it has all three, else its pinned
  Debian 13 builds (glibc 2.39 or later), shipped with the run.
* **Claude Code on the Claude plan:** real Claude Code runs there holding only the run's grant;
  its requests come home through the tunnel to Haskap's proxy, which accepts only Claude Code's
  own Messages API requests and sends each with your Claude sign-in. The sign-in never leaves
  this computer.
* **Its way out:** each socket it needs (Haskap's model proxy or allow-list gate, the command
  check, a browser's relay) is an Incus proxy device in the instance whose other end is this PC's
  own socket, through an SSH reverse tunnel. Every model request is admitted and charged here; the
  machine holds only the run's grant.
* **Its live preview:** an entry's live preview (a page it serves inside its sandbox, such as
  ZAP's API page or its GUI) opens from the run's page as it does for a run on this PC: Open
  live preview serves it on the same port of this computer, only to the browser that opened it
  from Haskap. The sandbox's bridge on the machine keeps a few connections open home through the
  same tunnel, and each connection from your browser is joined to one of them and to that port
  inside the sandbox there; the ports listening there are listed on the run's page as they are
  here. A port Haskap uses itself, or one the entry's adapter excludes, is never listed or
  reached. A port an entry exposes to this computer (ZAP's proxy) is carried the same way.
* **Its accounts' keys:** never sent to the machine. That holds for a key or sign-in an entry stored in its own files
  too: those files stay here, and the run says which accounts it goes without until you connect them in the entry's Setup.
  Its sandbox there holds a placeholder for
  each key, a random value of the key's own shape for this run only (a key file or a JSON key: a
  file of the same shape, a private key in it made for the run). Its requests to that account's
  own service go home through the same tunnel, where Haskap stands in for the service (a
  certificate of an authority made for the run, trusted only in that sandbox and its
  containers), puts the real key where the service takes it, signs again a request the sandbox
  signed with the placeholder (AWS, Tencent Cloud, Azure Storage's shared key, a JWT or an Entra
  app's certificate assertion; a large upload as it streams), and sends it on through the run's
  way out to the real service, its certificate checked here. An AWS presigned link the run
  writes for you (in its answer or a file) is signed again with the real key when its files come
  back to this computer, good for the same request and time the run made it for. A link signed over headers whose values nothing
  the run wrote gives cannot be signed again; the run's outcome says so, naming its host and
  those headers. Mail (IMAP, SMTP), IRC and databases
  (PostgreSQL, MySQL, MariaDB) are stood in for by their own protocols: the server gets the real
  password from here. A password goes in clear (or as MD5, or by MySQL 8's full
  authentication) only over TLS whose certificate is checked for the server's name; to a server
  whose certificate cannot be checked (a self-signed one) Haskap logs in only where the password
  itself is never sent (SCRAM, a scramble), and refuses the rest, saying why and the SHA-256
  fingerprint of the certificate the server showed. If that is your server's own certificate,
  trust it on the database account (Change, Server certificate, Look up its certificate: its
  whole fingerprint is shown to compare with `openssl x509 -noout -fingerprint -sha256` on the
  server, then Trust this certificate). Haskap then takes that one certificate, for that account
  at that host and port only, and refuses any other there (someone between answering in its
  place); Forget it, or a change of the account's host or port, ends it. Each request is
  recorded. A key nothing on the machine could use without
  holding it (a key file's password, an offline licence) is not given there, and the run says so.
  A machine needs nftables (`nft`) for entries whose network is transparent.
* **Programs you installed yourself** (Unity editors, Unreal Engine) are used on a machine from
  the same path there: install them on the machine at the folder you named in the entry's
  Setup. Haskap checks that folder there and gives it read-only to the run.
* **Another machine's programs** (Google's x86-64 Android SDK on arm64) run on a machine through
  the installation's pinned emulator; that machine needs Linux 6.7 or later.
* **Links in your project:** what a link leads to outside the project is not sent, so a run there
  works without it, and says so before it starts and in its outcome. Your own links stay as they are,
  whatever the run did with them there. A new link out of the project is left out and named; one that
  gives a project file's whole path comes back as a relative link to that file.
* **What changes in your project here meanwhile** (by you, or by a custom entry that the step's agent uses
  as its tool) stays, and what the step did there comes to it. Where both changed the same file, yours
  stays and the one from the machine is kept in a folder of its own, which the run's outcome
  names. Where both made commits with Git, your branch stays as it is, and the step's commits are in your
  repository under names that the outcome gives, to merge. The Linux VM on a Mac or Windows does the same.
* **Its results:** packed in the instance with a fingerprint for the archive and each file,
  pulled with Incus's file pull, and kept only when every fingerprint matches. Its outputs are
  then checked here as always.
* **Pausing:** a step that can resume keeps a snapshot of its instance when it pauses.

On this PC's own Incus the image steps start from is built the first time a step goes there
(a Debian instance with network only while it is prepared, then published as `haskap-base`),
through the pinned client and your own Incus access, never sudo. Its steps' instances there
are made with no profile at all, so they have no network device either, and only a root disk.
`./setup.sh` installs Incus on Debian 13+ and Ubuntu 24.04+ from the system's own package, sets
it up once (`incus admin init --minimal`) and adds you to the `incus` group (your own restricted
project; never `incus-admin`), asking for your password once. It then starts Haskap in that group
through `sg`, so there is no signing out. `./setup.sh --required-only` skips it.

A step is placed on a machine by the run's `--machine`, a workflow node's `machine`, or a step's
"Machine for a step" modifier, or where you put it on the plan card
([Routes](workflows.md#routes-and-how-long-it-takes)). "This PC" with Incus installed here (and you in the `incus`
group) is a machine too.

On a machine reached by SSH alone (no Incus; This PC's Linux VM is one) there is no instance. A
step whose entry has a limit of its own (its pinned image, or a process limit such as an
orchestrator's `compute.max_tasks`) runs in a systemd user scope there held to its manifest's
`compute.memory_mb`, as on this PC; the run records the most the scope used and, when the kernel
ended it for going over, says so (`memory_used`, "used more than its memory limit"). A step with
no limit of its own runs unscoped there, as here, and is fitted against its manifest's
`compute.memory_mb` (not an instance's default 4 GB). Its time limit stops it there as here.

## This Mac's Linux VM

The Mac app runs catalog entries natively, in a macOS sandbox. What macOS cannot hold natively
runs in a small Linux VM on the Mac instead: an entry that needs a virtual display, Linux
containers, every command checked before it runs, the public web or interception through
Haskap's checks, or that is built only for Linux. **Settings → Machines** shows the VM with
**Set up the Linux VM…**; until it is set up, such an entry says so instead of running.

| Project | Pin | Licence | How Haskap uses it |
| --- | --- | --- | --- |
| [vfkit](https://github.com/crc-org/vfkit) | the release's own `vfkit` file by size and sha256 (`config/toolchains.yaml` `vfkit:`); its code signature must carry Apple's virtualization entitlement | Apache-2.0 | Run as its own program, as you; it starts the VM on Apple's Virtualization.framework (never QEMU, nothing emulated) |
| Debian 13 | the dated `genericcloud` image for the Mac's own architecture by size and sha256, its sha512 from Debian's `SHA512SUMS` recorded (`mac_vm_image:`) | Debian's | The guest; its first boot is set up by cloud-init |

The pins are written by `scripts/macos_vm_pin.py`, which downloads each file and checks it
against its publisher's digest first. A Mac whose pin is missing cannot set the VM up, and says
so.

* **No password, nothing installed on the Mac.** The VM runs as you. Setting it up downloads
  the runner and Debian (a few hundred MB, after you confirm), then installs Haskap's Linux
  tools inside the VM (`./setup.sh --required-only` there, without sudo).
* **Light.** It is never started when the app starts, only when a step needs it. It stops by
  itself five minutes after its last step and when you quit Haskap; the guest also powers
  itself off after 15 minutes with no connection. Its memory and CPU cores are yours to set in
  **Settings → Machines**: by default a quarter of the Mac's memory (2 to 8 GB) and half its
  performance cores (1 to 4), at most half the memory and all the performance cores; a change
  applies the next time it starts. Runs that go on at the same time share it, whichever started
  it; changed settings, and an updated Haskap's copy in the guest, wait until nothing uses it. Its
  disk is one sparse file that takes space only as it is used.
* **Reached only by Haskap.** Its SSH server listens on no network address: Haskap reaches it
  over the VM's own socket (a Unix socket in Haskap's folder), with a key made for this VM and
  kept in Haskap's settings (never `~/.ssh`, never your SSH agent). The guest's host key is
  made on the Mac and given to it at first boot, so it is pinned before the VM ever runs. No
  folder of the Mac is shared with the guest.
* **A step there.** The run stays on the Mac: its model requests are admitted and charged
  there, the command check and your answers are the Mac's, and its outputs are checked on the
  Mac. In the guest, Haskap's own Linux code installs the entry as pinned (the first run),
  has its adapter prepare it, and starts it through Haskap's entry broker in the same
  bubblewrap sandbox as on a Linux PC. The run's working copy, outputs and scratch folders
  are shipped to the same paths in the guest and brought back, each checked by digest; each
  of the run's service sockets is forwarded home over the one SSH session, so the guest holds
  only the run's grant. What the entry keeps for its next run on the project (an agent's sessions,
  Gas City's beads, mutmut's results) is kept in the guest, where that run finds it. The schedules
  that PM Claude Skills sets there come back here, where Haskap starts them. A skill pack is installed
  there with its host agent and an orchestrator with the agent it starts, a licence you accepted holds there, and optional data you turned on is
  fetched there. The accounts you connected go as they do to any machine: a placeholder for each
  key, put in by the run on the Mac.
* **Nothing to install on the Mac** for an entry with no Mac build: once the VM is set up, its
  card says it is installed in the Linux VM at its first run.
* **A version not checked on the Mac yet runs there.** Haskap is developed on Linux, and each entry
  records which version its Mac parts were made for. When the entry has moved on since, the VM runs
  it once it is set up; until then, or when the VM cannot hold it or cannot start, it still runs
  on the Mac as before. Its card and the run say which, and no entry is refused for this. The same goes
  for an entry the Mac's own sandbox cannot hold at the moment (its checks fail after a macOS
  update, say): the VM runs it when it can. This works the same way on Windows.
* **Not there:** an entry built only for x86-64 Linux on an Apple Silicon Mac (nothing is
  emulated), an entry that requires a GPU, a plan's own sign-in in the sandbox (it never
  leaves the Mac: use another connection), optional data downloaded with an account of yours, an
  orchestrator whose agents each run in a jail of their own, and a live preview.

The VM is not a machine in the list above and uses no Incus: the VM itself is this Mac's
Linux, and Haskap's sandbox inside it is the same as on a Linux PC. `harness machines vm
status|set-up|start|stop|remove|settings` does the same in a terminal, and
`scripts/macos_vm_smoke.py` checks it on a real Mac and prints its timings and the VM
process's CPU and memory; `HASKAP_REAL_MAC_VM=1 HASKAP_LIVE_PROVIDER_TESTS=1` with
`tests/machines/test_real_vm_sharing.py` checks there that several of Haskap's programs share it
(`HASKAP_REAL_VM=1` on a Linux PC, for its own VM below).

## This PC's Linux VM

On Windows, **Settings → Machines** shows a different VM under the same name
(`harness/machines/windows_vm.py`): it is not a machine to place steps on but, like the Mac's,
where an entry that has no Windows build (jcode, Gas City, Rust Anything) or runs Linux containers
runs (the run itself stays on Windows). It is a WSL 2
distribution of Haskap's own where Windows has WSL 2, else Debian in QEMU emulated in software;
no administrator is asked, and your own WSL distributions, Docker and `.wslconfig` are never
touched. [Installing on Windows](../install/windows.md#what-runs-in-linux-this-pcs-linux-vm) says
what it pins and how it is held to its limits.

On a Linux PC with KVM, **Settings → Machines** offers a small Debian VM on this PC as a
machine of its own (`harness/machines/kvm_vm.py`): set it up once, and steps placed on it run
there as on a machine reached by SSH alone (no Incus): each in Haskap's bubblewrap sandbox, as
the VM's one unprivileged user, held to its limits by a systemd user scope there.

| Project | Pin | Licence | How Haskap uses it |
| --- | --- | --- | --- |
| QEMU | your distribution's `qemu-system-x86_64` and `qemu-img` (from `/usr/bin`), at least 6.2 | GPL-2.0 | Run as you, with KVM, its seccomp sandbox on and no default devices or configuration file (one plain display adapter, shown nowhere: the pinned image does not boot without one) |
| Debian 13 | the same dated `genericcloud` build as the Mac's, amd64 qcow2, by size, sha256 and sha512 (`config/toolchains.yaml` `linux_vm_image:`), checked again before each start | Debian's | The guest; each VM's disk is a qcow2 overlay on it; its first boot is set up by cloud-init |

* **No sudo, no root.** QEMU runs as you; it needs only `/dev/kvm`, which your user must be able
  to open. Without KVM (virtualization off in the firmware, no KVM module, or Haskap itself in a
  VM or container without it), or without QEMU and an ISO tool (`genisoimage`, `mkisofs` or
  `xorriso`), the VM is refused and the page says why; Haskap never changes either.
* **Light**, as the Mac's: started only when a step placed on it runs (or it is checked),
  stopped five minutes after its last step and when you quit Haskap, the guest powering itself
  off after 15 minutes with no connection. Memory and cores are yours to set: by default a
  quarter of the PC's memory (2 to 8 GB) and half its cores but one (1 to 4), at most half the
  memory and all the cores but one.
* **Reached only over SSH, its host key pinned first.** QEMU forwards one port of this PC's
  loopback to the guest's SSH server, and nothing else. The login key and the guest's host key
  are made for this VM and kept in Haskap's settings (never `~/.ssh`, never your SSH agent); the
  host key is given to the guest in its first-boot seed (0600, deleted once it booted) and
  pinned in Haskap's known-hosts file before the VM first runs, so whatever answers on that port
  must hold it. The login key is root's in the guest (`/etc/ssh/haskap`), outside its user's
  home.
* **No network after its first boot.** The first boot installs bubblewrap and what a step's
  sandbox needs from Debian's archive; afterwards the guest's network is QEMU's restricted one,
  reaching neither this PC nor beyond. A step's way out is the sockets its sandbox is given,
  forwarded home over SSH.

`harness machines vm status|set-up|start|stop|remove|settings` does the same in a terminal on
Linux. `HASKAP_REAL_VM=1 tests/machines/test_real_kvm_vm.py` sets one up for real (first passed
2026-12-04 on Ubuntu 26.04 with QEMU 10.2: set up, booted and checked in under two minutes).

## Removing a machine

Remove forgets its Incus remote, its pinned keys and its record. Its Incus still trusts Haskap's
certificate until you remove it there (`incus config trust list`, then
`incus config trust remove`).
