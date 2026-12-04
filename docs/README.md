# Haskap documentation

Haskap runs on Linux (x86-64; ARM64 from source, not verified). To install and
start it, see the [README](../README.md) and
[Getting started](getting-started.md). The terms used in these pages are
defined in the [glossary](glossary.md).

## Getting started and configuration

- [Getting started](getting-started.md): requirements, installing the desktop
  app or from source with `./setup.sh`, and the first start.
- [Desktop app](desktop-app.md): the Linux desktop app (.deb).
- [Signing in](access.md): the owner, the first run, signing in, recovery and
  signed-in browsers.
- [Model providers](providers.md): connecting each provider, availability,
  usage reads, the model registry and provider restrictions.
- [Plan evidence](plan-evidence.md): the public sources for each plan tier
  string and per-tier limit Haskap reads, with their dates and confidence.
- [Billing and limits](billing-and-limits.md): subscription and API billing,
  the API spending limit, usage limits and plan-limit pauses.
- [Agents](agents.md): Haskap, its guests, the owner's own agents, agent
  profiles, backups and tools.
- [Web research](research.md): the Researcher, who may search, search routes,
  search limits and paid search.

## Catalog, conversations and runs

- [Catalog entries](entries.md): the open-source projects Haskap runs unmodified
  through tested adapters, with the same controls for every entry; where each
  works today; how an entry is added and verified.
- [Conversations, workflows and runs](workflows.md): Haskap and the proposed
  plan, saved workflows, projects and the conversation list, execution,
  stopping and resuming, review and approval, and publishing to GitHub.
- [Crews](crews.md): working with people you trust, each on their own Haskap:
  adding a person, a crew's conversation and its rules.
- [Machines](machines.md) and [Compute resources](compute.md): other computers
  a step can run on.

## Technical reference

- [Architecture](architecture.md): where each responsibility lives, and the
  conversation stream.
- [Security model](security.md): what is enforced, the sandbox, network
  permissions and the limitations.
- [Run records](artifacts.md): what a run writes, and the Library.
- [Provider rules](providers-policy.md): each subscription connection against
  its provider's terms.
- [Support status](capabilities.md): what is supported, experimental or not
  supported, and how far each part is verified.

## Operations

- [Troubleshooting](troubleshooting.md): installation, sign-in, providers,
  limits, the sandbox, runs and the commands from a terminal.
- [Remote access](remote.md): the SSH tunnel, the HTTPS gateway and SSH hosts.

## Testing

- [Beta testing](beta-testing.md): who the beta is for, what to install, the
  tasks to try, and how to report what happened.
- [Live testing](live-testing.md): the runbook for a live end-to-end check on
  each connection, with the commands, what passing looks like, and the matrix
  cells each run confirms.

## One authoritative section per subject

Other pages link to these sections and do not restate them.

| Subject | Section |
|---|---|
| Billing and spending approval | [Subscription and API billing](billing-and-limits.md#subscription-and-api-billing), [API spending limit](billing-and-limits.md#api-spending-limit) |
| Usage limits | [Plan-limit pauses](billing-and-limits.md#plan-limit-pauses) |
| Web search | [Who may search](research.md#who-may-search), [Search limits](research.md#search-limits) |
| Agent configuration | [Agent profiles](agents.md#agent-profiles), [Backups](agents.md#backups) |
| Run execution | [Execution](workflows.md#execution), [Stopping, pausing and resuming](workflows.md#stopping-pausing-and-resuming) |
| Approval | [Review and approval](workflows.md#review-and-approval) |
| Git publishing | [Publishing](workflows.md#publishing), [Merging](workflows.md#merging), [Feedback from GitHub](workflows.md#feedback-from-github) |
| Sandbox | [Sandbox](security.md#sandbox), [Network permissions](security.md#network-permissions) |
| Run records | [Run records](artifacts.md#run-records), [Evidence](artifacts.md#evidence) |
