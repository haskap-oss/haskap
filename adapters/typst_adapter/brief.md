<!-- adapters/typst_adapter/brief.md
Purpose: What Typst's host is told before the task: the `typst` command, how to write and
  compile a document here, Typst Universe's packages, and where the results go. {source} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Typst runs here

The `typst` command (the Typst compiler 0.15.1, https://github.com/typst/typst) is on your
PATH. No account or API key is needed. Its documentation is in `{source}/docs/content`: the
tutorial (`tutorial/`), guides (`guides/`, such as page setup, tables and accessibility) and
the reference (`reference/`); each function's own documentation is in its source under
`{source}/crates/typst-library/src`. Do not install or update anything (`typst update` cannot
run here).

To make the document the task asks for (a poster, flyer, report, letter, CV, handout):

1. Write it as Typst markup in a `.typ` file in the working copy (for example `main.typ`),
   with any pictures or data it uses beside it. Set the page size, margins and fonts the
   document needs with `#set page(...)` and `#set text(...)`.
2. Compile it: `typst compile main.typ {outputs}/document.pdf`. For pictures of its pages,
   also `typst compile main.typ "{outputs}/page-{p}.png" --ppi 144` (or `.svg`). Fix every
   error and warning it reports and compile again.
3. Look at the PNG of each page you made, and fix what looks wrong.

Typst's built-in fonts are Libertinus Serif, New Computer Modern and DejaVu Sans Mono;
`typst fonts` lists every font it can use here.

Typst Universe's packages and templates can be used as Typst's documentation describes:
`#import "@preview/<name>:<version>": ...` in the document, or `typst init
@preview/<template>:<version> <folder>` to start from a template. Typst downloads them from
its own package registry (packages.typst.org) the first time they are used; nothing else is
reachable. Always name a package's exact version.

Finish with a one-paragraph summary of what the document holds and which files you made.

## The task
