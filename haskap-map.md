# What Haskap gives every catalog entry (from the code)

Working notes from reading the codebase, used to check each adapter against the promise:
every entry gets ALL of Haskap, and works 100% as upstream.

## Running an entry (harness/entries/)
- run.py: grant on the run's proxy (kept alive, revoked at end), proxy relay, risk-check
  service, broker starts its jail; pause/resume/stop.
- contract.py: RunContext in, LaunchPlan out, Outcome after. Same for every adapter.
- support.py: per connection x compute matrix; an entry is supported only when every cell is.
- steering.py: notes into a running step (next model request via proxy, or its PreToolUse
  hook); hold one step and let it go on.
- injection.py: insert agents/entries before, after, and between an entry's own graph steps.
- ask_person.py: an entry asks the person a question mid-run (MCP tool in its jail); run held.
- signals.py: live signals per run: model requests, tool calls, command checks, files changed.
- accounts.py: third-party accounts an entry uses itself (bot tokens, image/speech service
  keys, site sign-ins), connected once on the entry's page, handed only at run time.
- vendor_signins.py / vendor_signin_session.py: a pack's own vendor account sign-in.
- services.py: long-lived entry services (messaging gateways), auto-started and restarted.
- schedules.py: an entry's own scheduled jobs fired by Haskap as background runs.
- homes.py: per-entry home kept across runs (memory, skills it writes).
- entry_cache.py: per-entry model cache for unpinnable downloads (gated weights).
- rehost.py / rehost_tools.py: a non-plan client answered by the plan's own runtime.
- intercept.py: a per-run CA for tools that hard-code a provider address.
- way_out.py: one socket carrying model traffic plus named hosts / a target app.
- remote.py / remote_agent.py: a whole entry on a machine (Incus), same controls.
- rendered_skills.py: skills an orchestrator writes for its agents, checked and offered.
- meter_service.py: request counting for plan-own-client sessions.
- agent_jails.py: a jail per agent on a two-connection run.
- builder.py: an entry as a run's builder (worktree, tests, reviews, gate, approval).
- licence_accept.py, install.py, install_queue.py, py_source_build.py, source_build.py,
  cuda_toolchain.py (GCC and nvcc for CUDA source builds).

## Runtime services (harness/runtime/)
- container.py: an entry on its pinned OCI image as the jail root.
- container_engine.py: Haskap-served Docker-compatible socket for entries that start their
  own containers (Strix).
- podman_engine.py: a real container daemon (sandbox.needs "container-daemon": Trail of Bits'
  Docker and kind steps).
- service_stack.py / stack_holder.py: multi-container stacks (Penpot).
- gpu.py: GPU device nodes into the jail. display.py: Xvfb. browser_relay.py: Chrome via CDP.
- execve_guard.py: kernel-level check of every program started; its supervisor is
  native/exec_guard (Rust, the jail's parent, no Python per exec) where built, else this
  file's Python, the reference it is tested against.
- images.py, speech.py, cloud_tts.py, native_media.py, realtime.py, openrouter_images.py,
  gemini.py: media and native-API routes through the proxy.
- notifications.py: the owner's notifications (persist across reloads, every tab and device).
- macos_jail.py, windows_jail.py: the same JailSpec on macOS (Seatbelt) and Windows.
- request_limit.py, key_spend_cap.py, dispatch_gate.py: limits and billing.

## Machines and VMs (harness/machines/)
- Incus instances on this PC or added machines (SSH + Ansible or cloud-init).
- The Mac's Linux VM (vfkit, Debian 13) for what macOS cannot hold natively.

## Host agents (adapters/_shared/host_agents.py)
- Only claude-code and codex can be hosted by orchestrators today; choose() picks per
  connection. Skill packs run on claude-code, codex, opencode.

## The standard every entry is held to (catalog-wide tests)
- test_contract / test_every_connection: every connection (API keys, OpenRouter, local, Claude,
  ChatGPT, Kimi Code, GLM, Copilot) x every compute (this PC, a machine), or a listed exception.
- test_routes_every_entry / test_every_provider_carried: its real client's requests go through
  the proxy to every provider and come back.
- test_modifiers: all 9 run modifiers (Spread models, Model for a step, Spending cap, Time
  limit, Checkpoint, Approval mode, Tests must pass, Where deliverables go, Machine for a step).
- test_injection: before/after (always), a note while it runs on every connection, between
  and inside its own steps where declared.
- Library: an entry point gets the person's Library files only if it declares a `library`
  input. 44 entries have entry points without one (see audit.md).
- Notifications (harness/runtime/notifications.py): runs, conversations, PRs and services
  report "needs" and "done" events to the owner on every tab and device.
- Haskap agent tools on a running plan (haskap_agents/run_tools.py): show deliverables,
  propose a change to the running plan; steering.py and injection.py carry it into the entry.
