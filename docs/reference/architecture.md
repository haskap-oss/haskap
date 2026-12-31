# Architecture

Haskap is one Python package (`harness/`), one page (`harness/ui/index.html` with its scripts
in `harness/ui/page/`) and a catalog of adapters (`adapters/`). Haskap itself is two things:
its own planner agent, which talks with the person in one conversation, and one control layer
that every catalog entry, saved agent and workflow step runs under. The work itself is done by
pinned, unmodified open-source projects, each run through its adapter.

Each concern below has one home. A change that crosses a boundary goes through the interface
named here, not around it.

## Where each responsibility lives

| Concern | Home | Interface | Rule that holds it |
|---|---|---|---|
| The conversation and Haskap's planner | `harness/haskap_agents/` (`conversation.py`, `planner.py`, `tools.py`, `guides.py`, `groupchat.py`, `ledger.py`) | A host agent's session on the conversation's connection, given a short skill file and Haskap's MCP tools as its only tools; the guide to an occasional job comes when that job starts, and each turn the conversation's record as it changed | Every action the agent takes goes through a tool and is checked before it is recorded; one speaker at a time |
| Catalog entries | `adapters/index.yaml` (the closed list), `adapters/<id>_adapter/` (each entry's manifest and adapter), `catalog_upstream/<id>/` (the pinned upstream source), `harness/entries/` (`registry.py`, `manifest.py`, `install.py`, `run.py`) | `harness entries list`, `harness entries install` | Upstream code is pinned and never modified; an entry runs only through its adapter and Haskap's controls |
| Free and non-free areas | `harness/entries/areas.py`, `harness/haskap_agents/licence_memory.py` | `areas.area(manifest)`; the planner's licence question | A written list of free licences decides an entry's area, never the entry; a non-commercial entry needs the person's yes before a plan uses it |
| Running an entry | `harness/entries/run.py`, `broker.py`, `risk_service.py` | A grant on the run's proxy, the risk-check socket, the entry's jail | The entry gets no provider key; every model request is admitted against the run's limit; every risky command is checked |
| Workflows | `harness/host/` (`workflow.py` the format, `graph.py` the LangGraph host, `checkpoint.py`, `checks.py`, `apply.py`, `subcycle.py` a step its model does not do) | `harness host`; a plan's workflow (`haskap-host/1`) | Every step and loop is bounded; a run resumes from its checkpoint; results are checked before the next step |
| Saved agents and saved workflows | `harness/catalog/custom.py` (agents, with version history), `harness/host/saved_agents.py` (a saved agent as a step), `harness/haskap_agents/workflow_recipes.py` and `harness/ui/saved_workflow_routes.py` (saved workflows) | The Agents page; `@` mentions in the conversation; the Workflows tab | A saved agent's limits can lower a step's limits, never raise them |
| Provider adapters | `harness/providers/` (`__init__` the registry, `wire.py`, `limits.py`, `accounts.py`, `availability.py`, `connections.py`) | `Adapter`: endpoint, credential, protocols, card, billing units | A provider is added as an adapter; code asks the adapter, never a provider name |
| Subscription usage and plan tier | `harness/providers/quota.py`; `harness usage` | `quota.refresh`, `accounts.plan_tier()` | Metadata reads only, never a model request; unknown is never shown as 0 % or full |
| Model requests | `harness/runtime/proxy.py` | A model client points at the run's egress proxy with a per-run grant | Nothing run by Haskap holds a provider key; the proxy routes by the grant, reserves each request's worst case and counts the answer |
| Credential storage | `harness/runtime/credentials.py`, `harness/runtime/provider_keys.py`, `harness/github/auth.py` | `secret_for(name)`; the provider key service | Keys are kept in Haskap's settings folder (mode 700), which every sandbox hides; never in a prompt, tool environment, log or record |
| Sandboxes | `harness/runtime/jail.py` (an entry's or agent's jail; `macos_jail.py`, `windows_jail.py`), `harness/entries/broker.py`, `harness/runtime/confine.py`, `confine_net.py`, `confine_check.py` | The broker decides what a jail may reach; `untrusted.py` and `confined_driver.py` confine Haskap's own processes | Enforcement is in code: bubblewrap, Seatbelt, Landlock, seccomp, network namespaces ([security.md](security.md#sandbox)) |
| The backend's Rust | `harness/platform/shared/native/` (the library `haskap_native`), `harness/platform/native.py` (loads it), `native_build.py` (builds it for a checkout) | The Python module in front of each part: `harness/entries/kinds.py`, `overlaps.py`, `signals.py`, `target.py`, `harness/record/jsonl.py` | Rust decides from plain data it is given, and reads a run's own records for its live view and pages; Python reads the other files and the catalog. There is no Python copy, and Haskap does not start without the library. Adapters are Python and call the Python modules |
| Helpers inside a jail | `adapters/_shared/injail/` and `harness/platform/linux/netjail_forward.py` (Python scripts, the reference), `harness/platform/shared/sandbox-helpers/` (`haskap-helper`, their native form), `adapters/_shared/injail/helper_bin.py` (which one a command starts) | The command lines a runner writes into an agent's hooks and shell settings, and the transparent way out's relay | The scripts decide behaviour; the binary does exactly what they do, acts only for the exact scripts it was built from, and is compared with them byte for byte ([In-jail helpers](#in-jail-helpers)) |
| Billing and limits | `harness/subscription/policy.py`, `harness/record/budget.py`, `harness/record/prices.py`, `harness/runtime/dispatch_gate.py` | The run's one API spending limit, its ledger | Spending on API keys only inside the limit, each request held at its worst case first; an unknown price is unknown, never $0 ([billing-and-limits.md](../models/billing-and-limits.md)) |
| Research | `harness/providers/search/` | `web_search` and `fetch_url` | Public addresses only; content is untrusted; each billed search is charged to the ledger ([research.md](../guides/research.md)) |
| Machines | `harness/machines/`, `harness/compute/` | `harness machines`; Settings → Machines | A step on a machine runs in an Incus instance of its own with the same controls ([machines.md](../guides/machines.md)) |
| Installation and setup | `setup.sh`, `harness/install.py`, `harness/setup_cli.py`, `harness/runtime/toolchain_install.py` | `./setup.sh`, which hands over to `harness setup` | One source for what is installed; each runtime checked against pinned digests before use |
| Crews | `harness/crews/` (`node.py` the protocol, `transport.py` Iroh, `invite.py` adding a person, `crew.py` and `chat.py` a crew and its conversation, `rules.py`, `store.py`), `harness/ui/crews_routes.py`, `harness/ui/page/crews.js` | Settings, Crews; `@` a person in a conversation; `/api/crews/*` | Only people the owner added, and a crew's host or members, reach this Haskap; the host's Haskap alone holds and sends a crew's conversation; no key, sign-in or file is shared ([crews.md](../guides/crews.md)) |
| Sign-in | `harness/access/`, `harness/ui/setup_routes.py` | `web.authorize` on every request; `harness access` | Every session needs the owner's password and an emailed code, or, without sign-in, a link made on this computer ([access.md](../install/access.md)) |
| Git publishing | `harness/github/`, `harness/host/publish.py` | `/api/entry-runs/<id>/publish` on a run page; `harness host publish` | Each operation names the repository, branches and commits; pushes are by commit id, never forced; every step is journaled so a retry makes nothing twice |
| Run records | `harness/record/`, `runs/<run_id>/` | Append-only records | A reader shows what was recorded; nothing is reconstructed from a model's account ([artifacts.md](artifacts.md)) |
| Where data lives | `harness/paths.py`, `harness/runtime/storage.py`, `harness/runtime/root_move.py` | `paths.resolve(kind, configured)` | One data folder (`$HASKAP_HOME`; else `haskap-data/` in a source checkout; else `~/.local/share/haskap`), hidden from every sandbox |
| UI | `harness/ui/server.py` and the `*_routes.py` modules beside it, `index.html` | JSON endpoints | The page offers what the server accepts; it never builds structure |

## Separations that are easy to break

* **Context is not containment.** What an agent is told is decided by what Haskap passes it.
  What it can reach is what the sandbox enforces.
* **The API spending limit is set by a person.** One limit covers every paid call in a run.
  A subscription-only run spends nothing on API keys.
* **Upstream is not edited.** A behaviour Haskap needs is added in the adapter or the control
  layer, never by patching an entry's pinned source.

## Runs beside each other

On Linux the app starts every run (`harness host run`) as a fork of one process that has loaded Haskap
already (`harness/host/forker.py`), so runs at the same time share that memory: a run that has not begun
its work holds about 4 MiB of its own in place of 58, eight of them 119 MiB in place of 475, and the
second starts in 5 ms. That process holds no key and no run's data, starts with the first run and ends
five minutes after the last. A run outlives the window that started it as before. On macOS and Windows,
and from the command line, a run is a program of its own. `tests/host/test_forker.py` holds the most a
run may take, so a change that makes every run bigger fails there; what a run needs is loaded in that
process (`MODULES`) or only where it is used.

## In-jail helpers

A few of Haskap's helpers run inside an entry's jail on every tool call, started by the agent
itself from the command lines its runner writes into the agent's settings:

| Helper | Runs | Started as |
|---|---|---|
| `pretooluse_hook.py` (with `risk_client.py`) | before each shell command (and each call of a code or input tool Haskap checks) of Claude Code, Codex, GitHub Copilot CLI, Gemini CLI, Qwen Code, Kimi CLI, Hermes Agent, OpenHands, and promptfoo's agent providers | a PreToolUse hook |
| `meter_hook.py` | after each Claude Code tool call, and when it or a sub-agent stops, on a run with a request limit | a hook |
| `tool_shell.py` (with `confine.py`) | each command Claude Code's, goose's or Roo Code's shell runs, Bernstein's own commands, Copilot CLI's extensions | `CLAUDE_CODE_SHELL_PREFIX`, `GOOSE_SHELL`, Haskap's confined shell |
| `claude_shell.py` (in `adapters/claude_code_adapter/shim`; Linux) | each command, hook and tool server Claude Code's own runs start: checked, then run in the tool shell | `CLAUDE_CODE_SHELL_PREFIX` |
| `checked_shell.py` (with `confine.py`, `risk_client.py`) | each command line of an agent whose shell is Haskap's checked shell (interactive Codex, Copilot CLI's terminal, project hooks and tool commands) | Haskap's checked shell (`bash`) |
| `grant_relay.py` (with `confine.py`; Linux) | for goose's whole run: holds the run's grant and adds it to goose's own model requests, so nothing goose starts can read it | in front of goose's command |
| `terminal_program.py` (with `confine.py`; Linux) | for an entry point that opens its project's own terminal program (goose's chat, Codex's terminal): keeps that program in a terminal, which the pinned ttyd shows in the run's live preview | in front of the program's command |
| `codex_turns.py` (in `adapters/codex_adapter/shim`; Linux) | for a whole run of Codex: drives its app server, so its questions, goals, sub-agents and memories work without a terminal | in front of Codex's command |
| `hook_check.py` | each command hook of a skill pack's Claude Code plugin | the hook's command |
| `claude_project_hook.py`, `copilot_project_hook.py`, `project_hook.py` (with `risk_client.py`; Linux) | each of a working copy's own Claude Code, Codex, Copilot CLI or Gemini CLI hooks that may decide a tool call (and every Gemini CLI one) | the hook's command, which runs its line through the checked shell and keeps of its answer what Haskap's controls allow |
| `haskap_web_mcp.py`, `haskap_ask_mcp.py` (Linux) | for the agent's whole session: Haskap's web tools, its question to you, and a leader's team | an MCP server of the agent's |

Each is a Python script, started by the system Python (`/usr/bin/python3 -I`). Python's start
takes about 18 ms on a fast idle computer and 60 ms or more on a busy laptop, and a tool call
can start two or three of them, so each also has a native form: `haskap-helper`, one static
program built from `harness/platform/shared/sandbox-helpers/` (Rust, `libc` its only dependency), started in place of
Python with the same arguments (`haskap-helper <script> ARGS`). It starts in about a
millisecond.

**The scripts are the reference.** The binary carries a copy of each script it implements
and of the modules they import, and acts only when the script it is given, and each of those
modules beside it, is byte for byte that copy; otherwise it runs the script with the system
Python. A runner chooses the binary (`adapters/_shared/injail/helper_bin.py`) only when it is
present, a static program for this machine, and built from exactly the scripts in the
checkout (`haskap-helper --references`), and only for a script in that folder; otherwise it
writes the Python command lines as before. `HASKAP_HELPERS=python` forces the scripts.

The three project hooks each run the project's own hook as a child process, so a call costs
their start plus the hook's: on a 32-core computer about 29 ms with the Python and 3 ms with the
binary for a hook that only prints its answer. Gemini CLI's (`project_hook.py`) acts natively only
for a hook list shaped as Haskap writes it (`project_config.py`); for any other it starts the
Python before reading anything, so a broken list is reported in the Python's own words.

**Its MCP servers.** An agent starts every MCP server it is given when it starts, and most runs never
call Haskap's. The binary answers what each client asks first (what the server is, its tools) with the
script's own answers, and starts the script at the first call of a tool, which does the work. Until
then a server holds 0.3 MiB in place of 6. With the way out and the hooks above, what Haskap adds to a
Codex step went from 22 MiB to 1.3 (four at once, `harness/platform/shared/sandbox-helpers/src/mcp_front.rs`).

**The transparent way out's relay.** On Linux, `haskap-helper` also stands in for
`harness/platform/linux/netjail_forward.py`, the relay a jail whose tools reach the public web
(`network.web: public`, WHOIS, mail checks, account ports) starts behind: it serves the jail's
proxy port, the port its web connections are redirected to and its DNS resolver, all to the
run's gate, for the jail's whole life. Measured on a 32-core computer against a stand-in gate
(the Python, then the binary): 26 ms then 1 ms before the jail's program starts (the Python's
97 ms on a busy two-core laptop), 12.7 MiB then 1.2 MiB held while idle, 26 MiB then 8 MiB
with 200 connections open, 218 µs then 86 µs to connect and answer, 142 µs then 77 µs a DNS
query. The launcher that makes that jail's network before bubblewrap starts
(`harness/platform/linux/netjail.py`: the namespace, `ip` twice and `nft` once) is started by the binary
too: about 18 ms then 3 to 6 ms, most of what is left the namespace and those tools. The jail
(`harness/runtime/jail.py`, `Forward.helper`) binds the binary read-only at its own path and the
relay's script at `/run/haskap-relay/netjail_forward.py`, since the binary acts for a script by
its name. It stays the Python with `--intercept` (a tool whose model
provider's address Haskap stands in for: its TLS server needs a TLS library the binary does
not carry), on a machine, and on macOS and Windows, which have no such way out. Which helper
the binary is chosen for on which system is the `HELPERS` table in `helper_bin.py`.

**Every jail's way out and its environment.** On Linux the binary also starts the way out
every other jail with a network of its own has (`harness/subscription/claude_forward.py`: its
proxy port joined to the run's socket, for the jail's life) and the starter of a jail's program
with its environment from a descriptor (`harness/runtime/env_exec.py`): the forwarder 11 to 13 ms
then about 2 ms before the program starts and 7.8 MiB then 0.5 MiB held, env_exec 12 to 14 ms
then 0.5 to 2 ms. Both
are bound in `/run/haskap-relay/` under their own names (`Forward.helper`,
`JailSpec.env_helper`). A container's root keeps the Python for both (its programs start through
the host's loader), as do a machine, macOS and Windows.

**The preview bridge and the target forwarder.** Also on Linux, the binary stands in for
`preview_bridge.py` (an entry's live preview, and its webhooks) and `target_forward.py` (a
confirmed target app on this computer's loopback), which the broker starts in front of the
entry's program and binds read-only, the binary beside them. Measured the same way (the
Python, then the binary): the bridge 17 ms then 1.9 ms before the program starts and 11.1 MiB
then 1.4 MiB held, the forwarder 17 ms then 1.6 ms and 9.0 MiB then 1.2 MiB. The bridge's
reading of the jail's listening ports each second costs about the same either way (it is
mostly the kernel's work of writing `/proc/net/tcp`). Both stay the Python on a machine and on
macOS and Windows. AI-Scientist-v3's agent containers on Haskap's container daemon start behind
`way_out_relay.py`, by the image's own Python; where the binary is chosen, its runner binds the
binary into each container and its `docker` shim starts the relay with it instead: 12 ms then
1.3 ms, 7.4 MiB then 0.4 MiB held (this computer's Python measured; an image's may be slower).

**Where it is looked for**, first found wins: `harness/platform/bin/haskap-helper` in Haskap's root (where
the desktop build stages it), then the Cargo output of a source checkout:
`harness/platform/shared/sandbox-helpers/target/<arch>-unknown-linux-musl/release/`, `.../<arch>-unknown-linux-gnu/release/`
and `harness/platform/shared/sandbox-helpers/target/release/` (on a Mac `<arch>-apple-darwin` and `release`).

**How a jail gets it.** The broker binds the chosen binary read-only at its own path into
every jail that has the helpers' folder (`harness/entries/broker.py`). On a machine it is
shipped with the jail's other read-only places, which works because it is static and a
machine has the same platform as this computer. On a Mac the same binary, built there, is
named in the jail's Seatbelt policy. On Windows these helpers are not started this way, and
the scripts are kept.

**Built static.** A jail's root can be the host's, a container image's or a machine's, so the
binary must not depend on their C library. `harness/platform/shared/sandbox-helpers/.cargo/config.toml` makes every
Linux build static: the GNU targets link glibc statically, and the musl targets
(`x86_64-unknown-linux-musl`, `aarch64-unknown-linux-musl`, preferred for releases: smaller,
and they cross-build for arm64 with Rust's own linker) are static already. Build it with
`cargo build --release` in `harness/platform/shared/sandbox-helpers` (add `--target <arch>-unknown-linux-musl` for a
release).

**What differs.** Both forms give the same output, exit status, requests and files for
everything Haskap's differential tests generate (`tests/entries/test_native_helpers.py`). The
binary differs only where the Python interpreter itself, not the script, decides:

* Python is a dynamic program, so `LD_PRELOAD`, `LD_LIBRARY_PATH` and `LD_AUDIT` in a helper's
  environment load code into it (and ld.so prints its complaints); the static binary loads
  nothing.
* Where Python dies of an uncaught exception (a program that cannot be started, an
  environment entry named `=x`, a deleted working folder), the binary prints only the
  traceback's last line, with the same exit status 1.
* Python 3.14 raises `RecursionError` for JSON nested past what its stack holds (about 58,000
  levels with the default 8 MiB stack; fewer with a smaller one, elsewhere on other Python
  versions); the binary uses the 3.14 depths, and its message does not name the stack
  used (under an address-space limit too small for its 256 MiB stack, it stops at 1,500
  levels).
* `str.isprintable()` and `str.isalnum()` (in `repr()` and the meter's session ids) follow the
  Unicode tables of the Python the binary was built against (`harness/platform/shared/sandbox-helpers/gen_tables.py`).
* Locales: the binary treats every locale as UTF-8, and decides whether one exists from
  glibc's locale archive and folders, not from `LOCPATH`.
* A Ctrl-C while the PreToolUse hook or the checked shell waits for the risk service ends the
  binary as it ends Python, without Python's traceback.
* The relay: where one of the Python's threads dies of an uncaught exception (an address the
  gate gave that `inet_aton` refuses, a DNS answer too long for its message), the binary writes
  only the traceback's last line; the gate's JSON nested past 58,000 levels gives its
  `RecursionError` without saying whether an array or an object was being read. Addresses are
  read as glibc's `inet_aton` reads them in every build, musl's included. The relays'
  comparisons are `tests/platform/linux/test_native_netjail_forward.py` and
  `tests/entries/test_native_relays.py`, `tests/entries/test_native_forward_env.py`, the
  project hooks' `tests/entries/test_native_project_hooks.py`.

`harness/platform/shared/sandbox-helpers/bench.py` measures each helper both ways.
