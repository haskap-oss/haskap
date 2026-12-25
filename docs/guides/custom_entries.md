# Custom entries

A custom entry is a tool of your own that Haskap can use in plans like a
[catalog entry](entries.md). It has a folder of its own, apart from the built-in catalog, and is
always shown as custom, with who made it.

## Making one

When a plan has a step nothing in the catalog fits, a coding agent does that step, as before. Once the
run ended well and you kept its result, and the result is a program that can be used again (Python or
shell, started by a command, that takes something in), one card in the chat offers **Make it a custom
entry** or **Not now**. Not now is remembered for that result. You can also:

- ask in the chat: "add my script in ~/tools/rename to the catalog", "let me use this repo in plans";
- choose **Make a custom entry** in the Catalog, under **Custom**, for a folder of yours or a public
  GitHub repository.

You pick the agent (Claude Code, Codex, or an agent you saved), its model and a spending limit. The
making is a normal run: you can watch it, stop it, and it holds to its limit. The agent gets a kit with
the exact contract, written from the code Haskap itself uses to check it, a small worked example
(`harness/custom_entries/example/word-count`), and what will be checked.

## What Haskap checks

Haskap runs these itself; what the agent says about them counts for nothing.

1. Only the allowed files are there, and none holds what looks like a secret.
2. The manifest is valid, asks for nothing a custom entry cannot have, and its name is not a built-in
   entry's or close to one.
3. Its packages install, each pinned by hash.
4. Each entry point runs in the sandbox on its own small sample, and really makes the outputs it
   declares. It reaches no host the manifest does not name; if it names none, it has no network.
5. The entry's own tests pass, in the same sandbox.

What fails goes back to the agent with the exact reason, three times at most. After that the card says plainly
what is wrong, and nothing is put in your folder.

When everything passes, the card shows what it can access. It is used only after you choose **Add**.

## Its folder

All of them are in `haskap-custom-entries` in your home folder:

```text
haskap-custom-entries/
  word-count/
    README.md             what it does, how to use it, what it may access
    tool/                 the program
    adapter/
      manifest.yaml       what it takes, makes and may access
      runner.py           how Haskap starts it (the same contract as a built-in adapter)
      requirements.lock   its Python packages, pinned by hash (only when it has some)
    tests/                its own tests, and a sample for each entry point
```

**Open folder** in the Catalog shows it, only in a browser on the computer Haskap runs on. Haskap's own
records (what you approved, its hash, where it came from, a copy of the last versions) are in Haskap's
private data, not in this folder. Nothing of a custom entry is written into Haskap's own folders, and the
built-in catalog never reads this one.

**What you approved is what runs.** Your approval is for the hash of the whole folder. When any file
changes, the entry waits as "Changed since you approved it"; **See what changed** shows the difference and
**Approve this version** accepts it. A folder you put there yourself is listed as "Not approved yet", and
nothing else is done with it until you approve it.

**Update** has an agent change it; the new version goes through the same checks and waits for you.
**Remove** asks first, then moves the folder to Trash, or leaves it where it is.

## What it can and cannot do

| | |
|---|---|
| Where its code runs | Always in the sandbox, `runner.py` too. The runner runs in a helper with no network that sees only its own folder and the run's paths. What it answers is checked like any untrusted input: it cannot add folders, hosts, sockets or environment beyond the manifest you approved. If the sandbox cannot be set up, the run does not start. |
| Accounts and keys | None. A run that is given keys saved for runs cannot use one. |
| Internet | Only the hosts it names, at most eight, all public. |
| Model | The run's, through Haskap, with the run's spending and request limits, when its manifest says so. |
| Packages | Python packages pinned by hash, as wheels. Nothing is built or run while installing. |
| Not available | Containers, browsers, a display, a GPU, sign-ins, web search, serving anything, keeping something between runs, machines, code of its own in Haskap (senders, setup, upgrades). A manifest that asks for one is refused, with the reason. |
| In a plan | A step like any other, on this computer. It cannot act as a check and is never a teammate's step. |

The same checks as for every entry hold on top: the risky-command check, the checks on its result, and your
approval of what it made. Its name, summary, readme and tool descriptions are its maker's words: Haskap's
planner is told so, and gets them apart from Haskap's own fields. It is told only about entries you
approved and that passed.

Custom entries need the sandbox Haskap uses for catalog entries. On a computer where it does not start, a
custom entry does not run, and Haskap says why.

## Sharing

**Share** in the Catalog sends one to the other people of a [crew](crews.md), or saves it as one file
(`.haskap-entry`) that somebody else opens with **Import a file**. Only the folder's files are sent. Haskap
shows them first, and sends nothing while one holds what looks like a secret or names a folder of your
computer.

One you were sent waits, in the crew's chat and in the Catalog, with who sent it and what it can access.
Until you choose **Add and check it**, nothing of it is run, installed or imported, it is not in your
folder, and Haskap's planner does not know of it. Haskap then checks it here again: that it passed on the
sender's computer is not even part of the file.

## For contributors

The code is in `harness/custom_entries/`:

- `manifest.py`: what a custom manifest may hold, and why the rest is refused
- `folder.py`, `store.py`: the folder, its hash, approvals, versions, Trash
- `confined.py` and `adapters/_shared/injail/custom_runner.py`: the runner's helper, and the check of its answer
- `kit.py`, `making.py`, `checking.py`: the kit, the runs that make and check one, the checks
- `archive.py`, `sharing.py` and `harness/crews/entries.py`: the file, and sending it
- `registry.py`: the only way the rest of Haskap gets a custom entry (`harness.entries.registry.get`)

`harness.entries.registry.entries()` stays the built-in catalog alone. Code that should also know custom
entries asks `custom_entries.registry` for them. The tests are in `tests/custom_entries/`, the safety
rules in `test_safety.py`.
