# Install sizes: Light, Medium and Full

Haskap installs in one of three sizes. **Light** and **Medium** are picked by hand by the
Haskap team to give you the best of what the open-source catalog offers: Light is a first taste,
a few strong and different entries that need nothing but a connected model; Medium is the
everyday set, the workhorses of every shelf. **Full** is every catalog entry. A new entry,
including one contributed from outside the Haskap team, ships in Full; it moves into Medium or
Light only after the Haskap team has reviewed it and decided it earns the place.

The desktop app asks which size to install on its first start, and **Medium** is the default.
From source, `./setup.sh` installs Medium's entries; `./setup.sh --size light|medium|full`
installs exactly one size.

## What each size holds

| | Light | Medium | Full |
|---|---|---|---|
| Haskap, its sandbox and the model clients (Codex, Claude Code, the Kimi Code CLI, the GitHub Copilot CLI) | ✓ | ✓ | ✓ |
| Voice input, with the lightest speech model | ✓ | ✓ | ✓ |
| Tool search's model | ✓ | ✓ | ✓ |
| The catalog entries Haskap's own agents run on | ✓ | ✓ | ✓ |
| The hand-picked Light entries | ✓ | ✓ | ✓ |
| The hand-picked Medium entries | | ✓ | ✓ |
| The document readers | installed when a task first needs them | ✓ | ✓ |
| Every other catalog entry | | | ✓ |

**Light** is for trying Haskap or a small disk. Every Light entry runs on a model connection
alone: no account of its own to sign in to, no licence to accept, no GPU and no container.

**Medium** is for everyday use: Light plus the entries most work reaches for, on every shelf of
the catalog.

**Full** is for having everything at hand, and is by far the largest. It includes entries that
need an account, a GPU or a container to run.

Each size shows its disk space before anything is installed, measured for this release
(`config/install_sizes.json`; `./setup.sh check` shows it too).

## Changing size later

A size only adds: nothing installed is removed, whatever you choose later. In the desktop app,
**Backend > Install more…** installs a larger size. Any single entry installs from its
**Install** button in the Catalog, or when you say yes to Haskap asking to install one a plan
needs. From source, `./setup.sh install entry:<id>` installs one entry and
`./setup.sh install entries:all` every one ([Installing entries](../guides/entries.md#installing-entries)).

## Experiments

Crews (working with people you trust, each on their own Haskap: [Crews](../guides/crews.md))
and voice calls in a group chat are Haskap's **Experiments**: still being shaped, so no size
installs them. The install-size step of the desktop app's first start offers them with a
checkbox, **Also install the Experiments**; from source, `./setup.sh --experiments` adds them.
Later, **Settings > System > Experiments** installs them, or turns them off. Installing them
downloads the voices calls speak with and the tools a call's stage draws and shows slides with
(about 240 MB); Crews needs no download of its own.

Until they are installed, and after **Turn off**, Haskap shows neither: no Crews section in
Settings, no **Make it a crew**, no voice call button, and their routes refuse. Turning them
off keeps what was downloaded, so turning them on again is at once.

## How an entry gets into Light or Medium

The two smaller sizes are listed by hand in `config/install-tiers.yaml`; stars and downloads
do not decide them. An entry earns a place when the Haskap team has reviewed it and it is one
of the best at what it does. Light has two more rules, which the tests check: every Light
entry must run on a model connection alone, and every entry Haskap's own agents need is in
Light, so even the smallest install can run Haskap itself. Light is a subset of Medium, and
Medium of Full.

If you think an entry deserves a place in Light or Medium, open an issue saying what it does
better than the entries already there.
