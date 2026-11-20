# Glossary

The documentation uses each term below for one concept only. UI labels are in
bold, as the UI shows them.

**Agent.** A purpose, instructions, tools, models and limits. Built-in agents
come with Haskap; you make your own with Haskap from **Agents and
workflows** (**New agent**). In a run, each agent is one model-backed participant. See
[Agents](agents.md).

**Agent profile.** The saved model and connection of an agent: a primary and up
to five backups. Its model is changed with **Change** in its **View agent**. See
[Agent profiles](agents.md#agent-profiles).

**API spending limit.** The amount in US dollars that the owner sets before a
run that can use a paid API connection. It is the only approval of paid
spending in a run. A conversation with Haskap has a fixed limit, shown before
its first message. See
[API spending limit](billing-and-limits.md#api-spending-limit).

**Approval.** The owner's decision, on the run's **Approve** tab, to carry
out one named Git operation for a candidate: prepare the commit, push it,
open a pull request, mark it ready, or merge it. Each operation is a separate
approval; only an approved merge merges anything. See
[Review and approval](workflows.md#review-and-approval).

**Artifact.** A concrete output that a step makes and a later step can use: a
candidate (files in a commit), a document, data, review findings, measurements
or check results. Each artifact has a kind; steps connect by kind, never by
label. See [Artifact kinds](artifacts.md#artifact-kinds).

**Backup.** One of the up to five ordered entries of an agent profile after the
primary. Haskap uses a backup when the entries before it are not available.
See [Backups](agents.md#backups).

**Candidate.** One finished change that a builder produced, identified by its
commit and its tree. See [Candidate identity](artifacts.md#candidate-identity).

**Candidate commit.** An internal commit that a run makes on a `harness/...`
branch in its working copy, as its working record. It is not an approval and
the **Approve** tab never publishes it as it is. See
[Publishing](workflows.md#candidate-commits-and-the-final-commit).

**Communication.** The agent setting that controls what an agent can see from
other agents: **Blind**, **Hand-offs** or **Shared board**. See
[Web search, Communication and Interrupts](agents.md#web-search-communication-and-interrupts).

**Connection.** One way to reach a provider, with its own credential, billing
and **Use this connection** switch, on a card in **Settings > Model
providers**. The connections are the Anthropic API, the Claude subscription,
the OpenAI API, the ChatGPT plan, the Kimi Platform (API), Kimi Code and the
GLM Coding Plan. In code, a connection is a route. See
[Model providers](providers.md).

**Conversation.** The exchange between the owner and Haskap that
produces a task, its plan and the workflow that runs it.

**Data folder.** `haskap-data/` in the checkout, or the folder that
`HASKAP_HOME` names. It holds settings, credentials, conversations, runs and
the pinned runtimes.

**Designer.** The earlier workflow editor's agent, now removed with its profile and its
conversations. Haskap makes the workflow that runs each plan, in the same conversation, and
makes agents too. See [Custom workflows](workflows.md#create-a-workflow-with-designer) for
workflows made before.

**Egress proxy.** Haskap's local proxy for model requests on a paid API
connection. An agent sends its requests to the proxy and never holds a provider
key. See [Network permissions](security.md#network-permissions).

**Execution computer.** The computer that runs Haskap. All work (runs, model
requests, tools, the sandbox and the records) happens there. Another device
needs only a browser.

**Final commit.** The commit that Haskap makes when you approve: the reviewed
candidate's tree on the run's base, with the approved message. See
[Publishing](workflows.md#candidate-commits-and-the-final-commit).

**Gate.** The deterministic checks that decide whether a candidate is ready.
The gate makes no model call.

**Haskap.** Besides the product, Haskap's one agent of its own: it talks with the owner in a
conversation, writes the task and its plan of catalog entries, and makes the workflow that
runs it (role `spec`; it was called the Task Planner). See [Entries](entries.md#haskaps-own-agents).

**Interrupts.** The agent setting that controls how far an agent may interrupt
the owner: **Silent**, **Notifies**, **Asks** or **Requests approval**. See
[Web search, Communication and Interrupts](agents.md#web-search-communication-and-interrupts).

**Lead, helper.** A lead is an agent that delegates work with the `delegate`
tool. A helper is an agent that a lead starts. See [Delegation](workflows.md#delegation).

**Loop workflow.** A workflow that repeats its steps until its completion rule
holds. Loop workflows are experimental.

**Model registry.** `harness/catalog/models.yaml`: what each model can do on
each connection. See [Model registry](providers.md#model-registry).

**Owner.** The one person who can sign in to an installation of Haskap. See
[Signing in](access.md).

**Paid API connection (paid API).** A connection that the provider bills per
token through an API key: the Anthropic API, the OpenAI API and the Kimi
Platform.

**Plan-limit pause.** A run pauses when a subscription reports that its usage
limit is reached, and it can continue later. See
[Plan-limit pauses](billing-and-limits.md#plan-limit-pauses).

**Primary.** The first entry of an agent profile.

**Provider.** A company whose models Haskap uses: Anthropic, OpenAI, Kimi
(Moonshot AI) and Z.ai (GLM).

**Publishing.** Pushing an approved final commit to a branch on GitHub, and
opening, marking ready or merging its pull request, each as a separate
approval. See [Publishing](workflows.md#publishing).

**Recommended setup.** The per-role agent profiles that Haskap proposes for
the connected subscriptions (**Apply recommended setup**). See
[Recommended setup](agents.md#recommended-setup).

**Request limit, task token limit.** The caps on the model requests and the
tokens of a run. See [Billing and limits](billing-and-limits.md).

**Review.** The check of a candidate by reviewers from another model family
than its authors. Build review is Blind by default.

**Role.** The responsibility that a step gives an agent in a workflow (for
example writer, reviewer or coordinator). In a step, an agent does only what
its role allows and its tools give. The built-in agents each have one role.
See [Roles](agents.md#roles).

**Run.** One execution of a task's workflow by a team of agents.

**Run records.** The files that a run writes under `runs/<run_id>/` in the data
folder. See [Run records](artifacts.md#run-records).

**Runtime.** A provider's official program that Haskap runs for a subscription
connection: Claude Code, Codex or the Kimi Code CLI. The versions are pinned in
`config/toolchains.yaml`.

**Sandbox.** The bubblewrap and Landlock confinement in which agent tools and
checks run. See [Sandbox](security.md#sandbox).

**Step.** One assignment in a workflow: an agent, what it must do, its inputs
and its outputs. A step can also be a whole built-in workflow. See [Custom
workflows](workflows.md#custom-workflows).

**Subscription connection (subscription).** A connection that the provider's
plan quota pays for, run through the provider's runtime: the Claude
subscription, the ChatGPT plan, Kimi Code and the GLM Coding Plan. Haskap never
bills it per token.

**Task.** The checked description of a change, with its acceptance criteria,
that Haskap writes. It is stored as a ticket file.

**Task's workflow.** The ordered list of workflows that a run of the task
executes. In code, it is the stack.

**Team, team tree.** The agents of one run, and who leads whom. See
[Team tree](agents.md#team-tree).

**Tool.** One operation that an agent can use, for example editing files,
running commands or web search. A custom agent's tools are chosen on its page,
in groups. See [Custom agents](agents.md#custom-agents).

**Workflow.** Connected steps, with the rules for review, parallel work,
conditions and repeats. A built-in workflow is a YAML file in
`harness/catalog/blueprints/` (in code, a blueprint); your own workflows are
on **My workflows**. See [Workflows](workflows.md).

**Working copy.** The copy of the repository that a run works in. Haskap never
writes to the owner's repository.
