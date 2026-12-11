# Contributing to Haskap

Thank you for wanting to help. Read this page before you open a pull request: every change to
Haskap, from a person or an AI agent, follows it. A change that goes against it is not merged,
however good it is otherwise.

## What Haskap is

Haskap makes popular open-source AI projects easy to use for autonomous, agentic work. It is a
curated catalog of those projects, each run **unmodified** through a complete, tested adapter,
which you put together into workflows. You ask for what you want; Haskap's agents plan it, run
the right projects in order, check what they make and bring it back for your approval.

Haskap adds what the projects alone do not have:

- **Model connections.** Each project runs on whatever the person has connected (a Claude,
  ChatGPT, GitHub Copilot, Kimi or GLM plan, an API key, OpenRouter, or a local model), under one
  set of spending and request limits.
- **Places to run.** The person's own computer, a VM on it, or another machine they add, with the
  same controls everywhere; and crews of people they trust, each on their own Haskap.
- **One sandbox and the same controls for every project**, and the ability to steer, pause,
  change and chain projects within a run.

Haskap is a library of open-source programs, not a toolset of its own. When a job needs a tool,
the answer is a catalog entry, not new code in Haskap that does the job itself.

## The promise

**Every catalog entry works 100%, exactly as it does without Haskap.** That means every feature,
mode, phase and supported agent of the upstream project, on every connection and every place to
run. There are no exceptions: not for third-party accounts, local models, service terms, unusual
ports or anything else. Haskap does not support every open-source project, only its catalog, but
everything in the catalog is complete.

- **A gap is a bug in the adapter, never a documented limitation.** Do not write "not supported"
  into the docs or a manifest; fix it.
- **Research the upstream project in full before you touch its entry:** its README, docs,
  configuration and every command-line option. Everything it does is the target.
- **A feature that cannot be offered freely is offered under the condition that makes it
  allowed, never left out:** the person's own account, their acceptance of a licence's terms, or
  their word that their use is non-commercial.
- **Optional features just work.** Haskap's job is to keep out of their way: their dependencies
  installed, their network and accounts reachable, and no adapter configuration overriding them.
  Check one or two representative options; you do not need to test every one live.

## Every entry gets the same controls

The sandbox, spending and request limits, search caps, the risky-command check, result checks
by output type, pause and resume, approval, and credit to the project and its pinned version are
**identical** for every entry. Adapters differ only in how they deliver them.

## Rules that follow from the promise

- **Unmodified upstream.** Each entry's source is the upstream tree at a pinned commit, checked
  by its hash. Haskap changes what surrounds a project, never the project itself.
- **Everything is pinned; nothing updates by itself.** Every entry, dependency and runtime is
  pinned. A newer release comes as a new pin, with its adapter checked again and its tests run.
  Entries' own self-updates are switched off. A known vulnerability in a dependency is fixed the
  cheapest way first: refresh the lockfile at the same version, override one package, pin a new
  release of the project, or dismiss it with a reason. Each ends with the entry reinstalled and
  tested.
- **Credentials come only from the person,** through Haskap's account system
  (`harness/entries/accounts.py`). Never wire in an upstream's trial key, placeholder or default
  credential.
- **Safety is enforced by the kernel, not by promises.** Where a sandbox or a check cannot be
  set up, nothing starts. Nothing falls back to something weaker. Haskap never needs or asks for
  administrator rights for its own use; setup uses them only for system packages.
- **Projects are GitHub repositories.** A project is always a GitHub repository chosen after
  connecting a token. Do not add local-folder or other-host targets.

## How Haskap is built

From the person's side first. Using open-source projects for autonomous work should be as easy
as asking for it: no setup to understand, no configuration files, and no terminal needed in the
app. The person says what they want, picks from plain choices, and sees what is happening in
words they understand. The safety and the controls are there without asking anything of them. A
question comes only when it matters, such as approving what a run made or a choice only they can
make.

### Code

- **Every change is tested.** Run the tests for what you changed with `scripts/run_tests.py`
  (for example `scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py`). The whole suite must
  pass before a merge.
- **Unused code is deleted.** "Unused" is judged function by function: does anything a person
  can use today reach it, from the page, the command line, a built-in workflow, a sandbox mount
  or a command an agent runs? Nothing a person can use is lost.
- **No migrations or compatibility code for development-only data.** Change formats directly;
  old development files may stay on disk unread.
- **Each file starts with a header comment** (its path, `Purpose:` and `Used by:`), and each
  function has a comment above it saying what it returns, its errors and its side effects. Match
  the style of the files around yours.
- **Native programs keep their Python reference in step.** The Rust programs in `native/` (the
  exec check's supervisor and the in-jail helpers) do exactly what their Python originals do, and
  the Python stays as the fallback. A change to one is made to both, and the comparison tests
  (`tests/entries/test_exec_guard_rust.py`, `tests/entries/test_native_helpers.py`) must pass.
- **Nothing private and nothing disposable goes into Git:** no credentials, no personal data, and
  never the `mockups/` folder.

### Platforms

Linux first, then macOS, then Windows. Each is brought to the same promise before the next is
called done. A feature that works on one system and silently does less on another is a bug.

### Languages

A few languages done well, end to end, rather than many done partly. Haskap's page offers 15
languages: English, Arabic, Chinese (Simplified), French, German, Hebrew, Hindi, Indonesian,
Japanese, Korean, Polish, Portuguese (Brazil), Russian, Spanish, Turkish and Vietnamese.

- **Every new or changed piece of text in the app** is translated into all 15, in
  `harness/ui/words/<code>.json`, including its Mac wording where there is one. No language is
  left with English text.
- **The documentation stays in English,** except the README and the security page
  (`docs/reference/security.md`). A change to either one is made to all its translations in
  `docs/i18n/<code>/`.
- **Right-to-left languages (Arabic, Hebrew) mirror the layout.** Test what you add in one of
  them.

### The interface

- **Write for the person, in plain words.** Say what happened and what they can do, without
  internal names.
- **Floating corner controls go across from the sidebar.** The sidebar can be on either side,
  and a right-to-left language mirrors it, so place them by where the sidebar is, never by a
  fixed side.
- **A menu drawn over the page closes when the page scrolls,** so it never floats away from what
  opened it.

## Pull requests

- **Keep one change per pull request,** with the tests for it.
- **Describe what changed for the person using Haskap** and how you tested it, including
  anything you could not test, such as another operating system or an account you do not have.
- **Write commit messages as one plain, descriptive sentence** about what Haskap now does, as the
  existing history does.
- **Report a security problem privately.** Do not describe it in a public issue.

By contributing, you agree that your contribution is licensed under Apache-2.0, like the rest of
Haskap ([LICENSE](../LICENSE)).
