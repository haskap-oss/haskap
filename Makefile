# From a clean checkout:
#
#     ./setup.sh       install, start Haskap and open its setup in the browser
#
# The targets below are for running the UI from the command line, inspecting and
# testing. (The loop engine's run, spec, preflight, metrics, weekly, audit, prune and demo
# targets went with it, M13 S5; a catalog workflow runs through `harness host`.)
#
# No target here publishes, pushes, or registers anything anywhere.

PY_VERSION := 3.12
VENV       := .venv
# Windows (make in Git Bash): a venv keeps its Python in Scripts\, not bin/.
ifeq ($(OS),Windows_NT)
PYTHON     := $(VENV)/Scripts/python.exe
else
PYTHON     := $(VENV)/bin/python
endif
CONFIG     ?= config/pipeline.yaml
# TEST=... names the target's suite.
TEST_FLAG  := $(if $(TEST),--test-command "$(TEST)",)
# MODE=trial applies a budget overlay from config/modes/ (allowance, stage ceilings, rounds).
MODE_FLAG  := $(if $(MODE),--mode "$(MODE)",)
HARNESS    := $(PYTHON) -m harness.cli --config $(CONFIG) $(TEST_FLAG) $(MODE_FLAG)

.DEFAULT_GOAL := help
.PHONY: help setup setup-dev lock test test-fast test-release test-serial test-prune test-group test-seed test-prelive lint sandbox-check ui demo-empty dev clean test-browser deb dist-linux dmg dist-macos exe dist-windows package-prereqs

help:
	@echo "Install and set up (safe to repeat):"
	@echo "  ./setup.sh                     install, start Haskap and open its setup in the browser"
	@echo "  ./setup.sh status              what is installed and set up, and whether Haskap is running"
	@echo "  ./setup.sh --help              every option (stop, a new setup link, one runtime, repair)"
	@echo "  make setup                     install only: ./setup.sh --no-start"
	@echo "  make setup-dev                 add the development packages (ruff, the KeyGate tests' clients) to .venv"
	@echo ""
	@echo "Run:"
	@echo "  make ui                        the UI in this terminal (./setup.sh runs it in the background)"
	@echo "    add PORT=8770 for another port"
	@echo "  make demo-empty                the UI on scripted agents, starting with nothing; no keys"
	@echo "  make dev                       the UI on isolated development state; no real keys or email"
	@echo ""
	@echo "Inspect:"
	@echo "  make sandbox-check             what a catalog entry's jail can reach; the confinement probes"
	@echo "    add TEST=\"npm test\" if its suite is not run with pytest"
	@echo "    add MODE=trial for the small trial budget (config/modes/trial.yaml)"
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
	@echo ""
	@echo "Package the desktop app (each on its own OS; sets up what the build needs first):"
	@echo "  make deb                       Linux: the .deb (and an AppImage), then prints its sudo apt install line"
	@echo "  make dmg                       macOS: the .dmg (and a .zip) for this Mac, setting up what the build needs first"
	@echo "  make exe                       Windows: the installer .exe (ARCH=arm64 or x64 for the other), setting up the build's tools first"
	@echo "  (Windows without make: powershell -ExecutionPolicy Bypass -File desktop/windows/build_exe.ps1)"

# --- setup -----------------------------------------------------------------
# Installation is ./setup.sh's: it checks this computer, installs the pinned
# uv, makes .venv from requirements.lock (every package checked against its
# hash), installs the optional runtimes in config/toolchains.yaml (each
# checked against its pinned digests), and starts nothing with --no-start.
# Deliberately no `docker pull`: nothing in harness/ runs in a container.
setup:
	./setup.sh --no-start

# The development packages (pyproject.toml's dev extra: ruff and the KeyGate tests'
# Google/gRPC clients) on top of the runtime ./setup.sh installed, from
# requirements-dev.lock, each checked against its hash; Haskap itself is then put back
# editable, as ./setup.sh leaves it (the sync removes what the lock does not hold).
# A later ./setup.sh that reinstalls the runtime lock removes them again.
setup-dev:
	@test -x $(PYTHON) || (echo "no .venv yet: run ./setup.sh (or make setup) first, then make setup-dev"; exit 1)
	uv=$$($(PYTHON) -c "from harness.runtime import toolchains; print(toolchains.uv() or 'uv')"); \
	"$$uv" pip sync --python $(PYTHON) --require-hashes requirements-dev.lock && \
	"$$uv" pip install --quiet --python $(PYTHON) --no-deps --no-build-isolation -e .

# requirements.lock and requirements-dev.lock from pyproject.toml, with hashes: the
# runtime lock ./setup.sh and the desktop app install (the main dependencies and the
# build extra), and the development lock with the dev extra on top (make setup-dev).
# uv keeps the versions each lock already pins (the tested matrix) where the
# requirements allow them; the versions in config/lock-overrides.txt are held although
# a dependency's declared range leaves them out. Markers are kept (--no-strip-markers):
# the locks are resolved here but installed on every platform, and a package with no
# wheel for one (iroh: none for Intel Macs or Windows on Arm) is skipped there by its
# marker instead of failing the whole install.
lock:
	uv=$$($(PYTHON) -c "from harness.runtime import toolchains; print(toolchains.uv() or 'uv')"); \
	"$$uv" pip compile pyproject.toml --extra build --generate-hashes \
		--overrides config/lock-overrides.txt \
		--python-version $(PY_VERSION) --no-strip-markers -o requirements.lock && \
	"$$uv" pip compile pyproject.toml --extra dev --extra build --generate-hashes \
		--overrides config/lock-overrides.txt \
		--python-version $(PY_VERSION) --no-strip-markers -o requirements-dev.lock

# --- running ---------------------------------------------------------------

ui:
	$(HARNESS) ui --open $(if $(PORT),--port $(PORT),)

# The real UI on scripted agents and a local stand-in for GitHub, starting with nothing: no
# keys, no cost.
demo-empty:
	$(PYTHON) scripts/demo_ui.py

# The UI on isolated development state (.dev-state/): no real keys, sign-ins,
# providers or email. DEV_PORT=8780 by default.
DEV_PORT ?= 8780
dev:
	$(PYTHON) scripts/dev_ui.py --port $(DEV_PORT)

# --- inspecting ------------------------------------------------------------

# Lists what a catalog entry's jail can and cannot reach, probes the confinement of
# Haskap's own checks and compares this computer with the verified one.
sandbox-check:
	$(HARNESS) sandbox-check

# The suite runs in parallel (scripts/run_tests.py): N worker processes share
# the test files, longest first. Tests marked browser or toolchain skip where
# Chrome, Node, the Codex runtime, the Kimi Code CLI or Claude Code is missing, and the
# tests that need the agents' sandbox skip without bubblewrap and Landlock ABI 6,
# and tests that need an entry's pinned upstream source (or a git Haskap runs) skip
# where it is not fetched, except under test-release and test-browser, which fail
# instead (./setup.sh installs all but Chrome). websockets comes with requirements.lock.
RUN_TESTS := $(PYTHON) scripts/run_tests.py $(if $(N),-n $(N),)
TOOLS_REQUIRED := HASKAP_SOURCES=required HASKAP_SANDBOX_TESTS=required HASKAP_BROWSER_TESTS=required HASKAP_NODE_TESTS=required HASKAP_CODEX_TESTS=required HASKAP_KIMI_TESTS=required HASKAP_CLAUDE_TESTS=required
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
	@test -x $(VENV)/bin/ruff || (echo "ruff is not in .venv: it is a development package now, run make setup-dev"; exit 1)
	$(VENV)/bin/ruff check harness/ tests/ scripts/

# --- packaging -------------------------------------------------------------
# The desktop app's installers, built by desktop/electron/build.cjs (electron-builder),
# each on its own OS: build.cjs refuses a cross-OS build. One command from a clean
# checkout: it first makes .venv (./setup.sh --no-start; the build renders the icons
# with it) and installs the build's pinned npm packages (npm ci) when either is
# missing, and stops before building when Rust's cargo, which compiles the native
# helpers the package carries, is not installed. Nothing is signed or published.
ELECTRON := desktop/electron

package-prereqs:
	@test -x $(PYTHON) || ./setup.sh --no-start
	@test -d $(ELECTRON)/node_modules || (cd $(ELECTRON) && npm ci)
	@command -v cargo >/dev/null 2>&1 || { echo "Building the package needs Rust's cargo (it compiles Haskap's native helpers): install it from https://rustup.rs, then run this again."; exit 1; }

# Linux: the .deb, and the AppImage beside it, for this computer's architecture (its native
# programs are compiled here), then the line that installs it.
deb dist-linux: package-prereqs
	@cd $(ELECTRON) && node build.cjs linux
	@deb=$$(ls -t $(ELECTRON)/dist/*.deb 2>/dev/null | head -1); \
	  test -n "$$deb" || { echo "The build finished but wrote no .deb to $(ELECTRON)/dist/."; exit 1; }; \
	  echo ""; echo "Built $$deb"; echo "Install it with:  sudo apt install ./$$deb"

# macOS: on a Mac, the .dmg and .zip for that Mac's processor. desktop/macos/build_dmg.sh does the
# work (./setup.sh, which package-prereqs runs, is for Linux only): where one is missing it first
# makes .venv with the logo renderer and installs the build's npm packages (npm ci), and it stops
# when Node, Rust's cargo or Apple's Command Line Tools are not installed.
dmg dist-macos:
	@desktop/macos/build_dmg.sh

# Windows: the installer (.exe) for this PC's architecture, or ARCH=x64 / ARCH=arm64, from make in
# Git Bash. desktop/windows/build_exe.ps1 does the work, so a PC without make runs the same build
# with PowerShell alone: where one is missing it first installs Python 3.12 and .venv's logo
# renderer, the build's npm packages (npm ci), Rust (rustup, with winget) and the MSVC C++ build
# tools Rust links with (Visual Studio Build Tools, with winget), then builds and prints where the
# installer is. The installed app needs none of these.
exe dist-windows:
ifeq ($(OS),Windows_NT)
	@powershell.exe -NoProfile -ExecutionPolicy Bypass -File desktop/windows/build_exe.ps1 $(ARCH)
else
	@echo "make exe builds the Windows installer on Windows (electron-builder builds each OS's package on that OS)."; exit 1
endif

clean:
	rm -rf .pytest_cache .ruff_cache **/__pycache__ *.egg-info

