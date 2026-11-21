# Haskap
<!-- impeccable:product-schema 1 -->

## Platform
web

## Product Purpose
From a conversation to a reviewed repository change, on the user's computer.

## Capabilities and Constraints
The existing application implements planning, sandboxed agent runs, independent review, provider connections, settings, projects and explicit Git approval controls. The redesign preserves these contracts. Visual preferences affect presentation only; they do not change execution, provider settings, review evidence, approval decisions or Git permissions.

## Confirmed Scope
One cohesive minimal glass UI is carried across three requested branches. The user requested the actual working interface, Ditto-inspired restraint, and Opal's default typography pairing. Image mockups and competing visual directions are outside the confirmed scope. The user must approve the real UI preview before any push; no push occurs as part of preview work.

## Brand Commitments
Retain Haskap's existing symbol. Default to locally bundled Geist interface text and Instrument Serif Italic for the wordmark and editorial welcome. The wordmark navigates home while preserving the existing draft behavior. Graphite material supports dark appearances; light defaults remain cool and mineral. Working content and semantic statuses stay legible.

## Local Appearance Preferences
Settings → Voice and look shows every theme as a tile drawn in its own style. A theme is a whole style: light and dark colors, material, corners, borders, shadows, fonts, density and background. Every theme has a real light and a real dark mode. Opal (Pearl by day, Smoke by night) and Opal · Ocean are the glass themes, beside Graphite, Parchment, Swiss, Terminal, Paper, Poster, Blueprint and Neon; the dots under a tile are its variants. A theme Haskap no longer offers moves to the nearest one; saved themes keep working. The authoritative fourteen-choice font catalog is harness/ui/page/00_font_catalog.js, with bundled font files and licenses or explicit system stacks.

Create a theme opens a pop-up (harness/ui/page/theme_wizard.js) of six pages with Back and Next inside it, a step list and a live preview of a small Haskap: start from a style, colors (light and dark, with readability warnings), shape, type, background, name and save. Describe a theme has Haskap's own model make one from a description, opening these pages filled in. The person's own themes can be edited in the same pop-up, duplicated or deleted. Change background picks none, an animation or a picture. Preferences save locally in this browser; reset restores source defaults and keeps the person's themes.

Workspace layout is edited directly: hold a noninteractive region for about 550ms or press Control+Shift+Space, then drag a grip or an empty part of a region, or use arrow keys. The workspace reflows during dragging without labeled targets. Done/Escape exits. Welcome and run section orders, sidebar side and composer position persist. Settings has no centralized reorder lists. Text input, selection and scrolling remain available; reduced motion disables jiggle and reduced transparency/forced colors suppress ambient effects.

## Evidence and Preview
The source is the user-provided Haskap-Mac.zip and the repository checkout. Reference research verified tryditto.com and opal.fashion. scripts/ui_preview.py assembles the actual production frontend with fictional in-memory records: it does not execute agents, connect accounts, call models or change repositories. The working pipeline and read-only review fixtures demonstrate real UI surfaces, with their evidence explicitly synthetic. Offline exports namespace storage to isolate preview preferences. Backend and VM execution remain separate from frontend verification.

Arrangement corner menus let users hide individual presentation regions (welcome sections, run sections, sidebar and composer). Visibility saves locally and restores from Hidden sections in the always-visible header. Hiding preserves data and drafts, never cancels execution or changes approval state.
