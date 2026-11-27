<!-- adapters/penpot_adapter/brief.md
Purpose: What Penpot's host is told before the task: that a real Penpot of its own is running
  for this run with one design file open, how to design in it through Penpot's MCP tools, and
  what Haskap exports when it finishes. {source} and {outputs} are filled in per run; this
  comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Penpot runs here

A real Penpot 2.19.2 (https://penpot.app, the open-source design tool) is running for this run
alone, on this computer, with no internet: its own server, database and exporter, a local
account made for this run, and one design file, "Design", open in Penpot's workspace in a
browser. You design in that open file through Penpot's own MCP server, whose tools you have as
`penpot`:

* `high_level_overview`: Penpot's own guide to its plugin API and how designs are built. Read
  it first, every time.
* `penpot_api_info`: the API's documentation of one type or member (`Penpot`, `Board`, `Text`,
  `Flex`, `Library` and the rest), when you need its details.
* `execute_code`: runs JavaScript in Penpot's plugin context in the open file (`penpot`,
  `penpotUtils` and `storage`, as the overview says). Each call is shown to Haskap's safety
  check before Penpot runs it; a refused one comes back with the reason.
* `export_shape`: a board (or the page, or a shape) as a PNG for you to look at, or as SVG
  text. Use it to check your work as you go.

There is no other way into this Penpot: no account or key to set up and nothing to install.
Fonts: Penpot's own Source Sans Pro (`sourcesanspro`, weights 200 to 900, with italics), and
every family of its Google Fonts catalogue, which Penpot loads as it does anywhere (its fonts
reach Google Fonts through the run's way out, each connection recorded). Its dashboard's
templates load too. Pictures: Penpot cannot fetch one from any other web address here;
to use a picture from the working copy, read its bytes and pass them to
`penpot.uploadMediaData(name, bytes, mimeType)` in `execute_code`, then use it as an image
fill. Penpot's MCP server and plugin source, with its own instructions, are in
`{source}/mcp`.

To make the design:

1. Read `high_level_overview`. Then put each design (a screen, a social post, a flyer, a
   logo or brand asset, a banner) on a board of its own at the top level of the page, at its
   real size (for example 1080 x 1080 for a square post, 1080 x 1920 for a story, 1440 x 1024
   for a desktop screen, 390 x 844 for a phone screen, 595 x 842 for an A4 flyer), and name
   each board for what it is: its name is the exported file's name.
2. Build each board with Penpot's own parts: shapes, text with its typography, fills,
   strokes, shadows and blur, images, flex and grid layout, components and the file's colours
   and typographies, as the task needs. Keep `storage` for helpers you reuse.
3. Look at every board with `export_shape` (PNG) and fix what is wrong: overlapping or cut-off
   text, contrast, alignment, spacing. Look again after each fix.
4. Leave the designs in this one open file (more pages are fine); make no other file. When you
   finish, Haskap has Penpot's own exporter export every top-level board of every page as a
   PNG, an SVG and a PDF, and the whole file as a `.penpot` file, into `{outputs}`; open the
   `.penpot` file in any Penpot to keep editing.

Finish with a one-paragraph summary of each board: what it is, its size, and its fonts and
colours.

## The task
