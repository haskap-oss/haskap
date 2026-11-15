<!-- adapters/excalidraw_cli_adapter/brief.md
Purpose: What the Excalidraw CLI's host is told before the task: the `excalidraw` command, how
  to make an editable diagram offline, and where it goes. {install}, {source} and {outputs}
  are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How the Excalidraw CLI runs here

The `excalidraw` command (Excalidraw's own CLI, https://github.com/excalidraw/cli) is on your
PATH, offline: no account, no API key, no network. Its documentation is in `{source}/docs`
(read `mermaid.md`, `rendering.md` and `scripting.md`). Do not install or update anything.

To make an editable diagram:

1. Write the diagram as Mermaid (flowchart, sequence, class, ER, state, Gantt, quadrant or
   timeline) in a `.mmd` file in the working copy.
2. Convert it to an editable Excalidraw scene: `excalidraw mermaid diagram.mmd --out
   {outputs}/diagram.excalidraw`.
3. Render it: `excalidraw render {outputs}/diagram.excalidraw --out {outputs}/diagram.svg`
   and again with `--out {outputs}/diagram.png`; add `--fonts-url {install}/excalidraw-fonts/`
   to each render (Excalidraw's own fonts, Chinese, Japanese and Korean included, from the
   installation: nothing is fetched).

Its browser (`chromium`, a pinned Chrome) is on your PATH; leave `--browser-path` unset.
Finish with a one-paragraph summary of what the diagram shows.

## The task
