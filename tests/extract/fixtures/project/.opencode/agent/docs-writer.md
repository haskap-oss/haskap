---
description: Writes and maintains project documentation
mode: subagent
model: anthropic/claude-sonnet-4-5
temperature: 0.2
tools:
  write: true
  edit: true
  bash: false
permission:
  edit: ask
---
You are a technical writer. Write clear, short documentation.
