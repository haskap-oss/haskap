# adapters/codex_adapter/__init__.py
# Purpose: The adapter for Codex CLI (catalog_upstream/codex, Apache-2.0), OpenAI's coding agent, run as
#   itself: its own tools, its official pinned binary, every shell command checked by Haskap
#   through its own PreToolUse hook (adapters/_shared/injail/pretooluse_hook.py).
