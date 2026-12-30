# Instructions for coding agents working on Haskap

This file is for AI coding agents (Claude Code, Codex, Cursor, Copilot, Gemini CLI and others)
making changes to this repository. People can read it too.

**Before you change anything, read [`.github/CONTRIBUTING.md`](.github/CONTRIBUTING.md) in full.**
It explains what Haskap is for and the rules every change follows: upstream code is never
modified, everything is pinned, text in the app is translated into all 15 languages, how a
project joins the catalog, and which tests to run. This file adds what is specific to agents.
Follow both. Where they seem to disagree, ask the person you're working for.

## New features go under Experiments

A new feature of Haskap itself ships as one of the
[**Experiments**](docs/guides/experiments.md), next to Crews and voice calls.
It stays hidden until the person turns the Experiments on, and it moves out of them only when the
Haskap team decides it is ready. Don't move one out yourself.

These don't go under Experiments:

- **Catalog entries.** A new entry, a newer pin, an adapter's fix, or a feature an upstream
  project already has that its entry didn't offer yet. Every entry has to work exactly as it does
  without Haskap, so its features are never held back.
- **General fixes.** Bug fixes, failing tests, security fixes, translations, wording,
  performance, and changes to how something that already exists looks or behaves.

If you're not sure which one a change is, ask the person you're working for before you build it.

### How to put a feature under Experiments

1. **Its routes refuse while they are off.** Add its route prefix to `GATED` in
   `harness/ui/experiments_routes.py`. Code that is not a route checks `harness.experiments.on()`
   before it does anything.
2. **The page shows nothing of it while they are off.** Don't draw its section, button or menu
   item unless `experimentsOn()` (`harness/ui/index.html`) is true.
3. **It downloads nothing until it is used.** Turning the Experiments on is at once and downloads
   nothing. What the feature needs is downloaded the first time the person uses it, after they saw
   its size and said yes (as `ready()` in `harness/voice/call_route.py` does for voice calls),
   never as part of an install size. Turning them off keeps what was downloaded.
4. **They name it.** Give it its own `feature(...)` row on the Experiments card
   (`harness/ui/page/experiments.js`), its words in all 15 languages
   (`harness/ui/words/<code>.json`). Add it to `NAME` and `FEATURE` in `harness/experiments.py`
   and to the list in [Experiments](docs/guides/experiments.md#what-they-are).
5. **Tests check it is off by default.** Extend `tests/installation/test_experiments.py`: its
   routes refuse and the page hides it while the Experiments are off, and it works once they are on.
