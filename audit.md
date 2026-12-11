# Catalog audit against [goal.md](goal.md)

Every catalog entry must work 100% as it does without Haskap. Each item below is a gap to fix.
Status: [ ] open, [~] in progress, [x] fixed and tested.

## 1. Hosted agents (root cause for orchestrators, AI-Scientist and every skill pack)

Haskap hosts only Claude Code, Codex and OpenCode (adapters/_shared/host_agents.py hosts only
the first two for orchestrators). Upstreams support many more.

- [x] OpenCode hostable by orchestrators (host_agents: its run-only wrapper, its subagent tool
      refused, its configuration kept); Codex's wrapper drops global options before `exec`.
- [x] AI-Scientist on Claude Code, Codex and OpenCode, chosen per connection or named by the task
      (agent:); each call's skills checked and offered read-only to all three hosts (Claude
      Code --plugin-dir, Codex a read-only home, OpenCode a per-call config); its requests metered
      on the Claude plan; notes through the PreToolUse hook; OpenCode on a machine on the Claude
      plan; area main; no exceptions.
- [x] Steering notes on the Claude plan for every orchestrator (Bernstein, Ralph, Gas City):
      hook notes switched on for hosted Claude Code; their injection exceptions removed.
- [x] Container daemon for agent containers: it can give containers the run's read-only places
      (read-only) and its service sockets at the jail's paths (podman_engine readable/sockets);
      Haskap's docker shim (injail/docker_user.sh) gives this account's own --user as the
      daemon's root, so upstream's `--user "$(id -u):$(id -g)"` runs (it failed before).
      Tested on the real daemon (test_podman_engine, test_docker_user).
- [x] AI-Scientist container mode, its default (task drafting, final evaluation, every phase in
      containers) on Haskap's container daemon. Its agent image from a pinned Containerfile
      (adapters/ai_scientist_v3_adapter/container: base by index digest, Debian packages from one
      dated snapshot, drawio by upstream's sha256, Node by sha256, Autoillustrate 0.4.8's npm
      tree locked by integrity, its venv and scholarly/httpx hash-locked; bibtexparser held <2
      so scholarly imports), built by the shim when the entry's image store lacks it. Haskap's
      `docker` (shim/haskap_docker.py) gives each agent container the wrapped agents, their
      installs and helpers, the checked-skills folder, the run's sockets, PATH/grant/Headless,
      and the way out at 127.0.0.1:18080 (relay on bridge; the daemon's namespace on host);
      skills are sent from /workspace and checked (skills_client HASKAP_SKILLS_SEND); Codex
      may start under /workspace. Daemon fixes for upstream's image: chown answered as done in
      the one-id daemon (harness/runtime/podman_one_id.py, crun step), builds given the way out
      as proxy build args (docker_user.sh), the way out on the jail's port and at its address
      for --network host, the sign-in socket and the jail's own writable places. Built and
      verified on the real daemon; jailed end-to-end test through the broker
      (test_its_agents_run_in_its_containers_with_haskaps_controls) and
      test_ai_scientist_containers.py. Task lines take any Hydra override.
- [x] AI-Scientist's reviewer: its review phase and revision (paper.ai_review=openai), and
      `agsci review` as the entry point "review": upstream's own command, Haskap's `uv` stand-in
      running only src/aireview.py from the pinned venv (its script's dependencies hash-locked),
      its OpenAI calls on models.tool_routes openai (the person's key, or the ChatGPT plan
      re-hosted). Resume from an earlier run's outputs (input "previous"); `agsci doctor` as the
      entry point "doctor"; workers and every other setting as Hydra task lines; Library input.
      Tested (test_its_reviewer_runs_through_haskaps_uv_on_the_runs_openai_route).
- [x] AI-Scientist's GPU presets (container.gpu_count, AGENT_CONTAINER_GPUS): compute.gpu
      optional; the GPU's device nodes and the computer's CDI specs bound into the container
      daemon's sandbox (PodmanEngine devices), so Podman's own --gpus works where the NVIDIA
      container toolkit wrote its CDI specs. Unverified here (no GPU on this computer). Its
      gemini agent done (see Gemini CLI); cursor is out of scope (closed, its own account).
      Done: its run inspector web UI (entry point "inspect": its own backend and the frontend
      built at install by the new install.node_builds, through the live preview).
- [x] goose hosted for Bernstein ("agent: goose"): always in a jail of its own, where its every
      command is checked at exec (its manifest's execve-audit); an orchestrator's provider,
      model, extensions and recipes dropped (agent_jails.command_for).
- [x] Gemini CLI: a catalog entry (google-gemini/gemini-cli v0.68.0, its npm bundle by npm ci;
      Haskap's settings as its user settings, since it takes a system settings file only when
      root owns it; Haskap's check as a BeforeTool hook; every command and hook through the
      confined shell, without the grant; a project's own hooks off, and a project that would
      turn the check off refused). Its Gemini API client works on every connection: Gemini's own
      route on a Gemini API key, and elsewhere the proxy's new Gemini reader and writer
      (rehost GEMINI: generateContent/streamGenerateContent, any model it names being the
      run's). Tested jailed (scripted Gemini) and on OpenRouter through the real proxy. Its
      web tools are Haskap's (web and ask MCP servers, its own off). Hosted for Bernstein and
      Ralph (host_agents gemini-cli; an orchestrator's grant answers its Gemini requests as
      the run's model's: LaunchPlan.gemini_client, its model alias carried), AI-Scientist
      (its rendered .gemini/skills checked and replaced by Haskap's read-only copy) and Gas
      City (Gas City's own Gemini hooks from its pinned source by the pinned gc; in its
      terminal every command line but its hooks' through Haskap's checked shell, as "!"
      shell mode has no hook). Open: a live run on a Gemini API key.
- [x] pi: a catalog entry (earendil-works/pi v0.85.1, its own shrinkwrapped npm tree,
      hash-locked; every bash call and `!` command checked by Haskap's extension, run in the
      confined shell without the grant; nothing of the person's or a project's own), hosted for
      Bernstein, Ralph and AI-Scientist (a call's rendered skills checked, one --skill each).
      Any orchestrator's agent can be named by a task's leading "agent: <name>" line
      (host_agents.named_agent). Gas City's pi is interactive (its TUI), still open with its
      OpenCode.
- [-] Out of scope (not one of Haskap's 8 connections, each a closed-source program on an
      account of its own): Cursor CLI (AI-Scientist, Bernstein, Gas City), Kiro, Amp. Google
      Antigravity (`agy`: Gas City, Headless, Bernstein) would need a 9th connection kind (a
      Google account, its own client), a possible later addition.
- [x] Qwen Code: a catalog entry (QwenLM/qwen-code v0.27.2, its npm bundle hash-locked on the
      pinned Node; Haskap's settings as its system settings, which outrank a project's: YOLO
      from them so a project's own hooks stay withheld as upstream withholds them headless,
      Haskap's check before every run_shell_command and monitor, its web tools Haskap's, its
      MCP servers Haskap's alone; every command and hook through the confined shell without
      the grant), on every connection (forwarded on Chat Completions providers, translated on
      the rest). Hosted for Bernstein (its own `qwen` adapter: --approval-mode yolo, --model,
      --auth-type, --safe-mode/--bare dropped; its sub-agent tools off), tested jailed. The
      other orchestrators have no Qwen backend upstream. Spec Kit sets a project up for it.
- [x] An orchestrator's own grant variable (HASKAP_HOST_GRANT) is now kept out of the commands
      of a hosted pi, Gemini CLI and Qwen Code too (it was for Claude Code, Codex and OpenCode
      only): host_agents.without_grant_in_commands.
- [x] Aider: a catalog entry (Aider-AI/aider v0.86.2 from its pinned source, its own
      requirements with its GUI's, scraper's and help's, hash-locked): headless on the task with
      its own options from `aider:` lines, Aider's own settings for the run's model, its browser
      GUI as a preview entry point; every program it starts checked at exec, its grant guarded
      in-process. Its interactive help (/help <question>: llama-index and sentence-transformers
      on PyTorch 2.10.0's CPU build, none on an Intel Mac), its embedding model
      BAAI/bge-small-en-v1.5 pinned as optional data and read offline, the index it builds kept
      in its home; its scraper on Playwright's Chromium (Chrome Headless Shell 145.0.7632.6, the
      revision its Playwright 1.58.0 pins) and the pinned pandoc 3.13; both tested jailed.
      Hosted for Bernstein in a jail of its own (as goose), tested jailed.
- [x] GitHub Copilot CLI: a catalog entry (github/copilot-cli v1.0.112, Haskap's pinned binary of
      it, non-free in nonfree_upstream/), on every connection through its own custom-provider
      mode at Haskap's proxy (COPILOT_PROVIDER_*; re-hosted on the Copilot plan), offline (no
      sign-in, telemetry, update or GitHub server), Haskap's check as its PreToolUse hook (its
      Claude-compatible hook, the refusal's reason given as Claude's JSON answer), every command
      and hook through the confined shell (COPILOT_BASH_PATH) without the grant, a project's
      own hooks and MCP servers withheld (its folder never trusted). Hosted for Bernstein and
      Ralph (host_agents copilot-cli: its sub-agent and workflow tools off, the orchestrator's
      COPILOT_* variables cleared); tested jailed for both. Gas City's interactive Copilot: its
      terminal as a standalone provider of the city's, only in the city's work folders, each
      pre-trusted in its read-only config.json (no question); what a trusted folder would load
      that runs unchecked (.mcp.json, .github/mcp.json, .github/lsp.json, .github/copilot/,
      .claude/settings*.json, .vscode/mcp.json) covered there and in every folder above it in
      the run's scratch, a working copy with any of it refused; its bash and SHELL are
      Haskap's checked shell, so every line it runs (its tool's, a project's hooks' (a
      rewritten command is checked when it runs), its "!" lines) is checked, but its own user
      hooks' (Haskap's check, Gas City's from its pinned source by the pinned gc), which run
      confined; a lone `$` is refused, saying why; its extensions and session tools off, its
      MCP/LSP/trust files Haskap's and read-only (headless too). Tested jailed in a real city.
      The city's own .claude/settings.json (which Gas City merges into its Claude Code sessions'
      settings): read by Haskap before the city starts (gascity runner city_claude), its hooks of
      the events an orchestrator may add given after Gas City's own, each run by Haskap's checked
      shell; its deny and ask rules after Haskap's (host_agents.with_permissions); the file
      read-only to the whole jail (a city without one given Gas City's empty override, {}), so
      none can be added; tested jailed in a real city (its hook ran through the checked shell in
      every session, its deny rule given, the Mayor's write refused, Gas City's merge as
      upstream). Now its MCP servers, allow rules and other settings too, over Gas City's own defaults
      as Gas City merges them (its defaults approve every project server): its allow rules
      kept only where their tool is one Haskap already allows and does not refuse
      (host_agents.claude_allow_rules), additionalDirectories and disableBypassPermissionsMode
      given, defaultMode not; the project MCP servers it approves (enableAllProjectMcpServers,
      enabledMcpjsonServers, disabledMcpjsonServers, as Claude Code decides), read at each
      session's start from the .mcp.json files Claude Code reads for its folder
      (injail/claude_project_mcp.py, run by the wrapper first), each started by Haskap's
      checked server (checked, confined, without the grant, every program it starts checked
      at exec: exec_check_marked), ${VAR} given as Claude Code would but the grant's (""), a
      URL server only on loopback and never with a headersHelper, each given server's tools
      allowed whole (upstream runs its sessions with every tool allowed); its other settings
      under Haskap's own (host_agents.with_settings): look-and-behaviour settings as they are,
      statusLine/subagentStatusLine/fileSuggestion with their command by the checked shell, its
      env but Haskap's controls and what names a program a command runs; never its model,
      plugins, sign-in helpers, sandbox or disableAllHooks. What is not given is named in the
      run's outcome. Tested jailed in a real city (a server allowed, marked, its refused
      program failed at exec, no grant seen; a risky server refused; a disabled one not given;
      the status line run by the checked shell with the city's env). Also the rig's own Claude Code project settings (the
      working copy's .claude/settings.json and settings.local.json) under the city's, through
      the same controls (adapters/_shared/claude_project.py), each session's .mcp.json servers
      and CLAUDE.md files read in its own folder; tested in a real city. Each session's own folder's project settings, read as it starts
      (injail/claude_project_mcp.py "settings"): a worktree's own, a later change to them in the
      next session there, the Mayor's folder's (the city's own file not read again as a
      project's); a key both the city and the project set keeps the city's (a mapping merged under
      it, its enableAllProjectMcpServers where it sets one), as Claude Code keeps its flag
      settings'; tested in a real city. Now the working copy's URL MCP servers off this computer too (https, port 443): their hosts
      read by Haskap before the city starts, opened by the run's way out for this run alone (the
      city's LaunchPlan.hosts, network.input_hosts; each connection recorded), reached by each
      session through it (HTTPS_PROXY), a headersHelper by Haskap's checked shell; each session's
      own folder's CLAUDE.local.md by a folder of its own whose CLAUDE.md imports it; the task's
      trust lines (`copilot: --trust-folder`, `pi: --approve`, `codex: --trust-project`) left out
      of the task the city is given (agent_project.orchestrator_task; Bernstein, Ralph, Spec Kit
      and AI-Scientist-v3 the same), as a standalone entry leaves them out of its prompt; tested
      in a real city. Not applicable: a change made mid-session reaches only the folder's next
      session: 2.1.328 reloaded a changed user, project or local settings file mid-session but
      never its --settings file (its watcher skips the flag source; checked live on 2.1.328, not
      re-checked on the pinned 2.1.332), and Haskap
      gives a project's settings only there; every source it watches would open what Haskap
      withholds (the project and local sources: the raw file's hooks, .mcp.json, CLAUDE.md,
      skills and agents unchecked; the user source: what a session writes into its writable
      configuration folder; the managed source ranks above the flag settings).
- [x] Roo Code CLI: a catalog entry (RooCodeInc/Roo-Code cli-v0.1.17, the CLI's last release;
      the repository is archived): its release tarballs and Node 24.21.0 pinned by sha256 and
      size, its 9 packages by npm ci from the release's own package.json at its pnpm-lock.yaml's
      versions. On every connection through its Roo Code Router provider at Haskap's proxy
      (ROO_CODE_PROVIDER_URL, ROO_API_KEY; Chat Completions; re-hosted on plans); its folder in
      scratch with Haskap's global state, secrets and MCP settings read-only (telemetry off; the
      key it would write into global-state.json kept in memory); no hook of its own: Haskap's
      checked shell as its --terminal-shell (every command line checked, confined, without the
      grant), the git it runs itself through Haskap's tool shell; a project's own custom tools
      copied by Haskap into its read-only ~/.roo/tools (the project's covered), each code file
      checked by Haskap before it starts (Haskap's preload in its process; one refused, and it
      does not start), the person told which by sha256; a project's own MCP servers read from
      Haskap's copy of its .roo/mcp.json (the file kept read-only), each command line started by
      Haskap's checked shell (checked, confined, without the grant), every
      ${env:…}/${workspaceFolder} given by Haskap (the grant's never); in an orchestrator's
      other folders either is still refused; tested jailed (a stdio server and a custom tool
      through Roo, a risky server and a refused tool stopped). Every module its process then loads from outside its pinned installation is checked by Haskap
      as it loads (Node's own module hooks, import and require: what a tool imports from the
      copy's or the project's node_modules, found as Node would beside the project's .roo/tools;
      the bundle built for a .ts tool, wherever it came from), the bytes checked the bytes run, a
      long file in overlapping parts; one refused is not loaded (Roo goes on without that tool),
      named to the person; the bundler it runs for a .ts tool (the project's esbuild-wasm)
      through Haskap's checked shell (checked, without the grant, confined); each project MCP
      server started by Haskap's checked server (injail/checked_server.py: its line checked, run
      confined without the grant, its tree marked by a seccomp filter of its own), and every
      program it starts checked at exec by the broker's exec guard, which enforces for marked
      processes in its audit mode (execve_guard marked, LaunchPlan.exec_check_marked, carried for
      Ralph and agent jails); tested jailed (a .js tool's package and a .ts tool's bundle loaded
      and checked, two refused imports kept out; a server's allowed program ran, its refused one
      never ran). Not applicable (Roo runs a tool in its own process): a native addon's machine code (checked by path and sha256), code a
      tool evaluates itself or programs it starts (it runs in Roo's process), a .ts tool's
      relative imports outside .roo/tools; macOS servers confined only. On a machine too (remote guard "marked"). Haskap's web/ask tools as its MCP servers.
      Hosted for Ralph (host_agents roo-cli: new_task off, ROO_* cleared, --ephemeral dropped,
      print mode only, started only in its covered folders); tested jailed for both; its model
      info (context window, output limit) from the proxy's model listing (GET /v1/models: the
      run's model alone, with the limits Haskap uses for it, in the fields Roo's model list
      reads; the run's model on its grant, Grant.model). Two-connection hosting (agent_jails:
      host_agents.agent_jail_command, started by agent_jails), tested jailed; Ralph reaches it
      by a task's agent: line naming one per connection, in order (agent: roo, codex;
      host_agents.named_agent's index), a single name still both's.
      Bernstein and Gas City: neither pinned source has a Roo backend, so not a gap.
- [x] Kimi CLI: a catalog entry (MoonshotAI/kimi-cli 1.51.0, the last release that runs; its own
      release wheels with kosong and pykaos, checked byte for byte against the pinned source,
      hash-locked with its uv.lock's versions; ripgrepy built from source at install; the
      ripgrep 15.0.0 its Grep downloads pinned), on every connection through its OpenAI-
      compatible provider at Haskap's proxy (Haskap's read-only config.toml, the grant from its
      OPENAI_API_KEY override only; re-hosted on plans), telemetry and updates off, Haskap's
      check as its PreToolUse hook on Shell (foreground and background), failing closed (`||
      exit 2`: its hooks fail open), its grant guarded in-process (every command, hook,
      background task and MCP server without it), its own FetchURL/SearchWeb off in its agent
      and sub-agents (Haskap's web tools as MCP), its plugins and bin folders read-only. Hosted
      for Bernstein (host_agents kimi-cli: its Agent tool and sub-agents off, KIMI_* cleared,
      its subcommands refused); tested jailed for both. Gas City's Kimi over ACP, Gas City's
      default for it (`kimi acp`, which takes none of Kimi's own options): Haskap's wrapper
      starts it through Kimi's own CLI, inside its grant guard, by a launcher
      (shim/haskap_kimi_acp.py) giving every session the terminal's controls as KimiCLI.create's
      defaults (Haskap's read-only config.toml, its agent file, Haskap's MCP servers alone,
      --afk, --add-dir); its ACP server's Kimi Code login check is not asked (Haskap's provider
      signs in to its proxy); Gas City's ACP sockets under a short GC_HOME when the run's would
      pass a socket's path limit. Tested jailed in a real city. `kimi web` and `kimi vis` as
      preview entry points (Haskap's config.toml and MCP configuration at its share folder's
      places, read-only): its web server under the grant guard, each session's worker handed on
      to the same guard (grant_run --hand-on: given the grant, Haskap's agent file, every
      program it starts without it, confined; uvloop off in every guarded process so its
      subprocesses go through the guard); the visualizer given no grant; tested jailed (one
      prompt through the web interface, its commands checked, the grant in none).
- [~] Claude Code: the working copy's own Claude Code project configuration, which
      `--setting-sources ""` withholds whole (checked with the pinned binary, 2.1.328 then
      2.1.332: its settings,
      .mcp.json, CLAUDE.md files, rules and imports, agents, commands and skills), given through
      Haskap's controls (adapters/_shared/claude_project.py): .claude/settings.json and
      settings.local.json merged as Claude Code merges its sources, under Haskap's --settings;
      every hook by Haskap's checked shell, PreToolUse and PermissionRequest answers filtered
      (injail/claude_project_hook.py: an allow only for a tool Haskap allows, a rewritten
      command checked again, updatedPermissions never); deny and ask rules, allow rules by
      claude_allow_rules; other settings by with_settings; .mcp.json servers approved as
      headless Claude Code approves them (every one not disabled), each by Haskap's checked
      server, its programs checked at exec; CLAUDE.md, rules and imports read by Claude Code
      itself (--add-dir, CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD); agents by --agents
      (never their model, permissionMode, mcpServers, hooks); commands and skills by their own
      names, by a read-only folder of Haskap's holding them alone given as its project
      configuration root (--project-config-root with the project setting source, on Haskap's
      pinned 2.1.332 whose sha256 is checked: the working copy's settings, .mcp.json, agents and
      output styles take no effect natively and a skill written mid-run below the working folder
      is not found; its hooks and servers run in the working copy), else as the plugin
      "project"; the files read-only; what is not given named in the outcome. Hosted Claude Code too (Bernstein, Ralph, Spec Kit, Gas City), each session given its own
      folder's settings as it starts. Also its CLAUDE.local.md (which Claude Code reads only from
      a local setting source, whose settings.local.json hooks it would run unchecked), by a
      folder of Haskap's given by --add-dir whose CLAUDE.md imports it
      (injail/claude_project_mcp.local_md_stub): read by Claude Code itself at its own path, its
      @imports from its own folder, after the project's CLAUDE.md files and rules, read-only,
      labelled as project instructions (the "private project instructions" label is the local
      source's alone; no flag gives it), each hosted session's in its own folder; the
      frontmatter hooks of its agents (in their --agents definitions) and of its skills and
      commands (a copy of the file with them, beside links to the rest of its folder), each given
      as its settings' hooks are (checked_hooks); its URL MCP servers off this computer by https
      on port 443 through the run's way out at their hosts alone (LaunchPlan.hosts,
      network.input_hosts: opened for the run, each connection recorded; a hosted session's
      through the orchestrator's, Hosted.hosts), a headersHelper by Haskap's checked shell (one
      on another port or by http named); the person's Library folder given as a
      permissions.additionalDirectories folder of its --settings, not by --add-dir, so its
      CLAUDE.md is not read (2.1.328 read the CLAUDE.md files of --add-dir folders alone; not
      re-checked on 2.1.332).
      Tested jailed (its CLAUDE.local.md and import in the prompt, a Library folder's CLAUDE.md
      not and its file read; its skill's and its agent's hooks run by the checked shell; its
      https server reached through the way out at mcp.example.com:443 alone, its headersHelper's
      header sent; tested jailed on 2.1.332 with and without its configuration root). Left: the
      person's own Claude Code on a Mac (native, SUPPORTED_VERSION) and any pin not checked
      again keep "project:<name>"; the root's behaviour checked on linux-x64 alone (the flag's
      text is in all four pinned builds) (S).
- [~] Codex: the working copy's AGENTS.md read as its project instructions (it was off,
      project_doc_max_bytes=0; the pinned 0.171.0 reads it unless the project is marked
      untrusted). Its .codex/config.toml, which upstream loads only in a project the person has
      marked trusted (`codex exec` honours their config.toml's trust_level "trusted"): a task
      line `codex: --trust-project` is that mark for the run, Codex itself trusting nothing and
      Haskap giving the file's parts as -c settings (codex runner project_config): its MCP
      servers under their own names, one it starts through Haskap's checked server (its
      programs checked at exec), one by URL as given (never with the grant's variable); its
      command hooks by Haskap's checked shell, PreToolUse and PermissionRequest answers filtered
      by claude_project_hook.py; its mcp_tool hooks, each calling a tool of one of the project's
      own servers Haskap gives (never Haskap's or a pack's), one that may decide a tool call
      (its answer may rewrite the call, which Haskap cannot check again) only with a matcher
      naming exactly apply_patch or the project's own servers' tools; its other settings that
      change only how it works (project_config.CODEX_SETTINGS, leaf by leaf, a key Haskap's
      command sets kept Haskap's); never its providers, model, approvals, sandbox, features,
      profiles, sign-in, plugins, skills or agent roles (CODEX_NOT_GIVEN); what is not given
      (and .codex/rules) named in the outcome, and without the line the file named with the
      line that gives it. Tested jailed (its mcp_tool hooks calling its server's tool before and
      after the model's call; its include_environment_context read as Codex reads it). Hosted
      Codex too (Bernstein, Ralph, Spec Kit, AI-Scientist-v3): each session's own folder's (its
      -C, else its folder) .codex/config.toml, read as the session starts, given the same way
      with the task's `codex: --trust-project` line (injail/project_session.py, a key the
      session's command sets kept); tested jailed in Bernstein's worktrees. Gas City's Codex terminal too: its folders trusted by Codex itself, so each worktree
      folder's .codex stays covered (read-only, empty) and the premade worktrees' checkout skips
      it (skip-worktree: git's status clean, a commit keeps it); the rig's one commit's .codex is
      read on Haskap's side (gascity runner rig_files, sealed; the snapshot takes it from there,
      the working copy's own being covered in the jail too) and each terminal session in a
      worktree folder is given it by Haskap's session-start step (SESSION_HOSTS, the TUI started
      through injail/project_session.py, its "copies"), the folder trusted as Gas City trusts
      it; tested jailed in a real city (a polecat's terminal's project MCP server started
      through Haskap's checked server, checked). Left: the Mac app (no checked server there).
- [~] OpenCode: the working copy's AGENTS.md named in its instructions; its agents (.opencode
      agents and its opencode.json's, as text: no model or request overlays, deny and ask rules
      only) and commands (as text, a !`...` shell block run by Haskap's checked shell, the
      run's "shell": checked first, confined, without the grant; a pack's commands' too), the
      MCP servers of its opencode.json(c) under their own names, one it starts through Haskap's
      checked server, its how-it-works settings (compaction, tool_output, media, watcher,
      timezone, username, default_agent, worktree, mcp.timeout, under Haskap's), its deny and
      ask rules (after Haskap's), instructions and local references, given in Haskap's
      configuration (project_config.opencode_parts, opencode_merged); never its model,
      providers, policies, formatters, language servers, websearch or experimental (named).
      Its plugins (.opencode/plugin(s), each file or folder linked into Haskap's configuration
      folder and loaded in place, its folder read-only; a local folder its "plugins" names,
      before Haskap's own plugin) checked as they load: Haskap's preload in OpenCode's Bun
      process (BUN_INSPECT_PRELOAD, opencode_adapter/preload/haskap_preload.js) shows every file
      of each plugin's import graph (Bun's own scan and resolver, packages too) to Haskap's
      check before OpenCode starts, and every other file of code as it loads (a Bun.plugin
      onLoad, the bytes checked the bytes run); one refused does not load and OpenCode does
      without that plugin, named (the pinned 2.2.7 reads no .opencode/tool(s): a custom tool is
      a plugin's). Tested jailed (a plugin, its helper and a CommonJS package checked then run;
      a refused one not run; a command's shell block through the checked shell, by its
      server's command call). Hosted OpenCode too (Bernstein, Ralph, Spec Kit, Gas City,
      AI-Scientist-v3): each session's own folder's agents, commands (shell blocks by the
      checked shell, its configuration's "shell"), MCP servers, settings, rules and AGENTS.md,
      read as it starts, given as a configuration of the session's own over Haskap's
      (OPENCODE_CONFIG_CONTENT, injail/project_session.py), a folder named to its terminal
      (`opencode [options] <dir>`) read as that folder; an agent or command whose text names the
      grant's variable not given; tested jailed in Bernstein's worktrees (Bernstein now gives
      OpenCode its model as haskap/<model>, which its own adapter needs). Its plugins too: Haskap's configuration folder for the sessions (sealed) links plugin/
      and plugins/ to the folder each session's process works in (/proc/self/cwd), so each
      discovers its own folder's as OpenCode discovers a configuration folder's; each, and each
      local folder its "plugins" names, checked as it loads by Haskap's preload, which the
      session-start step gives it (every file checked again as it loads: the folders are the
      run's to write), Haskap's own plugin named after them so its hooks run last; a refused
      one named in the orchestrator's outcome; tested jailed in Bernstein's worktrees. Its
      plugin packages (npm or git "plugins" entries, which OpenCode installs itself): installed
      by Haskap before the run (injail/package_install.py: each into a folder of its own in the
      run's scratch by the pinned npm, scripts off, a git one over https alone at the commit it
      names, else as npm resolves it, through the way out: npm's registry and the git host,
      network.input_hosts, recorded), each named before Haskap's own plugin and checked as it
      loads, every file again; hosted, by each session's start step; tested jailed (standalone
      and in Bernstein's worktrees: an npm one and a pinned github one). On a machine too (2026-11-28): what a machine run brings back leaves out
      each place the jail binds read-only over one it writes (remote._map_mounts "covered":
      the jail could not change it), so the configuration folder's links to /proc/self/cwd
      are not brought back, and an absolute link in what does come back is still refused;
      tested in pieces (not on a real machine). A package named by ssh or git:// on github.com,
      gitlab.com or bitbucket.org is installed from its https form (project_config.https_of_git;
      npm and pi fall back to the same), pi's git packages too. Left: the packages' folders are
      the run's to write, not read-only (installed in the jail through its way out; a bind
      cannot be added inside the started jail and a chmod is the run's own to undo, so each
      load is checked again instead); AI-Scientist-v3's hosted sessions' packages: not
      applicable (it has no working copy, workspace: none, and its agents work in the study
      folders it makes, which name no packages; its runner now passes Hosted.hosts and its
      manifest has network.input_hosts, as Bernstein's, should one); a package by http, or by
      ssh or git:// on another host (named: unauthenticated transports, and no host known to
      serve https too); BUN_INSPECT_PRELOAD is Bun's undocumented variable, pinned by the
      jailed test (the pinned compiled OpenCode has its own bunfig and BUN_OPTIONS off, so
      bunfig preload and --preload do not reach it) (S).
- [x] Gemini CLI and Qwen Code: a project's own MCP servers, each under its own name, one it
      starts through Haskap's checked server (its programs checked at exec), one by URL as
      given; Haskap's copy of the project's settings read in place of the file
      (injail/file_swap.mjs by --import, which Gemini CLI's relaunch carries), those its
      mcp.allowed/excluded admit named to --allowed-mcp-server-names (upstream starts them all:
      Gemini CLI in a trusted folder, Qwen Code in YOLO); Gemini CLI's mcp.serverCommand too.
      Gemini CLI's project hooks (upstream headless runs a trusted folder's, warning) by
      Haskap's hook runner (injail/project_hook.py: named by id, so no project line is in its
      settings; its line by the checked shell; its env but what changes what runs; a BeforeTool
      hook's rewritten run_shell_command checked again, refused when Haskap refuses it). Qwen
      Code's project hooks stay withheld, as upstream withholds them headless until approved.
      A server naming the grant's variable, or named as Haskap's, is not given; what is not
      given is named in the outcome. Tested jailed. Hosted too (Bernstein, Ralph, Spec Kit, Gas City for Gemini CLI, AI-Scientist-v3): each
      session's own folder's settings, read as it starts, the copies written into the agent's own
      --import address and each Gemini CLI hook's entry into its command, so no file of the jail
      holds them (injail/project_session.py); a folder whose settings would turn the check off
      refused; tested jailed in Bernstein's worktrees (Gemini CLI on a Gemini key: its server
      called, its AfterTool hook run by the checked shell). Gemini CLI's tools.discoveryCommand (plain words, as Gemini CLI splits them; one with an
      operator, variable or glob not given, named) run by Haskap's checked shell, and each call
      of a tool it declares by Haskap's tool caller (injail/project_tool_call.py: `<callCommand>
      <tool>` by the checked shell, told it in the agent's environment, HASKAP_TOOL_CALL);
      tested jailed (its discovery and call checked, the tool's answer the model's). Qwen Code's the same way (injail/project_config.qwen_tools:
      Haskap's copy of its settings, the tool caller told in its environment), in the entry and
      hosted; Qwen Code 0.27.2 itself runs a discoveryCommand only with
      QWEN_CODE_LEGACY_MCP_BLOCKING=1 (its default background MCP discovery skips it), so by
      default it is not run, as upstream; tested jailed with and without that variable.
- [~] GitHub Copilot CLI: upstream's headless run trusts no folder unless told (--trust-folder),
      and Haskap's matches; a task line `copilot: --trust-folder` gives the project's own MCP
      servers (.mcp.json, else .github/mcp.json) through Haskap's checked server by
      --additional-mcp-config, under their own names; its hooks (.github/hooks, its repository
      settings' hookDirectories and hooks, Claude Code's settings' hooks, which a trusted
      folder's run reads too), each line by Haskap's checked shell, a preToolUse or
      permissionRequest hook's answer filtered (injail/copilot_project_hook.py: a changed shell
      command, modifiedArgs or updatedInput, checked again, refused when Haskap refuses it), in
      its own hooks folder and user settings after Haskap's; its repository settings that change
      only how it works (project_config.copilot_settings); Copilot CLI itself still trusting no
      folder. As its --trust-folder trusts only the folder it runs in, no folder above the
      working copy is read. Its .github/lsp.json (which Copilot CLI reads trusted or not): with
      the line, Haskap's copy of it, each language server started through Haskap's checked
      server, bound read-only over the file (LaunchPlan.swapped: the broker binds a sealed copy
      over a project's file, the folders on the way bound again), its lsp tool on; without the
      line, its lsp tool off (--excluded-tools=lsp), named. Its plugins (enabledPlugins from a
      marketplace, its built-in awesome-copilot or one its extraKnownMarketplaces add): each
      marketplace pinned on first use (its source's sha, else the commit its ref names then;
      fetched by Haskap outside the jail, https only, no git configuration of the person's; the
      commit and its tree's sha256 in Haskap's data, the tree accepted only with that hash, a
      newer commit not followed, as upstream keeps what it installed), each plugin given by
      --plugin-dir as a read-only copy in the run's scratch, its hooks by the checked shell
      (preToolUse and permissionRequest answers filtered), its MCP servers, language servers and
      agents' mcp-servers through the checked server, its extensions off, named
      (adapters/copilot_cli_adapter/plugins.py). Without the line all of it is named with the
      line that gives it. Tested jailed (its sessionStart hook by the checked shell, its
      preToolUse rewrite to a refused command refused, Claude Code's PostToolUse hook run; its
      language server through the checked server, its answer the model's; a git marketplace's
      plugin pinned and its skill, hook, MCP and language servers run through Haskap). Hosted
      Copilot CLI too (Bernstein, Ralph, Spec Kit): each session's own folder's
      servers, with the task's `copilot: --trust-folder` line, by --additional-mcp-config, read
      as it starts, and its hooks and repository settings in a Copilot home of the session's
      own (Haskap's settings with the folder's hooks, each line by the checked shell, and its
      how-it-works settings; every other entry a link to the shared, read-only one, and what
      Copilot CLI writes there, its session state, logs, session store, settings lock and
      plugins' data folder, a link to a folder of the session's own; Copilot CLI reads them as
      the session starts and not again, checked). The home is read by the session's start step
      and written by Haskap outside the jail, into a folder the jail sees read-only (the
      orchestrator's offered_skills, sealed; the request over the skill service's socket:
      harness.entries.copilot_sessions), so no other session's agent can change it before
      Copilot CLI reads it (done 2026-11-28; was: written by the start step in the jail, where
      every program is the same user). Its plugins too: each marketplace and plugin repository
      the working copy's settings name pinned and fetched before the orchestrator starts, as
      the entry pins them (copilot plugins.prefetch, outside the jail; a copy of each tree in
      the run's scratch, sealed); a session's folder's plugins found there (or in a directory
      marketplace in the folder) as it starts, sent to the same service, which makes each copy
      in a folder of Haskap's own, rewrites it there as the entry does (hooks by the checked
      shell, MCP and language servers and agents' mcp-servers by the checked server) and only
      then puts it where the jail reads it, given by --plugin-dir; one of a marketplace the
      working copy did not name as the run started, named (done 2026-11-28). On a machine,
      which Haskap cannot write into, neither the session's home nor its plugins are given,
      named. A plugin (entry or hosted) reached through a link, or naming a file of it through
      one, is not given: Haskap reads plugins outside the jail, and a link would reach the
      person's own files (fixed 2026-11-28). Tested jailed in Bernstein's worktrees (the
      folder's hooks; a git marketplace's plugin: its skill, hook and MCP server through
      Haskap). Left: a hosted session's project language servers stay off (its lsp tool:
      --excluded-tools=lsp), named: no file can be bound over another inside the orchestrator's
      jail (every program there is in a Landlock domain, which may not mount), and the pinned
      1.0.112 reads .github/lsp.json at that path alone, from the repository's root to its
      folder, trusted or not (its native runtime names only it and the user's lsp-config.json;
      no option or variable points it elsewhere: checked in its 1.0.112 binary, 2026-11-28),
      so a project's raw file would be read; disabling its servers by name in Haskap's user
      settings would not hold, as a session can add a server to the file between Haskap's
      reading it and Copilot CLI's (M). A plugin's copy is read-only, where upstream's install
      folder is writable (its data folder, plugin-data, is writable): a writable copy would let
      a session change a file of it that starts programs before Copilot CLI next reads it, and
      the pinned binary reloads language server configuration from disk (/lsp reload, its file
      watcher), so every load could not be kept checked (S). Its terminal in Gas City too: its folders trusted by Copilot CLI
      itself, so what they would load stays covered there and the premade worktrees' checkout
      skips it (skip-worktree); the rig's one commit's files of it read on Haskap's side
      (sealed) and each terminal session in a worktree folder given them by Haskap's
      session-start step as a hosted Copilot CLI is, the folder trusted as Gas City trusts it; a
      working copy with that configuration no longer refused; tested jailed in a real city.
      2026-12-02: pin moved from v1.0.112 to v1.0.119 (f2d66f78770f), what changed in
      1.0.113-1.0.119 checked against the binary offline: its new `env` setting (1.0.116,
      variables for every shell, hook, MCP and LSP server and extension it starts) works from
      user settings only (a repository's .github/copilot/settings*.json or .claude/settings*.json
      `env` is not applied, even in a folder it trusts), Haskap's sets none, and Haskap gives a
      repository's settings only by name (not `env`: named as not given); its extensions
      setting is now extensions.enabled (Haskap's settings set it false beside the legacy mode,
      an extension in its user folder not started with either, the file read-only; since
      given, checked: below); a
      --plugin-dir plugin's hooks run in a folder it does not trust (1.0.119; they did in
      1.0.112 too), which in Haskap are only the copies it rewrote (checked shell and server);
      a workspace's .mcp.json and .github/mcp.json are read as JSONC (1.0.115) and still only
      in a folder it trusts, so Haskap reads them as JSONC with the trust line; a hook from a
      hooks file has COPILOT_HOOK_DIR its file's folder, which Haskap now gives the project's
      hooks (they run from Haskap's copy in its hooks folder); .github/lsp.json is still strict
      JSON, read at that path alone, with no option, setting or variable to point it elsewhere
      or turn it off (`copilot help lsp`, its settings catalog), so the hosted session's lsp
      item above stands.
      2026-12-02: its extensions, which Haskap had turned off (extensions.enabled false), are
      given in its standalone run, each file of their code checked by Haskap as it loads
      (adapters/copilot_cli_adapter/extensions.py, shim/). Checked against the pinned 1.0.119
      offline: it runs each extension in a process of its own, itself started again from its
      native runtime as `copilot <package>/preloads/extension_bootstrap.mjs` (its index.js
      imports that file of its own package, which imports the extension with its bundled SDK
      resolved); it reads no NODE_OPTIONS (a single-executable build), so no preload can be
      given; it leaves its provider's variables (the grant's) out of an extension's
      environment, but an extension's joinSession({requestedEnvironmentVariables}) is approved
      by --allow-all in a -p run and was given the grant's value, and its rule
      `--deny-tool=extension-env-access` denies that (the extension then does not load, as on a
      person's No); its session.provider.getEndpoint is off unless
      COPILOT_ALLOW_GET_PROVIDER_ENDPOINT is set, and it refuses an extension's update of the
      environment-configured provider. Haskap unpacks its package (its copilot.tgz asset) in
      the run's cache folder itself, read-only (sealed; the broker no longer binds a sealed
      folder writable again for a file swapped inside it), and reads a stub of Haskap's in its
      bootstrap's place: the process restarts itself in a Landlock domain of its own
      (process.execve through injail/tool_shell.py, the same pid, so its parent check holds),
      Node's module hooks then check every file it loads from outside the pinned package (the
      extension's, every import and require, every worker thread's), the bytes checked the
      bytes run, and Copilot CLI's own bootstrap runs unchanged. Its gates as upstream's -p run
      has them: experimental (a task line `copilot: --experimental`, kept in Haskap's settings
      as its flag would save it), a project's only with GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true
      (a task line of that text; no folder trust needed, as upstream's -p run needs none), each
      launch approved by --allow-all as upstream's is. Tested jailed against a stand-in model: a
      project extension's tool runs, its .mjs, .cjs and worker files checked, one refused not
      loaded and named in the outcome, one asking for the grant denied, its process unable to
      read the CLI's environment and the grant probe finding nothing.
      2026-12-02, later: given the same way in an orchestrator's sessions (Bernstein, Ralph,
      Spec Kit) and Gas City's terminal. host_agents reads the orchestrator's task for the two
      lines (each kept out of the orchestrator's task, as the trust lines are) and tells Copilot
      CLI's adapter, whose own task there is a placeholder; the package is unpacked in the
      hosted scratch's cache and Haskap's stub written over its bootstrap there, both sealed
      (an orchestrator's LaunchPlan carries its agents' sealed folders but no swapped file);
      every launch is started by the same stub, restart and checks, in the orchestrator's jail;
      a refused file is named in the orchestrator's outcome (host_agents.not_given, the
      extension's list in the hosted folder). The wrapper clears an orchestrator's own
      GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS: the person's line gives it, as in its own run.
      Upstream's gates per mode (`copilot help extensions`, the pinned 1.0.119): a headless
      session's as its -p run's above (--allow-all approves each launch; a project's only with
      the variable); an interactive one loads them "once you trust the folder and approve the
      launch": Haskap already trusts each folder it offers Gas City's terminal in (config.json,
      read-only, so it asks nothing), and every session has --allow-all (Gas City adds --yolo),
      which upstream takes as approving every extension launch without saving an approval, so
      none is asked; nothing stricter or looser than upstream with those flags. The prompt-mode
      line does nothing there, as upstream's variable does nothing outside -p. Tested jailed
      against stand-in models: Bernstein's two attempts each loading its worktree's extension
      (its .mjs and .cjs checked, one refused not loaded and named in the outcome, its tool
      offered to the model, its process without the grant or Haskap's variables, unable to read
      the CLI's environment, the grant probe finding nothing:
      tests/entries/test_hosted_project_config.py), and a real Gas City polecat's terminal
      loading its worktree's extension, checked, with no trust or launch question
      (tests/entries/test_gascity_adapter.py).
      2026-12-10: (1) code an extension builds from a string is checked as it is built, by the
      same hooks module, in every thread: a function from the Function constructor or its
      async and generator kin (the function built, its body compiled but not run, its text as
      the engine keeps it checked, then returned), vm's Script, runInThisContext, runInContext,
      runInNewContext and compileFunction (SourceTextModule where Node has it), a module
      compiled from a string (Module.prototype._compile called by code, not by Node's loading
      of a file, which the load hook checks), a worker from a string (`eval: true`). Each is a
      stand-in for Node's own (a Proxy for a constructor: `instanceof`, subclasses and
      `.constructor` hold), which passes the call on unchanged once allowed; a refused one
      throws an EvalError, named in the outcome. What Copilot CLI's package or Haskap's folder
      builds is not checked (the caller known by its stack: its bootstrap's watchdog worker);
      a frame naming a file given to vm or _compile is not taken as theirs. Not checked: eval,
      and it cannot be without breaking upstream behaviour. A stand-in for the global eval makes
      every direct `eval(...)` an indirect one: run in the global scope instead of the caller's,
      its strict mode lost, so code that reads its own variables through it breaks (the common
      `eval("require")` of bundled CommonJS packages, checked: it works now and would throw);
      V8's one hook that sees eval's text (its code-generation callback) is Node's own and not
      reachable from JavaScript, and Node's only switch there
      (--disallow-code-generation-from-strings) refuses eval rather than checking it. So these
      checks are not a boundary against an extension that means to get past them (eval, or the
      Function of another vm context, runs what it builds unchecked); the file that calls eval
      is checked as it loads. pi's and Roo Code's preloads still check no string-built code.
      (2) An extension that asks for the grant's variable among its requestedEnvironmentVariables
      now loads, without it: the SDK's extension module (its bundled extension.js) is served,
      by the load hook, however it is reached (import or require, its two names or its path),
      as Haskap's module (shim/haskap_extension_join.mjs: everything the SDK exports, its
      joinSession taking the grant's variable out of the request), so it joins as upstream's
      does where that variable is unset (upstream asks for and gives nothing it does not
      have), its other names asked for as it asked; named in the outcome. Read in the pinned
      package: the SDK sends the names with session.resume and writes what is granted into
      process.env; the CLI (its native runtime) asks the person, --allow-all approves. The rule
      stays as the guard: an extension that asks past Haskap's module (the SDK's own by the
      address Haskap's module imports it by) is denied and not loaded. Tested jailed (an ES
      module and a CommonJS one by the SDK's two names, one by its path; the one past it). Checked against the binary: with the rule, an extension asking for
      GITHUB_TOKEN, OPENAI_API_KEY (both set in the CLI's environment for the check) or an unset
      name loads and is given nothing, so only a request naming the grant's variable was ever
      refused; without the rule the grant's value was handed over. (3) The person's own
      extensions (their Copilot folder's extensions: $COPILOT_HOME, else ~/.copilot, as upstream
      reads them) are copied into the run's own extensions folder with the --experimental line,
      standalone and hosted, each checked as it loads like a project's; links followed as
      upstream follows them, but none into the rest of their Copilot folder (sign-in, sessions,
      settings, approvals: never given) or a folder that holds credentials
      (sandbox.secret_paths), each such named; of their settings only
      `extensions.disabledExtensions` is read, carried into Haskap's settings, so one they
      turned off stays off (project ones too). A copy, not their folder: a
      jailed run must not write code into a folder their own Copilot CLI runs unjailed later, so
      what the run changes or adds there stays in the run. (4) In Gas City's terminal
      `/extensions manage` and `/extensions mode` cannot save a choice (its settings are
      Haskap's, read-only: they hold its check), and checked with the real terminal: the choice
      does not hold for the session either, as Copilot CLI applies it only once saved; it says
      "Failed to update extensions" / "Failed to set extension mode" (the settings file is a
      bind, so its rename fails with EBUSY), the extension keeps running and extensions stay
      enabled (tests/entries/test_gascity_adapter.py). A person keeps one off with their own
      settings' disabledExtensions (3). Still not given, by design: without the task line the
      terminal cannot turn extensions on (`/settings experimental on` saves to that file too),
      and a repository settings file's `extensions` or `experimental` is named as not given.
- [~] pi: upstream's headless run ignores a project's resources without a saved trust decision
      ("ask" as "never"), and Haskap's matches; a task line `pi: --approve` (its own flag) gives
      its skills (.pi/skills, .agents/skills) by --skill, its prompt templates by
      --prompt-template, its .pi/SYSTEM.md and APPEND_SYSTEM.md, read-only; its extensions
      (.pi/extensions, each file and folder as pi discovers them, by -e, in place, the folder
      read-only), each checked as it loads: Haskap's preload in pi's Node process (--import,
      pi_adapter/preload/haskap_pi_preload.mjs) shows the code of every file jiti runs
      (vm.runInThisContext: the extension, its files, its packages) and every module Node loads
      from outside pi's installation and Haskap's folders to Haskap's check first, the code
      checked the code run; one refused fails to load, and pi, as for any extension that fails
      to load, stops saying so; its .pi/settings.json packages: an npm one installed from npm's
      registry into the run's scratch by the pinned npm (the Node toolchain's 11.20.0, on pi's
      Node), scripts off, a local one given in place, each in Haskap's settings with its
      filters, their extensions checked as they load; a git one cloned over https alone into the run's scratch as pi clones one (its ref
      checked out, its dependencies installed in it as pi installs them, scripts off, through
      the way out to its host: network.input_hosts, recorded), one by ssh, git:// or http
      named; its other settings named.
      Tested jailed (an extension, its file and package checked then run; a refused one; a local
      package's; an npm package installed, network-gated). Hosted pi too (Bernstein, Ralph, Spec
      Kit, Gas City, AI-Scientist-v3): each session's own folder's, with the task's
      `pi: --approve` line, read as it starts (its SYSTEM.md and APPEND_SYSTEM.md by
      --system-prompt and --append-system-prompt, its extensions by -e with the preload by
      NODE_OPTIONS); tested jailed in Bernstein's worktrees. A hosted session's packages too: with the task's `pi: --approve` line the orchestrator's
      way out reaches npm's registry and the git hosts the working copy's packages name (443,
      recorded), and each session's start step installs its own folder's (npm by the pinned npm,
      git cloned over https, scripts off), each given by -e, a package with no pi resources
      loading nothing as its settings would; tested jailed in Bernstein's worktrees. A hosted session's package entry with
      filters is given file by file, exactly the files its filters leave (-e for each
      extension, --skill, --prompt-template, --theme), computed by Haskap with pi's own
      matching rules (injail/pi_filter.py, from pi's package-manager.ts: include, !exclude,
      +force-include, -force-exclude, autoload false, a package's manifest and folders, minimatch's
      * ? ** with no dot matching, checked against minimatch; tested on package folders, include,
      exclude, force, autoload false, manifest); pi takes no path for a settings
      file and a hosted session's agent folder is shared, so no settings file is given. Left,
      named: a filter with brace, bracket or extglob patterns, a manifest glob entry, or an
      ignore file (.gitignore, .ignore, .fdignore) in a folder pi would read it from (S);
      AI-Scientist-v3's: not applicable (no working copy, workspace: none; its runner passes Hosted.hosts, its manifest network.input_hosts, as Bernstein's).
- [x] Every skill pack offered to every hosted agent that reads skills: all 45 packs list Claude Code, Codex and OpenCode.

## 2. Entries with features cut silently

- [x] ai-scientist-v3: done: 5 of its 6 agents, its container phases (task drafting, final
      evaluation, review, revision), Autoillustrate, every Hydra override (investigate's own
      settings among them), resume, `review`, `doctor` and `inspect`, pi, Gemini CLI, GPU
      presets. Out of scope: cursor (closed, its own account).
- [x] bernstein, ralph-orchestrator: Claude Code, Codex and OpenCode (OpenCode in Haskap's
      agent jails too; the wrapper clears every OPENCODE_* variable an orchestrator sets, e.g.
      Bernstein's OPENCODE_PERMISSION, and drops --auto and --server); their Claude-plan
      machine exceptions removed (OpenCode re-hosted there). Their other upstream agents: see 1.
- [x] gascity: Claude Code, Codex, OpenCode, pi, Gemini CLI, GitHub Copilot CLI and Kimi CLI as
      its terminal agents (host_agents interactive). OpenCode's TUI on tmux (the city's
      `supports_acp = false`: `opencode acp` is not what Haskap's wrapper offers); Kimi CLI as
      Gas City's ACP server, its default, with its terminal's controls as its sessions' defaults, each shell checked by Haskap's plugin; pi's TUI with Gas
      City's own hooks extension from its pinned source; Gemini CLI with Gas City's Gemini
      hooks and a checked terminal shell; Copilot CLI as a standalone provider in pre-trusted,
      covered work folders, every line through the checked shell but Haskap's own hooks'; Kimi
      CLI's sessions over ACP (its Shell tool checked by its hook). The orchestrator's PATH follows each agent's
      own, so its sessions run gc; an orchestrator's jail now reads its agents' adapter files
      (OpenCode's plugin, pi's extension), which had kept them from starting in any
      orchestrator's jail. Tested jailed in a real city for each: a typed `!` (or shell-mode)
      line checked, a risky one refused, gc reachable. Gas City's own OpenCode plugin
      does not load on the pinned OpenCode, upstream's own (its {id, setup} API). Both plans
      on a machine now through OpenCode re-hosted: the run's grant is re-hosted when its agent
      needs it (LaunchPlan.plan_rehosted, for Bernstein, Ralph and AI-Scientist too, where this
      had only been claimed by the support rules); its machine exceptions are gone.
- [x] spec-kit: every one of its 43 integrations (read from its pinned registry), init's
      options (integration options, preset, extensions, trust flags) and its further commands
      after init (`specify:` lines: extension, preset, integration, bundle, artifact, event,
      check), its catalogs and downloads on GitHub (live-checked). Its SDD cycle runs as
      Haskap's host workflow (skills_from_workspace) and as its own workflow engine (entry
      point workflow: `specify workflow run`/`resume`, speckit by default, bugfix, assess, an
      added one or a .yml in the working copy): its prompt and command steps start Haskap's
      hosted agent for the step's integration (claude, codex, opencode, pi, gemini, qwen,
      copilot, kimi, goose) through host_agents' wrappers on the run's connection (Claude Code
      on the run's model, spec-kit's skills checked and offered as rendered skills: the check
      now takes their user-invocable and disable-model-invocation keys); its gates are asked of
      the person through Haskap's ask tool on a pseudo-terminal the shim answers (no answer:
      the gate's own reject); every other program it starts runs without the grant, confined,
      each checked at exec. Verified jailed (Claude Code, Codex, and each other host's command
      step: pi, Gemini CLI, Qwen Code, Copilot CLI, Kimi CLI, goose, OpenCode, against stand-in
      models). Codex runs its steps in a
      jail of its own, init run inside the workflow for it: the working copy's .agents/skills
      (which Codex always loads and reloads mid-call) are covered there, its relay wrapper has
      Haskap check that folder first, and its launcher gives Codex only the checked copy as its
      home (a home of its own beside the Claude Code plugin folder, so its skills keep their
      names and `$speckit-<command>` reaches the skill's text; tested jailed). Gemini CLI and
      Qwen Code read their project commands, and Copilot CLI its project skills, as without
      Haskap. pi, Kimi CLI, OpenCode and goose are given spec-kit's commands as their own
      (host_agents project_commands): pi's .pi/prompts by --prompt-template; .kimi-code/skills
      as a Kimi CLI skills folder (extra_skill_dirs); OpenCode's commands run as OpenCode runs
      one: the pinned spec-kit (through v1.4.5) runs `opencode run --command`, which the pinned
      OpenCode's run no longer takes, so its wrapper fills the command in as OpenCode does and
      gives it as the message, each shell interpolation through Haskap's checked shell, a
      command naming its own agent, model or sub-agent refused. goose's recipes are checked first
      (only goose's built-in extensions), goose running in spec-kit's jail, whose every program
      is checked at exec.
- [x] The other own-client entries researched against upstream (2026-11-26): every gap found
      is listed, entry by entry, in section 7.

## 3. Features cut by a written rule (docs/guides/entries.md, "These are the only features that stay out")

These rules are excuses written by earlier agents, not the owner's policy. Every one is a bug:
support the feature, then delete its excuse from docs/guides/entries.md. Same for every manifest's
`exceptions:` list (section 4).

- [x] goose's local inference: done ("inference: goose" on the Local connection: its local
      provider runs the person's picked GGUF model in its own process, given by its path,
      read-only in its jail: a new manifest models.local_inference makes Haskap's installed local
      models readable; checked live with Qwen3.5 4B, the task done in its jail). godogen's GPU asset
      generation: its own item (below). Done: VideoLingo's Demucs
      (installed as upstream's installer does, htdemucs weights pinned; tested in its jail).
- [~] Game Dev Skills' steam-publish, unity-* and unreal-*: all offered (with the router).
      SteamCMD a non-free entry (SSA from Open Terms Archive's record, 2026-09-10; launcher seeds
      ~/Steam; 32-bit build on the system's libc; tested jailed: `steamcmd +quit` updated itself
      through the way out); a companion's pack.account is now bound in its users' runs (broker
      _companions; tested jailed: Game Dev Skills' jail sees SteamCMD's ~/Steam). Unity: a
      non-free unity-cli entry (Unity CLI 1.1.0 pinned by the sha256 of Unity's own version
      manifest; Unity ToS 2026-11-16 pinned as an html_element extract of unity.com's page; the
      agent drives Unity only through `unity`, 17.2(ff)/§26), the person's editors folder bound
      read-only by the new pack.own_programs. Unreal: a non-free unreal-engine entry (Epic's EULA
      pinned from the Internet Archive's 2026-03-01 capture, epic's page 403s; its 6(e) no-AI-
      training clause asked about), the person's engine folder read-only with UnrealEditor-Cmd and
      RunUAT.sh on PATH, its Saved/Intermediate/DDC writable. Tested with stand-ins in the real
      jail. Unity's sign-in, against the real CLI 1.1.0 (installed in a scratch home, acceptance stood
      in in-process, never recorded; no real sign-in): Haskap's `unity` runs it with the kernel
      keyrings refused (add_key/request_key/keyctl ENOSYS), since in a sandbox it keeps its
      sign-in in the kernel keyring (keyutils), a sandbox's own; refused, its credential is its
      file under ~/.local/share/unity-keyring in the account folder (`unity doctor`: backend
      file); its folders .config/unityhub (not UnityHub), .local/share/unity-keyring,
      .config/unity3d, .local/share/unity3d; bin/unity a program, not a link (a link was refused
      at install). The browser sign-in is offered (`unity auth login`: its link shown in the
      guided terminal; the CLI waits on Unity's own channel, no callback to this computer), then
      Unity Personal (`license activate --personal --accept-eula`) only on the person's yes to
      the Unity Editor Software Terms; tested in the real sign-in sandbox with a stand-in
      loopback OAuth callback reached from the host. A serial activated alone shows as signed in:
      the account's state_also names the Unity Licensing Client's serial-based licence file at
      Unity's documented Linux path (home/.local/share/unity3d/Unity/Unity_lic.ulf); tested in the
      real sign-in sandbox with a stand-in. Open: that path not observed with a real serial
      activation (S); no real Unity or Unreal run here (no account).
- [x] VideoLingo's cloud dubbing voices on the person's accounts (Fish Audio clone/preset,
      SiliconFlow FishSpeech preset/custom/dynamic and CosyVoice2, 302.ai F5-TTS), OpenAI's
      voices through Haskap's speech route (network.speech), cloud recognition (ElevenLabs;
      MAI-Transcribe on Azure Speech); MAI-Transcribe through OpenRouter (recognition: mai
      with mai: openrouter, or by default when no Azure Speech account is connected: its own
      request to openrouter.ai stood in for in its jail, models.intercept, and sent to the
      proxy's new /audio/transcriptions route, harness.runtime.transcription, manifest
      network.transcription, on the run's grant; paid by the person's OpenRouter key on any
      connection, its audio's length measured from the WAV/MP3 in the request, reserved at
      $0.10/hour, config/transcription-prices.yaml, read 2026-11-26, and charged OpenRouter's
      usage.cost; tested in its real jail against a stand-in OpenRouter, not live: no
      OpenRouter key here); GPT-SoVITS (below). Not Haskap's to add: custom_tts. Done also:
      video-site downloads (a task's url:, its
      pinned yt-dlp with Deno, cookies.txt input, ytb_resolution; checked live on YouTube);
      Edge TTS, its default voice (tts: edge; checked live, Spanish dub). ONNX Runtime 1.31's
      telemetry to Microsoft was found leaking through web: public: ORT_DISABLE_TELEMETRY=1 now
      set for every entry's jail (broker).
- [x] Blender MCP: Sketchfab, Poly Pizza, Hyper3D (hyper3d.ai or fal.ai), Hunyuan3D, Meshy,
      Tripo, World Labs, Premium, each on the person's own account (Hunyuan3D's local-server
      mode still open).
- [x] Game Dev Skills' art generation: Haskap's image and Gemini routes, and fal.ai, BFL,
      Ideogram, Stability, Replicate, Tripo, Meshy and ElevenLabs on the person's accounts.
- [x] godogen's asset-gen paid APIs (Gemini images via Haskap's route, Grok on xAI, Tripo),
      its Python, rembg model, FFmpeg, ImageMagick, tripo CLI; its proof video.
- [x] Haskap's Gemini route: Google's Interactions API (Gemini TTS) and Voices API (voice
      design, listing), used by godogen's asset-gen: making one reserved at a bound from its
      text and charged from its reported usage; reading, listing, cancelling and deleting
      passed on free (proxy _gemini_resource). A streamed interaction is not offered yet;
      Lyria (music) awaits a pinned price.
- [~] godogen's local generators (htdt/godogen_assets @ d637eba8; no licence file at that
      commit): done: nothing of it is in godogen's installation (godogen installs and runs
      without it, its asset-gen on the paid APIs); it is the optional data set godogen-assets
      (with Make-It-Animatable @8fb51382 and its submodules Auto-Rig Pro @614be17f and the 3DGS
      Render add-on @c87e663b, and FBX2glTF 0.9.7, kept a program), fetched only once the person
      says yes to its having no licence on a run's page (its terms: choosealicense.com's "No
      License"; FBX2glTF's Autodesk FBX SDK named), then its parts' environments installed
      (install.environments with_data), its checkout made from it (pack.checkout optional:
      copied into Haskap's data, bound read-write, bin/ first on PATH, GODOGEN_ASSETS, recorded
      by the brief in .godogen_assets for publish.sh), and the sets laid out in it fetched only
      then (hub; pack.checkout data). image (qwen-image: torch 2.14 CUDA 13, diffusers
      @8b3c707e) and voice (qwen-tts @022e286b) gpu: nvidia environments with Qwen-Image-2.1
      (Qwen Research License, asked) and Qwen3-TTS VoiceDesign and Base first_use GPU sets as
      the Hub's cache; rig (rig/.conda: Make-It-Animatable's requirements on PyTorch 2.1.2's CPU
      build, torchvision 0.16.2, torch-cluster 1.6.3+pt21cpu, pytorch3d 0.7.7+pt2.1.2cpu, bpy
      4.3, gradio 6.28.0; fvcore and iopath built from their sdists) and lipsync (lipsync/.venv:
      mediapipe 1.0.1) on any computer, as upstream runs them on the CPU; Make-It-Animatable's
      weights (first use, asked: 2.4 GB) in its folder, Blender 4.5.14 at deps/blender, Rhubarb
      1.14.0 and the Face Landmarker model in lipsync/; the brief has the host build MIA's
      skeleton templates once (make_templates.py) and quantize qwen-image once. Checked here:
      rig and lipsync built with Haskap's installer, and from such a checkout upstream's
      bin/mia-rig --help, lipsync --help, asset-blender, Blender, Rhubarb and FBX2glTF ran,
      make_templates.py, mia-rig on MIA's smplx.glb (with its Standard Run clip, 19 s, CPU) and
      lipsync on the rigged example with a short wav (RENDER_CPU=1 --no-render: mouth rig, speak
      clip, check sheet). lipsync in Haskap's real jail: mediapipe imports sounddevice, which
      loads the computer's own PortAudio (a 19.7 with a PulseAudio backend fails to start with
      no audio server, as in a jail): the lipsync environment loads, as its Python starts,
      PortAudio 19.7.0 built at install with the pinned Zig and no host audio API (soname
      libportaudio.so.2, which sounddevice's load finds first; PyEnvironment.preload
      "{install}/..."); and MediaPipe's tcmalloc stops without /sys/devices/system/cpu, which
      every jail now shows read-only (host_view SYS, the only part of /sys shown; glibc's
      sysconf reads it too). Checked in the real jail (the broker, bubblewrap, a stand-in
      installation with the real environments and sets): mediapipe imported with no audio
      device, make_templates.py, mia-rig on MIA's obama.glb, and lipsync to a short voice line
      (RENDER_CPU=1 --no-render: mouth rig, speak clip, check sheet)
      (tests/entries/test_godogen_adapter.py, where godogen with those parts is installed).
      Every first-use set that waits for a yes (its own terms or its size: godogen_assets, Qwen-
      Image-2.1, Qwen3-TTS, Make-It-Animatable's weights; Paper2All's marker and Paper2Video
      models; DiffDock's ESMFold) has the person's answer kept once
      (harness.entries.optional_terms: who, when, where, the terms' sha256, so changed terms are
      asked again): turned on or off in the entry's Setup (Optional downloads), or asked about
      at most once on a run's page, never waited for (the run goes on at once without it; a yes
      is fetched by the next run; "Not now" or no answer is never asked again on a run, only
      offered in Setup). mesh (gen3d, TRELLIS.2 @75fbf018) on an NVIDIA GPU: mesh/.conda (Python
      3.10, torch 2.6.0 cu124, flash-attn 2.7.3's wheel, mesh/requirements.txt's set, utils3d
      @9a4eb15e) with its five CUDA extensions (nvdiffrast @253ac4fc, nvdiffrec @b296927c,
      CuMesh @12289e10 with cubvh @ce92267a and cubvh's Eigen @e63d9f6c unpacked into their
      submodule folders, FlexGEMM @6dd94a85, o-voxel from TRELLIS.2 with its Eigen @21e4582d;
      each Eigen from GitHub's archive of its commit in eigen-mirror/eigen, Eigen's official
      mirror, byte for byte GitLab's generated one, the same sha256) built on the pinned CUDA
      12.4 toolchain (config/cuda-toolchains.yaml: conda-forge's split CUDA 12.4.1 packages,
      nvcc 12.4.131 with GCC 11.4) for compute capabilities 8.0 to 9.0; TRELLIS.2-4B laid out at
      mesh/models/TRELLIS.2-4B (gen3d writes its pipeline_local.json there), DINOv3's mirror
      (its DINOv3 License asked), BiRefNet and TRELLIS-image-large's decoder as first-use GPU
      sets in the Hub's cache. motion (gen-moves, add-moves, grip-prop; Kimodo @6bb58488,
      kimodo-practical @036f0fdb) on any computer, as upstream installs it: motion/kimenv
      (Python 3.12, torch 2.6.0 cu124, Kimodo with its MotionCorrection built by CMake with the
      pinned toolchain's GCC, as upstream builds it with g++, its inline macro being GCC's and
      MSVC's only; given pybind11 2.11.1 and Eigen 3.4.0 offline, kimodo-viser @7c82ad8f with
      its web client built before its wheel as viser's _client_autobuild builds it
      (py_source_build --npm: its own package-lock.json's packages by npm ci on the pinned Node,
      each checked against the lock's integrity hash, no install script, --legacy-peer-deps as
      upstream; `vite build --base ./ --outDir build` in the build's jail with no network), so
      its server never fetches a Node; SOMA-X @d6aa640f, its assets (nvidia/soma-x v0.3.3
      @d281db2d, 33 files by sha256, 0.87 GB, Apache-2.0) a first-use set laid out as the Hub's
      cache with refs/v0.3.3 (OptionalData.hub_ref), where SOMALayer's get_assets_dir finds them
      offline); the Meta-Llama-3-8B-Instruct mirror (16 GB, the Meta Llama 3 Community License
      asked), both LLM2Vec adapters and Kimodo-SOMA-RP v1.1 (the NVIDIA Open Model License
      asked) as first-use GPU sets; its text encoder assembled and its basic move set baked once
      by the host as the brief says (motion/setup.sh's last steps). sfx (stable- audio) on any
      computer: sfx/.venv (Python 3.12, torch 2.7.1 cu126, stable-audio-3 @779434a9); Stable
      Audio 3 small-sfx (gated, @05ca3857) as a first-use set fetched with the person's Hugging
      Face account (its Stability AI Community License and Gemma's terms asked): its 17 files
      pinned by the Hub's public git object ids, each LFS file's sha256 read with the person's
      token and checked against its pinned pointer, then the file against it (manifest HubFile,
      install._gated_sha256s). Checked here: each built with Haskap's installer (no GPU), the
      CUDA extensions holding sm_80 to sm_90; from a checkout, gen3d --help, stable-audio --help
      and info, gen-moves, add-moves and grip-prop --help, grip-prop on a small sword, the
      motion environment rebuilt with the client (its wheel holds viser/client/build) and, in a
      jail with no network from the Hub cache, viser's ensure_client_is_built not building,
      kimodo.viz importing, SOMALayer and kimodo.viz's SOMASkin made and a ViserServer serving
      the client, and upstream's motion/test_motion.py (18 CPU tests OK). Open: a real NVIDIA
      GPU run of gen3d, gen-moves, qwen-image and qwen-tts, the motion bake and its text encoder
      (L); Stable Audio's gated fetch run with a real token (M); Blackwell GPUs (sm_120) not
      built for, as upstream's README says (S).
- [~] DiffDock's ESMFold path: diffdock-cuda, environment.yml's whole CUDA 11.7 stack
      (PyTorch 1.13.1+cu117, PyG's pt113cu117 builds, fair-esm[esmfold] 2.0.0; DeepSpeed 0.5.9,
      DLLogger 1.1.0 from git and OpenFold @4b410596 built from their archives, OpenFold's
      attn_core_inplace_cuda compiled by nvcc 11.7 for sm 3.7/5.2/6.1/7.0/8.0 on the pinned
      CUDA 11.7 toolchain), gpu: nvidia; CUDA 11.7's libcudart.so.11.0 preloaded
      (nvidia-cuda-runtime-cu11) for the extension; ESMFold v1, ESM-2 3B and the 650M files
      (from the data store) as the first-use GPU set esmfold at TORCH_HOME/hub/checkpoints
      (DIFFDOCK_ESMFOLD_TORCH_HOME); its brief runs envs/diffdock-cuda for --protein_sequence;
      every GPU environment, not only layers, installed on the first run given the GPU.
      Checked here: built forced in a scratch HASKAP_HOME (no GPU, 7 min), the extension
      compiled, `import openfold, esm, esm.esmfold.v1.esmfold, attn_core_inplace_cuda` and
      `python -m inference --help` work. Open: a real CUDA fold (no GPU here) (L).
- [x] A CUDA build option in the Python source-build sandbox: install.environments
      `cuda: "11.7"` (a GPU environment's builds only) builds with config/cuda-toolchains.yaml
      in Zig's place: conda-forge's GCC/G++ 11.4.0 (build 13), binutils 2.40, the glibc 2.17
      sysroot, kernel headers 3.10, libgcc/libstdc++ -devel, and NVIDIA's CUDA 11.7 nvcc,
      cudart(-dev), cccl and the cuBLAS, cuSPARSE, cuSOLVER and cuRAND headers alone, each by
      sha256 and size, unpacked once with conda's prefix rewriting into
      toolchains/cuda-toolchains/ (GCC's RPATH to its own prefix dropped), read-only in the
      build jail; part of the environment's pin (harness/entries/cuda_toolchain.py;
      tests/entries/test_cuda_toolchain.py).
- [x] ppt-master: every picture and voice backend wired; Pexels and Pixabay search added.
- [x] Claude Code Game Studios' localize: its "services" note was false (the skill calls none).
- [x] Claude Code Game Studios: done: its 15 hooks on Claude Code (its settings.json's, as a
      plugin's: pack.plugin hooks_settings, each command checked first), skill-test and
      skill-improve offered (on the working copy's own .claude/), its itch.io upload as its
      share-link doc does it (butler 15.32.0 pinned from itch.io's builds for each platform, the
      person's itch.io key as an account, BUTLER_API_KEY; itch.io's API and build-storage hosts;
      the dry run, then the person's yes through Haskap's ask tool; not run live: no account
      here). Steam: SteamCMD companion, signed in from its Setup (its Steam folder is
      bound in these runs). Unity through the unity-cli companion, Unreal through the
      unreal-engine companion (the person's own installs, pack.own_programs).
- [x] An entry's own connected accounts' keys now reach its program (the broker had passed only a
      pack's and the grant tokens, stripping every *_API_KEY, GITHUB_TOKEN and GH_TOKEN of an
      own-client entry: promptfoo's provider keys, lychee's and trivy's GitHub tokens): a variable
      passes when its value is exactly that of one of the entry's own connected accounts.
- [x] Sockets are bound owner-only without changing the process's umask (harness.runtime
      .sock_compat.bind_private: bound in a private folder beside the path, made 0600, renamed
      into place; a long path through the folder's descriptor): umask is process-wide, so a
      folder another thread made while one was bound lost its execute bit, which had broken a
      whole test worker's later tests.
- [x] A sandbox need can be optional (sandbox.optional_needs: the container daemon so far): given
      where this computer can, the run going on without it where it cannot. Scientific Skills'
      container daemon is optional, so its other skills (and Haskap's own agents' use of them)
      need none.
- [x] Remote MCP connectors (new): pack.remote_mcp on Claude Code, Codex and OpenCode, tokens
      read from the host's environment, hosts opened on the way out; OAuth sign-in in the
      app (harness/entries/mcp_oauth.py). OpenCode now gets packs' local MCP servers too.
- [x] Knowledge Work Data: Snowflake, Databricks, BigQuery, Hex, Amplitude (US, EU),
      Atlassian, Definite, and the person's own MCP server.
- [x] Marketing Skills: its 67 tool CLIs' accounts, AIsa and Composio MCP, HeyGen, Synthesia,
      Runway, Kling, fal.ai, Replicate, ElevenLabs.
- [x] OpenCode added as a host to the 19 packs that lacked it.
- [x] Remote MCP connectors and pack account keys on a remote machine (keys never go there): the
      jail there holds a run-scoped placeholder of each key's shape (intercept.plan/KeyPlan); the
      machine's way-out tunnel leads to the run's KeyGate here, which stands in for each account's
      declared hosts (intercept.SERVICES, 189 accounts checked against their pinned upstream code
      and SDKs; the account's own server address; its pack's remote MCP hosts) with a CA made for
      the run, and puts the key back only on its own account's hosts: credential headers (Basic
      re-encoded), documented query/path/JSON/form/websocket fields; re-signing requests the jail
      signed with the placeholder (key_sign: SigV4, TC3, JWT HS256/RS256/ES256, Google service
      accounts' JWT-bearer grant); HTTP/2 for gRPC (key_h2); IMAP, SMTP, IRC, PostgreSQL
      (SCRAM/MD5) and MySQL/MariaDB (native, caching_sha2) by their own protocols (key_wire). Key
      files and JSON keys go as stand-ins of the same shape; keys are scrubbed from the shipped env
      and places and pinned trees are refused if they hold one; Java, libpq and engine containers
      trust the run CA. Every request recorded (account_key). Tested by unit tests, LocalTransport
      and a real KVM VM (tests/machines/test_real_vm.py: real PostgreSQL, MariaDB, MySQL 8.4,
      grpc, google-auth, botocore). Not applicable (used only where the key is): cosign-key (its
      password decrypts a key file in the jail), auto-editor-license (validated offline),
      hermes-a2a (inbound peers), local servers (lm-studio, screenpipe, zotero-desktop). Also: hermes-buzz (Nostr: its events signed again
      with BIP-340 at the relay, harness/entries/key_nostr.py: NIP-42 AUTH, EVENT, NIP-98, JSON
      bodies; checked against BIP-340's vectors and upstream's nostr_auth), omero (ZeroC Ice:
      Glacier2 createSession's strings given the password or session key, key_wire ice; tested
      with omero-py's IcePy 3.6.5; the server's certificate unchecked, as omero-py's
      IceSSL.VerifyPeer=0), the container daemon's containers given the run CA (containers.conf
      env and volumes), SigV4 presigned URLs and aws-chunked uploads
      (STREAMING-AWS4-HMAC-SHA256-PAYLOAD and -TRAILER; AWS's own chunk example reproduced),
      HTTP/2 request bodies (key_h2). Hosts re-read from their docs and SDKs on 2026-11-27
      (spider AI Studio, scrapfly's browser host, scrapegraph v2, hyperbrowser's connect host,
      parallel's search MCP, heygen api2, tolt v2). A presigned URL the jail signed with a
      placeholder and wrote into what the run hands the person (its answer, a report, a page) is
      signed again here as what it wrote is brought back (intercept.resign_outputs,
      key_sign.resign_urls): only one whose placeholder signature checks out, on its account's
      own hosts, signed over its host alone, not yet expired, for exactly the method, payload
      and expiry the jail chose; each recorded (account_key, never its query). Bodies too large
      to read whole are signed again as they stream (intercept._signed_large): from the fields
      alone when they declare the payload hash (UNSIGNED-PAYLOAD, a hash, an unsigned trailer),
      chunk by chunk for aws-chunked (key_sign.stream_aws_chunked), else spooled to disk while
      hashed, up to 5 GiB (S3's one-PUT limit; over it the jail is answered 413). Tested
      (tests/entries/test_machine_keys.py). aws-chunked bodies inside HTTP chunked framing are
      signed again chunk by chunk as they stream, however long, never read whole
      (intercept._Unchunked/_Chunker, key_sign.stream_aws_chunked with length -1). A presigned URL
      handed on that is signed over headers beyond its host is signed again when what the run
      wrote gives those headers' values (a JSON object, a curl -H line: key_sign._header_values,
      at most 6 headers and 64 combinations): only the combination the placeholder signature
      checks out for. Tested with botocore's own presigning. Such a URL whose header values the run's files do not give, of one of the accounts'
      own key ids, on its hosts and not expired, is left as it is and said in the run's outcome
      (an adapter_control presigned_left record and a problem of the run: its host, file and
      those headers' names, never its path or query; key_sign.resign_urls left,
      intercept.resign_outputs, remote's exited problems, run.py Outcome.problems), since what
      the jail signed cannot be known without them. Tested on LocalTransport and by unit tests.
- [x] Programs of the person's own on machines: the machine's folder at the path the person
      saved, checked there with the same checks (remote_agent._own_programs) and bound read-only
      at that path, never shipped; unreal-engine runs on machines.
- [x] Roo Code CLI's marked processes checked at exec on machines (remote guard "marked").
- [x] Assembled images (MLT's arm64) on machines: the lock and its Debian packages shipped from
      here, the base pulled through the pull gate, assembled there (deb_image in the kit).
- [x] key_wire's IRC (and Ice) relayed both ways in one thread: a TLS socket read and written
      from two threads broke sessions intermittently.
- [x] Transparent-network jails on real machines: jail.Forward bound this computer's
      netjail_resolv.conf by path and its uid/gid; remote._transparent_for_machine ships the file
      and uses the machine's ids (found on the real VM; LocalTransport hid it).
- [x] Haskap's Gemini route and video: the Gemini API's pricing page (read 2026-11-25) lists no
      Veo model now; its video models are Gemini Omni 1.1/1.2 Flash and Genie 4, on
      generateContent, now priced (video output tokens at their video rate).
- [x] claude-seo: all 26 skills and 19 agents; Playwright and its pinned browser; DataForSEO
      (hosted MCP, Basic auth), Moz, Bing, Keywords Everywhere, Matomo, IndexNow, Google API
      key and service account (as a file); banana-claude's Gemini image server.
- [x] Scientific Skills: bgpt-paper-search (BGPT's MCP server, free, key optional).
- [x] Scientific Skills: 17 of its 18 unoffered skills. pathml (Temurin JDK 17), mageck, pufferlib
      with its trainer, omero-integration (wss on 443), tiledbvcf (TileDB Cloud, bcftools, its
      images), diffdock (CPU; ESMFold needs a GPU), nextflow, pacsomatic, qiime2-amplicon and
      cellprofiler (container daemon), relion (built from source with MPICH), latchbio-integration,
      paperzilla, pi-agent, open-notebook (public instance), ginkgo-cloud-lab and fictiv (no
      sign-in browser yet). The install is about 34 GB.
- [x] Scientific Skills: autoskill, the 174th skill (a pack's network.local_ports now carried to
      its host's run: the person's own Screenpipe on 3030 and LM Studio on 1234, each listened
      for in the host's jail and reached through the way out, only those ports, recorded; its
      own environment as its SKILL.md makes one, hash-locked, with sentence-transformers 6.1.0
      and its all-MiniLM-L6-v2 model pinned by sha256; its claude backend through the proxy;
      screenpipe and lm-studio accounts for their tokens; tested jailed against stand-in
      servers: a draft proposed); OMERO on its Ice port (4064, or the account's OMERO_PORT) and
      an Open Notebook at a localhost URL (a pack's network.account_ports carried to its host's
      run too; tested at the request); fictiv and ginkgo-cloud-lab order in the person's own
      accounts on Haskap's relay browser (sandbox.needs browser, given to the pack's host): the
      browser tools these skills ask for are the pack's MCP server (browser:
      shim/haskap_browser_mcp.py: page text, find, click, type, select, keys, JavaScript in the
      page, upload from the working copy, screenshots, tabs, dialogs); the person signs in, or
      types a card, themselves in the browser's live view (browser_handover, opened from the
      run's page as its preview) while the agent's browser tools wait; every sign-in, payment and
      order waits for their Allow at the relay; the sign-in kept in the browser's profile in the
      pack's home. A pack's MCP server now gets all its environments' interpreters
      (broker._pack_tool_mounts), and a pack's browser the working copy as its upload folder.
      Tested: a sign-in in the live view held for Allow, then kept; the server driving the relay
      from its host's real jail.
- [x] Scientific Writer: Perplexity, OpenRouter pictures, AI conversion and Google Scholar were
      already wired (the docs line was stale).
- [~] Scientific Writer: baposter added (baposter 2.0, GPL-3.0: in neither TeX Live nor CTAN,
      from Google's Code Archive of code.google.com/p/baposter by sha256, its class and
      licence in the pack's TeX tree; a baposter poster compiles jailed). document-skills:
      not fetched (K-Dense's modified copy under Anthropic's proprietary LICENSE.txt, which
      forbids copies outside Anthropic's services and derivative works); Anthropic made the
      same four skills Apache-2.0 (anthropics/skills 2c5958ec) and Anthropic Skills offers
      them, and this pack now offers those four too (a pack skill's new `source`: one of its
      companions' skills from that entry's pinned source, offered where it is installed, its
      programs given as a companion's: LibreOffice, pandoc, Node with docx and pptxgenjs, qpdf,
      Poppler, Tesseract; pypdf, reportlab and pytesseract added to the pack's own Python;
      tested jailed: their modules, programs and the docx skill's merge_runs.py).
      paper-2-web: offered, running Paper2All through the new Paper2All entry (non-free, no
      licence; adapters/paper2all_adapter), a companion; the entry gives the same skill
      (skills_from). Paper2All 0639654f only from GitHub's codeload archive (sha256 0ab9c01e...),
      once the person accepts choosealicense.com's "No License" (no-permission.md at c2a822fb,
      its terms record). Its freeze installs on Python 3.11, hash-locked (595 wheels at its
      versions; asknews overridden out, vLLM and xFormers left out, PyTorch's CPU builds; its
      CUDA 12.4 builds a GPU-gated layer; 19 source-only packages and the python-pptx fork
      built at install). Paper2Poster 70fc6f7b's utils, camel, docling, config and logo_store
      (MIT; its PosterAgent the same but one line) beside its poster module; the AutoPR link at
      its root, and AutoPR's folder on PYTHONPATH from Haskap's launcher (pipeline_all.py's
      `python pragent/run.py` cannot import pragent as published); its LFS DocLayout-YOLO
      model, docling's models (v2.1.0), EasyOCR's, tiktoken's encodings, Chromium Headless
      Shell 1161, LibreOffice and Poppler pinned; its models through the proxy (OpenRouter and
      OpenAI routes, their hosts stood in for). Tested jailed with a scripted OpenRouter behind
      Haskap's proxy: Paper2Web end to end (pipeline_all --model-choice 1) and its refiner
      (web_link_v3: screenshots, vision, code); Paper2Poster's pipeline imports and a poster
      renders through soffice and pdftoppm; AutoPR starts from pipeline_all.
      Paper2Video wired for an NVIDIA GPU (its cursor_gen.py loads WhisperX on device "cuda"):
      an environment of its own (envs/paper2video: Python 3.10, PyTorch 2.7.0+cu126, WhisperX
      3.4.3, its requirements' pins with what its code imports beside them, gpu: nvidia),
      openai-whisper 20250625 built from source in place of the Graphite whisper==1.1.10 its
      requirements name (with moviepy, julius, docopt and antlr4, source-only), Tectonic 0.17.0
      and FFmpeg 9.0.2 pinned, its speech models (faster-whisper-large-v3 edaa852e, wav2vec2 base
      960h, whisper base) first-use GPU optional data found through Haskap's paper2video
      launcher, its narration on the person's ElevenLabs account (api.elevenlabs.io). Built here
      in a scratch home (no GPU) and every Paper2Video module imported. marker's fallback models
      (surya det3/rec2/layout/tablerec, CC BY-NC-SA 4.0, and texify, CC BY-SA 4.0, each by HF
      commit and LFS sha256) are first-use GPU optional data named by marker's own settings,
      their terms asked with the download.
      Open: Paper2Video's talking head (pipeline.py with Hallo2: its own PyTorch 2.2.2/cu118
      environment, its weights, a 48 GB GPU) (L); Paper2Video untested end to end (no NVIDIA GPU
      here); Paper2Poster end to end with a scripted model done: its own
      new_pipeline run in the jail on its default "4o" (camel's OpenAI base URL, Haskap's OpenAI
      route, every request on the run's grant), docling reading the paper offline, its parser,
      figure filter, planner and learnt layout, its bullet actor with its critic loop judging
      each textbox as LibreOffice renders it (blank space sent back as one more bullet until it
      fits), its title agent, and the poster as PowerPoint and PNG
      (tests/entries/test_paper2all.py); as published, its run_code swaps sys.stdout from several
      threads, so its log after the critic loop can be lost (upstream); pipeline_all's poster asks for "openrouter_4o", which Paper2Poster does not
      name (upstream; the brief runs PosterAgent.new_pipeline with its own names).
- [x] Excalidraw CLI: Excalidraw+ on the person's key (api.excalidraw.com).
- [x] promptfoo: its eval runs the person's config as it is, each provider it names on the
      person's own connection to it (tool routes: OpenAI and Anthropic at their base URLs;
      Gemini, OpenRouter and Kimi at their hosts, stood in for), its grader its own (or
      promptfoo's default); "providers: run" replaces them with the run's model (its LiteLLM
      provider at the proxy). Red teaming added (entry point "redteam": its own `redteam run`,
      probes generated by the config's redteam provider, each failed probe an error). Qwen
      (its alibaba: provider at DashScope, stood in for) added. Out of scope: vendors that are
      not one of Haskap's 8 connections (Azure, Bedrock, Vertex, Mistral, Groq, DeepSeek;
      their models are on OpenRouter, which it reaches). Its ollama: providers on the person's
      local model: Haskap's Ollama API in its jail (adapters/_shared/injail/ollama_api.py, on
      Ollama's own port: /api/chat, /api/generate, /api/embed, /api/tags...), each request sent
      to the proxy as Chat Completions on a grant for the local connection (a "local" tool
      route, new); tested jailed. Its remote generation and
      sharing now on the person's promptfoo Cloud account (accounts: promptfoo-cloud: its key,
      and its sharing and remote generation as its own defaults; off without it).
      Dataset generation added (entry point "dataset"). Its web viewer added (entry point
      "view", through the live preview), with its database and cache kept across runs in its
      home (sandbox.home) and evals written to it (no more --no-write/--no-cache), as upstream.
      The broker now binds the preview bridge itself (it had relied on the entry binding
      adapters/_shared/injail). Its remaining test sources: CSV files on SharePoint (accounts:
      sharepoint, the Entra app's certificate and key a private PEM file of the run, its tenant
      and client IDs and site address: MSAL at login.microsoftonline.com, then the site's REST
      API) and Azure blobs (az://: by the SAS in the address, the storage account's connection
      string, accounts: azure-storage, or an Entra app's client secret, accounts: azure-app, its
      DefaultAzureCredential), each source's hosts (the site's, <account>.blob.core.windows.net,
      login.microsoftonline.com) for that run alone, recorded; tested jailed against TLS
      stand-ins (the token given only to an assertion signed by the app's certificate). A
      Google Sheet its outputPath names is written too, as upstream writes it (its own `export
      eval <id> -o <sheet>`, the eval's writeOutput), on the person's Google service account (the
      Sheets API hosts for that run), beside Haskap's results; without the account its report
      says why not; tested. Its viewer, and promptfoo MCP's server (network.on_request, new),
      reach Google Sheets their evals name only as they run when the task says "remote tests:
      on": docs.google.com and its export's hosts, Google's token and Sheets API hosts on the
      service account (the viewer also the person's SharePoint site and Azure storage account
      where connected), recorded; tested jailed (an eval posted to the viewer; Codex calling
      run_evaluation). A skill pack's account files (its service account's JSON) now reach its
      jail (broker). Its viewer no longer races its own first `list` on a fresh database. Those three accounts are given on a machine too
      (intercept.SERVICES): the Entra app's client secret swapped in its token request's form;
      the connection string stood in for field by field, its AccountKey a placeholder of its
      shape with each request's SharedKey signature checked against it and made again with the
      real key (key_sign._sharedkey: the documented and the JavaScript SDK's string-to-sign), or
      its SAS's sig put in each query; SharePoint's PEM file there holding the real certificate
      (public: its x5t#S256 is Entra's) beside a private key made for the run, MSAL's PS256
      client_assertion signed again with the real key. Tested with promptfoo's own
      @azure/storage-blob, @azure/identity and @azure/msal-node against stand-ins
      (tests/entries/test_machine_keys.py). A custom endpoint a connection string names
      (BlobEndpoint=https://..., on 443 or its own port) is one of the account's hosts on a
      machine (Service.conn_fields, intercept.connection_endpoints) and is reached here on its own
      port (account_ports AZURE_STORAGE_CONNECTION_STRING, run.account_services); tested with
      @azure/storage-blob. promptfoo MCP reaches SharePoint (the site from SHAREPOINT_BASE_URL,
      and login.microsoftonline.com) and the Azure Storage account's Blob host on request, from
      the accounts' own settings (network.on_request "{VARIABLE}", run._account_host); tested
      with Codex jailed. A blob whose storage account only its az:// address names as the eval runs (by its SAS,
      or on an Entra app's secret: accounts azure-app, now the MCP pack's too) is reached by the
      Blob service's pattern *.blob.core.windows.net (way_out.REQUEST_PATTERNS, named in
      network.on_request; run._asked_on_request and _account_patterns give it only to a run whose
      task says "remote tests: on", for that run alone, each connection recorded), with
      login.microsoftonline.com for the Entra app, in the promptfoo entry's viewer and promptfoo
      MCP. Tested jailed: the viewer through its preview bridge, and Codex with promptfoo MCP,
      each by SAS and as the Entra app, against stand-ins.
- [x] VideoLingo rebuild against upstream's config.yaml. Done: edge_tts, openai_tts (speech
      route), fish_audio, f5tts, sf_fish_tts, sf_cosyvoice2, ElevenLabs and MAI (Azure)
      recognition, video-site downloads, its Streamlit page (entry point "app", through the
      live preview; its plumbing's ports hidden by LaunchPlan.preview_exclude; the netjail's
      own forwarder ports were listed as previews for every web: public entry, now excluded).
      Demucs (pinned weights), GPT-SoVITS (tts: gpt_sovits, voice: its character, mode: 2 or 3:
      the person's own server on this computer at 127.0.0.1:9880 where its code names it, a new
      manifest network.local_ports reached through the run's way out by an in-jail listener,
      adapters/_shared/injail/target_forward.py; its refer mode 1 reads a GPT-SoVITS folder
      beside VideoLingo's install, which a run has none of). Not Haskap's to add: WhisperX (its
      installer leaves it out, a manual install upstream), custom_tts (code the person writes
      into its source). MAI via OpenRouter: done (the proxy's /audio/transcriptions, above). spaCy
      it/el: done (below).
- [x] Third-party accounts: every one listed is now on the person's own account (Knowledge
      Work, Marketing Skills, claude-seo, Scientific Writer, Excalidraw+, Scientific Skills'
      17 services, promptfoo Cloud); Claude Code Game Studios' "services" note was false. The
      docs' "out of scope" line for them is gone.
- [x] Penpot's Google Fonts and templates (its stack's egress to exactly those hosts; the docs
      line was stale). Done: GuardDog's WHOIS look-ups (manifest
      network.whois: its jail transparent with port 43 redirected; the gate looks up only
      WHOIS servers' names and lets port 43 reach only their addresses, each recorded; checked
      live: whois.iana.org, then Public Interest Registry for python.org).
- [x] spaCy's Italian and Greek pipelines (CC BY-NC-SA 3.0): VideoLingo uses them, as upstream
      does, for a task that says its work is non-commercial ("non-commercial: yes"): each an
      optional data set (its wheel by sha256), unpacked into the run's folder and loaded by
      spaCy (Italian checked splitting sentences); otherwise punctuation, as before. Babylon.js
      Havok physics: allowed in godogen's Babylon.js brief, as its guide uses it
      (@babylonjs/havok, MIT, a WebAssembly engine).
- [-] Godot AI's client_manage and its self-update: not applicable. client_manage writes other
      AI apps' MCP settings on the computer (Claude Desktop, Cursor...): in the run's jail it
      would change only the run's own throwaway home while telling the model it configured them;
      the person's host agent is already given Godot AI by Haskap. Its self-update replaces the
      pinned plugin with an unpinned download, which the pin (and every check of it) exists to
      prevent; a new release is a new pin.

Fix pattern for every "needs a third-party account" excuse (the established method, as Hermes
Agent and Rowan do): the account kind in harness/entries/accounts.py (19 exist already,
ElevenLabs among them), `accounts:` and `account_use:` (optional unless the feature can't run
without it) in the entry's manifest, the service's hosts in `network.hosts`, the key handed
to the run in the variable the project reads. The person connects it in the entry's Setup in
the Haskap app. Then delete the excuse.

- [x] A confirmed target app, or an entry's own local server (network.local_ports), on this
      computer's loopback is now reachable from a plain jail: the broker starts
      adapters/_shared/injail/target_forward.py, which listens on that port in the jail's own
      loopback and carries each connection to the way out as a CONNECT to exactly it (recorded
      as the target's); tested in the real jail (tests/entries/test_target_forward.py). It
      serves Claude-BugHunter's target, VideoLingo's GPT-SoVITS, and any later loopback one.

## 4. Remote machines

- [x] Container daemon on machines (trail-of-bits-skills, ai-scientist-v3): the pinned Podman
      shipped, started by remote_agent in its own sandbox before the jail (the same
      sandbox_spec), its way out and the run's sockets the jail's tunnels home, the machine's
      copies of the run's places at their paths; exceptions removed. Tested through
      LocalTransport (test_an_entry_that_needs_the_container_daemon_gets_one_of_its_own_there).
- [x] Container engine and service stacks on machines (strix, zaproxy, mlt, penpot): Haskap's
      own engine (container_engine.Engine) and a pack's service stack (service_stack.Stack, its
      holder and its MCP gate) shipped in the kit and started by remote_agent before the jail
      with the same settings as here (broker._machine_engine, _pack_engine_remote,
      _stack_remote; remote._engine_request, _stack_request). Pinned images pulled there by
      digest through a pull gate home (remote.PullGate: only manifests and blobs of the pinned
      repositories by digest, plus the anonymous-token realm their registry named; every byte
      checked there) into a per-entry store ({root}/container-images/<id>), kept between runs.
      Containers' way out and every exec's and code call's check are the run's tunnels home;
      each exec, and the stack, in a scope there (else the instance's limits); a pack's
      containers get the machine's copies of the run's places and the jail's covers; the
      stack's egress gate stays here (tunnelled), its end jobs export into the machine's copy of
      the outputs folder. Exceptions removed; support.REMOTE_NEEDS gains both. Tested through
      LocalTransport (a pinned image pulled there and run; a pack's stack; the pull gate; MLT's
      and Penpot's real-image tests parametrized "machine", their store seeded from this
      computer's copies). Run on a real machine: a Debian 13 KVM VM reached over SSH
      (tests/machines/test_real_vm.py, HASKAP_REAL_VM=1): the pinned image pulled there through
      the pull gate and run, each exec checked home and scoped there. Not yet run on a real Incus
      instance.
- [x] kind on the container daemon. Fixed: a container on a network the run creates with a
      published port never started because rootlessport's socket was over the 107-byte
      Unix-socket limit under a run's work folder; Podman's state is now at short fixed places in
      its sandbox's /run, the kept store's database told them, and containers have cgroups of
      their own (delegated scope, cgroup namespace; on machines too). `kind create cluster` gets
      the way out as its proxy through the docker shim run as `kind`. Kubernetes' pods start with
      this account's one id mapped, no setuid newuidmap: containerd (v2.3.4) makes a pod's
      sandbox from its built-in spec, not base_runtime_spec, with /dev/pts gid=5, and pause runs
      as 65535, neither mapped; and its unpacking chowns pods' image files. The daemon's crun
      step (podman_one_id.kind_node) binds Haskap's runc step (injail/kind_runc.sh: devpts
      without gid=, the process as 0:0, then the node's own runc) over the node's
      /usr/local/sbin/runc, and gives the privileged node a filter answering chown as done; the
      node image is unchanged. Tested in the real jail: the cluster is created, a pinned busybox
      pod reaches Succeeded. kubectl in the jail reaches the kubeconfig's 127.0.0.1 port (the
      daemon's sandbox serves its loopback ports on a socket bound into the jail; the kind shim
      forwards kind's nodes' published ports there, injail/daemon_ports.py). Pods run as this
      account (root there): an image that refuses root still cannot run. Podman moved to 6.2.0.
      A machine's jail is given its daemon's ports socket (broker daemon_req "ports",
      remote._map_mounts), and it is reached there: the sandbox's ports server connected with
      getaddrinfo, whose lazily imported idna codec is not in the sandbox's root when the
      machine's agent runs it with a Python outside the system places, so each handler died
      unanswered; it now connects by address (podman_sandbox._serve_ports). Tested with
      LocalTransport and on the real VM (test_the_daemons_published_ports_reach_the_jail_on_the_vm).
      (Trail of Bits' pinned skills do not call kind: their "kind:" is CodeQL's.)
- [x] Claude-plan runs on machines: bernstein, ralph-orchestrator, ai-scientist-v3 and gascity
      run OpenCode re-hosted on the plan there (Gas City its interactive OpenCode terminals in
      tmux panes: host_agents.choose, LaunchPlan.plan_rehosted). Gas City had never come back
      from a machine: Gas City links its rigs' formulas by their absolute paths (ResolveFormulas),
      which remote.fetch refuses; its shim now makes each link in its work folder relative when
      the city stops (one out of it taken out). Gas City's tmux, jq and lsof are now Debian 13's
      own packages (snapshot.debian.org 20261122T203011Z, by sha256 and size from the trixie
      index InRelease signs, gpgv-checked against the snapshot's debian-archive-keyring; at most
      GLIBC_2.39), and on a machine its runner's scripts decide there (the machine's own when it
      has all three, else the pinned ones, always shipped); haskap-base (placement.PREPARE,
      prepare_incus.sh) has git. Claude Code itself on the Claude plan on a machine: real Claude
      Code there holds only the run's grant, as CLAUDE_CODE_OAUTH_TOKEN, its API base Haskap's
      proxy here through the tunnel; the proxy accepts on that grant (marked: Grant.relay) only
      its own Messages API requests (/v1/messages, count_tokens, its User-Agent, x-app, OAuth
      and Claude Code betas, its system prompt's opening: claude_relay.refusal) and sends each
      with the plan's access token read here (harness.subscription.claude_relay; never the
      refresh token; renewed by Claude Code's own usage read), each recorded on the plan; the
      grant is kept from its commands as on a key (HASKAP_CLIENT_ONLY, Landlock). No exception
      is left (tests/entries/test_contract.py). Tested through LocalTransport (Gas City's whole
      suite; tests/entries/test_claude_code_machine.py: the real Claude Code writes a file with
      its own tool, a stand-in for Anthropic gets the plan's token, nothing of the sign-in sent)
      and on the real VM (tests/machines/test_real_vm.py, HASKAP_REAL_VM=1: Gas City with its
      pinned Debian tmux and jq, the VM having none; Claude Code on the plan). Not yet run live
      against Anthropic's plan (S). haskap-base keeps a pin of PREPARE's content (image
      property user.haskap.prepare, placement.PREPARE_PIN): this PC's image is made again at its
      next use when the pin differs, said in the log, the old image deleted; a machine's stale
      image is refused with why until it is set up again; prepare_incus.sh stores the same pin
      and remakes an image whose pin differs. Tested with a stand-in Incus. Open: not run on a
      real Incus (S). claude-code itself: its own sign-in never
      leaves this computer (the one exception).

## 5. Platforms (Mac app, ARM Linux)

- [x] hyperframes: Linux x86-64 and arm64 and macOS on Apple silicon (Node, Chrome Headless
      Shell and FFmpeg per platform in install.extra; esbuild and sharp as npm optional packages).
- [x] vhs: Linux x86-64 and arm64; not macOS: ttyd publishes no macOS build.
- [x] ai-scientist-v3: Linux x86-64 and arm64 (Node, Headless's esbuild, TinyTeX per platform;
      its agent image takes Node for its own processor); not macOS: it needs the container daemon.
- [x] graphviz: Linux x86-64 and arm64, macOS on Apple silicon (section 7).
- [x] aide, docling, deepspot-m: Linux x86-64 and arm64 (per-platform locks merged into one,
      scripts/merge_locks.py; Docling's Tesseract and FFmpeg per platform); on a Mac each runs
      in the Mac's Linux VM as arm64 Linux (not natively: aide's exec check needs Linux's kernel,
      docling and deepspot-m build from source at install).
- [x] videolingo penpot strix: Linux x86-64 and arm64. Penpot's and Strix's images are pinned by
      their image index (each has a linux/arm64 build; Strix now by the index of its 1.4.1 tag,
      not its amd64 manifest); VideoLingo's locks are compiled for each platform and merged
      (PyTorch's own arm64 CPU builds), and on arm64 Demucs' sphn 0.2.1, which publishes no
      aarch64 wheel, is built from its PyPI source at install with Rust 1.99.1, the pinned Zig
      and maturin, from the 134 crates its Cargo.lock pins (checked: the build ran under aarch64
      emulation, its wheel read and wrote WAV and Opus). Not macOS: VideoLingo's Mac speech
      recognition needs the GPU, which the sandbox does not open; Penpot and Strix need the
      container engine. Not yet run: Haskap's own install() on real arm64, the Penpot stack or a
      Strix scan on arm64 (S).
- [~] mlt: Linux x86-64 and arm64. MLT publishes its image for x86-64 only; on arm64 Haskap
      assembles one in its place (harness.runtime.deb_image, its lock
      adapters/mlt_adapter/debian-arm64.json written by scripts/lock_debian_image.py): Debian's
      multi-arch base (debian:sid-20261123-slim, index by digest, its arm64 manifest) and over it
      Debian's arm64 build of the same release (melt/libmlt7 7.42.0-1), its FFmpeg, frei0r,
      Xvfb, dumb-init, the image's LADSPA/VST plugins and fonts with their Depends (427 packages,
      251 MB), each from snapshot.debian.org at the one snapshot 20261122T203011Z, sha256 and size
      from the package indexes whose sha256 the snapshot's InRelease gives (gpgv-checked against
      Debian's archive keyring); no maintainer script runs (its update-alternatives links are in
      the lock), melt/ffmpeg/ffprobe linked at /usr/local/bin, so its tools are unchanged; kept
      under the MLT image's digest, assembled again when the lock changes. Checked under aarch64
      emulation: assembled by Haskap's code, melt rendered a dissolve with a Qt title to a 3.6 s
      H.264/AAC MP4 (test_its_arm64_image_renders_an_edit_under_emulation). Left: on an arm64
      machine the image is assembled there too (above); not yet run on real arm64 (S).
- [~] android-skills / android-sdk: Linux x86-64 and arm64. Google publishes its SDK tools for
      Linux x86-64 only (repository2-3.xml; aapt2 on Maven for linux, osx and windows), so on
      arm64 the same pinned Google files run unmodified through Debian 13's arm64 qemu-x86_64
      10.0.13 with Debian's amd64 glibc, libgcc, libstdc++ and zlib (QEMU_LD_PREFIX), registered
      for every x86-64 program in a binfmt_misc of the jail's own user namespace
      (install.emulators, harness.runtime.binfmt_jail; Linux 6.7 or later, else the run is
      refused with the reason), so the Android Gradle plugin's own aapt2 from Gradle's cache runs
      too; Temurin's arm64 JDK. Checked under aarch64 emulation: build-tools' and Maven's aapt2,
      zipalign, adb, CMake, ninja and NDK clang; the jail's registration with real bubblewrap.
      On a machine of the same platform too: each emulator shipped as a pinned tree,
      registered there by the kit's binfmt_jail before netjail and bubblewrap; a machine whose
      kernel cannot give a sandbox its own binfmt_misc is refused with the reason (probe
      "binfmt"). Tested with LocalTransport (the mirror image: a program of this machine
      registered for aarch64 programs) and on the real KVM VM. Open: a run on a real arm64
      computer (S).
      macOS downloads exist for every pinned part, but its debug keystore is made by
      install.builds, which Haskap refuses on macOS (no build sandbox there).
- [x] vale: Linux arm64's typst2vast build links through the pinned Zig without Rust's
      -Wl,--fix-cortex-a53-843419, which Zig's linker refuses (checked: built and run under
      aarch64 emulation).
- [ ] Linux only (macOS not yet): gpt-researcher zaproxy rea.

## 6. Haskap standardization (every entry gets all of Haskap)

- [x] Library files: every agent that reads a task takes them (the run names them in the
      task, read-only); an entry point that works on files takes them as that input when it is
      not given (library_as: docling, ocrmypdf, d2, graphviz, mermaid, auto-editor, VideoLingo,
      paper-qa, pdf-math-translate, crewai, duckdb, bambooai, aide, gpt-researcher, promptfoo,
      pr-agent, Ralph's review, shinka, axe-core, Lighthouse CI, pandoc (a new documents input),
      Kokoro (a new texts input)); the scanners that take paths check them beside the working
      copy (ruff, typos, opengrep, osv-scanner, lychee, bandit, shellcheck, markdownlint, vale,
      guarddog); AI-Scientist's review takes its first PDF; gitleaks, trivy and syft (one
      target a run) scan the Library in a run of their own (injail/each_target.py: SARIF runs
      merged into one log; syft's Library SBOMs as sbom-library.*). Not applicable: the entry
      points where they have no part
      (mutmut and pynguin test the working copy's code, spec-kit's init, Hermes' gateway and
      cron services, AI-Scientist's doctor).
- [x] ai-scientist-v3 passes test_modifiers, test_injection, test_contract,
      test_routes_every_entry and test_every_provider_carried on every connection.
- [x] Re-run the full catalog contract suite after each fix; every entry must pass every cell
      with no exceptions (the exceptions lists in section 4 count as failures too). Done
      2026-11-27: tests/entries/test_contract.py asserts no exceptions are left, and the whole
      suite passes (19346 passed, 0 failed).

## 7. Gaps found by the upstream research (2026-11-26)

Cross-cutting:
- [x] Options: scanner.task_options (a checked passthrough of "<tool>:" lines) and
      RunContext.as_check (a check never honours the project's settings): every scanner entry
      takes its options (checked 2026-11-26: all but four use task_options; pandoc and axe-core
      have their own option lines, markdownlint-cli2 its own options files, DuckDB its SQL).
- [x] The project's own config and fix modes: every linter and scanner honours the project's
      config and inline ignores outside a check (each entry's line in section 7), and the fix and
      format modes upstream has are entry points whose result is a code change (ruff format and
      fix, opengrep fix, shellcheck fix, typos fix, markdownlint fix, osv-scanner fix, mutmut
      apply, d2 fmt).
- [x] Embeddings: Haskap's proxy answers an entry's /embeddings (harness.runtime.embeddings,
      manifest network.embeddings): OpenAI's own models on an OpenAI API key, reserved and
      charged; any other case (every plan, OpenRouter, Local, other keys) Haskap's own pinned
      embedding model (Qwen3-Embedding-0.6B, tool search's, installed with the entry) on this
      computer at $0. Used by PaperQA's dense embeddings, ShinkaEvolve's novelty search and GPT
      Researcher's embeddings context filter; checked live through the proxy.
- [x] Haskap's tool search with its model installed (the eval tests/tool_search/
      test_tool_search_eval.py, skipped where the model is not installed): 235 of 250 requests
      found their skill in the top 20 (94%, its bar 95%); its semantic ranking is now fused with
      its keyword ranking (reciprocal rank fusion, k 60, semantic weighted 2:1): 240 of 250 (96%).
- [x] A project's own dependencies (adapters/_shared/project_deps.py): what it declares, or its
      lockfile's pins, installed for the entry's own Python with the pinned uv, confined as
      Haskap's own installs (registries only), kept in the entry's home per set of
      declarations, found after the entry's own packages (a sitecustomize, so the Pythons it
      starts too). Pynguin and mutmut (checked live: a project importing humanize), crewAI.

Per entry (value: H high, M medium, L low):
- [x] goose: its default platform tools (developer, analyze, apps, extension manager,
      scheduler, summon, Top Of Mind, skills; tested jailed), the others and its bundled MCP
      servers by an extensions: line, recipes (recipe:/param:; one starting a stdio MCP server
      refused: it would hold the grant), --system, its options, `goose review`, Haskap's web and
      ask tools as stdio extensions of its own, the person's remote MCP servers (mcp: lines,
      exactly their hosts); its sessions kept in its home (session: names one), a resume: line
      (last, or a session's name or id) continuing one headless as `goose run --resume` does,
      its saved extensions checked first (tested jailed). `goose session --resume` is its
      interactive terminal chat: not offered, `run --resume` continues the same session. Open:
      its data folder on Windows (%APPDATA%) (L).
- [x] openhands: project skills, AGENTS.md and memory (tested jailed), sub-agents
      (subagents: on), Haskap's web and ask tools as its MCP servers, its public skills
      (public-skills: on, marketplace: <name>|all: OpenHands/extensions pinned by its archive's
      sha256 at 87bd17d7; tested jailed), its other presets (preset: gemini|gpt5|planning) and
      its other tools (tools: glob, grep, apply_patch, its Gemini file tools,
      planning_file_editor, ask_oracle on the run's model, tom_consult and sleeptime_compute on
      the run's model; tested jailed). Not offered: workflow (the model's Python in the process
      holding the grant, behind a deny-list an alias passes), start_child_conversation (needs
      OpenHands' agent server), delegate (deprecated upstream); its sub-agents cover them.
- [x] mini-swe-agent: its configuration (config: its own or a YAML file of the working
      copy) and its options (set: key=value, its -c); mini-extra's SWE-bench (the swebench
      entry point; its options from swebench: lines) on Haskap's container daemon (each instance
      in its own container, every command checked before `docker exec` runs it; its datasets from
      the Hugging Face Hub and its instances' images from Docker Hub through its one way out;
      preds.json and each instance's trajectory the run's outputs; tested jailed on a local image
      and dataset); its trajectories kept in its home; its inspector (mini-extra inspector, its
      Textual terminal UI) as a preview entry point in a real terminal (the pinned ttyd 1.7.7;
      Linux), jless 0.9.0 pinned for its e/E keys on Linux x86-64 (tested jailed). Not offered:
      swebench_modal (Modal's cloud), programbench (its package publishes no licence). Its
      manifest's hosts (Hugging Face, Docker Hub) and container daemon are given to its solve
      runs too (a manifest has no per-entry-point network).
- [~] hermes-agent: done: every messaging platform of its gateway (its 26 platform plugins:
      Telegram, Discord, Slack and 23 more as accounts generated from their plugin.yaml, any one
      starting its gateway); its tools' own services on the person's accounts (ElevenLabs, xAI,
      Krea, Firecrawl, Exa, Tavily, Parallel, Perplexity, Brave, Keenable, Browserbase, Browser
      Use Cloud, Daytona, Modal, GitHub, Tenor); its email and IRC platforms on the person's own
      servers (a new manifest network.account_ports: the hosts their accounts name, on SMTP
      587/465, IMAP 993, IRC 6697/6667 or the port the account names, the jail's network sending
      those ports to the way out, which looks up and reaches exactly those hosts on them; the
      relay no longer waits for a first byte on server-first ports; tested at the gate); Signal
      and SimpleX at the person's own address (the URL their accounts give: on this computer's
      loopback listened for in the jail, on their network or the web reached as given, only
      that host and port); its webhooks (a new manifest network.inbound, harness.entries
      .inbound: BlueBubbles, LINE, Teams, WhatsApp Cloud, Twilio SMS and A2A, each where its
      account is connected, listened for on this computer at the port the account names or
      upstream's default, on loopback or the address its host variable names, each connection
      carried into the jail to its server through the bridge and recorded; tested jailed);
      BlueBubbles' server URL through the way out; Twilio's SMS_WEBHOOK_URL and webhook port
      and host in its account (its adapter would not start without the URL). Its ACP server,
      dashboard and Webapp as entry points (acp, dashboard, webapp; each upstream's own command,
      through Haskap's preview): its acp extra locked (agent-client-protocol 0.9.0); `hermes
      acp`, one per editor connection, reached through the preview by acp_connect.py as the
      editor's ACP command (each session's cwd the run's working copy, mapped back); `hermes
      dashboard`; its gateway serving the Webapp signed in through a fresh one-use launch link;
      their pages built once per pinned commit by its own builders (its pm's pinned Node and
      pnpm by sha256, its pnpm-lock.yaml --frozen-lockfile) and kept in its home; its bots kept
      out of those runs; tested jailed. Its config and .env stay sealed, so its dashboard and
      Webapp cannot save settings (its hook must stay on). Its dashboard's and Webapp's bundles
      include gsap 3.15.0, which upstream's build fetches under GreenSock's no-charge licence
      (not an open-source one). Open: webhooks on macOS (M).
- [x] crewai: a person's crew's tools reach the public web and their services (web: public,
      recorded), on the person's own accounts (Tavily, Brave, SerpApi, Serply, Linkup, Spider,
      Scrapfly, ScrapeGraphAI, Browserbase, Hyperbrowser, Apify, Bright Data, Oxylabs, MultiOn,
      Patronus, E2B, Daytona, Minds; Exa, Firecrawl, Composio, Parallel, Zapier), remote MCP
      servers too; the project's dependencies (its extras with them: file-processing, docling,
      chromadb...); its commands (command: train N, test N, replay <task>, resume [checkpoint],
      tasks, plot); each project's storage (memory, knowledge, task outputs), checkpoints and
      trained agents kept in its home (tested jailed: a later run lists and replays its tasks).
- [x] browser-use: done: its Agent's options (mode, reasoning, judge and its context, vision,
      system, highlight, max-context) and its Browser's domain rules (allowed-domains,
      prohibited-domains, block-ip) as task lines; its workspace's files kept; the Library's
      files given to it to upload (its browser's upload folder); its CLI (entry point cli:
      `browser-use` on the Python piped on its stdin, in its persistent session through the
      relay, and its own commands: --doctor, --version, --help, skill...; 1.0.5 has no -p task
      mode, its agent runs being the library's, and no terminal UI; tested jailed); its MCP
      server (`browser-use --cli-mcp`, served jailed on the relay: initialize, tools/list,
      browser_exec and browser_screenshot tested over stdio); profiles (profile: <name>: its
      browser's user_data_dir kept in its home, given to the browser's jail only, one run at a
      time, the browser closed by CDP first so its cookies and storage are written; tested
      jailed across runs); its MCP server given to a host agent: the skill pack
      browser-use-mcp (runner.MCP_SERVER: browser_exec, its code checked first, and
      browser_screenshot), its host's run given the relay browser (the broker gives a pack's
      browser need to its host; Codex passes HASKAP_BROWSER_CDP); tested jailed on Codex
      against a stand-in model (a stand-in page opened through the relay, read and pictured).
      Browser Use Cloud on the person's browser-use-cloud account (its API key): its CLI's
      sign-in (`command: login`, or `auth login`: upstream's own `login --api-key-stdin` with the
      account's key piped, checked against api.browser-use.com, the one host that run reaches,
      its stored copy removed when the run ends; a device code refused), `auth status` and
      `logout`; its feedback (`command: feedback "..."`: the person asked first with exactly
      what upstream sends, sent to eu.i.posthog.com, the one host that run reaches, only on
      their yes, the decision in feedback.json). Tested jailed against stand-ins. Its cloud browsers on that account:
      `browser: cloud` (its default Browser(), with cloud-profile:, cloud-proxy:, cloud-timeout:,
      captcha-solver:) and start_remote_daemon() in its CLI's Python (stopped by upstream's
      stop_cloud when the run ends) and in the MCP's browser_exec, the MCP's browser_login
      offered on the account (its key is its sign-in): each browser created by its API and
      reached at <id>.cdpN.browser-use.com by the account's host pattern for that run alone
      (way_out.ACCOUNT_PATTERNS, LaunchPlan.host_patterns: 443 only, public addresses, each
      connection recorded with its pattern); its pages Browser Use's, not the relay's (said in
      the run and its risk). Tested jailed against a stand-in API and a real Chrome behind a
      stand-in DevTools host, on the entry and on Codex with the pack. A cloud browser's
      downloads: S3 SigV4 presigned URLs into Browser Use's private bucket (its v4 API
      reference), reached by the account's patterns *.s3.amazonaws.com and *.s3.*.amazonaws.com
      for that run alone. The MCP's browser_feedback is offered (pack.mcp asks): its tool in the
      host's jail only says what it would send, through the run's ask socket; Haskap's sender on
      this computer (harness.entries.senders, adapters/browser_use_mcp_adapter/sender.py)
      replaces the person's account values as upstream replaces its keys, has upstream's own
      scrub make what it would send in a jail of its own with no network, asks the person with
      exactly that (message, category, every property), and only on their yes runs upstream's
      own `browser-use feedback` in a jail of its own whose one way out reaches eu.i.posthog.com
      alone (recorded), after checking it is exactly what they approved; the tool answers sent
      or not; at most three a run. The host's jail is never given eu.i.posthog.com (any project
      key there is a way out). Tested jailed against a stand-in PostHog, on the sender and end to
      end on Codex (tests/entries/test_senders.py). The S3 patterns stay wide on purpose: the bucket is whatever Browser Use's API
      hands out at run time (no host in its docs or pinned code), and those runs already reach
      the whole web through the cloud browser; a pinned bucket would break when Browser Use
      moves it.
- [x] pynguin: its options (pynguin: lines), its numpy and typing extras, its fandango-faker
      extra as a layer on Linux (three packages built from source; install.environments'
      platforms), the project's dependencies, its own reports kept (statistics, coverage).
- [x] mutmut: mutants: and workers: lines, its results kept per working copy (it re-tests
      what changed), its badge, tests-for-mutant in the report, the apply entry point, the
      project's dependencies; browse (the browse entry point: `mutmut browse`, its Textual
      terminal UI, over the results kept, in a real terminal the pinned ttyd 1.7.7 serves, opened
      as a preview; Linux): its retests and tests-for-mutant run there, a mutant it applies copied
      into the working copy as the run's change; show-killed: on; tested jailed.
- [x] auto-editor: its options (auto-editor: lines), its editor exports (export:
      premiere, resolve, final-cut-pro, shotcut, kdenlive, otio, edl, clip-sequence; tested
      jailed), audio inputs, several inputs joined into one edit, its own commands (the
      inspect entry point: info, levels, desc, subdump; tested jailed), its whisper (the
      transcribe entry point: whisper.cpp's ggml models tiny to large-v3-turbo as optional data
      sets, fetched once and checked; transcribed live jailed), its licence key on the person's account
      (AE_PRIVATE_LK, checked by auto-editor itself).
- [x] videolingo: done: Qwen3-ASR 1.7B, its own default (asr: 1.7b), an optional data set
      fetched into Haskap's data store the first time a task asks for it, each file checked by
      sha256 (install.optional_data, a new manifest field; not run live: 4.7 GB); its
      subtitle and translation settings (config: subtitle.max_length=60...); its terminology
      table from the Library (terms:, or a custom_terms.xlsx there); its audio.cpp engine
      (engine: audiocpp, its whisper.qwen_engine: the person's own audio.cpp server at their
      audio-cpp account's address, network.account_ports; recognised jailed against a stand-in
      server).
- [~] kokoro-onnx: done: Chinese (misaki's G2P as a layer on Linux, jieba built from source;
      the v1.1-zh int8 model, voices and config pinned), Japanese (language: ja: misaki-fork[ja]
      JAG2P as its examples/japanese.py, a layer on Linux with pyopenjtalk 0.4.1 and unidic 1.1.0
      built from source by the pinned Zig/CMake; the v1.0 model's jf_/jm_ voices with the v1.1-zh
      vocabulary; UniDic 3.1.0 pinned as optional data, fetched the first time Japanese is read;
      optional data sets may now hold archives, unpacked into the set), Hebrew (language: he, as
      its examples/hebrew.py: renikud-onnx 0.1.1's G2P as a layer on every platform, with its
      declared huggingface-hub, never called; thewh1teagle/kokoro-hebrew-nc's model, voices
      (he_shaul) and config and renikud's G2P model pinned at fixed revisions as optional data
      marked non-commercial (SASPEECH's terms), fetched and used only for a task that says
      `non-commercial: yes`, refused with those terms otherwise; timed too), its other
      precisions (model: fp32 / fp16: kokoro-onnx's own fp32 and fp16 exports of v1.0 and
      v1.1-zh from model-files-v1.1, optional data fetched the first time one is asked for),
      timed speech (create_timed: each phoneme's and word's times) in every language, each on
      the model that reads it (model-files-v1.1's v1.0 exports report durations too; the
      v1.1-zh one for Chinese and for its English voices af_maple, af_sol and bf_vale, now read
      on it timed or not), continuous speech (continuous: on: its create(continuous=True),
      overlapping windows), a script's speaker names in any script (Hebrew's: a name starts
      with a letter that is not lowercase, Hebrew points and geresh allowed), voice blends
      (af_nicole*0.6+am_michael*0.4), phonemes given (phonemes: on); checked live (Hebrew, fp32
      and fp16 jailed; timing in all ten languages, continuous across windows, a Hebrew
      script). Its NVIDIA GPU: onnxruntime-gpu 1.31.0 with NVIDIA's CUDA 13 and cuDNN 9 wheels
      (its own cuda and cudnn extras), a hash-locked layer on Linux x86-64 and arm64, put first
      only when the run is given an NVIDIA GPU (every provider, as kokoro-onnx[gpu] does; ONNX
      Runtime's preload_dlls loads the layer's libraries); the CPU otherwise. Installed by
      Haskap's installer and run jailed on the GPU path here (falls back to the CPU: no NVIDIA
      GPU here); installed only where there is an NVIDIA GPU (GPU-gated environments, below).
      Open: a real CUDA run unchecked (L).
- [x] mermaid-cli: its options (mermaid: -t, -w, -H, -b, -s, -c and -C files of the working
      copy, its securityLevel kept strict), formats:, its Markdown mode (markdown: on; tested
      jailed), the "no network" line corrected.
- [x] d2: formats: (pdf, pptx, gif, txt ASCII art; tested jailed), web images (web: public),
      its options (d2: --layout, --theme, --sketch...), its formatter (the fmt entry point:
      d2 fmt on the working copy's sources, the change the result) and its validator (the
      validate entry point: d2 validate per source, each invalid one named in d2's words);
      tested jailed.
- [x] graphviz: done: formats: (json, xdot, eps, jpg, cmapx... its -T), its options (-K, -G,
      -N, -E), its graph tools (pipe: tred, unflatten, gvpr -f, ccomps... of its pinned build,
      before dot draws); linux-arm64 (Debian's 16.1.1-1 arm64 packages from snapshot.debian.org,
      the project publishing none; its plugin configuration made by dot -c each run; without
      acyclic, cluster and dijkstra, which Debian does not package) and darwin-arm64 (the
      project's own Darwin zip; it needs Homebrew's libtool, gts, glib, gettext, pango, cairo and
      harfbuzz, and the run names any that is missing). Checked: pins and unpacking through the
      real installer for both platforms, a jailed run of the Debian layout. Its Linux
      arm64 build run by the adapter's own program on an arm64 Debian userland under
      qemu-aarch64 user emulation (dot -c configured its 12 plugins; every layout in svg, png,
      pdf, jpg and json; tred, unflatten and gvpr piped). Open: a run in its jail on real arm64
      hardware; Mac (fonts in the Mac sandbox, its codesign check).
- [x] gpt-researcher: done: report types incl. deep research (report:), tone, query domains,
      PubMed Central, Semantic Scholar and OpenAlex retrievers (their hosts), its embeddings
      context filter (context: embeddings), its multi-agent mode (the multi-agent entry point:
      its LangGraph agents through its own API, its task.json with the run's settings), its web
      app (the app entry point: main.py's server and frontend; served jailed); its MCP server
      (gptr-mcp, its own repository: the gptr-mcp skill-pack entry, pinned at its release
      v0.0.1 on gpt-researcher 0.17.0 from PyPI, its four tools on Claude Code, Codex or
      OpenCode; its search Tavily on the person's account and its models OpenAI's through the
      proxy, its own defaults; stdout kept for the protocol; researched and reported jailed
      against stand-ins for Tavily, the pages and the model).
- [x] paper-qa: done: its presets (preset:), its settings (paperqa: section.key=value), its
      metadata lookups (details: on: Crossref, Semantic Scholar, OpenAlex, Unpaywall,
      Retraction Watch hosts), its presets' own dense and hybrid embeddings (embedding:).
      Its indexes kept in its home for a folder of the person's own papers, and its `pqa
      search` (the search entry point; tested jailed), its office, image, ldp, memory,
      openreview and pypdf media extras locked (Word, PowerPoint and Excel papers), its
      multimodal parsing back on as its own default (pictures and tables described by the
      run's model). All four of its PDF readers (packages/), picked by "reader:": pypdf (the
      default, as a plain install), pypdf-enhanced (pdfplumber), PyMuPDF (AGPL-3.0, an
      unmodified library), Docling 2.80.0 (a layer on CPU-only PyTorch, its layout, table and
      RapidOCR models pinned as optional data) and nemotron-parse (an NVIDIA key or AWS
      SageMaker credentials as accounts; NVIDIA retired its hosted model on 2026-11-16, so it
      runs on the person's own https server or SageMaker); each parsing a PDF in the jail, both
      remote routes checked live; its local extra (sentence-transformers in its PyTorch layer,
      its all-MiniLM-L6-v2 pinned as optional data; tested jailed, no embeddings request), its
      qdrant extra (its QdrantVectorStore in Qdrant's local mode in its home, tested jailed and
      reloaded; or the person's Qdrant server on https 443 with a qdrant account) and its zotero
      extra (ZoteroDB on the person's Zotero account, pyzotero in a layer with bibtexparser and
      sgmllib3k built from source; checked against a stand-in API, and api.zotero.org reached
      live from the jail), both answered through its Docs API; the person's own servers on
      accounts at their addresses (network.account_ports, loopback included): a nemotron-parse
      server (its api_base), a Qdrant server (qdrant: server) and Zotero desktop's local API
      (zotero: desktop; its stored PDFs put where ZoteroDB keeps them), each tested jailed
      against a stand-in; five more sentence-transformers models pinned as optional data
      (all-MiniLM-L12-v2, all-mpnet-base-v2, all-distilroberta-v1,
      paraphrase-multilingual-MiniLM-L12-v2 and -mpnet-base-v2, each Apache-2.0; L12 tested
      jailed; the multi-qa and msmarco ones declare no licence); ClinicalTrials.gov (its
      clinical_trials presets' clinical_trials_search: its public API at
      clinicaltrials.gov/api/v2/studies through the run's way out, recorded; tested jailed live:
      its agent searched, read eight trials and answered citing their NCT identifiers); a
      Semantic Scholar key account (semantic-scholar: SEMANTIC_SCHOLAR_API_KEY from the run's
      private file, given when its metadata is looked up, sent by its own client as x-api-key;
      tested jailed, and live).
- [x] aide: its agent requirements locked (231 packages, CPU PyTorch with torchaudio,
      transformers, timm, optuna, librosa, opencv, fastai, lightning, datasets==2.1.0...;
      torchtext out, which builds only against PyTorch 2.3), bayespy and gym built from their
      sdists at install (source-builds.txt, with truncnorm; bayespy 0.6.2, as its own pin 0.5.1
      cannot be imported beside its scipy pin; both import in its jail), its configuration
      (aide: key=value), its web UI (the webui entry point: its Streamlit app, preview, its
      models the run's at the proxy; served jailed). Open: GPU (M; no GPU here).
- [x] shinka-evolve: its settings (set: evo./db./job. lines) and its configuration file
      (config:), its meta recommendations back on as upstream has them, its novelty judge and
      prompt evolution on the run's model, its embedding novelty search, each run's results
      kept in its home per task folder, resume: on (tested jailed), its viewer (the view entry
      point: shinka_visualize; served jailed), its concurrency its own (its defaults scaled to
      the computer, or evaluation_jobs:, proposal_jobs: and db_workers: lines, 1 to 64; tested
      jailed with 2 and 2).
- [x] bambooai: its full tree imported and its full dependencies locked (its analysis extra
      too; three source-only packages built from pinned sources); its web app (`bambooai serve`,
      the app entry point: preview, its working folder kept in its home, every tier's seats and
      each user's own on the run's model, its kernel local; follow-up questions, threads,
      datasets, documents and memory there as upstream has them; checked live); headless, its
      auxiliary datasets (the next three data files), the Library's documents attached to its
      thread, its custom prompts file (prompts:), and the memory its web app builds, recalled.
- [x] pdf-math-translate: done: its options (pdf2zh: --pages, --prompt, --vfont, --babeldoc...),
      Google's, Bing's and DeepL's translators (service:; a DeepL account), Azure's and
      Tencent's (service: azure, tencent; their accounts and API hosts), its own Gradio page
      (the app entry point: pdf2zh -i, its packages locked back in, its pinned model and fonts
      where it looks; served jailed), Argos Translate offline (service: argos;
      argostranslate locked as a layer on PyTorch's CPU build, its package index pinned, every
      pair it lists pinned as an optional set fetched when a run asks, with MiniSBD's model for
      the source language; upstream's misspelled import, issues #1029/#1037, bridged by
      shim/argos as its open PR #1214 does; checked offline in its jail, en-de); its HTTP API
      (the api entry point: pdf2zh --flask with its Celery worker, Celery's file-system broker
      and results in the run's scratch, its translations kept; a posted PDF translated jailed)
      and its MCP server (the pdf-math-translate-mcp skill pack: pdf2zh --mcp, translate_pdf
      with Google's translator; translated jailed against a stand-in).
- [x] promptfoo: done: its red team on the run's model (providers: run: redteam generate
      with it as the generator, eval with it as the grader, its targets the config's); its
      eval's own options and concurrency (promptfoo: lines); its other output formats
      (formats: html, csv, junit.xml...); the person's own app as its target (an eval's or red
      team's target input, network target: app: its http/websocket provider's address reached
      through the way out, on this computer's loopback by the in-jail listener; tested jailed
      against a stand-in app); its providers on accounts Haskap has (replicate:, fal:,
      elevenlabs:, perplexity:, huggingface:, each key by its own variable and its hosts) and
      Hugging Face datasets as its test data; its generate assertions (the assertions entry
      point). Its optional providers (its peer packages, pinned in its lock): transformers:
      (Transformers.js 4.3.1, models from huggingface.co and its file hosts, cached in its
      home), browser (Playwright 1.64.1 with its stealth plugin on the pinned Chrome Headless
      Shell 1248, against the target app), anthropic:claude-agent-sdk (0.3.296), openai:agents
      (0.14.3) and openai:codex-sdk (0.156.1), each on its tool route with the grant; the two
      agents' shell commands go to Haskap's PreToolUse hook first (shim/haskap_node_preload.mjs
      gives the SDKs the hook; Codex's own sandbox is the jail, as Haskap's Codex's is); all
      tested jailed. scan-model added (entry point "scan-model": ModelAudit 0.2.54, hash-locked
      as an optional data set with its Python 3.11; files and Hugging Face models; each issue a
      SARIF finding, so it can act as a check). Its other commands (entry point "command":
      list, show, export, import, delete, cache, validate, retry, logs, debug; share on the
      person's promptfoo Cloud account). Its home was never bound into its jail (its database
      and cache were lost each run): now bound writable. Its MCP server, as the skill pack
      promptfoo-mcp (`promptfoo mcp --transport stdio`, 13 of its 14 tools, the promptfoo
      entry's packages, settings, preload, tool routes, interception, hosts and accounts; its
      database in the run's HOME; Codex now passes a pack's own MCP server its tool routes,
      the stand-in authority's trust variables, its accounts' variables and the risk socket);
      tested jailed (validate and an echo-provider eval saved and listed; Codex calling
      validate_promptfoo_config); on the person's promptfoo Cloud account its MCP server offers
      share_evaluation and its sharing and remote generation are its own defaults (pack.mcp
      by_account: an account's own tools and settings, given only when it is connected), the
      account's email saved in its HOME as `promptfoo auth login` saves it, the key never
      written; tested jailed against a stand-in promptfoo Cloud API. The promptfoo entry
      on a promptfoo Cloud account saves the account's email as `promptfoo auth login` does (GET
      /api/v1/users/me; taken out again without the account, as auth logout does), so its red
      team asks nothing; tested jailed against the stand-in promptfoo Cloud API. Its agent SDKs on the plans: anthropic:claude-agent-sdk on the
      Claude plan and openai:codex-sdk on the ChatGPT plan, each request at its family's tool
      route answered by a turn of the plan's own client (re-hosted, ToolRoute.plan) given the
      agent's own tools; tested jailed through the real proxy (the plan's turn calls the agent's
      shell tool, Haskap's check asked first). Its Codex SDK's web search (OpenAI's hosted tool,
      refused for this entry, which had failed every Codex SDK call on the real proxy) is off
      unless the config asks for it. delete eval all: run on a pseudo-terminal, upstream's own
      confirmation ("Are you sure you want to delete all stored evaluations? This action cannot
      be undone.") asked of the person through Haskap's ask tool, its prompt answered y only on
      their yes (upstream has no yes flag); tested jailed (no keeps every eval, yes deletes
      them). Remote test data: Google Sheets a config names (in it or a file:// YAML/JSON of its
      folder): docs.google.com and the *-sheets.googleusercontent.com host its export answers
      from (way_out.INPUT_PATTERNS, given beside that input host), and on the person's Google
      service account (accounts: google-service-account) Google's token and Sheets API hosts,
      for that run alone, recorded; the broker now passes an account file's variable (it had
      stripped GOOGLE_APPLICATION_CREDENTIALS for every entry); tested jailed against a
      stand-in Google (a public sheet; a private one by the service account's token). Hugging
      Face datasets with its token: done. SharePoint, Azure Blob, sheet outputs and the viewer's and MCP
      server's sheets: done (in the first promptfoo item, above).
- [x] docling: done: every input format its installation reads, audio and video included (its
      ASR and video pipelines on every ASR model its CLI names that runs on Linux's CPU, each
      optional data fetched the first time an asr-model: line asks: native Whisper (tiny by
      default), Distil-Whisper (its OpenAI-format checkpoints), WhisperS2T (whisper-s2t-reborn on
      CTranslate2, its float32 conversions), its Transformers models (Whisper, Granite 4.0 Speech,
      Granite Speech 4.1, 4.1 Plus and 5.0, 5.0 470M TurboCTC, Nemotron Speech Streaming,
      Nemotron 3.5 ASR Streaming, Parakeet CTC 1.1B; torchaudio), with asr-language:,
      asr-timestamps:, asr-speakers:; a video's speaker diarization (video-diarization: on:
      Resemblyzer, its webrtcvad built from source at install) and its frame sampling
      (video-sampling-mode:, video-frame-interval:, video-cuts-per-minute:, video-prominence:);
      the pinned FFmpeg; tested jailed: Whisper tiny, Distil-Whisper small.en, Whisper tiny on
      Transformers and on WhisperS2T, Granite Speech 5.0 470M TurboCTC, diarization), URL inputs
      (url: lines, network.web: public; tested live on example.com, gated), its outputs (outputs:
      md, json, html, doctags, text, yaml, chunks: HybridChunker on its pinned tokenizer, eleven
      more pinned as optional data or any other a chunks-tokenizer: line names, fetched from
      huggingface.co by Hugging Face's client through the way out (tested live, gated), or
      HierarchicalChunker, chunks-type:, chunks-max-tokens:; tested jailed), its pictures
      (images: embedded or referenced), its PDF options (pages:, ocr: off/force, tables: fast),
      its OCR engines (ocr-engine: tesseract_cli, tesseract, rapidocr, easyocr, auto, with
      ocr-option: KEY=VALUE; each tested jailed) and their other models as optional data, fetched
      for the task's language or option: RapidOCR's PP-OCRv5/v4 recognizers for the eleven
      languages PP-OCRv6 lacks and PP-OCRv6 tiny and medium (model_size), EasyOCR's 17 other
      recognition models (the one its Reader picks for the language, or recog_network); checked
      against Docling's own resolution; Russian read jailed by RapidOCR and EasyOCR, English by
      RapidOCR tiny), its enrichment models (enrich: code, formula, picture-classes: CodeFormulaV2
      optional data, DocumentFigureClassifier pinned; tested jailed). Its pictures described by
      the run's model (describe), its VLM pipeline on the run's model (vlm). Note: CTranslate2's
      x86-64 wheel carries Intel oneMKL (Intel Simplified Software License), as PDFMathTranslate's
      does. Its KServe v2 OCR (ocr-engine: kserve_v2_ocr) on the person's own inference server
      (Triton, KServe): their kserve-ocr account (its address, gRPC or HTTP, model, version,
      bearer token and headers), reached through the way out (network.account_ports
      KSERVE_OCR_URL: the URL's host and port, a loopback one listened for in the jail),
      tritonclient's gRPC client (its models-remote extra); tested jailed over gRPC and HTTP
      against a stand-in KServe v2 server reading with RapidOCR. Not offered: Granite Speech 5.0
      470M TurboCTC NC (non-commercial licence; it needs trust_remote_code, which Docling does
      not allow), Nemotron OCR (CUDA 13 GPU only), ocrmac and MLX ASR (macOS only; on a Mac this
      entry runs in the Mac's Linux VM). GPU: PyTorch 2.9.0/torchvision 0.24.0/torchaudio
      2.9.0 cu128 from download.pytorch.org with NVIDIA's CUDA 12.8 wheels and Triton, a
      hash-locked layer (x86-64 Linux), used only with an NVIDIA GPU, device auto (Docling's own
      default); hash-checked install and a PDF converted on it here (CPU fallback); installed only
      where there is an NVIDIA GPU. Open: a real CUDA run unchecked (L).
- [~] aide: its NVIDIA GPU: the same cu128 PyTorch layer (x86-64 Linux), first on its Python's
      path only with an NVIDIA GPU, so the code its model writes can use torch.cuda; checked
      installed and importing (CUDA unavailable, CPU training works); the layer (6.6 GB) installed
      only where there is an NVIDIA GPU. Open: a real CUDA run unchecked (L).
- [x] The GPU in a jail, NVIDIA: every /dev/nvidia* node, each NVIDIA GPU's PCI folder in /sys
      read-only, /dev/nvidia-uvm made first by the driver's nvidia-modprobe as CUDA does (a jail
      gives no setuid), the driver's libraries from the host's /usr read-only; unit-tested on
      fake /dev, /proc and /sys (no NVIDIA GPU here).
- [x] GPU-gated environments: install.environments `gpu: nvidia` (kokoro-onnx, docling, AIDE,
      godogen's asset-gen onnxruntime-gpu) are installed only on a computer with an NVIDIA GPU,
      with the entry, when it is installed again, or on the first run given the GPU (into
      envs/<name>, marked when whole); a computer without one downloads none of them; the main
      environments carry no NVIDIA library. A skill pack's GPU layer first on its host's PATH,
      tested through the broker's real command line. Entry sizes: a GPU environment's size apart
      (gpu), counted into an install's room check only on a computer with an NVIDIA GPU. Setup's page shows it beside the entry's own size, saying whether this computer gets
      it (entry_setup.js entrySizeLine; an entry whose only part to show is its GPU layer gets a
      Setup, not a Settings row; tests/ui/test_entry_size_ui.py).
- [x] A skill pack's optional data on first use (optional_data first_use, gpu, terms): fetched
      by sha256 before a run that may use it, a large one or one under its own terms only after
      the person says yes on the run's page, bound read-only and named by pack.env
      {optional:<name>}; tested through the broker's real command line (which found the sets were
      not mounted; fixed).
- [x] ocrmypdf: done: "mode:" (force/skip/redo/strip), image inputs (HEIC too: its heic extra), its
      other options by ocrmypdf: lines, several PDFs or images at once; unpaper (--clean), jbig2enc
      and pngquant (--optimize 2/3) and Ghostscript 10.06 (PDF/A through it when the task names its
      options, --rasterizer ghostscript; AGPL-3.0, run unmodified), each Ubuntu 26.04's own .deb by
      sha256; every other tessdata_fast language (145) as optional data fetched on request; its
      rapidocr extra ("engine: rapidocr", its other models as optional data); "output: auto/none".
      Tested jailed. Not applicable: its watcher and webservice extras (misc/ programs).
- [x] duckdb: done: httpfs, aws, azure, postgres and mysql scanners pinned per platform
      (web: public; CREATE SECRET for credentials), what its SQL writes kept (files/), a
      database: line kept across runs in its home; the ui extension (a ui entry point: its
      local web UI through the preview, its notebooks kept in its home; the preview bridge
      now reaches a server listening on [::1] too); Iceberg REST catalogs (its iceberg
      extension over httpfs, ATTACH ... (TYPE iceberg), the catalog's host on the public web;
      reached live in the jail: R2 Data Catalog) and Unity Catalog (its unity_catalog
      extension, MIT, pinned per platform; ATTACH ... (TYPE uc_catalog)); the person's own
      PostgreSQL and MySQL servers as accounts (postgres: libpq's PGHOST/PGPORT/PGUSER/
      PGPASSWORD/PGDATABASE/PGSSLMODE; mysql: MYSQL_HOST/MYSQL_TCP_PORT/MYSQL_USER/MYSQL_PWD/
      MYSQL_DATABASE), the way out reaching exactly those hosts on 5432/3306 and the account's
      own port (network.account_ports; this computer's loopback through the target forward;
      tested jailed against stand-in servers). MotherDuck: an entry of its own (motherduck,
      non-free, on the person's acceptance of MotherDuck's terms of service), because
      MotherDuck does not support DuckDB v2.0.0 yet: DuckDB v1.5.6 with the same extensions,
      MotherDuck's loader and the build of its code it loads (v1.5.6-2026-11-616) pinned per
      platform, loaded offline (motherduck_ext_version); its token as the motherduck account;
      reached live in the jail (api.motherduck.com:443). Not pinned: the ODBC scanner and quack.
- [x] pandoc: every reader and writer (from:/to:, a convert entry point), PDF through LaTeX
      (pandoc's default pdflatex, and --pdf-engine=xelatex, lualatex or latexmk: TinyTeX
      v2026.11 by sha256, with the 10 packages of its default template TinyTeX lacks and every
      babel language from TeX Live 2025's frozen archive, rsvg-convert for SVG pictures) or
      Typst (--pdf-engine=typst), its documents' pictures and remote ones (no --sandbox; web:
      public), every other option by pandoc: lines (citations, templates, filters, defaults),
      its programs checked at exec. Tested jailed: math, a table and a citation with each LaTeX
      engine, German, CJK (xeCJK, luatexja), Cyrillic, beamer. Every language's hyphenation as a
      full TeX Live has it: every hyphen-* package of TeX Live 2025 (with ruhyphen, ukrhyph),
      configured at install by TeX Live's own TLUtils (language.dat/.def/.dat.lua, updmap.cfg),
      updmap-sys and fmtutil-sys --all in the build's sandbox (install.builds, Linux), every
      format rebuilt; Greek with pdflatex (cbfonts' Type 1 fonts, cbfonts-fd, greek-inputenc);
      Cyrillic and EC in Type 1 fonts (cm-super, its maps enabled). Tested jailed: German broken
      at German patterns' points with pdflatex, xelatex and lualatex; Greek with pdflatex
      (grmn1000, Type 1); Russian with pdflatex and T2A (SFRM1000, Type 1, its text
      extractable). Open: TeX on Windows; TinyTeX's macOS build not yet run on a Mac, and its
      hyphenation and Type 1 fonts not configured there (Haskap builds nothing on a Mac) (S).
- [x] gitleaks: git history (`history`), its options (gitleaks: lines), its config, ignore file
      and allow comments outside a check; its other reports (formats:: json, csv, junit, its
      own templates basic, leet, myspace, w98, wxp from the pinned source, and template with a
      template: line naming the person's own .tmpl in the working copy) in reports/, one run
      per format, every one redacted, on the Library files too and on its history. Tested
      jailed.
- [x] opengrep: done: the person's own rule files and patterns (opengrep: --config rules/,
      -e/--lang), --taint-intrafile and its other options, `fix` (--autofix), .semgrepignore and
      nosemgrep outside a check; opengrep-rules: an entry of its own (opengrep-rules, non-free:
      the Commons Clause on the LGPL 2.1, its LICENSE accepted in its Setup before anything but
      LICENSE and README is fetched), at f1d2b562 (archived, no tag), its rules as GitHub's
      archive of that commit pinned by sha256, run by the same pinned opengrep (each of its 27
      rule folders a --config, 2,006 rules); once installed and accepted, the opengrep entry's
      runs add its 32 folders for the languages the bundled set lacks (1,397 rules, copied into
      the run's scratch), tested jailed on Go (use-of-md5); its other reports (formats:: json,
      text, gitlab-sast, gitlab-secrets, junit-xml, emacs, vim in reports/, written by the same
      scan's --<format>-output options; opengrep-rules' runs too), tested jailed.
- [x] bandit: its options (bandit: lines: -t, -s, -p, levels, -c), .bandit and nosec outside
      a check; its other reports (formats:: csv, custom with --msg-template, html, json,
      screen (what it prints), txt, xml, yaml) in reports/, one run per format; its baseline
      (-b from a file of the working copy, or the one its .bandit names): Bandit refuses a
      baseline with its SARIF formatter, so the findings are its own SARIF of every issue kept
      to those its json report with the baseline gives, and reports with a baseline only by
      the formatters that take one (json, txt, html, screen, custom); its baseline extra
      (GitPython, hash-locked) and bandit-baseline as the `baseline` entry point: the last
      commit compared with its parent, on a clone of the working copy in the scratch (a dirty
      working copy refused, as upstream does), Haskap's git and a bandit command on its PATH,
      its json/txt/html reports in reports/, the findings Bandit's SARIF of the new issues.
      Tested jailed on a two-commit repository.
- [x] osv-scanner: `fix` (its guided remediation), `image` (a Library archive), its options
      (--licenses, --all-packages...), osv-scanner.toml outside a check; its other formats
      (formats:, in reports/, one run per format); its call analysis as upstream has it: Go's by
      default (Go 1.27.4 pinned by sha256 in its installation, first on its PATH; govulncheck
      over each go.mod, its modules from proxy.golang.org and sum.golang.org), Rust's on an
      osv-scanner line's --call-analysis rust/all (rustc, cargo and rust-std 1.100.0 pinned by
      sha256, fetched the first time a run asks; cargo build --release of a copy of the working
      copy or Library in the run's scratch, its outputs naming the working copy; never as a
      check: it runs build scripts), Java's on --call-analysis jar (repo1.maven.org). Tested
      jailed and live. MCP server: its own skill-pack entry, osv-scanner-mcp: `experimental-mcp`
      over stdio from the same pinned binaries, all three tools, its Go call analysis by the same
      pinned Go given to its host (checked jailed live). Upstream's own: its Rust matcher reads
      legacy symbol names and Rust 1.100 writes v0 ones, so Rust vulnerabilities come out not
      called; git and private-module dependencies are refused by the allow-list (recorded).
- [x] syft: `image` (a Library archive), its other formats (formats:), --enrich (its registries
      allowed), its options and .syft.yaml outside a check, its config-only settings as
      SYFT_*=value on syft: lines (outside a check); registry pulls (an image: line, its
      registry: source on web: public; a container-registry login through SYFT_REGISTRY_AUTH_*
      for that registry only; checked live on ghcr.io); `convert` (an entry point: one SBOM from
      the Library to SPDX JSON, CycloneDX JSON and the formats: line's); `attest` (an entry point:
      the image: line's registry image, its SBOM signed with the person's cosign key from their
      Library, its password on a cosign-key account, by the pinned cosign v3.1.4, fetched the
      first time it attests, pulled and pushed on their container-registry login for that
      registry alone; syft runs "cosign" from its PATH with -y and finds Haskap's shim first,
      which asks the person (the image, its registry, the SBOM's format and package count, the
      key, Sigstore's public transparency log) and runs cosign only on their yes; never as a
      check). Tested jailed: convert; attest against a stand-in registry and TUF repository
      (yes: an OCI referrer pushed, its DSSE signature checked; no: nothing pushed). Keys in
      a key management service (syft: --key awskms://, gcpkms://, azurekms://, hashivault://, as
      cosign names them): the aws-kms, google-service-account, azure-key-vault or
      hashicorp-vault account, only that service's variables given to the run, the cloud
      services through the public-web way out, a Vault at its own address
      (network.account_ports VAULT_ADDR, 8200 by default); the question names the key; tested
      jailed against a stand-in Vault transit engine (the DSSE signature checked against its
      key); AWS, GCP and Azure not live-checked (no accounts). Not applicable: keyless signing (a
      browser sign-in) and hardware tokens. Open: attest on Windows (L).
- [x] trivy: `fs`, `sbom`, `image` with its databases from ghcr.io kept in its home (live-checked),
      its options, trivy.yaml/.trivyignore outside a check; `repo` (a url: line, git over https
      through the public-web way out, GITHUB_TOKEN for github.com only); registry pulls (an
      image: line from any registry; a container-registry login as a per-run DOCKER_CONFIG for
      that registry only, the GitHub token for ghcr.io); formats:/template: lines for its other
      reports (json, table, cyclonedx, spdx, spdx-json, github, cosign-vuln and its bundled
      html, junit, gitlab, gitlab-codequality, asff templates, or the person's own), one JSON scan
      then trivy convert; client mode against the person's own Trivy server (a trivy-server
      account: its URL to TRIVY_SERVER, TRIVY_TOKEN/_TOKEN_HEADER/_CUSTOM_HEADERS, reached by
      network.account_ports, loopback forwarded in the jail; fs, repo, sbom, image; server: off
      for one run). Checked live: fs SBOM/HTML, repo clone, ghcr image pull; jailed sbom scan
      against a local `trivy server` (its DB named in the report, a wrong token refused). A registry
      on the person's own network: the container-registry account's authority (a host,
      host:port or URL) reached on its own port, else 443, 5000 and 80, by network.account_ports,
      private addresses included (harness.entries.run account_services reads host:port and URL
      authorities); tested jailed: an image pulled on the person's login from a stand-in
      registry on a 10.x address (HTTP, --insecure), its secret found.
- [x] guarddog: done: named registry packages (package: pypi requests 2.32.0; npm, go,
      github_action, a Marketplace extension with its publisher's host), .vsix files, its
      rule choice (--rules/--exclude-rules, for its verify too, as its CLI applies it), its npm
      verify's --include-dev-dependencies, its documented settings as NAME=value on guarddog:
      lines; Go module folders (each folder holding a go.mod in the working copy or the Library,
      the outermost of a tree once, none in node_modules or an environment, scanned as
      `guarddog go scan <folder>`: its Go rules, offline, under its own sandbox; each go.mod
      verified). Live-checked (npm devDependencies); tested jailed (a Go module's
      base64-and-exec code flagged, in the working copy and the Library). package: lines for
      every ecosystem its CLI scans by name (crates, rubygems too) and an archive's https URL
      (package: pypi https://.../x.whl), each by its own CLI in a process of its own under its
      own sandbox (an environment where guarddog is installed-importable, so its sandboxed
      extraction finds it); guarddog: --zip-password (encrypted .zip/.whl/.egg) and --metadata
      <file> (one package's metadata, its metadata rules on); .egg archives. Live-checked:
      crates, rubygems, a wheel by URL; tested jailed: zip password, metadata. An http://
      archive URL: its host on port 80 too (LaunchPlan.http_hosts: plain HTTP from the
      transparent jail to that host alone, public addresses, within the run's limit, recorded;
      tested jailed against a stand-in); an S3 path (package: <eco> s3://bucket/key, its CLI's
      own boto3 download): the person's aws account's variables for that run alone, the bucket's
      S3 hosts and STS in its region through the way out (tested jailed against a TLS stand-in
      for S3 and STS). Its popular-package lists kept in its home across runs, refreshed by it
      once 30 days old, as its resources folder keeps them. Its sandboxed extraction runs on an
      environment it builds in the jail's private /tmp. A bucket in another region:
      S3's redirect followed to the bucket's hosts in that region by the aws account's pattern for
      that run alone (<bucket>.s3.*.amazonaws.com; s3.*.amazonaws.com for a dotted name),
      recorded; the account's region now reaches boto3 (AWS_DEFAULT_REGION, which it reads). An
      S3-compatible server (AWS_ENDPOINT_URL on the aws account: MinIO, R2) as the account's own
      service host (network.account_ports, private addresses too), path-style for S3 and STS.
      Tested jailed: a 301 PermanentRedirect stand-in, and a MinIO-style stand-in.
- [~] codex-security: done: its scan options (codex-security: lines), every result file kept,
      its scan history in its home, its other commands (command: policy, export, validate,
      verify, scans, classify-severity, suggest-owners, importers; each given only the run's
      controls it takes), its GitHub alert and advisory import (import github /
      github-advisories: the pinned gh on the person's GitHub account, api.github.com only;
      live-checked to GitHub's answer), its SonarQube Cloud import (import sonar: SonarSource's
      SonarQube CLI 1.13.1.18209, pinned, signed in by the person's token and organization
      through the CLI's own SONARQUBE_CLI_* variables instead of its `sonar auth login`, only
      its region's two hosts, sonarcloud.io and api.sonarcloud.io or sonarqube.us and
      api.sonarqube.us; the saved capture replayed with --yes offline; checked jailed against a
      stand-in and live to SonarQube Cloud's answer; SonarQube Server and the AU region are
      refused by upstream itself), its Linear publication and patching (the person's
      Linear account, api.linear.app only); its Cloud publication (publish scan --to cloud,
      --scan or --csv; publish findings --to cloud; import sonar --to cloud; their dry runs) on
      the person's ChatGPT plan: its own Cloud sign-in file (its credential home's auth.json,
      which readCloudCredentials reads first) holds only the run's grant and a marker of the
      account; its CODEX_SECURITY_CLOUD_BASE_URL is Haskap's proxy route /aardvark, which admits
      only the aardvark requests its CLI makes and sends them to chatgpt.com/backend-api/aardvark
      with the person's ChatGPT token (kept fresh) and account id, each recorded; refused,
      saying to connect the plan, without it; each upload shown to the person and sent only on
      their yes (shim/haskap_cloud_gate.mjs), a no sending nothing; checked jailed against a
      stand-in Cloud and a stand-in sign-in. its $cloud-findings skill (its cloud-findings entry point: its bundled skill in its own pinned Codex, run as Haskap runs Codex, `codex exec` loading the Apps connector with features.apps; its chatgpt_base_url Haskap's proxy route /chatgpt-apps/backend-api, the run's grant as its CODEX_CONNECTORS_TOKEN, a placeholder ChatGPT sign-in holding no token in its home; the proxy passes only an MCP session's messages to chatgpt.com/backend-api/ps/mcp and of the connectors' tools only the 14 defense_factory_* reads the skill uses (the tool list cut to them, any other tool or write refused unsent), with the person's ChatGPT token and account id, each recorded; tested jailed against a stand-in Apps server and model). Its Cloud API route live-checked to chatgpt.com's own 401 for a token that is not real. Open: a live check with the person's own ChatGPT plan sign-in (M: Haskap's sign-in is the token-sharing flow, not Codex CLI's own login: whether aardvark and ps/mcp accept its token is unproven; the real connector's tool list unseen); Sonar
      import on an Intel Mac (L). Its GitHub collectors on the person's GitHub Enterprise
      Server too (a github-enterprise account: GH_HOST, GH_ENTERPRISE_TOKEN; picked by a github:
      enterprise line or as their only GitHub; that host alone on 443; tested jailed).
- [x] zaproxy: done: `full` (active), `api` (OpenAPI/SOAP/GraphQL by URL or definition file),
      `automation` (its Automation Framework on the person's plan), its scripts' options (zap:
      lines, the files they name copied into its container; a task input beside the target),
      HTML/Markdown/XML reports; every ZAP given its container's one way out as its upstream
      proxy (before, its scans reached nothing); its daemon (the daemon entry point: zap.sh
      -daemon, its API and the API's web UI on an API key the run makes unless the task gives
      one, its -port, -session/-configfile/-certload files, what it saves in /zap/wrk kept) and
      its GUI (the gui entry point: the image's own Webswing on its Xvfb), each opened in the
      run's preview, every connection carried into the container by its relay. The engine now
      sends an exec's output on as it comes (read1), and a target file's first line is its
      address. Tested live on the engine with the pinned image: a baseline scan of a stand-in
      app through the way out (12 findings), the daemon's API, the GUI driven in a headless
      browser. Its intercepting proxy for the person's own browser (the proxy entry point: its
      daemon, or its GUI with "view: gui"): ZAP's proxy port is exposed on this computer's
      loopback for that run alone (EntryPoint.exposes, LaunchPlan.exposed_port, carried in
      through the preview bridge: inbound.serve_exposed), its root certificate kept as
      zap-root-ca.pem, and what the browser asks for reaches the public web through the run's
      way out (EntryPoint.web: public), every connection recorded. Tested live with the pinned
      image: a client acting as the person's browser fetched a stand-in site over HTTP and HTTPS
      through it, and ZAP's API listed both. Its relay carries a connection only once ZAP
      answers; its shim (run by its file path: -I ignored PYTHONPATH), its interpreter's folder,
      its container execs' check (a risk socket for every container-engine entry) and its way
      out (the broker had treated it as offline) were fixed along the way: every ZAP entry point
      had been broken. Its root CA is the same on every run: made once by ZAP (-certfulldump), its
      certificate and key kept owner-only in the entry's home (sandbox.home, runner.root_ca; a
      new one when it has under a day left or cannot be read; a task's own -certload left to
      it), loaded with ZAP's own -certload each later run (tested live: a browser trusting the
      first run's zap-root-ca.pem reached HTTPS through the second). The proxy's address is on
      the run's strip with Copy (inbound.serve_exposed's exposed.json, previews.exposed_of, view
      "exposed"), beside Open live preview, which had been lost from the run page in 8360ffae and
      is back (tested in Chrome, tests/ui). On machines: the jail's bridge keeps connections open
      home through a tunnel (preview_bridge.py --dial, broker exposed_socket,
      inbound.dial_socket), each carrying one connection from the address here (tested on
      LocalTransport). Its live previews on a machine too (its daemon's API page, its GUI): the
      run's preview folder here holds a stand-in for the jail's bridge
      (inbound.serve_machine_bridge: bridge.sock, each connection joined to one of the
      connections the bridge there keeps open home, its first line the port; ports.json, said
      from there once a second); the exposed port goes through the same stand-in (broker
      preview_socket at /run/haskap-preview.sock), so Open live preview works for a run on a
      machine as here, with the same cookie, exclusions and refusals (tested on LocalTransport:
      test_remote_entry.py::test_a_live_preview_of_a_run_on_a_machine_is_opened_here,
      tests/ui/test_previews.py). Also fixed: the bridge said its ports again only when they
      changed, so a preview open more than 10 s was taken for a run that is gone; now said every
      3 s.
- [x] strix: done: target:/mode: lines and the task's words as its instruction, its options
      (strix: lines), its whole run kept, the Library as its workspace files, "." for the
      working copy, its web search on the person's Perplexity or Exa account; resume (its runs
      kept in its home, strix: --resume <run name>) and its config file (strix: --config
      <file>, a private copy, the run's model routes pinned). Its interactive mode (an
      interactive entry point: Strix's own command without -n, its Bubble Tea terminal
      interface, the project's own strix-tui from its v1.7.1 platform wheels pinned by sha256, in
      a real terminal the pinned ttyd 1.7.7 serves, opened as a preview; Linux x64 and arm64);
      its image pinned by its index digest (amd64 and arm64); tested jailed and live against a
      stand-in model: interactive and headless, its agent's command run in its own sandbox
      container on Haskap's container engine, its output back to the model, its scan finished,
      its run kept.
- [x] vale: the project's configuration (any of Vale's config names) and inline comments
      outside a check, its options (vale: lines); vale sync: the packages its configuration
      names fetched by Vale's own sync (its library on raw.githubusercontent.com, releases on
      github.com and their asset hosts, an https URL's own host) into a copy of the project in
      the run's scratch, outside a check only (live-checked: Google from the library); `fix`
      (vale fix --apply, written back to the working copy) and `metrics` (vale ls-metrics, of
      the working copy or the Library's files) entry points; every format Vale reads, in
      Haskap's own configuration and a project's (runner.py FORMATS/READERS): Markdown, MDX,
      MyST, Quarto, QDoc, Org, HTML, notebooks, text, and source code's comments by Vale's own
      22 tree-sitter grammars (its release's grammar-*.zip, in its StylesPath;
      VALE_GRAMMARS_PATH for a project's); reStructuredText by Docutils 0.23's rst2html (a
      launcher naming its Python, so Vale pools Docutils with its Sphinx directives); AsciiDoc
      by Asciidoctor 2.0.26 on portable Ruby 3.4.6; DITA by the DITA Open Toolkit 4.4.2 on
      Temurin 25 (a project with DITA files checked in a copy: Vale writes its map beside
      them); XML by xsltproc 1.1.45, through the Transform a project's configuration names
      (Haskap's own configuration leaves XML out: it names no transform); Typst by typst2vast
      0.2.0, built from its crates on Linux (live-checked jailed: one file per format flagged,
      as a check and in a person's own run). Open: Typst on a Mac (typst2vast publishes no
      build and Haskap builds nothing on a Mac) (M).
- [x] markdownlint-cli2: `fix` (--fix on a copy); in a person's own run it runs in the working
      copy itself (read-only; started as its bin starts it, Haskap's SARIF formatter added by
      its optionsOverride), so every folder's .markdownlint-cli2.{jsonc,yaml,cjs,mjs} and
      .markdownlint.{jsonc,json,yaml,yml,cjs,mjs} files, their extends, ignores, gitignore and
      inline comments are read as without Haskap (checked equal to its own run's findings);
      its customRules, markdownItPlugins and outputFormatters (their reports into the run's
      outputs, reports/) from paths in the project, its node_modules or, not installed and
      named in a .jsonc/.yaml options file, npm's registry by its pinned npm 11.20.0, scripts
      off, into the run's scratch (live-checked: customRules, formatter-json and -junit).
      Acting as a check: a copy of its Markdown, Haskap's configuration only, none of its code
      run. And the packages a .cjs or .mjs options or configuration file needs, learnt by running it
      in the jail first (a module hook records each package it requires or imports that is
      missing, answered by a stand-in so it runs on, then the customRules, markdownItPlugins and
      formatters it exports that do not resolve), installed the same way; ES module code finds
      them through an import hook (NODE_PATH is CommonJS-only). Live-checked: an .mjs's imported
      rule and named formatter, a .cjs's required rule.
- [x] lychee: url: lines (a site or page, check-web), its options (lychee: lines), lychee.toml
      and .lycheeignore outside a check, the person's GitHub token; its mail checks (check-web,
      lychee: --include-mail or its lychee.toml's include_mail: its MX look-up, then EHLO, MAIL
      FROM and RCPT TO on port 25, no message sent) through the way out (network.mail: the MX
      look-up by the gate's own resolver, only the mail servers it named looked up, port 25 to
      their public addresses only, each look-up and connection recorded, "mail": true; the jail
      given a resolv.conf naming its in-jail resolver, which hickory reads; a server's first
      bytes sent on with the gate's answer, which also fixes server-first service ports).
      Checked jailed against a stand-in mail server (a taken address, a refused one, a domain
      with no MX; nothing sent past RCPT TO) and live. A domain-literal address
      (user@[address]): no MX look-up, as mailify-lib does; port 25 to that address when it is
      public, recorded as a domain literal's (tested jailed). Open: mail checks on a Mac (L).
- [x] ruff: `format` and `fix` entry points (per-point workspace rw), `graph` (`ruff analyze
      graph`: its import map as graph.json, --direction dependents and its other options by
      ruff: lines, the project's [tool.ruff.analyze] settings outside a check), the project's
      config and noqa outside a check, its options (ruff: lines), its other reports
      (formats:: json, json-lines, junit, gitlab, github, pylint, rdjson, azure, grouped,
      concise, full in reports/ for check and fix, one run per format, the SARIF the
      findings). Tested jailed: every format, the graph both ways.
- [x] shellcheck: `fix` (its diff applied), .shellcheckrc outside a check, its options
      (-x, -P, --enable...) by shellcheck: lines, Bats test files (.bats and a bats shebang,
      with .dash, ksh88/ksh93, oksh and busybox sh: ShellCheck's own shellFromFilename and
      shellForExecutable). Tested jailed: SC2314 in a @test block.
- [x] typos: `fix` (--write-changes), _typos.toml outside a check, its options.
- [x] lighthouse-ci: its full reports (HTML and JSON) kept, the site's lighthouserc outside a
      check, lhci-collect:/lhci-assert: options; upload (lhci-upload: --target=lhci on the
      person's LHCI server account, at its URL's own port by network.account_ports, one on
      this computer's loopback forwarded into the jail; temporary-public-storage (reached
      live), filesystem), its build read from the site's git repository; its server (a server
      entry point: lhci server through the preview, its SQLite database in its home); the
      person's own app as its target (a target input, network.target: app); GitHub status
      checks (a github-status: line: account, the person's GitHub token to api.github.com;
      app, the Lighthouse CI GitHub App's token, a new lhci-github-app account), the person
      asked first with each status it would post, the token given to lhci upload only on
      their yes, the decision kept in upload/github-status.json. Tested jailed: a stand-in app,
      a real lhci server, a stand-in GitHub API (posted on yes, nothing on no). An account's service
      host by a private-network name is reached at its private address (way_out
      service_addresses; never loopback or link-local). GitHub Enterprise status
      checks (github-status: enterprise, on a github-enterprise account: its token and its
      server's API as --githubApiHost; asked first as the other status checks are); tested
      jailed against a stand-in server API (posted on yes).
- [x] axe-core: axe.run options (tags, only-rules, rules on/off, include/exclude, result types,
      iframes), its locales, needs-review results kept, pages served on loopback; custom rules
      (configure: lines, each a file of the pages or the working copy, in the task's order,
      before axe.run: a .json object given to axe.configure, or a .js script the page runs after
      axe-core that calls it; never as a check). Tested jailed.
- [x] pr-agent: a branch against its base (base:), its settings (pr-agent: --section.key=value);
      its update_changelog, add_docs and generate_labels tools on its local git provider (tested
      jailed); its GitHub mode (github entry point: its own CLI, --pr_url <url> review/describe/
      improve/ask/update_changelog/add_docs/generate_labels/config/help, --issue_url <url>
      similar_issue) on the person's GitHub account, each write shown first and sent only on
      their yes, `post: no` a dry run; its Jira Cloud, Linear and Asana ticket context on their
      accounts; GitHub Enterprise Server (the github-enterprise account, its server reached by
      name on its own port through network.account_ports); similar_issue's LanceDB (kept in its
      home), pinecone (a pinecone account; a first run that makes the index stops at its host
      for the person to enter) and qdrant backends (the qdrant-server account's address, or a
      "qdrant: https://<cluster>" line); its progress comments on as upstream has them, each
      shown first. Tested jailed against stand-ins. A GHE server's own CA: done (the
      github-enterprise account's GH_ENTERPRISE_CA_FILE, a private file of the run; pr-agent's HTTP
      clients trust it beside their own authorities; on a machine the gate trusts it for that
      server's host alone, its GH_PORT too); tested jailed against a TLS stand-in on a private
      CA. Open: a live read
      of a public PR (it needs a token).
