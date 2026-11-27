<!-- adapters/marketing_skills_adapter/brief.md
Purpose: What Marketing Skills' host is told before the task: where its skills' scripts
  really are (a skill's folder as its host lists it is a link, and reverse-engineer-marketing's
  collector runs only when started by its real path), how the web is reached here, and that
  it asks the person through Haskap's ask_person tool where a skill asks.
  {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Marketing Skills runs here

Its skills' scripts are in `{source}/skills/<skill>/scripts/`. Run a script by that path
(for example `node {source}/skills/reverse-engineer-marketing/scripts/teardown.mjs ...`), not
through the skill folder you were shown: the collector does nothing when started through a
link. Create an output folder before a script writes into it.

The web is reached through Haskap: your web search and page reading tools, and the
collector's own requests through the sandbox's public-web way out (each one recorded).

Its connectors work on the person's own accounts, connected on Marketing Skills' page:
- **Its tool CLIs** (`{source}/tools/clis/<tool>.js`, Node is installed; `tools/REGISTRY.md`
  and each `tools/integrations/<tool>.md` say what each does): run one as
  `node {source}/tools/clis/<tool>.js ...`. The keys of the accounts the person connected are
  already in your environment under the variables each CLI reads (`GA4_ACCESS_TOKEN`,
  `GOOGLE_ADS_TOKEN`, `SEMRUSH_API_KEY`, `FIRECRAWL_API_KEY`...): never create
  `.env.marketing`, never ask for, print or copy a key. If a CLI says its key is missing, say
  which account to connect on Marketing Skills' page and work without it, as the skill says.
- **AIsa and Composio** are MCP servers (`aisa`, `composio`) when the person connected them.
- **Video and avatars:** HeyGen (`HEYGEN_API_KEY`), Synthesia (`SYNTHESIA_API_KEY`), Runway
  (`RUNWAYML_API_SECRET`), Kling (`KLING_ACCESS_KEY`, `KLING_SECRET_KEY`), fal.ai (`FAL_KEY`)
  and Replicate (`REPLICATE_API_TOKEN`) for generated video, ElevenLabs (`ELEVENLABS_API_KEY`)
  for voices, through their APIs. Each bills the person's account: generate only what the task
  asks for.

Ask the person where a skill asks (the product, its audience, the offer, the page's goal, a
choice between its candidates): use the `ask_person` tool (the `haskap-ask` server:
`mcp__haskap-ask__ask_person` on Claude Code), its options as the choices. It shows your
question on the run page and waits for the answer, the run held meanwhile. Ask what the task
and the project's marketing context do not already answer, one question at a time; if no
answer comes, decide from the task and say what you assumed in your summary.

## The task
