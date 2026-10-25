<p align="center">
  <img src="assets/logo.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  From a conversation to a reviewed change in your repository, on your own computer.
  Builder agents work in copies of the repository, reviewers from another model
  family check each candidate, and nothing is merged unless you approve it.
</p>

<p align="center">
  <img alt="Version 0.2.0-alpha.1" src="https://img.shields.io/badge/version-0.2.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux x86_64" src="https://img.shields.io/badge/platform-Linux%20x86__64-5c6670">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-5c6670">
</p>

## What it does

- **Plan with the Task Planner.** Describe the change in a conversation. The
  Task Planner writes a task with acceptance criteria and shows a short proposed
  plan that you start or adjust.
- **Build and research with agents, sandboxed by default.** Workflows for
  implementation, repair, optimization, browser validation, research and
  computational science, with options such as helpers under a lead or tests
  written first. Agents work in confined copies of the repository
  ([Security](docs/security.md)).
- **Your own agents and workflows.** Make agents with the tools you choose on
  the Agent profiles page, and design workflows in a conversation with
  Designer. Haskap checks each proposal before you see it and approve it
  ([Custom agents](docs/agents.md#custom-agents),
  [Custom workflows](docs/workflows.md#custom-workflows),
  [Glossary](docs/glossary.md)).
- **CAD design.** Describe a part or an assembly; a CAD Builder writes
  parametric source, Haskap's CAD check measures it and a CAD Reviewer looks at
  it in 3D ([CAD design](docs/workflows.md#cad-design)). `./setup.sh` installs
  the CAD tools with the rest of Haskap.
- **Independent review of every change.** Reviewers on other model families and
  deterministic checks (tests, scope, protected files, secrets) judge each
  candidate. Haskap adds them to every workflow that makes a change.
- **You decide what reaches Git.** You read the exact change, request changes
  in your own words, and approve each Git step: a local commit, a branch, a
  pull request or a merge.
- **Your providers, your limits.** API keys or subscription sign-ins, with
  request and spending limits that you set. Recommended models follow the
  connections you have and what Haskap learned from its own runs; your own
  choices are kept ([Recommended setup](docs/agents.md#recommended-setup)).
- **Conversations that stay organized.** Conversations are kept between
  sessions and grouped into projects. The Task Planner can use relevant work
  from other conversations in the same project, and shows which
  ([Project context](docs/workflows.md#project-context)).

## Install

You need Linux on x86_64 with kernel 6.12 or later, bubblewrap, and a user
account with sudo. In the Haskap folder, run:

```bash
./setup.sh
```

This is the only installation step. It installs what is missing, checks each
download, builds the CAD tools (a few minutes the first time), and starts
Haskap in your browser. Nothing else is downloaded later. Run it again at any
time to continue or repair an installation. The full list of requirements and
steps is in [Getting started](docs/getting-started.md).

## First start

1. Become the owner: your email address, a Haskap password and an emailed code
   ([Signing in](docs/access.md)).
2. Connect a model provider in **Settings > Model providers**
   ([Model providers](docs/providers.md)).
3. Connect GitHub or choose a local repository, then describe the change.

To try Haskap without keys, run `make demo`: the real UI with scripted agents
and local stand-ins. Other commands: `make ui` runs the UI in a terminal, and
`make preflight` checks the configuration and the sandbox without model
requests.

## Documentation

- [Getting started](docs/getting-started.md)
- [Model providers](docs/providers.md) and [Billing and limits](docs/billing-and-limits.md)
- [Workflows](docs/workflows.md) and [Publishing to Git](docs/workflows.md#publishing)
- [Projects and conversations](docs/workflows.md#projects-and-the-conversation-list)
- [Security](docs/security.md)
- [Troubleshooting](docs/troubleshooting.md)
- [All documentation](docs/README.md) and [Contributing](CONTRIBUTING.md)

## Alpha limitations

- One owner on one Linux computer. Other devices use it through a browser
  ([Remote access](docs/remote.md)).
- Verification with real providers and with GitHub is partial
  ([Support status](docs/capabilities.md#how-far-it-was-verified)).
- Providers' terms on automated use of a subscription differ. Read
  [Provider rules](docs/providers-policy.md) before you use a subscription.
- The security model has limits ([Security](docs/security.md#limitations)).

Licence: MIT ([LICENSE](LICENSE)); [third-party notices](THIRD_PARTY_NOTICES.md)
