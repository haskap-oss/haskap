<h1 align="center">Contributing to Haskap</h1>

<p align="center">
  <b>English</b> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/es/CONTRIBUTING.md">Español</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/hi/CONTRIBUTING.md">हिन्दी</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/pt-BR/CONTRIBUTING.md">Português (Brasil)</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/fr/CONTRIBUTING.md">Français</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/ja/CONTRIBUTING.md">日本語</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/ko/CONTRIBUTING.md">한국어</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/de/CONTRIBUTING.md">Deutsch</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/he/CONTRIBUTING.md">עברית</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/ar/CONTRIBUTING.md">العربية</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/id/CONTRIBUTING.md">Bahasa Indonesia</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/ru/CONTRIBUTING.md">Русский</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/tr/CONTRIBUTING.md">Türkçe</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/vi/CONTRIBUTING.md">Tiếng Việt</a> ·
  <a href="https://github.com/haskap-oss/haskap/blob/main/docs/i18n/pl/CONTRIBUTING.md">Polski</a>
</p>

Thanks for taking a look. Haskap is still early, and help of any size makes a real difference:
a bug report, a fix, a translation, work on the Mac or Windows versions, a new catalog entry, or
a feature you wish it had. This page explains what Haskap is trying to be, how to get it running,
and what we look for in a pull request.

## What we're building

Building software takes a lot of steps: shaping the idea, planning, writing the code, testing,
security checks, review and shipping. Plenty of open-source projects do one of those steps
really well. Haskap puts them together. Each step goes to the project that's best at it, the
projects are chained into one pipeline, and the whole thing runs from a conversation, on your
own models and your own machines.

Haskap doesn't try to replace those projects or rebuild what they do. It's the layer around them:
the sandbox, the spending limit, the model connections, the workflows, and the approval step at
the end. When a job needs a new kind of tool, the answer is usually a new catalog entry, not new
code inside Haskap that does the job itself.

## The promise everything else follows from

Every project in the catalog should work exactly as it does without Haskap: every feature, mode
and supported agent, on every model connection and every place it can run. If something an
upstream project can do doesn't work in Haskap, that's a bug in its adapter. Please fix it or
report it, rather than writing it down as a limitation. Before you work on an entry, read through
the upstream project properly (its README, docs, config and command-line options), so you know
everything it's meant to do. If a feature needs something the person has to provide, like their
own account or accepting a licence, Haskap asks for it. The feature isn't dropped.

A few rules come from that:

- Upstream code is never modified. Each entry runs the upstream source at a pinned commit, checked
  by its hash. Haskap changes what's around a project, not the project itself.
- Everything is pinned and nothing updates itself. A newer upstream release comes in as a new pin,
  with its adapter checked again and its tests rerun.
- Keys and accounts only ever come from the person, through Haskap's account system. Never wire
  in an upstream's trial key or default credential.
- Every entry gets the same controls: the sandbox, the spending and request limits, the
  risky-command check, the checks on what it made, and approval. Adapters differ only in how they
  deliver them.
- Safety is enforced by the system, not by trust. If a sandbox or a check can't be set up, the
  run doesn't start, and nothing quietly falls back to something weaker. Haskap never needs admin
  rights for its own use.

We also care a lot about how it feels to use. Someone should be able to say what they want, pick
from plain choices, and understand what's happening, without reading a config file or opening a
terminal.

## Getting set up

You'll need Linux on x86-64 with kernel 6.12 or later. macOS works too, but the Linux side is
where most development happens.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` installs what's missing and checks every download against its pinned hash. You can
run it again any time to continue or repair an install. It also builds the parts of
Haskap written in Rust (`harness/platform/`), with your own Rust, or with a pinned one it downloads
when yours is missing or too old. After you change that Rust, run it again.

Then `make setup-dev` adds the development packages (the linter and the KeyGate tests'
Google/gRPC clients, from `requirements-dev.lock`) to `.venv`: `setup.sh` installs the
runtime alone, so a person's install does not carry them.

To try the interface without any keys, run `make demo-empty`. It starts the real app with
scripted agents and local stand-ins, so nothing calls a model or leaves your computer.

Tests run through `scripts/run_tests.py`. Run the ones for the part you changed, for example:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

The whole suite has to pass before anything is merged. It's large, so you don't need to run all of
it while you work.

## Ways to help

**Bugs.** Open an issue with the bug report form. Say what you did, what you expected and what
happened, plus your OS and how you installed Haskap. Fixes are very welcome, and small ones are a
good way to get to know the code.

**Mac and Windows.** Linux comes first, then macOS, then Windows, and each one should reach the
same promise before we call it done. If you're on a Mac or Windows PC, testing and fixing things
there is some of the most useful work right now. [TO-DO.md](https://github.com/haskap-oss/haskap/blob/main/TO-DO.md) has the open
items.

**Translations.** The app is available in 15 languages, and every piece of text in it is
translated into all of them, in `harness/ui/words/<code>.json` (some strings also have a Mac
version). If you change or add text in the app, it needs translating too. Native speakers
checking the existing translations would help a lot. The docs stay in English, apart from the
README, the security page and this guide, which are translated under `docs/i18n/`. A change to
any of them needs the same change in all 15 translations.

**Catalog entries.** Each entry is an upstream project pinned in `catalog_upstream/<id>/` plus an
adapter in `adapters/<id>_adapter/`. [How an entry is built](https://github.com/haskap-oss/haskap/blob/main/docs/guides/entries.md#how-an-entry-is-built)
walks through the pieces. Look at an existing adapter for a similar kind of project before you
start a new one. A new entry ships in the Full install; the Haskap team reviews which
entries earn a place in Light or Medium
([Install sizes](https://github.com/haskap-oss/haskap/blob/main/docs/install/sizes.md)).

**Features.** For anything larger than a fix, please open an issue first, so we can talk about
how it fits before you spend time on it.

A new feature of Haskap itself ships as one of the
[Experiments](https://github.com/haskap-oss/haskap/blob/main/docs/guides/experiments.md):
hidden, with its routes refused, until the person turns the Experiments on, and it leaves them
only when the Haskap team decides it's ready. A new or updated catalog entry, and a fix, don't go
there. [AGENTS.md](https://github.com/haskap-oss/haskap/blob/main/AGENTS.md) says how, for you
and your coding agent.

## How a project joins the catalog

Adding an open-source project, or moving one to a newer release, goes through the same steps:

1. **Read all of it.** Its README, docs, configuration, command-line options, plugins,
   connectors and optional extras, so you know everything it can do.
2. **Check its licence.** A free licence goes in the main catalog. A licence that isn't free, but
   still lets it be passed on, goes in the non-free area, as Debian does. Terms that forbid passing
   it on, or using it together with other tools, keep it out.
3. **Pin it, unchanged.** Import it at a pinned commit with `scripts/upstream_import.py` (a
   release tag where there is one). Only its record, with the tree's hash, is committed.
   Everything it installs is pinned by hash too, with self-updates and telemetry turned off.
4. **Make every feature work.** Install what each feature needs. Every service it can use (a
   GitHub sign-in, Sentry, Notion, an image or speech provider) gets an account in
   `adapters/<id>_adapter/accounts.yaml`, listed under the manifest's `accounts:` with what it is for.
   The person connects it once in the entry's Setup, and runs use it from then on. Hosted
   connectors are declared in `pack.remote_mcp`, with OAuth in the person's browser where the
   service uses it. Hermes Agent and Knowledge Work Data are good examples. Never mark a feature
   as unavailable because it needs an account. Only a real blocker, such as a vendor's terms
   forbidding it, becomes a notice in the catalog, with the reason.
5. **Give it Haskap's controls.** It runs in the sandbox with the same limits, command checks,
   result checks and approval as every other entry. Where Haskap does something itself (opening
   a pull request after your approval, a newer release as a new pin), that replaces the entry's
   own way of doing it.
6. **Make it findable.** Add its row to the catalog guide, its skills and "People ask for this
   when" lines to tool search (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`),
   its stars, sizes and third-party notice, and its catalog texts in all 15 languages.
7. **Test it.** Add offline tests for it, and run it live (`scripts/live_entry.py`) where it uses
   a model, recording the requests it took in its manifest.

[Full functionality](https://github.com/haskap-oss/haskap/blob/main/docs/guides/entries.md#full-functionality)
and [How an entry is built](https://github.com/haskap-oss/haskap/blob/main/docs/guides/entries.md#how-an-entry-is-built)
go into each part in detail.

## Writing the change

- Add or update tests for what you change.
- If your change leaves code that nothing uses any more, delete it. "Unused" means nothing a
  person can reach today (the app, the command line, a built-in workflow, a command an agent
  runs) ends up calling it.
- Haskap hasn't had a stable release yet, so there's no migration or compatibility code for data
  that only existed during development. Change formats directly.
- Every file starts with a short header comment (its path, what it's for and what uses it), and
  each function has a comment above it. Copy the style of the files around yours.
- Part of Haskap's backend is a Rust library, `harness/platform/shared/native/`. It has no Python copy:
  the Python module in front of each part (`harness/entries/kinds.py`, for one) is what the rest of
  Haskap and every adapter imports. Adapters are Python.
- The Rust programs in `harness/platform/` mirror Python code that stays as their fallback. If you change
  one, change the other. The comparison tests (`tests/entries/test_exec_guard_rust.py` and
  `tests/entries/test_native_helpers.py`) check they still behave the same.
- In the interface, write for the person using it, in plain words. The sidebar can sit on either
  side, so anything floating in a corner should go on the side away from it. Arabic and Hebrew
  mirror the layout, so check your change in one of them too.
- Never commit credentials or personal data.

## Sending a pull request

Keep each pull request to one change. In the description, say what's different for someone using
Haskap and how you tested it, including anything you couldn't test, like another OS or an account
you don't have. The pull request template has a short checklist based on this page.

Commit messages in this repo are one plain sentence describing what Haskap now does. Have a look
at `git log` for examples.

If you find a security problem, please don't post it in a public issue. Report it privately
through GitHub's security advisories for this repository instead.

By contributing, you agree that your work is licensed under Apache-2.0, like the rest of Haskap
([LICENSE](https://github.com/haskap-oss/haskap/blob/main/LICENSE)).
