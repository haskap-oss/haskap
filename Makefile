# From a clean checkout:
#
#     ./setup.sh       install, start Haskap and open its setup in the browser
#
# The targets below are for running from the command line, inspecting and
# testing. `make run` runs the saved agent profiles; an agent with no saved
# profile uses its model in config/agents.yaml, which needs Anthropic and OpenAI
# keys, saved in Settings > Model providers or exported in the shell.
#
# No target here publishes, pushes, or registers anything anywhere.

PY_VERSION := 3.12
VENV       := .venv
PYTHON     := $(VENV)/bin/python
CONFIG     ?= config/pipeline.yaml
# Point a run at any checkout without editing a committed config:
#   make run TICKET=... REPO=/path/to/repo APPROVE=1
REPO_FLAG  := $(if $(REPO),--repo "$(REPO)",)
# TEST=... names the target's suite; SELF=1 allows the harness itself, which is
# refused by default so that working on it is a decision, not a forgotten flag.
TEST_FLAG  := $(if $(TEST),--test-command "$(TEST)",)
SELF_FLAG  := $(if $(SELF),--self,)
# MODE=trial applies a budget overlay from config/modes/ (allowance, stage ceilings, rounds).
MODE_FLAG  := $(if $(MODE),--mode "$(MODE)",)
HARNESS    := $(PYTHON) -m harness.cli --config $(CONFIG) $(REPO_FLAG) $(TEST_FLAG) $(SELF_FLAG) $(MODE_FLAG)

# Human approval is a deliberate act, so it is opt-in on the command line and
# never a default. `make run ... APPROVE=1` records it; without it the gate
# refuses on `human_approval` and the run escalates, which is correct.
APPROVE_FLAG := $(if $(APPROVE),--human-approved,)

# Approval to spend on paid API routes is also deliberate: `make run ... API_LIMIT=10`
# gives the run its API spending limit in USD (`harness run --api-spending-limit`, at
# most budget.run_usd). Without it a team with a paid API route is not started.
API_LIMIT_FLAG := $(if $(API_LIMIT),--api-spending-limit $(API_LIMIT),)

.DEFAULT_GOAL := help
.PHONY: help setup lock test test-fast test-release test-serial test-prune test-group test-seed test-prelive lint preflight sandbox-check spec run ui demo demo-empty dev audit metrics weekly prune clean test-browser

help:
	@echo "Install and set up (safe to repeat):"
	@echo "  ./setup.sh                     install, start Haskap and open its setup in the browser"
	@echo "  ./setup.sh status              what is installed and set up, and whether Haskap is running"
	@echo "  ./setup.sh --help              every option (stop, a new setup link, one runtime, repair)"
	@echo "  make setup                     install only: ./setup.sh --no-start"
	@echo ""
	@echo "Run:"
	@echo "  make run OBJECTIVE=\"...\"        plan a ticket from an objective and build it"
	@echo "  make run TICKET=tickets/x.md    build a ticket the spec agent already wrote"
	@echo "    add APPROVE=1 to record human approval (the gate refuses without it)"
	@echo ""
	@echo "  make spec OBJECTIVE=\"...\"       talk to the spec agent; it writes a ticket"
	@echo "  make ui                        the UI in this terminal (./setup.sh runs it in the background)"
	@echo "    add PORT=8770 for another port"
	@echo "  make demo                      the free demo: scripted agents, runs in every state; no keys"
	@echo "  make demo-empty                the same, starting with nothing"
	@echo "  make dev                       the UI on isolated development state; no real keys or email"
	@echo ""
	@echo "Inspect:"
	@echo "  make preflight                 validate wiring and keys. No model calls."
	@echo "  make sandbox-check             what an agent inside the sandbox can reach"
	@echo "    add REPO=/path/to/repo to point any command at another checkout"
	@echo "    add TEST=\"npm test\" if its suite is not run with pytest"
	@echo "    add SELF=1 to work on this harness itself (refused otherwise)"
	@echo "    add MODE=trial for the small trial budget (config/modes/trial.yaml)"
	@echo "    with no REPO= a new project is created under haskap-data/projects"
	@echo "  make audit RUN=run-abc         one run's decision trail"
	@echo "  make metrics RUN=run-abc       aggregates for one run"
	@echo "  make weekly                    sample runs, aggregate, verify trace chains"
	@echo "  make prune ARGS=\"--keep-newest 200\"   propose old runs for deletion"
	@echo "  make prune ARGS=--copies       working copies no run is using"
	@echo "  make prune ARGS=--worktrees    builder worktrees a killed run left"
	@echo ""
	@echo "Test (in parallel: half the cores, at most 12 workers; N=... to change):"
	@echo "  make test-fast                 lint and every test but the browser, toolchain and whole-run ones; under a minute"
	@echo "  make test-release              lint and the whole suite; fails where Chrome, a runtime, the sandbox or Docker is missing"
	@echo "  make test                      the whole suite; browser tests skip where their tools are missing"
	@echo "  make test-browser              only the browser and toolchain tests, tools required"
	@echo "  make test-group G=storage      one feature's tests (a directory under tests/)"
	@echo "  make test-prelive              every execution path on every route, on the stand-ins and the pinned runtimes (required)"
	@echo "  make test-seed                 rewrite the checked-in test timing seed from this checkout's times"
	@echo "  make test-serial               the whole suite in one process"
	@echo "  make test-prune                remove the roots of finished or killed test runs (marked ones only)"
	@echo "  make lint"

# --- setup -----------------------------------------------------------------
# Installation is ./setup.sh's: it checks this computer, installs the pinned
# uv, makes .venv from requirements.lock (every package checked against its
# hash), installs the optional runtimes in config/toolchains.yaml (each
# checked against its pinned digests), and starts nothing with --no-start.
# Deliberately no `docker pull`: nothing in harness/ runs in a container.
setup:
	./setup.sh --no-start

# requirements.lock from pyproject.toml, with hashes. The vendored OpenHands
# packages are installed from this checkout (./setup.sh), so they are left
# out of it; their dependencies are in it. The packages in
# config/lock-excludes.txt are left out of it and never installed.
lock:
	$$($(PYTHON) -c "from harness.runtime import toolchains; print(toolchains.uv() or 'uv')") pip compile pyproject.toml --extra dev --extra browser --extra build --generate-hashes \
		--no-emit-package openhands-sdk --no-emit-package openhands-tools \
		--no-emit-package openhands-workspace --no-emit-package openhands-agent-server \
		--excludes config/lock-excludes.txt --python-version $(PY_VERSION) -o requirements.lock

# --- running ---------------------------------------------------------------

run:
	@test -n "$(OBJECTIVE)$(TICKET)" || \
		(echo 'usage: make run OBJECTIVE="..."  or  make run TICKET=tickets/0001-T-1.md'; \
		 echo '       add APPROVE=1 to record human approval'; \
		 echo '       add API_LIMIT=USD to approve paid API use up to USD'; exit 1)
	$(HARNESS) run $(if $(TICKET),--ticket "$(TICKET)",) "$(OBJECTIVE)" $(APPROVE_FLAG) $(API_LIMIT_FLAG)

spec:
	@test -n "$(OBJECTIVE)" || (echo 'usage: make spec OBJECTIVE="what you want"'; exit 1)
	$(HARNESS) spec "$(OBJECTIVE)"

ui:
	$(HARNESS) ui --open $(if $(PORT),--port $(PORT),)

# The real UI on scripted agents and a local stand-in for GitHub: no keys, no
# cost. `demo` prepares runs in every state first (a few minutes);
# `demo-empty` starts with nothing.
DEMO_PORT ?= 8790
demo:
	$(PYTHON) scripts/demo_walkthrough.py --port $(DEMO_PORT)

demo-empty:
	$(PYTHON) scripts/demo_ui.py

# The UI on isolated development state (.dev-state/): no real keys, sign-ins,
# providers or email. DEV_PORT=8780 by default.
DEV_PORT ?= 8780
dev:
	$(PYTHON) scripts/dev_ui.py --port $(DEV_PORT)

# --- inspecting ------------------------------------------------------------

preflight:
	$(HARNESS) preflight

# Runs inside the sandbox and lists what an agent there can and cannot reach.
sandbox-check:
	$(HARNESS) sandbox-check

audit:
	@test -n "$(RUN)" || (echo "usage: make audit RUN=run-abc123"; exit 1)
	$(HARNESS) audit "$(RUN)"

metrics:
	@test -n "$(RUN)" || (echo "usage: make metrics RUN=run-abc123"; exit 1)
	$(HARNESS) metrics "$(RUN)"

weekly:
	$(HARNESS) weekly --sample $(or $(SAMPLE),20)

# The suite runs in parallel (scripts/run_tests.py): N worker processes share
# the test files, longest first. Tests marked browser or toolchain skip where
# Chrome, Node, the Codex runtime, the Kimi Code CLI or Claude Code is missing, and the
# tests that need the agents' sandbox skip without bubblewrap and Landlock ABI 6,
# except under test-release and test-browser, which fail instead (./setup.sh
# installs all but Chrome). websockets and Playwright come with requirements.lock.
RUN_TESTS := $(PYTHON) scripts/run_tests.py $(if $(N),-n $(N),)
TOOLS_REQUIRED := HASKAP_SANDBOX_TESTS=required HASKAP_BROWSER_TESTS=required HASKAP_NODE_TESTS=required HASKAP_CODEX_TESTS=required HASKAP_KIMI_TESTS=required HASKAP_CLAUDE_TESTS=required
# The release check also runs the SSH and HTTPS-gateway journeys against real
# OpenSSH and Caddy in Docker (lscr.io/linuxserver/openssh-server, caddy:2),
# and fails if Docker or an image is missing instead of skipping.
JOURNEYS_REQUIRED := HASKAP_SSH_TESTS=required HASKAP_GATEWAY_TESTS=required

test:
	$(RUN_TESTS) -q tests/

# The development check: lint, then everything but the browser, toolchain and
# slow (whole-run) tests.
test-fast: lint
	$(RUN_TESTS) -q -m "not browser and not toolchain and not slow" tests/

# The release check: lint and the whole suite, with every tool and the
# Docker journeys required. Only the paid live-provider tests stay optional.
test-release: lint
	$(TOOLS_REQUIRED) $(JOURNEYS_REQUIRED) $(RUN_TESTS) -q tests/

test-browser:
	$(TOOLS_REQUIRED) $(RUN_TESTS) -q -m "browser or toolchain" tests/

# One feature's tests, a directory under tests/: make test-group G=storage
test-group:
	@test -n "$(G)" -a -d "tests/$(G)" || (echo "usage: make test-group G=<one of: $$(cd tests && ls -d */ | grep -v -e support -e fixtures -e __pycache__ | tr -d / | tr '\n' ' ')>"; exit 1)
	$(RUN_TESTS) -q tests/$(G)/

# The pre-live verification: every execution path on
# every route (planning, tools, images, delegation, review, fallback,
# interruption, Resume, malformed and cut responses, timeouts, limits, partial
# tool execution, approvals), on the stand-ins and the real pinned runtimes,
# before any real credential. The index is tests/support/prelive.py
# (`$(PYTHON) -m tests.support.prelive` prints the map). Each runtime, Chrome
# and the sandbox are required: a missing one fails, never skips.
test-prelive: lint
	@$(PYTHON) -m tests.support.prelive --check
	@args=$$(mktemp) && $(PYTHON) -m tests.support.prelive --args > $$args && \
	  $(TOOLS_REQUIRED) $(RUN_TESTS) -q @$$args; rc=$$?; rm -f $$args; exit $$rc

# The checked-in timing seed (scripts/test_timings_seed.json), from this
# checkout's recorded times: after tests are added, renamed or moved.
test-seed:
	$(PYTHON) scripts/run_tests.py --write-seed

# One process, in file order (a debugger, pytest's own options).
test-serial:
	$(PYTHON) -m pytest tests/ -q

# What earlier runs left: only roots the runner marked as its own, whose run is
# over (a failed run keeps its failing tests' directories until then).
test-prune:
	$(PYTHON) scripts/run_tests.py --prune-stale

lint:
	$(VENV)/bin/ruff check harness/ tests/ scripts/

clean:
	rm -rf .pytest_cache .ruff_cache **/__pycache__ *.egg-info

prune:
	$(HARNESS) prune $(ARGS)
