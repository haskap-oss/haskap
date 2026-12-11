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
| The conversation and Haskap's planner | `harness/haskap_agents/` (`conversation.py`, `planner.py`, `tools.py`, `groupchat.py`, `ledger.py`) | A host agent's session on the conversation's connection, given a short skill file and Haskap's MCP tools as its only tools | Every action the agent takes goes through a tool and is checked before it is recorded; one speaker at a time |
| Catalog entries | `adapters/index.yaml` (the closed list), `adapters/<id>_adapter/` (each entry's manifest and adapter), `catalog_upstream/<id>/` (the pinned upstream source), `harness/entries/` (`registry.py`, `manifest.py`, `install.py`, `run.py`) | `harness entries list`, `harness entries install` | Upstream code is pinned and never modified; an entry runs only through its adapter and Haskap's controls |
| Free and non-free areas | `harness/entries/areas.py`, `harness/haskap_agents/licence_memory.py` | `areas.area(manifest)`; the planner's licence question | A written list of free licences decides an entry's area, never the entry; a non-commercial entry needs the person's yes before a plan uses it |
| Running an entry | `harness/entries/run.py`, `broker.py`, `risk_service.py` | A grant on the run's proxy, the risk-check socket, the entry's jail | The entry gets no provider key; every model request is admitted against the run's limit; every risky command is checked |
| Workflows | `harness/host/` (`workflow.py` the format, `graph.py` the LangGraph host, `checkpoint.py`, `checks.py`, `apply.py`) | `harness host`; a plan's workflow (`haskap-host/1`) | Every step and loop is bounded; a run resumes from its checkpoint; results are checked before the next step |
| Saved agents and saved workflows | `harness/catalog/custom.py` (agents, with version history), `harness/host/saved_agents.py` (a saved agent as a step), `harness/haskap_agents/workflow_recipes.py` and `harness/ui/saved_workflow_routes.py` (saved workflows) | The Agents page; `@` mentions in the conversation; the Workflows tab | A saved agent's limits can lower a step's limits, never raise them |
| Provider adapters | `harness/providers/` (`__init__` the registry, `wire.py`, `limits.py`, `accounts.py`, `availability.py`, `connections.py`) | `Adapter`: endpoint, credential, protocols, card, billing units | A provider is added as an adapter; code asks the adapter, never a provider name |
| Subscription usage and plan tier | `harness/providers/quota.py`; `harness usage` | `quota.refresh`, `accounts.plan_tier()` | Metadata reads only, never a model request; unknown is never shown as 0 % or full |
| Model requests | `harness/runtime/proxy.py` | A model client points at the run's egress proxy with a per-run grant | Nothing run by Haskap holds a provider key; the proxy routes by the grant, reserves each request's worst case and counts the answer |
| Credential storage | `harness/runtime/credentials.py`, `harness/runtime/provider_keys.py`, `harness/github/auth.py` | `secret_for(name)`; the provider key service | Keys are kept in Haskap's settings folder (mode 700), which every sandbox hides; never in a prompt, tool environment, log or record |
| Sandboxes | `harness/runtime/jail.py` (an entry's or agent's jail; `macos_jail.py`, `windows_jail.py`), `harness/entries/broker.py`, `harness/runtime/confine.py`, `confine_net.py`, `confine_check.py` | The broker decides what a jail may reach; `untrusted.py` and `confined_driver.py` confine Haskap's own processes | Enforcement is in code: bubblewrap, Seatbelt, Landlock, seccomp, network namespaces ([security.md](security.md#sandbox)) |
| Helpers inside a jail | `adapters/_shared/injail/` (Python scripts, the reference), `native/helpers/` (`haskap-helper`, their native form), `adapters/_shared/injail/helper_bin.py` (which one a command starts) | The command lines a runner writes into an agent's hooks and shell settings | The scripts decide behaviour; the binary does exactly what they do, acts only for the exact scripts it was built from, and is compared with them byte for byte ([In-jail helpers](#in-jail-helpers)) |
| Billing and limits | `harness/subscription/policy.py`, `harness/record/budget.py`, `harness/record/prices.py`, `harness/runtime/dispatch_gate.py` | The run's one API spending limit, its ledger | Spending on API keys only inside the limit, each request held at its worst case first; an unknown price is unknown, never $0 ([billing-and-limits.md](../models/billing-and-limits.md)) |
| Research | `harness/providers/search/` | `web_search` and `fetch_url` | Public addresses only; content is untrusted; each billed search is charged to the ledger ([research.md](../guides/research.md)) |
| Machines | `harness/machines/`, `harness/compute/` | `harness machines`; Settings → Machines | A step on a machine runs in an Incus instance of its own with the same controls ([machines.md](../guides/machines.md)) |
| Installation and setup | `setup.sh`, `harness/install.py`, `harness/setup_cli.py`, `harness/runtime/toolchain_install.py` | `./setup.sh`, which hands over to `harness setup` | One source for what is installed; each runtime checked against pinned digests before use |
| Crews | `harness/crews/` (`node.py` the protocol, `transport.py` Iroh, `invite.py` adding a person, `crew.py` and `chat.py` a crew and its conversation, `rules.py`, `store.py`), `harness/ui/crews_routes.py`, `harness/ui/page/crews.js` | Settings, Crews; `@` a person in a conversation; `/api/crews/*` | Only people the owner added, and a crew's host or members, reach this Haskap; the host's Haskap alone holds and sends a crew's conversation; no key, sign-in or file is shared ([crews.md](../guides/crews.md)) |
| Sign-in | `harness/access/`, `harness/ui/setup_routes.py` | `web.authorize` on every request; `harness access` | Every session needs the owner's password and an emailed code ([access.md](../install/access.md)) |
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

## In-jail helpers

A few of Haskap's helpers run inside an entry's jail on every tool call, started by the agent
itself from the command lines its runner writes into the agent's settings:

| Helper | Runs | Started as |
|---|---|---|
| `pretooluse_hook.py` (with `risk_client.py`) | before each shell command (and each call of a code or input tool Haskap checks) of Claude Code, Codex, GitHub Copilot CLI, Gemini CLI, Qwen Code, Kimi CLI, Hermes Agent, OpenHands, and promptfoo's agent providers | a PreToolUse hook |
| `meter_hook.py` | after each Claude Code tool call, and when it or a sub-agent stops, on a run with a request limit | a hook |
| `tool_shell.py` (with `confine.py`) | each command Claude Code's, goose's or Roo Code's shell runs, Bernstein's own commands, Copilot CLI's extensions | `CLAUDE_CODE_SHELL_PREFIX`, `GOOSE_SHELL`, Haskap's confined shell |
| `checked_shell.py` (with `confine.py`, `risk_client.py`) | each command line of an agent whose shell is Haskap's checked shell (interactive Codex, Copilot CLI's terminal, project hooks and tool commands) | Haskap's checked shell (`bash`) |
| `hook_check.py` | each command hook of a skill pack's Claude Code plugin | the hook's command |

Each is a Python script, started by the system Python (`/usr/bin/python3 -I`). Python's start
takes about 18 ms on a fast idle computer and 60 ms or more on a busy laptop, and a tool call
can start two or three of them, so each also has a native form: `haskap-helper`, one static
program built from `native/helpers/` (Rust, `libc` its only dependency), started in place of
Python with the same arguments (`haskap-helper <script> ARGS`). It starts in about a
millisecond.

**The scripts are the reference.** The binary carries a copy of each script it implements
and of the modules they import, and acts only when the script it is given, and each of those
modules beside it, is byte for byte that copy; otherwise it runs the script with the system
Python. A runner chooses the binary (`adapters/_shared/injail/helper_bin.py`) only when it is
present, a static program for this machine, and built from exactly the scripts in the
checkout (`haskap-helper --references`), and only for a script in that folder; otherwise it
writes the Python command lines as before. `HASKAP_HELPERS=python` forces the scripts.

**Where it is looked for**, first found wins: `native/bin/haskap-helper` in Haskap's root (where
the desktop build stages it), then the Cargo output of a source checkout:
`native/helpers/target/<arch>-unknown-linux-musl/release/`, `.../<arch>-unknown-linux-gnu/release/`
and `native/helpers/target/release/` (on a Mac `<arch>-apple-darwin` and `release`).

**How a jail gets it.** The broker binds the chosen binary read-only at its own path into
every jail that has the helpers' folder (`harness/entries/broker.py`). On a machine it is
shipped with the jail's other read-only places, which works because it is static and a
machine has the same platform as this computer. On a Mac the same binary, built there, is
named in the jail's Seatbelt policy. On Windows these helpers are not started this way, and
the scripts are kept.

**Built static.** A jail's root can be the host's, a container image's or a machine's, so the
binary must not depend on their C library. `native/helpers/.cargo/config.toml` makes every
Linux build static: the GNU targets link glibc statically, and the musl targets
(`x86_64-unknown-linux-musl`, `aarch64-unknown-linux-musl`, preferred for releases: smaller,
and they cross-build for arm64 with Rust's own linker) are static already. Build it with
`cargo build --release` in `native/helpers` (add `--target <arch>-unknown-linux-musl` for a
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
  Unicode tables of the Python the binary was built against (`native/helpers/gen_tables.py`).
* Locales: the binary treats every locale as UTF-8, and decides whether one exists from
  glibc's locale archive and folders, not from `LOCPATH`.
* A Ctrl-C while the PreToolUse hook or the checked shell waits for the risk service ends the
  binary as it ends Python, without Python's traceback.

`native/helpers/bench.py` measures each helper both ways.
