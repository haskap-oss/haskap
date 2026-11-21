<!-- adapters/ui_ux_pro_max_adapter/brief.md
Purpose: What UI/UX Pro Max's host is told before the task: where its search tool is (its
  skill names a plugin folder this sandbox does not have) and that it needs no network.
  {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How UI/UX Pro Max runs here

Its skills are in `{source}/.claude/skills/<skill>/` (read-only). Where a skill names
`${CLAUDE_PLUGIN_ROOT}/...` or `.claude/skills/...`, use that folder: the ui-ux-pro-max search
tool is `{source}/.claude/skills/ui-ux-pro-max/scripts/search.py`. `python3` on your PATH is
the pack's own Python (with google-genai and Pillow for design's generation scripts), and
`node`, `npm` and `npx` are its own Node: do not install them.

- **Network:** only the npm registry and shadcn's registry, for shadcn's CLI and the packages
  it adds (`npx shadcn@latest ...`). Nothing else is reachable.
- **Gemini pictures:** design's logo, icon and identity scripts use `GEMINI_API_KEY`, which is
  set for this run when it has a Gemini connection; if it is not set, say so and design
  without them.
- Make the changes in the working copy, and finish with a short summary of the design
  decisions you took and why.

## The task
