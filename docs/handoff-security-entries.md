# Handoff: adding OWASP ZAP, Strix and REA to the Haskap catalog

Written for an engineer who will add these three security-testing entries. Haskap's own
safety system interrupts an AI model doing this work, so a person finishes it. This document
is about **wiring the unmodified, pinned upstream tools into Haskap's existing machinery**.
It contains no attack techniques; each tool's own documentation covers how the tool works.

The owner's framing, which the entries must hold to: every target is the person's **own**
app, started inside the same Haskap run, or a file the person attaches and confirms they may
analyse. Nothing reaches any other host. The projects are run unmodified and version-pinned.

## What is already built (use it; don't rebuild it)

- **The container engine** (`harness/runtime/container_engine.py`). A rootless,
  Haskap-controlled Docker-compatible socket. An entry that declares the `container-engine`
  need gets `DOCKER_HOST=unix:///run/haskap-docker.sock` in its jail, and every container it
  starts is one of Haskap's sandboxes: pinned images only (by digest), every exec
  risk-checked, no network but the run's single way out, a memory limit, torn down after the
  run. See `Engine.__init__` for the knobs: `images` (ref→digest), `work_root`, `way_out`,
  `risk`, `memory_mb`.
- **The manifest fields** (`harness/entries/manifest.py`, `needs.py`): `sandbox.needs:
  [container-engine]` and `sandbox.engine_images` (each image pinned by digest). The broker
  builds the engine in `harness/entries/broker.py` `_engine_for`.
- **The check-entry pattern** (`adapters/lychee_adapter`, `gitleaks_adapter`): an entry point
  with a `scan-findings` output (SARIF 2.1.0) and `check: {findings: findings}`. It then
  works as a check step, with a severity threshold. ZAP should use this.
- **The import process:** `.venv/bin/python scripts/upstream_import.py <id> <repo> <commit>
  --licence <SPDX> --tag <tag> [--keep PATH ...]`. A project permission rule allows it.
  Never pass `--replace` without the owner's say-so.
- **Pinned releases** (`install.method: release`): see `adapters/lychee_adapter/manifest.yaml`
  for the shape — per-platform URL + sha256.

## The one gap that blocks everything: the app under test and its network

The container engine's `way_out` is **the run's single way out** (the proxy). These tools
must instead reach **only the app under test**, started inside the run, and nothing else —
not the proxy for anything but the tool's own model requests, not the internet.

So add, as a design piece:
- A manifest way to declare "this run starts an app under test" (its image/command, or a
  port the person's app listens on in the run's workspace).
- An **app-only allow-list** for the engine's `way_out`: the tool's containers reach that
  app's address and port, plus the run's proxy for the tool's own model requests (Strix,
  REA), and nothing else. This is new; it is the main engineering task.
- A test proving a container cannot reach any other host.

Until this exists, none of the three can run safely. ZAP (passive, one target URL) needs the
smallest version of it; Strix and REA need the full version.

## 1. OWASP ZAP — a passive baseline scan, as a check entry

- **Repo:** https://github.com/zaproxy/zaproxy — **Apache-2.0**. Pin the latest stable
  release by tag; take its published release archive + sha256, like lychee.
- **Needs a Java runtime.** There is **no pinned JRE in `config/toolchains.yaml` yet** — add
  one (a pinned Temurin/Adoptium JRE archive by sha256), or run ZAP from its own pinned
  Docker image through the container engine (simpler, and it reuses what's built).
- **Shape:** a check entry (`kind: own-client`, calls no model). Entry point runs ZAP's
  **baseline** (passive) scan against the one app the run started. Convert ZAP's JSON/XML
  report to SARIF in the runner (as lychee's runner does), output `findings` (scan-findings),
  `check: {findings: findings}`.
- **Target:** only the toy/app under test, via the app-only allow-list above. No other host.
- **Settings:** updates and add-on downloads off (ZAP tries to fetch add-ons on start —
  pin them or disable; its `-silent` / `-cmd` flags and an add-on dir cover this).
- **Test:** a tiny deliberately-flawed app in the run; assert a known passive finding appears
  as SARIF and that the scan reached nothing else.

## 2. Strix — agents test the person's running app

- **Repo:** https://github.com/usestrix/strix — **Apache-2.0**. Pin the latest release.
- **It starts its own containers** (an engine API). That is exactly what the container engine
  is for. Check which Docker API calls its pinned release makes (it uses docker-py) and
  confirm the engine serves them (`container_engine.py` already serves create/start/inspect/
  kill/remove, the exec stream, and archive in/out).
- **Its sandbox image** is large — check the size and get the owner's OK before any pull;
  pin it by digest in `sandbox.engine_images`.
- **Network:** the app-only allow-list is essential here — its containers reach only the app
  under test plus the proxy for its own model requests.
- **Model:** it runs on the run's connection through the proxy, re-hosted on a plan.
- **Confirm-authorisation:** like REA, every run asks the person to confirm they may test the
  target (R3 / always-ask), and the target is limited to the app started in the run.
- **Test:** against a toy app in the run; a refused command never runs; no other host reached.

## 3. REA (Reverse Engineer Anything) — understand software you're allowed to analyse

- Find the repo the proposal means (MIT). Confirm the pin and licence before importing.
- **Dual-use:** every run asks the person to confirm they are allowed to analyse the target,
  before anything runs. The target is a file the person attached, in the sandbox only.
- Likely a skill pack or own-client; follow whichever existing adapter matches once its shape
  is known. No network beyond the run's way out.
- **Test:** a harmless sample binary; the confirmation gate; sandbox-only, no egress.

## Rules that still apply

- Nothing committed. No `--replace` without the owner. Never modify `catalog_upstream/`.
- Never weaken a control. Keep `harness/runtime/risk_checker.py` as is (downloads piped to a
  shell are refused by rule).
- Memory safety: the `capped` wrapper, one heavy job at a time, `free -g` first.
- Update `adapters/index.yaml`, `THIRD_PARTY_NOTICES.md`, `docs/entries.md`, `ROADMAP.md`.
