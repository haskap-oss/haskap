# Catalog entries

A catalog entry is a popular open-source AI project that Haskap runs **unmodified**, through
an adapter written and tested ahead of time. The project does the work; Haskap gives it the
same controls as every other entry: a sandbox, your connections and limits, a check before
every command, checks on what it produced, your approval, and credit to the project.

This is the first milestone of that catalog. Two entries exist:

| Entry | What it does | Licence | Listed |
|---|---|---|---|
| [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) v2.4.6 | A small coding agent: makes the change a task asks for | MIT | Yes |
| [Codex CLI](https://github.com/openai/codex) 0.160.0 | OpenAI's coding agent, run as itself | Apache-2.0 | Not yet (see [Open questions](#open-questions)) |

## What every entry gets

The controls are the same for every entry. An adapter only decides *how* it delivers each
one; a manifest that does not say how is refused, so no entry can be listed with a control
missing.

| Control | How it is delivered today |
|---|---|
| Sandbox | Its own bubblewrap jail with no network of its own: it reads only its installation, its pinned source, its adapter and the run's places, and writes only the run's places. Your home folder is empty inside. |
| Your connections and limits | Its only way out is a relay to Haskap's model proxy. It holds a grant token, never a provider key. Every request is admitted and charged against the run's limits like any agent's; the grant expires unless kept alive and is revoked when it ends. Tools a provider would run itself (its web search, code execution) are refused unless the entry is allowed them. |
| A check before every command | Through the entry's own hook (Codex's PreToolUse hook) or the command layer it is configured to use (mini-swe-agent's environment class). Haskap's safety check decides; a refused command never runs and the entry is told why. |
| Checks on results | By what it produced, the same for every entry: a code change is a candidate like a builder's (tests, regression check, reviews by another model family, the gate); other outputs are checked by their kind. |
| Pause, resume and stop | Stop ends the whole jail. A run pauses between steps; pausing inside a running entry (the whole jail held) is built in the runner but not yet connected to the run page. A resumed run takes a finished entry run up from its records instead of running it again. |
| Approval | Nothing reaches your repository until you approve it. |
| Credit | The run's graph shows the project, a link to its repository, the exact pinned version and its licence. |

Everything is pinned and nothing updates itself, not even from upstream: a new version of an
entry arrives only in a new Haskap release, after its adapter is tested again.

## Where an entry works

`harness entries list` shows each entry and, for every kind of connection, whether it works
on this computer or exactly what is missing. Today:

* **API keys** work through the proxy for both entries (Codex: OpenAI models, which speak
  the Responses API it uses). **OpenRouter** works for mini-swe-agent; for Codex it is not
  built yet.
* **Claude, ChatGPT, Kimi Code and GLM plans** for entries are not built yet. They need
  either re-hosting (the entry's agents run through Claude Code or Codex) or the plan's own
  sign-in inside the entry's sandbox. Haskap's own agents keep working on your plans as
  before.
* **Local models** are not a connection Haskap has yet.
* **Running an entry on a saved machine** is not built yet.

## Using an entry

In a workflow you make with Designer, a step can name an entry and one of its entry points.
A step whose entry point makes a code change is a writing step: the entry makes the builder's
turn in the same working copy, and everything around it (commit, tests, reviews, the gate,
approval) is unchanged. Any other entry point runs in a folder of its own and its outputs are
checked by their kind.

```sh
harness entries list               # every entry, where it works, whether installed
harness entries check              # every pinned source unchanged?
harness entries install <entry>    # install one exactly as pinned
```

## How an entry is built

Each entry has two folders:

```
oss/<id>/                  the upstream source, unmodified, at the pinned commit
  .haskap-upstream.json    repository, commit, tag, licence, and a hash of the whole tree
adapters/<id>_adapter/
  manifest.yaml            what it is, how it is installed, its entry points, routes, controls
  runner.py                the command to start and how to read its exit (two methods)
  shim/                    what runs inside its jail (a hook, an environment class)
  requirements.lock        its dependencies, every one hash-pinned
adapters/_shared/          what many adapters use
```

To add one:

1. Import the upstream source at an exact commit:
   `scripts/oss_import.py <id> <repo> <commit> --licence <SPDX> --tag <tag>`.
   The tree hash makes any later edit visible; `harness entries check` and the test suite
   check it.
2. Write a hash-locked lockfile (wheels only; no install scripts run) and the manifest. Every
   control must name how it is delivered; every connection kind must be routed.
3. Write `runner.py`: `prepare` returns the command, environment, working directory and what
   it reads and writes; `interpret` says how it ended. Set everything through the project's
   documented options and environment; never patch it.
4. List it in `adapters/index.yaml`, install it with `harness entries install <id>`, and
   verify it for real in its jail with `scripts/verify_entry.py <id>`.

## Open questions

* **Large upstream sources.** Codex's source is 105 MB; committing every entry's source into
  this repository would make it gigabytes. The owner decides how large sources are kept (in
  this repository, or a pinned mirror outside it).
* A writing step done by an entry still has its step's model describe the commit afterwards
  (how every writing step reports today); that should come from the entry's own outcome.

The milestones after this one are in [ROADMAP.md](../ROADMAP.md).
