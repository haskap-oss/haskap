<!-- adapters/ui_ux_pro_max_adapter/brief.md
Purpose: What UI/UX Pro Max's host is told before the task: where its search tool is (its
  skill names a plugin folder this sandbox does not have) and that it needs no network.
  {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How UI/UX Pro Max runs here

Use its `ui-ux-pro-max` skill. Its search tool is at
`{source}/.claude/skills/ui-ux-pro-max/scripts/search.py` (read-only); run it with
`python3`, as its skill describes, wherever it names `${CLAUDE_PLUGIN_ROOT}/...`. It reads only
its own data files and needs no network and no package. Make the changes in the working copy,
and finish with a short summary of the design decisions you took and why.

## The task
