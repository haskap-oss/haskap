# Haskap documentation

To install and start Haskap, see the [README](../README.md) and
[Getting started](getting-started.md). The terms used in these pages are
defined in the [glossary](glossary.md).

## Getting started and configuration

- [Getting started](getting-started.md): requirements, installing with
  `./setup.sh`, the first start and the demo.
- [Signing in](access.md): the owner, the first run, signing in, recovery and
  signed-in browsers.
- [Model providers](providers.md): connecting each provider, availability,
  usage reads, the model registry and provider restrictions.
- [Plan evidence](plan-evidence.md): the public sources for each plan tier
  string and per-tier limit Haskap reads, with their dates and confidence.
- [Billing and limits](billing-and-limits.md): subscription and API billing,
  the API spending limit, request, token and time limits, plan-limit pauses.
- [Agents](agents.md): roles, agent profiles, the recommended setup, backups,
  context management, the team tree and tools.
- [Web search](research.md): who may search, search routes, search limits and
  paid search.

## Workflows

- [Workflows](workflows.md): the Workflows page, Haskap,
  projects and the conversation list, composition, hand-offs, execution, delegation, stopping, pausing and
  resuming, recovery, evaluation, review and approval, and publishing (the
  final commit, branches, pull requests and merging).
- [Agent and workflow catalogue](catalogue.md): each agent and workflow in
  detail (generated from `harness/catalog/`).
- [Catalog entries](entries.md): open-source projects Haskap runs unmodified
  through tested adapters, with the same controls for every entry; where each
  works today; how an entry is added and verified.

## Technical reference

- [Architecture](architecture.md): where each responsibility lives, and the
  conversation stream.
- [Security model](security.md): what is enforced, the sandbox, network
  permissions and the limitations.
- [Run records](artifacts.md): what a run writes, the evidence and candidate
  identity.
- [Provider rules](providers-policy.md): each subscription connection against
  its provider's terms.
- [Extending Haskap](extending.md): adding an agent profile and a workflow.
- [Support status](capabilities.md): what is supported, experimental or not
  supported, and how far each part is verified.

## Operations

- [Troubleshooting](troubleshooting.md): installation, sign-in, providers,
  limits, the sandbox, runs and the commands from a terminal.
- [Remote access](remote.md): the SSH tunnel, the HTTPS gateway and SSH hosts.

## One authoritative section per subject

Other pages link to these sections and do not restate them.

| Subject | Section |
|---|---|
| Billing and spending approval | [Subscription and API billing](billing-and-limits.md#subscription-and-api-billing), [API spending limit](billing-and-limits.md#api-spending-limit) |
| Resource limits | [Request limits](billing-and-limits.md#request-limits), [Token limits](billing-and-limits.md#token-limits), [Plan-limit pauses](billing-and-limits.md#plan-limit-pauses) |
| Web search | [Who may search](research.md#who-may-search), [Search limits](research.md#search-limits) |
| Agent configuration | [Agent profiles](agents.md#agent-profiles), [Web search, Communication and Interrupts](agents.md#web-search-communication-and-interrupts), [Backups](agents.md#backups), [Context management](agents.md#context-management) |
| Workflow execution | [Execution](workflows.md#execution), [Stopping, pausing and resuming](workflows.md#stopping-pausing-and-resuming) |
| Approval | [Review and approval](workflows.md#review-and-approval) |
| Git publishing | [Publishing](workflows.md#publishing), [Merging](workflows.md#merging), [Feedback from GitHub](workflows.md#feedback-from-github) |
| Sandbox | [Sandbox](security.md#sandbox), [Network permissions](security.md#network-permissions) |
| Evidence | [Evidence](artifacts.md#evidence), [Candidate identity](artifacts.md#candidate-identity) |
