<!-- adapters/marketing_skills_adapter/brief.md
Purpose: What Marketing Skills' host is told before the task: where its skills' scripts
  really are (a skill's folder as its host lists it is a link, and reverse-engineer-marketing's
  collector runs only when started by its real path), and how the web is reached here.
  {source} is filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Marketing Skills runs here

Its skills' scripts are in `{source}/skills/<skill>/scripts/`. Run a script by that path
(for example `node {source}/skills/reverse-engineer-marketing/scripts/teardown.mjs ...`), not
through the skill folder you were shown: the collector does nothing when started through a
link. Create an output folder before a script writes into it.

The web is reached through Haskap: your web search and page reading tools, and the
collector's own requests through the sandbox's public-web way out (each one recorded). Every
connector that needs an account (ads platforms, analytics, SEO data providers, Firecrawl) is
unavailable: work without it, as each skill says.

## The task
