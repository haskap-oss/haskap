# Haskap's goal

Haskap OSS makes popular open-source AI projects easy to use for autonomous,
agentic work. It is a curated catalog of those projects, each run
**unmodified** through a complete, pre-written and tested adapter, that you
put together into workflows: ask for what you want, and Haskap's agents plan
it, run the right projects in order, check what they make and bring it back
for your approval.

Haskap provides what the projects alone do not:

- **Model connections**: each project runs on whatever you have connected (a
  Claude, ChatGPT, GitHub Copilot, Kimi or GLM plan, an API key, OpenRouter, or
  a local model on your computer), with one set of spending and request
  limits.
- **Places to run**: your own computer, a VM on it, or another machine you
  add, each step in a sandbox with the same controls; and crews of people you
  trust, each on their own Haskap.
- **One sandbox and the same controls for every project**, and the ability to
  steer, pause, change and chain projects in a run.

Haskap is a library of open-source programs, not a toolset of its own.

## The promise

**Every catalog entry works 100%, exactly as it does without Haskap.** Every
feature, mode, phase and supported agent of the upstream project, on every
connection and every place to run. No exceptions: not for third-party
accounts, local models, service terms, unusual ports or anything else. Haskap
does not support every open-source project, only its catalog; but what is in
the catalog is complete.

A gap is a bug in the adapter, never a documented limitation. Before an entry
is touched, its upstream project is researched in full (README, docs, configs,
CLI options); everything it does is the target.

Where a feature cannot be offered freely, it is offered under the condition
that makes it allowed, never left out: the person's own account, their
acceptance of a licence's terms, or their word that their use is
non-commercial.

## Every entry gets the same controls

The sandbox, spending and request limits, search caps, the risky-command
check, result checks by output type, pause and resume, approval, credit to the
project and its pinned version are **identical** for every entry. Adapters
differ only in how they deliver them.

## Rules that follow from the promise

- **Unmodified upstream.** Each entry's source is the upstream tree at a pinned
  commit, checked by its hash. Haskap changes what surrounds a project, never
  the project.
- **Everything pinned, nothing updated on its own.** Every entry, dependency
  and runtime is pinned. A newer release comes as a new pin, with its adapter
  re-checked and its tests run again. Entries' own self-updates are off. A
  dependency's known vulnerability is fixed cheapest first: refresh the
  lockfile at the same version, override one package, a new pin of the
  project, or dismiss it with a reason; each ends with the entry reinstalled
  and tested.
- **Credentials come only from the person**, through Haskap's account system.
  Never an upstream's trial key, placeholder or default credential.
- **Safety is enforced by the kernel, not by promises.** Where a sandbox or a
  check cannot be made, nothing starts; nothing falls back to something weaker.
  Haskap never needs or asks for administrator rights for its own use (setup
  uses them only for system packages, such as Google Chrome and Incus).
- **Optional features just work.** Haskap's job is to keep out of their way:
  their dependencies installed, their network and accounts reachable, no
  adapter config overriding them.

## Platforms

Linux first, then macOS, then Windows, each brought to the same promise
before the next is called done.

## Languages

A few languages done well, end to end (the page, the server's words, the
desktop app, the voices), rather than many done partly: today English and ten
others. The docs stay in English, except the README and the security page.

## How Haskap is built

From the person's side first. Using open-source projects for autonomous work
should be as easy and intuitive as asking for it: no setup to understand, no
configuration files, no terminal needed in the app. The person says what they
want, picks from plain choices, and sees what is happening in words they
understand. The safety and the controls are there without asking anything of
them; a question comes only when it matters, such as approving what a run made
or a choice only they can make.

The code follows:

- Unused code is deleted, judged function by function by whether anything a
  person can use reaches it. Nothing a person can use is lost.
- No migrations or compatibility code for development-only data before the
  first release.
- Every change is tested; the whole suite passes before a merge.
