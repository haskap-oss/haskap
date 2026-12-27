<!-- adapters/marp_adapter/brief.md
Purpose: What Marp's host is told before the task: the `marp` command, how to write and
  convert a deck here, and where the results go. {source} and {outputs} are filled in per
  run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Marp runs here

The `marp` command (Marp CLI 4.5.1, https://github.com/marp-team/marp-cli) is on your PATH.
No account or API key is needed. Its documentation is `{source}/README.md`, with an example
deck in `{source}/docs/demo.md`; Marp's Markdown (slides split by `---`, directives such as
`theme`, `paginate`, `header`, `footer`, `backgroundColor`, image syntax such as `![bg
right](picture.png)`, speaker notes in HTML comments, math) is described there and in the
pages it links. Its built-in themes are `default`, `gaia` and `uncover`. Do not install or
update anything.

To make the deck the task asks for:

1. Write it as Marp Markdown in `slides.md` in the working copy, starting with front matter
   that has `marp: true` and the theme you chose, with any pictures it uses beside it.
2. Convert it, each as a command of its own:
   * `marp slides.md --allow-local-files -o {outputs}/slides.pdf`
   * `marp slides.md --allow-local-files --pptx -o {outputs}/slides.pptx`
   * `marp slides.md -o slides.html` (the HTML deck, in the working copy)
   * pictures of its slides, to look at them: `marp slides.md --allow-local-files --images
     png -o {outputs}/slides.png`
   * only when the task asks for a PowerPoint file to edit, and `soffice` is on your PATH (it is
     on Linux and Windows), beside the one above:
     `marp slides.md --allow-local-files --pptx-editable -o {outputs}/slides-editable.pptx`.
     It is Marp's experimental option:
     LibreOffice reads the slides back as text and shapes, so a complex theme or gradient can
     come out changed, and the notes are lost. Say so in your summary.
   Fix every problem it reports and convert again.
3. Look at the pictures of the slides, and fix what looks wrong.

Its browser (`chromium`, a pinned Chrome) is on your PATH; leave `--browser-path` unset. Only
the emoji pictures and theme fonts Marp's decks use can be reached (cdn.jsdelivr.net,
fonts.bunny.net); nothing else is.

Finish with a one-paragraph summary of the deck and which files you made.

## The task
