# Beta testing

This guide is for outside testers of Haskap 0.7.0-alpha.1. Haskap is alpha
software. Expect bugs and changes. Your reports are what the next release is
built on.

## Who it is for

* People with a Linux computer on x86-64, kernel 6.12 or later. Ubuntu or Debian
  installs its system packages automatically. On another distribution,
  `./setup.sh` names the packages to install first. Ubuntu 26.04 is the only
  release it has been verified on ([Requirements](../install/getting-started.md#requirements)).
* People who can use their own sudo account and have an internet connection.
* People who have, or can get, a model connection: a Claude, ChatGPT, Kimi Code
  or GLM Coding plan, an API key, OpenRouter, or a local model. A computer
  with no model connection can still run the demo below.

It is not for macOS, Windows or WSL. These are not supported
([Requirements](../install/getting-started.md#requirements)).

## What to install

Install Haskap exactly as the [README](../../README.md#install) gives it. Use
either:

* the desktop app: download the `.deb` from Releases and run the command the
  README shows ([Desktop app](../install/desktop-app.md)); or
* from source: `git clone https://github.com/haskap-oss/haskap`, then `cd haskap`,
  then `./setup.sh`, as [Getting started](../install/getting-started.md#install-and-start)
  describes.

On the first start, become the owner as [Getting started](../install/getting-started.md#first-use)
describes. You need a Gmail address and a Gmail app password for the emailed
code.

Then connect at least one model in **Settings > Models**. Connecting sends no
model request ([Model providers](../models/providers.md)).

## Tasks to try

Do these in order. Each one takes a few minutes. If a task does not work, stop
there, report it, and carry on with the next task.

1. **Check the install.** Run `./setup.sh status`, then `./setup.sh check`. Keep
   the output for your report.
2. **Look at the demo without keys.** Run `make demo-empty`. It prints the
   address and a demo sign-in. No model is called and nothing leaves the
   computer ([Getting started](../install/getting-started.md#try-it-without-keys)).
3. **Check the sandbox.** Run `make sandbox-check` and read what it reports.
4. **Connect one model.** Sign in as the owner, then connect one provider in
   **Settings > Models**. Note whether the card shows the account and plan.
5. **Make a small change in a throwaway repository.** Create a git repository
   for testing, with one text file. In a new conversation, ask Haskap to add a
   line to that file. Use a connection that runs a coding agent, such as Codex
   CLI or Claude Code ([Coding agents](../guides/entries.md#coding-agents)). While the run
   is going, press **Pause**, then **Resume**. When it finishes, read the card and
   choose **Approve**, **Ask for changes** or **Reject**
   ([Review and approval](../guides/workflows.md#review-and-approval)). Use a throwaway
   repository: approving a change to a GitHub project opens a pull request.
6. **Ask a question from your own documents.** Put two or three PDF or text
   files you wrote, or that you may share, in a folder. Ask Haskap a question
   that only those files answer. Check that the report cites them. GPT Researcher
   and PaperQA both read documents ([Research entries](../guides/entries.md#research-entries-and-web-search)).
7. **Make your own agent.** Select **New agent** on **Agents and workflows**,
   describe a job you do often, then **Save agent**. Then mention it with `@`
   in a new conversation ([Custom agents](../guides/agents.md#custom-agents)).
8. **Save a plan as a workflow.** When Haskap proposes a plan, choose **Save as
   workflow**. Find it on the **Workflows** tab ([Custom workflows](../guides/workflows.md#custom-workflows)).
9. **Check a blocked command.** In a conversation, ask Haskap for a step that
   downloads a script and pipes it straight into a shell. Haskap should refuse
   it. Report what it did and what it showed you.

## What to report and how

Report everything on GitHub, in the `haskap-oss/haskap` issues:

* A bug, or something that failed, uses the **Bug report** form.
* Anything else (a task that was hard, unclear wording, a missing feature)
  uses the **Beta feedback** form.

Both forms ask for the same basic facts. Please include:

* the output of `./setup.sh check`. Read it first and remove anything you do not
  want public;
* your Linux distribution and version, and your kernel (`uname -r`);
* which connection you used (a plan, an API key, OpenRouter or a local model),
  not the key itself;
* the task number from the list above, if it applies;
* what you did, what you expected, and what happened.

## Do not share secrets

Do not paste any of these into an issue:

* API keys, subscription tokens, or any key from a provider;
* your Haskap password, an emailed sign-in code, a setup link, or a session id;
* the `haskap-data/` folder, or files from it.

A troubleshooting report from a conversation can be downloaded
([Troubleshooting a conversation](../install/troubleshooting.md#troubleshooting-a-conversation)).
Its redaction removes known key formats and secret fields, but it cannot find a
secret written in plain prose or inside your project's files. The report also
names your computer's host name and project folder. Read it before you share
it.

If you find a security problem, do not describe it in a public issue. Contact
the maintainer directly first.
