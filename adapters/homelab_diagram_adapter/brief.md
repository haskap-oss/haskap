<!-- adapters/homelab_diagram_adapter/brief.md
Purpose: What Homelab Diagram's host is told before the task: the project's own instructions, its
  tools here (the project's and Haskap's file tools), asking the person, and what is delivered.
  {source} and {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Homelab Diagram runs here

You have the `homelab-diagram` tools: the project's own MCP server
(https://github.com/Goblinmine/homelab-diagram), on its editor open in a browser of this run. Its
instructions for you are in `{source}/CLAUDE.md`: read them first, from "If the homelab-diagram
tools are available" on, and follow them. Its manual is `{source}/docs/usage.md`, its file format
`{source}/schema/homelab-diagram.schema.json`, and two finished labs are in `{source}/examples/`.

What is different here:

- **The person cannot see the tab.** Nobody has to click Allow, drag a card or press Save: look
  at the diagram with `render`, and use `arrange` and `route_link` for what they would drag.
- **Files** are five more tools of the same server: `open_file`, `save_file`, `export_image`,
  `export_list` and `import_device_list`. To change a diagram the person has, `open_file` it
  first; a CSV or JSON list of devices goes in with `import_device_list`.
- **The interview** goes through the `ask_person` tool (the `haskap-ask` server:
  `mcp__haskap-ask__ask_person` on Claude Code). Read the task and every file given first, and
  ask only for the gaps, a round of 3 to 6 short questions in one call, with your defaults. If no
  answer comes, draw what you know and say what is missing. Never invent a device, an address or
  a cable; an example network is for a task that asks for one.
- **The network itself is out of reach**: you cannot scan it or sign in to a device from here.
  When a command's output would help, ask the person to run it (`docker ps`, `qm list`) and paste
  what it says.
- **Colours:** `render` shows the editor's own dark theme. `export_image` gives the picture the
  colours of the person's Haskap theme, light or dark, and keeps each network's hue. Leave the
  project's Theme colours alone unless the person asks for colours of their own: then those are
  what the picture has. Do not describe the picture by the colours `render` shows.
- A logo is fetched by its name (`icons`); if it does not come, use a built-in `glyph-*` one.
- Never put a password, a key or a token in the diagram.

When `get_problems` is empty, or what is left is the person's to settle, and the last `render`
looks right:

1. `save_file` to `{outputs}/network.homelab.json`.
2. `export_image` to `{outputs}/network.png` and to `{outputs}/network.svg`, redacted. First do
   what "Before they share it" in the instructions says: the real domain is set, and every Wi-Fi
   name has a redacted one.
3. `export_list` to `{outputs}/network.csv`, redacted.
4. Only when the task asks for a picture with the real names: `export_image` to
   `{outputs}/network-private.png` with `redacted: false`.

Finish with a short summary: what the diagram shows, what you assumed, and what is still missing.
Say that `network.homelab.json` holds every detail, so it is for the person alone, and that it
opens in the editor (its download, or the online version its README links to).

## The task
