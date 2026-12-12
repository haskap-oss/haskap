# Glossary

The documentation uses each term below for one concept only. UI labels are in
bold, as the UI shows them.

**Adapter.** The code that runs one catalog entry under Haskap's controls
without changing it: it says what to start and how to read how it ended. See
[Catalog entries](../guides/entries.md#how-an-entry-is-built).

**Agent.** A purpose, instructions, tools, models and limits. Built-in agents
come with Haskap; the owner makes their own with Haskap from **Agents and
workflows** (**New agent**). See [Agents](../guides/agents.md).

**Agent profile.** The saved models of an agent, in order: a primary and up to
five backups. Its model is changed with **Change** in its **View agent**. See
[Agent profiles](../guides/agents.md#agent-profiles).

**API spending limit.** The amount in US dollars a run may spend on paid API
connections, shown on its plan as "up to $X". At the limit the run pauses. See
[API spending limit](../models/billing-and-limits.md#api-spending-limit).

**Approval.** The owner's decision on a finished run: **Approve**, **Ask for
changes** or **Reject**. The approval mode (**Ask**, **Checks pass** or **Full
auto**) decides when Haskap asks. See
[Review and approval](../guides/workflows.md#review-and-approval).

**Backup.** One of the up to five ordered models of an agent profile after the
primary. Haskap uses a backup when the models before it are not available. See
[Backups](../guides/agents.md#backups).

**Catalog entry.** An open-source project that Haskap runs exactly as its makers
published it, at a pinned version, through an adapter. The **Catalog** lists
them; `.venv/bin/harness entries list` lists them from a terminal. See
[Catalog entries](../guides/entries.md).

**Connection.** One way to reach a provider, with its own credential, billing
and **Use this connection** switch, on a card in Settings, Models. In code, a
connection is a route. See [Model providers](../models/providers.md).

**Conversation.** The exchange between the owner and Haskap that produces a
task, its plan and the workflow that runs it. A run of the plan lives in the
same conversation.

**Crew.** A conversation with Haskap that people the owner added share, each on their own
Haskap: its **host** holds the conversation, its **lead** sets its rules. See
[Crews](../guides/crews.md).

**Data folder.** `haskap-data/` in a source checkout,
`~/.config/Haskap/backend-data/` in the desktop app, or the folder that
`HASKAP_HOME` names. It holds settings, credentials, conversations, runs and
the pinned runtimes.

**Deliverable.** A concrete output of a run, for example a changed file, a
document, measurements or review findings. A run's **Deliverables** panel shows
them.

**Egress proxy.** Haskap's local proxy for model requests. An entry or agent
sends its requests to the proxy on its run's grant and never holds a provider
key. See [Network permissions](security.md#network-permissions).

**Execution computer.** The Linux computer that runs Haskap. All work (runs,
model requests, tools, the sandbox and the records) happens there, or on a
machine added in Settings, Machines and keys. Another device needs only a browser.

**Host (of a crew).** The person whose Haskap holds a crew's conversation, its plan and its
runs: the person who started it. Members' Haskaps keep copies that follow it. See
[Starting a crew](../guides/crews.md#starting-a-crew).

**Haskap.** Besides the product, Haskap's own agent: it talks with the owner in
a conversation, writes the task and proposes its plan of catalog entries, with
the workflow that runs it. See [Haskap's own agents](../guides/entries.md#haskaps-own-agents).

**Haskap's checks.** The checks of a step's result that Haskap runs itself, such
as tests in the sandbox, fail-to-pass, protected paths, a review by another
model family and the quote check for a report.

**Lead (of a crew).** The person who changes a crew's rules, at first its host; the lead
can hand the lead to anyone in the crew. See [Rules](../guides/crews.md#rules).

**Model registry.** `harness/catalog/models.yaml`: what each model can do on
each connection. See [Model registry](../models/providers.md#model-registry).

**Owner.** The one person who can sign in to an installation of Haskap. See
[Signing in](../install/access.md).

**Paid API connection (paid API).** A connection that the provider bills per
token through an API key, for example the Anthropic API, the OpenAI API, the
Kimi Platform or OpenRouter.

**Plan-limit pause.** A run pauses when a subscription reports that its usage
limit is reached, and it can continue later. See
[Plan-limit pauses](../models/billing-and-limits.md#plan-limit-pauses).

**Primary.** The first model of an agent profile.

**Publishing.** Pushing an approved change to a new branch on GitHub and opening
its pull request. See [Publishing](../guides/workflows.md#publishing).

**Recommended setup.** The models per agent that Haskap proposes for the
connected subscriptions (**Apply recommended setup**). See
[Recommended setup](../guides/agents.md#recommended-setup).

**Run.** One execution of a plan's workflow. See
[Execution](../guides/workflows.md#execution).

**Run records.** The files that a run writes under `host-runs/<run_id>/` in the
data folder. See [Run records](artifacts.md#run-records).

**Runtime.** A provider's official program that Haskap runs for a subscription
connection: Claude Code, Codex, the Kimi Code CLI or the GitHub Copilot CLI. The
versions are pinned in `config/toolchains.yaml`.

**Sandbox.** The bubblewrap and Landlock confinement in which entries, agent
tools and checks run. See [Sandbox](security.md#sandbox).

**Saved workflow.** A workflow the owner kept on the **Workflows** tab of
**Agents and workflows**, to use again. See
[Custom workflows](../guides/workflows.md#custom-workflows).

**Skill pack.** A set of skills (short written steps that teach an agent one
job) from one open-source project, run as its makers published it.

**Step.** One assignment in a workflow: a catalog entry, a skill or an agent,
what it must do, its inputs and its outputs.

**Subscription connection (subscription).** A connection that the provider's
plan quota pays for, run through the provider's runtime: the Claude
subscription, the ChatGPT plan, Kimi Code, GitHub Copilot and the GLM Coding
Plan. Haskap never bills it per token.

**Task.** The checked description of the work that Haskap writes: its goal,
**Done when**, **Stop if** and its assumptions.

**Tool.** One operation that an agent can use, for example **Edit files**,
**Run commands** or **Web access**. See [Custom agents](../guides/agents.md#custom-agents).

**Workflow.** Connected steps, with Haskap's checks, the owner's decision, and
the rules for review, conditions and repeats. See [Workflows](../guides/workflows.md).

**Your people.** The people the owner added in Settings, Crews, by a one-time link and six
emoji checked together: the only people who can reach the owner's Haskap. See
[Your people](../guides/crews.md#your-people).
