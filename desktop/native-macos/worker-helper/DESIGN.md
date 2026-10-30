# Native worker identity boundary — review proposal

Status: design only. No helper executable, installer, service registration, OS
account, or administrator action is implemented or performed here. Native agent
execution stays disabled. The existing failed host-argument control stays in the
availability probe.

## Why this is needed

The current native prototype confines files, networking and process-group changes
with Seatbelt. Its actual negative control still shows that a target can read a
fresh same-user fixture's command-line arguments with numeric `KERN_PROCARGS2`.
Denying sysctl names and the tested syscall filters did not stop that read.

Apple's current [XNU argument handler](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_sysctl.c#L1253)
checks the target UID against the caller UID. Its code-signing restriction for
environment variables does not make same-user arguments private. A different
worker UID is therefore a concrete kernel boundary to validate, rather than a
claim that another profile string fixes the existing test.

The proposal adds that identity boundary around target-controlled execution. The
Electron UI, accounts, planner, model clients, approval decisions and publishing
credentials remain in the owner's app processes. No VM is involved.

## Minimal service model

Use a small pool of non-login worker identities, one per concurrently active run.
Start with two slots; queue additional runs. Each slot has a dedicated UID and
primary group, no password, no interactive login shell, no administrator group,
and no access to the owner's home. Do not recycle a slot until every process from
its previous run has ended and its execution lease has been revoked.

Run the fixed native launcher as its slot's UID through a launchd job's `UserName`
setting. The launcher does not run as root and accepts no root command. Root is
needed only for installing/removing the identities and root-owned files. Separate
UIDs between active runs preserve the outer Linux PID-namespace separation;
per-tool Seatbelt profiles still enforce each role's filesystem permissions.
If policy later requires argument privacy between roles inside one run, UID
allocation must be per role domain instead, with an explicit scheduling design.

Use on-demand service activation, not `RunAtLoad`, `KeepAlive`, login items, or an
automatic app startup. The user still chooses Start Haskap. Closing/stopping the
runtime revokes leases and ends its workers. Installing this helper never starts
or modifies the retained stopped Linux VM.

All launcher binaries, bundled runtimes and launchd descriptions must be
administrator-owned and not writable by the owner app or a worker. The actual
release signing identity, bundle identifiers, supported macOS minimum and
upgrade policy must be fixed before implementing registration. The current
ad-hoc development app is not evidence of a production-ready helper installation.

## Authenticate the app, not a claimed PID

Use XPC with a fixed service name for each slot. Enforce the owner's effective
UID and an exact code-signing requirement for the designated Haskap host process
before accepting messages. The application must enforce the helper's exact
requirement in the reverse direction. Requirements include the release Team ID
and signing identifier; a matching application name, arbitrary signed binary,
bearer string supplied by the renderer, or PID lookup is insufficient.

Apple supplies [connection peer code-signing requirements](https://developer.apple.com/documentation/foundation/nsxpcconnection/setcodesigningrequirement(_:))
for this purpose. Set requirements before resuming connections, and fail closed
when the expected signed peer is absent. A worker child must not authenticate
merely by executing the signed launcher again: the required app signing identity
and effective owner UID must both match.

Keep XPC in a small native bridge owned by the Electron main process. The web
renderer receives ordinary Haskap API results, never the privileged/helper IPC
interface, signing requirements, authorization handles or worker credentials.

## Narrow run protocol

The helper API is a lease-based execution protocol, not a generic administrator
shell:

1. `beginRun`: authenticate the app, choose an unused fixed slot, create a random
   run identifier, install a bounded workspace manifest, and bind the connection
   to that run. The app's existing Start/approval gate must already have accepted
   the workflow and its capabilities. Selecting a worker never approves a run.
2. `launchTool`: accept a run lease, tool kind, bounded argument list, environment
   allowlist, workspace-relative read/write/protected scopes, exact approved
   network endpoints and deadline. Resolve paths relative to helper-controlled
   run roots; reject traversal, symlink escapes and arbitrary host path grants.
3. `stdin`, `signal`, `status`: address only an opaque tool ID belonging to the
   authenticated connection's run. Signals are an enum, not an arbitrary PID.
   Streams and requests have length, concurrency and lifetime bounds.
4. `endRun`: revoke the lease first, stop owned groups while retaining their
   process identities, wait for completion, then release the slot. Broken XPC
   connections take the same cleanup path. Report unresolved cleanup and keep
   the slot quarantined rather than reusing it.

The program vocabulary can include fixed bundled Python/tool workers, selected
system tools and a target command in the staged workspace. Every such process
already runs as the non-login UID and receives its fresh Seatbelt policy before
any target code executes. No request can select a UID, add groups, execute as
root, install packages on the host, change service registration or edit the
helper's files.

Per-tool positive/negative attestations remain actual kernel operations. Check
writes outside the candidate, protected files and aliases, credentials, network,
parent signals, process-group escape, and owner-process argument isolation.
Failure must prevent tool readiness; an IPC reply claiming “sandboxed” is not a
substitute. Preserve the host-side broker's launch/close locking and approved
per-run endpoint allowlists.

## Filesystem and credential mapping

This is the principal redesign, not a one-line `setuid` change.

- The current `macos_exec.Service` uses real owner paths and a private `0700`
  scratch directory. Those grants cannot simply be forwarded to a different UID.
  Its authorization JSON, request directory and socket key stay with the owner
  and must never become readable by a worker.
- Create a root-owned slot parent under a dedicated machine-level Haskap worker
  directory. Give its dedicated worker group only the permissions needed to
  create run children; the worker must not own or chmod the slot parent. Keep
  other users out. Use fresh private candidate/scratch/record subdirectories per
  run. Any owner ACL is scoped to this installation's owner, not everyone or a
  broad shared group. Do not change ownership or ACLs on a person's checkout.
- Stage a sanitized repository snapshot into that run's candidate. Exclude
  owner credentials, untracked secret inputs and remote credentials. Normalize
  metadata and links. A protected regular file with hardlink aliases is refused;
  recursive protected directories need the same check.
- Preserve relative path identity in model-visible tools and translate it only
  at the broker boundary. Candidates, snapshots, checks, SDK editor workers and
  Git operating on agent-written trees all use worker roots. Paths displayed in
  the UI may name the original repository but must not grant access to it.
- Return changes through the existing snapshot/review/final-check and Git
  approval flow. Promotion happens in the owner process only after those gates.
  Never execute hooks, filters or commands obtained from a candidate as the
  owner merely to transfer its results. Publishing credentials stay in the
  owner-side publishing broker.
- Bundle a relocatable, immutable Python/SDK/tool runtime with the helper. The
  current editable Python environment points into an owner's development
  checkout and cannot be treated as a worker runtime. Giving the service broad
  home-directory or Keychain access to make those imports work defeats the
  design.
- Model clients and official Claude/Codex sign-ins stay in the owner UID. Send
  only tool requests and observations across the worker boundary. Do not pass
  API keys, subscription tokens, a Keychain grant, inherited host environment,
  owner model-proxy authority or a provider-runtime directory to target tools.

Browser/application isolation and general command egress remain separate
unsupported native capabilities until their own boundaries pass. Installing a
worker identity does not automatically make those paths available.

## User approval and installation

The app can present one concrete setup action: “Enable native workflows” with an
explanation that it installs a small execution helper and non-login identities,
requires administrator approval, uses no VM, and starts workers only when a run
starts. Show the exact system paths, identities, resource/concurrency policy and
removal behavior in the review details.

Apple's [Service Management registration documentation](https://developer.apple.com/documentation/servicemanagement/smappservice/register())
requires administrator approval before a LaunchDaemon is bootstrapped. Its
[helper migration guidance](https://developer.apple.com/documentation/servicemanagement/updating-helper-executables-from-earlier-versions-of-macos)
also describes approval/status handling. Identity creation is a separate
installer responsibility; registering a service must not be represented as
having created or secured the UID pool automatically.

The installer needs a root-owned journal of exactly what it created. Refuse
colliding account names, UIDs, groups, files and services instead of repurposing
existing objects. Stage and verify signed files before activation. Revoke old
leases and drain workers before any update; a mixed old helper/new app protocol
must fail its version check. Runtime failure or revoked system approval leaves
native workflows unavailable and preserves chat, accounts and existing data.

Rollback stops only this installation's verified workers, unregisters its jobs,
and restores its previous verified helper package. Removal of worker data or
accounts happens only after workers have drained and ownership matches the
installer journal; destructive data removal needs an explicit choice. Do not
remove the existing VM or its tools, owner repositories, sign-ins or app data.

## Required validation before enabling anything

A release candidate needs a real, explicitly approved temporary installation and
negative controls under its actual worker UID. Compilation or a same-user
simulation cannot establish this boundary.

- A harmless owner-UID argv/env canary is unreadable to target code; a fixture
  from another active worker UID is also unreadable. No actual credentials are
  inspected to prove this.
- Invalid signing identity, wrong owner UID, expired lease, replay, forged tool
  ID and replaced app/helper binaries cannot launch commands.
- Original checkout, owner home, credentials, other run records, helper files,
  protected aliases and unauthorized endpoints stay inaccessible.
- A real SDK editor and terminal can modify the staged candidate, run checks,
  return observations, pass review, and stop/cancel without orphaned processes.
- Stopping during launch/attestation, parent crash, app update, approval
  revocation and low-resource failure leave no usable stale lease or reused UID.
- A real workflow reaches its existing final review and Git approval screen;
  publishing remains an explicit, separately authorized action.

## Why there is no executable prototype here

A fixed launcher stub could compile without proving any of the identity,
workspace-transfer, runtime-packaging or signed-peer requirements above. The
current SDK and Git paths assume shared owner-readable real paths, so a helper
alone is not a working port. A useful executable prototype requires the staged
filesystem/runtime work and a human-approved temporary UID/service setup.
Proceeding without those would repeat the misleading “app launches, workflows
work” claim this change is intended to eliminate.
