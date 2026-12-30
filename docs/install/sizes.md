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
| Haskap, its sandbox and the model clients (Codex, Claude Code, the Kimi Code CLI, the GitHub Copilot CLI, the Antigravity CLI) | ✓ | ✓ | ✓ |
| Voice input, with the lightest speech model | ✓ | ✓ | ✓ |
| Tool search's model | ✓ | ✓ | ✓ |
| The map of your machines ([Machines](../guides/machines.md)) | ✓ | ✓ | ✓ |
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

Each size's disk space, and the entries it holds, are [below](#disk-space).

## Disk space

Each size shows its disk space before anything is installed. These are the sizes measured for
this release (`config/install_sizes.json`, written by `scripts/install_sizes.py` from each
entry's measured size in `config/entry-sizes.json`; `./setup.sh check` shows them too). A GB
here is 1,000,000,000 bytes.

| Part | Light | Medium | Full |
|---|---|---|---|
| Haskap and its Python environment | 522 MB | 522 MB | 522 MB |
| Model clients (Codex, Claude Code, Kimi Code CLI, Copilot CLI) | 1.8 GB | 1.8 GB | 1.8 GB |
| Document readers | when a task first needs them | 3 MB | 3 MB |
| Tool search model | 2.0 GB | 2.0 GB | 2.0 GB |
| Map of your machines | 14 MB | 14 MB | 14 MB |
| Voice input | 252 MB | 252 MB | 252 MB |
| Catalog entries | 7.5 GB | 36.3 GB | 178.0 GB |
| **In all** | **12.1 GB** | **40.9 GB** | **182.6 GB** |
| Free space it needs to install | 13.7 GB | 42.9 GB | 193.2 GB |

The free space it needs is its size, plus room for the downloads and caches of its largest
single part or entry while that one is installed (they are removed afterwards), plus 1 GiB.

## The entries in each size

### Light: 16 entries, 7.5 GB

| Entry | Size | |
|---|---|---|
| Claude Code | 402 MB | needed by Haskap's own agents |
| Codex CLI | 583 MB | needed by Haskap's own agents |
| Superpowers | 2 MB | |
| Spec Kit | 60 MB | |
| UI/UX Pro Max | 290 MB | |
| browser-use | 129 MB | |
| ppt-master | 380 MB | |
| GPT Researcher | 1.2 GB | needed by Haskap's own agents |
| PaperQA | 1.9 GB | |
| Premortem | 1 MB | needed by Haskap's own agents |
| PM Skills | 7 MB | |
| Pandoc | 965 MB | |
| gitleaks | 25 MB | |
| Trivy | 287 MB | |
| REA | 1.1 GB | |
| ruff | 158 MB | |

Light also fetches the pinned source alone of two skill packs Haskap's own agents are given a
skill of: Scientific Skills (27 MB) and PM Claude Skills (89 MB). They are counted in Light's
7.5 GB, and in Medium's.

### Medium: 56 entries, 34.6 GB

Medium is every Light entry, and these 40:

| Entry | Size | |
|---|---|---|
| OpenCode | 321 MB | |
| goose | 237 MB | |
| Hermes Agent | 406 MB | |
| Impeccable | 315 MB | |
| Cloud and DevOps Skills | 12 MB | |
| Matt Pocock Skills | 278 MB | |
| Agent Skills by Addy Osmani | 577 MB | |
| Modern Web Guidance | 261 MB | |
| crewAI | 741 MB | |
| Playwright Test | 432 MB | |
| Kokoro TTS | 634 MB | 2.6 GB more on a computer with an NVIDIA GPU |
| Frontend Slides | 40 MB | |
| Slidev | 1.1 GB | |
| Marp | 562 MB | |
| Mermaid | 858 MB | |
| D2 | 75 MB | |
| Graphviz | 17 MB | |
| Typst | 75 MB | |
| Marketing Skills | 227 MB | |
| claude-seo | 1.6 GB | |
| Godot AI | 222 MB | |
| Claude Code Game Studios | 540 MB | |
| AI-Scientist-v3 | 1.2 GB | |
| promptfoo | 2.4 GB | |
| Docling | 3.3 GB | 7.1 GB more on a computer with an NVIDIA GPU |
| OCRmyPDF | 623 MB | |
| PDFMathTranslate | 2.3 GB | |
| DuckDB | 1.7 GB | |
| Knowledge Work | 3.4 GB | |
| opengrep | 201 MB | |
| Bandit | 19 MB | |
| OSV-Scanner | 411 MB | |
| Syft | 146 MB | |
| Codex Security | 942 MB | |
| Vale | 429 MB | |
| markdownlint-cli2 | 165 MB | |
| lychee | 27 MB | |
| ShellCheck | 18 MB | |
| typos | 81 MB | |
| pr-agent | 859 MB | |

An entry's GPU environments are installed only on a computer with an NVIDIA GPU, and are not
counted in the sizes above.

### Full: 115 entries, 176.2 GB

Full is every catalog entry: Medium's 56 and 59 more, among them the entries that need an
account, a GPU or a container to run. [Catalog entries](../guides/entries.md) lists them all,
and each entry's **Install** button in the Catalog shows its size.

## Changing size later

A size only adds: nothing installed is removed, whatever you choose later. In the desktop app,
**Backend > Install more…** installs a larger size. Any single entry installs from its
**Install** button in the Catalog, or when you say yes to Haskap asking to install one a plan
needs. From source, `./setup.sh install entry:<id>` installs one entry and
`./setup.sh install entries:all` every one ([Installing entries](../guides/entries.md#installing-entries)).

## Experiments

No size turns on Haskap's Experiments (Crews, voice calls in a group chat and custom entries): you turn
them on yourself, which downloads nothing; your first voice call asks before it downloads its voices
([Experiments](../guides/experiments.md)).

## How an entry gets into Light or Medium

The two smaller sizes are listed by hand in `config/install-tiers.yaml`; stars and downloads
do not decide them. An entry earns a place when the Haskap team has reviewed it and it is one
of the best at what it does. Light has two more rules, which the tests check: every Light
entry must run on a model connection alone, and every entry Haskap's own agents need is in
Light, so even the smallest install can run Haskap itself. Light is a subset of Medium, and
Medium of Full.

If you think an entry deserves a place in Light or Medium, open an issue saying what it does
better than the entries already there.
