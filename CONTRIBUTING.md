# Contributing

This page is for people who change Haskap's code, tests or documentation. To
install and use Haskap, see [README.md](README.md).

## Development setup

1. Run `./setup.sh` (or `make setup` to install without starting Haskap). It
   makes `.venv` from `requirements.lock` and installs the pinned runtimes.
2. Run `make test-fast` to check the setup: lint and the tests that need no
   browser, runtime or whole run.

Commands that you run by hand from the checkout use the checkout's
`haskap-data/` unless you isolate them. To keep your installation out of an
experiment, export `HASKAP_HOME=/tmp/<scratch>` first, or `HASKAP_LAYOUT=xdg`
with scratch `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `XDG_DATA_HOME` and
`XDG_CACHE_HOME`.

`make dev` starts the UI on isolated development state with no real keys,
sign-ins, providers or email. `make demo` starts it on scripted agents and
local stand-ins.

**Dependencies.** Python packages are declared in `pyproject.toml` and
installed from `requirements.lock`, with a hash for every package. After you
change them, run `make lock`, then `./setup.sh`. The packages in
`config/lock-excludes.txt` are left out of the lock and are not installed. Add
a package there only if nothing Haskap uses needs it, and say why in that file
and in `THIRD_PARTY_NOTICES.md`. Runtimes are pinned, with
their digests, in `config/toolchains.yaml`. The vendored OpenHands SDK is in
`vendor/openhands-sdk/` at the commit in `vendor/.upstream-sha`, under its own
MIT licence. Do not modify upstream files: Haskap uses the SDK's extension
points (tool parameters, hooks, condensers, response schemas).

## Repository layout

```
setup.sh          install and start from a checkout; hands over to `harness setup`
harness/          the application (one Python package)
  cli.py          the `harness` command
  install.py, setup_cli.py   installation checks, runtimes and the background UI
  access/         owner sign-in, emailed codes, mail settings, the setup link
  pipeline.py     orchestration of one task: rounds, reviews, final checks
  workflow/       the run definition, the task's workflow (the stack), estimates
  catalog/        agent profiles, workflows (blueprints) and the model registry, as YAML
  agents/         roles, prompts, response schemas, the Task Planner
  delegation/     the delegate tool and the team tree
  loop/           loop workflows and hand-offs
  specialists/    test engineer, browser roles, documentation, dependency check
  decide/         the gate and every other decision (no model calls)
  review/         blind snapshots, model-family routing, masking
  providers/      provider adapters, connections, availability, usage reads
  subscription/   the subscription runtimes (Claude Code, Codex, Kimi Code CLI)
  research/       web search and page reading
  context/        context and continuation: agent briefs, run-record reading, runtime context observation
  runtime/        sandbox, Landlock confinement, path guard, egress proxy, git
  record/         audit events, spans, ledger, budget, resume records
  github/         GitHub token, clones, the Git operations after approval, drafted messages
  ui/             the local web UI: server, readers, one HTML page and its scripts
config/           pipeline rules, the command-line team, prices, pinned runtimes
docs/             user, operator and contributor documentation (index: docs/README.md)
tests/            behaviour tests by feature (tests/<feature>/test_*.py)
  support/        stand-ins, worlds and helpers (imported, not collected)
  fixtures/       recorded data and sample applications (not collected)
scripts/          test runner, demo, catalogue generator, brand assets, operator checks
vendor/           the vendored OpenHands SDK
```

[docs/architecture.md](docs/architecture.md) says which module owns each
responsibility and which interfaces cross module boundaries.

## Coding standards

- Python 3.12. `make lint` runs `ruff check` on `harness/`, `tests/` and
  `scripts/` (settings in `pyproject.toml`).
- Code under `harness/decide/` makes no model calls. A module in that
  directory falls under the rule.
- Decisions fail closed: when a check cannot complete, the result is a refusal
  or an escalation, never a pass.
- Audit events are declared classes in `harness/record/events.py`. Tests write
  logs through the real writer (`tests/support/audit_fixture.py`).
- The UI page builds the DOM with `textContent` only and loads nothing from the
  network.
- Do not change behaviour as part of a rename, an annotation or a
  documentation change.
- Brand: `assets/logo.png` is the only drawing of the logo; do not redraw or
  replace it. `scripts/brand/build_assets.py` makes the UI's copies from it.
  The brand blue is `#526B98`; in the UI, use the theme tokens in
  `harness/ui/index.html` (`--accent`, `--accent-fill` and the others), not the
  colour value.

## Source annotations

Annotations are for a developer who does not know the project's history.
Describe current behaviour only.

- **File header.** Every maintained source file starts with a short header in
  the language's comment syntax: the repository-relative path, `Purpose:` in
  one line, and `Used by:` with the importers, entry points or primary callers
  that you verified (for example by searching for imports). Write `unknown`
  when you cannot establish a caller.

  ```python
  # harness/<area>/<module>.py
  # Purpose: <what the file is for, in one line>.
  # Used by: <the verified importers or entry point, or "unknown">.
  ```

  A long `Purpose:` or `Used by:` line continues on the next comment line,
  indented three spaces. A shell script puts the header after its `#!` line;
  `harness/ui/index.html` puts it in a comment after `<!doctype html>`.
  `tests/infra/test_source_headers.py` checks every header.

- **Function contract.** Each maintained function or method has a concise
  docstring (or comment) that says what it does and, where they apply, its
  inputs, return value, errors and side effects. Keep simple functions to one
  line. Do not repeat the type signature.
- **Inline comments.** Explain non-obvious decisions, security requirements,
  invariants, concurrency constraints, provider restrictions and error
  handling. Do not narrate the syntax.
- Do not invent importers, exceptions, return values or side effects. Remove
  annotations that describe old behaviour, fixed defects or development
  history. Do not use em dashes.

## Documentation conventions

- Write to the ASD-STE100 Simplified Technical English baseline: short
  sentences, active voice where it fits, one term for one concept. Do not
  claim STE100 compliance.
- Use the terms in [docs/glossary.md](docs/glossary.md). Add a new term there.
- Write procedures as numbered direct actions, one action per step. Write
  reference material as neutral, precise prose.
- Do not use em dashes. Put commands, identifiers and paths in backticks, and
  UI labels in bold as the UI shows them.
- Each subject has one authoritative section (listed in
  [docs/README.md](docs/README.md)). Link to it; do not restate it.
- Every technical statement must agree with the code. State what is not
  verified. Do not put source citations in user documentation, and do not
  describe development history.
- `docs/catalogue.md` is generated: run `.venv/bin/python scripts/catalogue.py`
  after you change a profile or a workflow (`--check` fails when it is out of
  date).
- Phase 12 workflow names must be unique, standalone and nonoverlapping, with
  one distinctive use-this-when line. Do not use dots, colons, "with helpers"
  or agent names. Variants are options and PARTS, never listed as standalone
  workflows.
- A test in `tests/execution/` checks every command in README, CONTRIBUTING
  and `docs/` against the real Makefile and the `harness` argument parser.

## Running tests

`scripts/run_tests.py` runs the suite in parallel (`-n N` workers; `make` uses
`N=...`). Prefer a focused set while you work:

```bash
.venv/bin/python scripts/run_tests.py tests/access/   # one directory or file
make test-group G=storage                              # one feature directory
make test-fast       # lint, then all but the browser, toolchain and slow tests
make test            # the whole suite; tests skip where their tools are missing
make test-browser    # only the browser and toolchain tests, tools required
make test-release    # lint and the whole suite, every tool required
make test-serial     # the whole suite in one pytest process
make test-prune      # remove the roots that finished or killed test runs left
```

Environment flags (`required` makes a missing tool a failure instead of a
skip):

| Flag | Effect |
|---|---|
| `HASKAP_SANDBOX_TESTS=required` | bubblewrap and Landlock ABI 6 must be present |
| `HASKAP_BROWSER_TESTS=required` | Google Chrome must be present |
| `HASKAP_NODE_TESTS`, `HASKAP_CODEX_TESTS`, `HASKAP_KIMI_TESTS`, `HASKAP_CLAUDE_TESTS`, `HASKAP_PNPM_TESTS` `=required` | the pinned runtime must be present |
| `HASKAP_SSH_TESTS=required`, `HASKAP_GATEWAY_TESTS=required` | the SSH and HTTPS gateway journeys run against Docker (`lscr.io/linuxserver/openssh-server`, `caddy:2`) |
| `HASKAP_FRESH_INSTALL_TESTS=1`, `HASKAP_DEMO_TESTS=1` | opt-in: a fresh installation, and the demo start-up (several minutes each) |
| `HASKAP_LIVE_PROVIDER_TESTS=1` | opt-in: the few tests that call a real provider; they cost money |
| `HASKAP_TEST_SHOTS=<directory>` | browser tests keep screenshots there, each test module in a subfolder named for what it shows (for example `review-page/`); unset: no screenshots |
| `HASKAP_TEST_ISOLATED_TOOLCHAINS=<folder>` | take the pinned runtimes from that folder |
| `HASKAP_TEST_TMP=<folder>` | put the test roots there (keep the path short: socket paths have a length limit) |

`make test-release` sets the sandbox, browser and runtime flags and the SSH
and gateway flags.

**Isolation.** Each test run works in its own root,
`<temp>/haskap-tests-<id>`, which it removes when it passes. A failed run keeps
its logs and the failing tests' directories. Every test process runs in a
mount namespace where your home directory is an empty scratch mount and your
Haskap data folders are hidden (`tests/support/readguard.py`).
`tests/conftest.py` gives every run its own configuration, state, data and
cache folders, git without your global configuration, and no exported
credentials. Tests take the runtimes only from the pinned installation
(`tests/support/pinned.py`). No test makes a paid call or reaches beyond the
loopback interface, except the opt-in live provider tests and the Node checks
that fetch missing packages from the npm registry. A child process that a test
starts must keep the test environment, or run a copy of the checkout
(`tests/support/checkout_clone.py`).

A process under a test refuses your Haskap data also without that namespace
(`harness/paths.py`, test mode). Test mode is on when `HASKAP_TEST_MODE` is set
(`scripts/run_tests.py` and the conftest files set it, and children keep it),
when pytest is loaded, or when an ancestor process is under a test. In test
mode, the checkout's `haskap-data/` and the Haskap folders in your home
directory cannot be used as a root or written, and the stores of the GitHub
token, provider keys, sign-ins, sessions and run records write only inside a
test root (a folder with a `.haskap-test-owner` marker). The `conftest.py` at
the checkout root stops a session on `harness/`, `scripts/` or `tests/` that
is not isolated. Do not run pytest on a test file outside the checkout with
its own `--rootdir`: no conftest of the checkout loads there.

**Test layout.** Tests are grouped by feature, one directory each under
`tests/` (`access`, `security`, `providers`, `subscriptions`, `spending`,
`planning`, `delegation`, `execution`, `review_gate`, `research_vision`,
`storage`, `github`, `ui`, `journeys`, `installation`, `troubleshooting`,
`infra` and others). Markers (`browser`, `toolchain`, `slow`) and the flags
above, not the directory, say what a test needs. Prefer tests of behaviour
through real entry points (the CLI, the UI server, the pipeline) over tests
that read source text. `scripts/test_timings_seed.json` orders a first
parallel run; regenerate it with `make test-seed` after you add, rename or
move tests.

## Security-sensitive changes

These areas hold Haskap's security guarantees
([docs/security.md](docs/security.md)): `harness/runtime/` (sandbox, Landlock,
path guard, egress proxy, dispatch gate, protected files), `harness/access/`,
`harness/decide/`, `harness/review/`, `harness/record/` (budget, ledger,
audit) and `harness/github/` (`publish.py`, `stages.py`, `branches.py`,
`drafts.py`). For a change there:

- Keep the fail-closed behaviour. Never widen what an agent can read, write or
  reach without an explicit decision.
- Add a behavioural test that fails without the change. Check that it fails
  when you revert the change (a mutation check).
- Never log or record a credential. Never add a network call outside the
  egress proxy for an agent.
- Do not report a suspected vulnerability in a public issue. Contact the
  maintainer directly.

## Contribution workflow

1. Make one focused change on its own branch.
2. Update the documentation that the change affects, and only that.
3. Run `make lint` and the tests for the affected features. Run
   `make test-release` before a release.
4. Describe what changed, why, and how you tested it. State what you could not
   verify.

## Release archive

The release is a source archive, `haskap-<version>.tar.gz`, with its
`.sha256` and `.manifest` files. `scripts/release_archive.py` writes it. It
reads the files from the working tree, so a file that git does not track is
packed too. The script always lists those files.

1. Run `make test-release`.
2. Commit every change. Remove or commit each untracked file.
3. Run `.venv/bin/python scripts/release_archive.py --out DIR --tracked-only --strict`.
   `--tracked-only` packs exactly the last commit. It stops if `git status`
   shows a change or an untracked file.
4. Publish the archive with its `.sha256` file.

To build a test archive from an uncommitted tree, use `--strict` with
`--allow-untracked FILE`. FILE names each untracked file that you want to
pack, one path per line. `--strict` stops on every other untracked file, and on
names that look like internal development material.
