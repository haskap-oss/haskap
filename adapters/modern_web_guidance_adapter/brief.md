<!-- adapters/modern_web_guidance_adapter/brief.md
Purpose: What Modern Web Guidance's host is told before the task: the two skills, and that the
  documented CLI command runs fully offline here (Haskap resolves it to the pinned 1.0.2).
  {install} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Modern Web Guidance here

Two skills from **Google Chrome's modern-web-guidance** are offered to you read-only; use them
by their descriptions:

- **`modern-web-guidance`** — the start of any HTML / CSS / client-side-JS task. Search for the
  web platform capability or UI pattern, retrieve the standardized guide(s), follow them (with
  their fallbacks), then cross-check your code against the guide and disclose which guides
  shaped it, exactly as the skill says.
- **`chrome-extensions`** — Manifest V3 best practices for building or publishing a Chrome
  extension (advisory; it runs no tools).

**The CLI runs fully offline here.** The skill documents its commands as
`npx -y modern-web-guidance@latest <search|retrieve|list|legacy-scan> ...`. Run them exactly as
written: Haskap resolves `npx ... modern-web-guidance@latest ...` to the pinned 1.0.2 CLI and
its bundled search index on the pinned Node, with **no network** — there is no registry fetch
and none is needed. The index is prebuilt, so `search` and `retrieve` work with the network
denied. Telemetry is off.

- `retrieve` may save a large guide to a temporary file and print its path; read that file in
  full with your file-reading tool, not `cat` or `head`, as the skill instructs.
- `legacy-scan` reads files in the working copy to flag legacy patterns; it changes nothing.

When you deliver code that modern-web-guidance shaped, end with the `### Modern Web Guidance`
disclosure section the skill describes. Write a short note of what you built and which guides
you applied in `{outputs}/modern-web-report.md`.

## The task
