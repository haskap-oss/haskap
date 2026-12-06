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
| Sandboxes | `harness/runtime/sandbox.py`, `confine.py`, `confine_net.py`, `pathguard.py` | The executor decides what a tool or command may reach | Enforcement is in code: bubblewrap, Landlock, seccomp, the path guard, network namespaces ([security.md](security.md#sandbox)) |
| Billing and limits | `harness/subscription/policy.py`, `harness/record/budget.py`, `harness/record/prices.py`, `harness/runtime/dispatch_gate.py` | The run's one API spending limit, its ledger | Spending on API keys only inside the limit, each request held at its worst case first; an unknown price is unknown, never $0 ([billing-and-limits.md](../models/billing-and-limits.md)) |
| Research | `harness/research/` | `web_search` and `fetch_url` | Public addresses only; content is untrusted; each billed search is charged to the ledger ([research.md](../guides/research.md)) |
| Machines | `harness/machines/`, `harness/compute/` | `harness machines`; Settings → Machines | A step on a machine runs in an Incus instance of its own with the same controls ([machines.md](../guides/machines.md)) |
| Installation and setup | `setup.sh`, `harness/install.py`, `harness/setup_cli.py`, `harness/runtime/toolchain_install.py` | `./setup.sh`, which hands over to `harness setup` | One source for what is installed; each runtime checked against pinned digests before use |
| Crews | `harness/crews/` (`node.py` the protocol, `transport.py` Iroh, `invite.py` adding a person, `crew.py` and `chat.py` a crew and its conversation, `rules.py`, `store.py`), `harness/ui/crews_routes.py`, `harness/ui/page/crews.js` | Settings, Crews; `@` a person in a conversation; `/api/crews/*` | Only people the owner added, and a crew's host or members, reach this Haskap; the host's Haskap alone holds and sends a crew's conversation; no key, sign-in or file is shared ([crews.md](../guides/crews.md)) |
| Sign-in | `harness/access/`, `harness/ui/setup_routes.py` | `web.authorize` on every request; `harness access` | Every session needs the owner's password and an emailed code ([access.md](../install/access.md)) |
| Git publishing | `harness/github/`, `harness/host/publish.py` | `/api/entry-runs/<id>/publish` on a run page; `harness host publish` | Each operation names the repository, branches and commits; pushes are by commit id, never forced; every step is journaled so a retry makes nothing twice |
| Run records | `harness/record/`, `runs/<run_id>/` | Append-only records | A reader shows what was recorded; nothing is reconstructed from a model's account ([artifacts.md](artifacts.md)) |
| Where data lives | `harness/paths.py`, `harness/runtime/storage.py`, `harness/runtime/root_move.py` | `paths.resolve(kind, configured)` | One data folder (`$HASKAP_HOME`; else `haskap-data/` in a source checkout; else `~/.local/share/haskap`), hidden from every sandbox |
| Troubleshooting | `harness/ui/troubleshooting.py`, `harness/record/redaction.py` | One builder for a conversation's troubleshooting entry and its report download | Only the conversation's own record; secrets removed by one module ([troubleshooting.md](../install/troubleshooting.md)) |
| UI | `harness/ui/server.py` and the `*_routes.py` modules beside it, `index.html` | JSON endpoints | The page offers what the server accepts; it never builds structure |

## Separations that are easy to break

* **Context is not containment.** What an agent is told is decided by its Communication
  setting and what Haskap passes it. What it can reach is what the sandbox enforces.
* **The API spending limit is set by a person.** One limit covers every paid call in a run.
  A subscription-only run spends nothing on API keys.
* **Upstream is not edited.** A behaviour Haskap needs is added in the adapter or the control
  layer, never by patching an entry's pinned source.
