# adapters/claude_code_adapter/__init__.py
# Purpose: The adapter for Claude Code, Anthropic's coding agent, run as itself: its official
#   pinned binary (proprietary, so pinned by its hash rather than copied into catalog_upstream/), its own
#   tools, every shell command checked by Haskap through its PreToolUse hook
#   (adapters/_shared/injail/pretooluse_hook.py).
