---
name: Haskap Pearl
description: Minimal glass workspace with local visual personalization
colors:
  primary: "#354B43"
  primary-hover: "#253C33"
  canvas: "#F3F4F3"
  panel: "#E9ECEB"
  raised: "#FBFCFB"
  ink: "#222A29"
  secondary: "#58615F"
  border: "#D6DCD9"
  dark-canvas: "#141618"
  dark-panel: "#202326"
  dark-raised: "#24272B"
  dark-ink: "#ECEFF1"
  dark-secondary: "#BEC4C9"
  dark-primary: "#D0D7DE"
  dark-border: "#464D54"
typography:
  display:
    fontFamily: '"Instrument Serif", Georgia, serif'
    fontSize: "clamp(46px, 4.9vw, 68px)"
    fontWeight: 400
    lineHeight: 1.08
    letterSpacing: "-0.025em"
  body:
    fontFamily: "Geist, system-ui, sans-serif"
    fontSize: "14px"
    lineHeight: 1.5
    letterSpacing: "-0.012em"
  wordmark:
    fontFamily: '"Instrument Serif", Georgia, serif'
    fontSize: "29px"
    fontWeight: 400
    lineHeight: 1.1
    letterSpacing: "-0.02em"
rounded:
  control: "9px"
  box: "12px"
  card: "14px"
  glass: "19px"
spacing:
  field-gap: "8px"
  advanced-row-gap: "20px"
  shell-gap: "24px"
  advanced-section-gap: "28px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "#FFFFFF"
    rounded: "{rounded.control}"
    padding: "0 15px"
    height: "38px"
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
  appearance-group:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.ink}"
    rounded: "{rounded.card}"
    padding: "0 20px"
---

# Design System: Haskap Pearl

## Overview

Haskap is a working conversation with agents. The interface keeps the current draft, recorded evidence and next decision legible, with liquid glass reserved for floating navigation and the composer. Ditto informs the restrained conversational hierarchy; Opal informs the default Geist and Instrument Serif Italic pairing. The existing Haskap symbol remains intact, and its wordmark links home.

The visual design is one cohesive implementation across the requested branches. Appearance changes are real, browser-local presentation preferences; they do not alter providers, execution, review evidence, approval or Git behavior. The actual frontend, rather than an image mockup, is the approval surface.

## Colors

The frontmatter records the committed default light and smoky graphite values from `harness/ui/index.html`. Operational running, warning and failure colors retain their own text and glyphs. They are separate from the customizable accent.

Every theme has a light and a dark palette (harness/ui/page/appearance_studio.js BUILTIN): Opal, Opal · Ocean, Graphite, Parchment, Swiss, Terminal, Paper, Poster, Blueprint and Neon, each with three to five variants (an accent, or a warmer or cooler base) made readable in both modes. Retired themes (Smoke, Midnight and the earlier palettes) move to the nearest one. Describe a theme (harness/ui/theme_maker.py) asks Haskap's model, through the model proxy, for a strict JSON theme checked against the same lists.

Custom canvas, text, accent, panel, secondary and border values remain the user's values. Panel choices tint content and glass. Background luminance selects appropriate dark or light sheen, glint, edge, depth and ambient-light treatments, so a dark custom palette does not inherit a bright white material rim from a legacy theme state. Explicit material opacity and blur remain in force. Primary-action foreground switches between light and dark ink to suit the chosen accent.

## Typography

Defaults use Geist for interface text and Instrument Serif Italic for the welcome display and wordmark. The welcome header repeats the wordmark at a quieter size (23px); operational titles retain their compact interface typography. Code and diffs keep their dedicated monospace stack.

`harness/ui/page/00_font_catalog.js` is the authoritative catalog for selectable font IDs, labels, CSS families and styles. Its fourteen choices are Geist, Instrument Serif Italic, System sans, System mono, Inter, DM Sans, Outfit, Space Grotesk, Plus Jakarta Sans, Newsreader, Source Serif 4, IBM Plex Mono, JetBrains Mono and Manrope. Downloadable faces and their license files are bundled locally in `harness/ui/assets/fonts`; system stacks use the platform's installed fonts. Selecting a font does not contact an external font service.

Body and heading faces are independently selectable. Advanced controls support text size (14–20px), line height (1.4–1.9), welcome heading size (40–80px), and compact, comfortable or spacious density. Font styles follow the catalog; Instrument Serif uses its actual italic face.

## Layout

The default desktop shell has a sidebar (246px), a flexible main pane, separation (24px) and outer inset (18px). Below the drawer breakpoint (860px), navigation uses the existing focus-managed mobile drawer. Welcome remains an editorial introduction, quiet setup sequence and editable draft suggestions; working conversation content uses a stable scrolling region.

Appearance is compact: a horizontal carousel of all twelve theme previews precedes one rounded group with Accent, Background, Text and Font rows. Advanced is collapsed by default and contains extra surface colors, typography, material controls and background effects. Fields use explicit accessible labels, separation between labels and controls (8px), advanced grid rows (20px) and section groups (28px). Reset remains outside Advanced and preserves the panel's position before the history settings.

Layout changes happen in the workspace. Hold a noninteractive part of a movable region for approximately 550ms, or press Control+Shift+Space. The regions then gently jiggle and expose grips. Pointer dragging reorders welcome introduction/setup/suggestions and run status/pipeline/tabs. The layout reflows during pointer movement. Dragging the sidebar or composer directly across the workspace changes its side or vertical position, without labeled drop zones. Entire movable regions, including their controls, can be grabbed in arrangement mode. A floating copy follows the pointer while the original position is dimmed; normal controls resume after Done. Stable root pointer capture survives reordering, and cancellation removes the copy and restores the saved layout. Arrow Up/Down on a focused region or composer grip and Arrow Left/Right on a sidebar grip provide keyboard equivalents. Done or Escape exits arrangement. There are no centralized layout-reorder lists or arrangement-mode checkboxes in Settings.

Movement beyond 8px before the hold threshold cancels activation, as do pointer release and cancellation. Inputs, textareas, selects, buttons, links, code, preformatted and editable content are excluded. Existing text selection and scrolling remain available. Pointer capture supports drag/drop without depending on native HTML button dragging. Orders and placements persist locally.

## Elevation & Depth

Default navigation and composer use transmitted surface fills with blur (24px) and saturation (1.6), directional diffuse depth and fine specular edges. Light fills differ between navigation (40%) and composer (50%); the graphite defaults use their own cool, subdued tints. Their exact material values live in the sidecar and source CSS, rather than being duplicated as portable color primitives.

A theme is a whole style (harness/ui/page/appearance_studio.js): colors for light and dark, a material, a corner style, borders, shadows, fonts, density and a background, written as CSS variables and as data-material, data-corners, data-borders and data-shadows on <html>. Opal glass is the material described above; Flat, Solid and Outlined take the glass away. Every corner in the page reads the corner variables (--r-card, --r-box, --r-ctl, --r-pill, --r-btn, --r-input, --r-side, --r-composer, --r-sheet), and a corner written as a length is min(length, --r-cap): Sharp sets them all to 0, Slight to at most 4px, Rounded keeps the radii here, Pill rounds buttons, fields, chips and the composer fully. Opal's own controls support opacity (20–95%) and blur (0–32px); Rounded supports a corner size (8–28px); desktop sidebar width is 220–340px. Reduced transparency, increased contrast, forced colors and unsupported blur use solid, legible surfaces.

Backgrounds are none by default, Home included (harness/ui/page/ambient_background.js). Aurora uses CSS ambient lights; Silk uses a transparent WebGL shader with Aurora fallback; Tide, Dot grid and Fireflies move only by transform and opacity. Each takes three colors, strength (0–60%), cycle duration (8–60 seconds) and a still option. A picture of the person's own is kept in IndexedDB, scaled to at most 2560px and 3 MB, with dim (0–80%) and blur (0–24px); without storage there is no picture. The body renderer mounts once. Hidden/offscreen views stop animation; reduced motion preserves a still frame, and reduced transparency (for animations) or forced colors suppresses the effect. Rendering is decorative, pointer-transparent and independent of agent activity.

## Shapes

Defaults distinguish compact controls, content boxes and floating glass using the frontmatter radii. Theme preview tiles use gently curved corners (10px); the Appearance group uses the content-card radius. Direct manipulation grips are small six-dot SVG controls and remain hidden outside arrangement. Arrangement uses a restrained alternate rotation (−0.2 to 0.2 degrees); reduced motion replaces movement with outlines.

## Components

**Visual style.** The scrollable preview carousel applies every named theme directly, without a duplicate Theme dropdown. Accent, Background and Text pair native color pickers with validated six-digit hex fields. Invalid input stays visible with an inline recovery message and does not enter CSS. The Font dropdown uses the authoritative catalog.

**Advanced.** Surface colors, heading face, reading scale, density, glass and optional ambient effects remain functional controls behind one disclosure. They apply immediately and save in this browser. Reset removes appearance and backdrop overrides, restores the original design and retains the surrounding page order.

**Workspace arrangement.** Long-press and the keyboard shortcut enter one explicit arrangement state. Grips retain focus after keyboard moves. Pointer cancellation keeps the previous saved order; no drop-zone overlays are used. Done and Escape leave the workspace usable without arrangement controls.

**Navigation and forms.** Mobile drawer focus management, visible keyboard rings, semantic state words, existing dialogs and error states remain intact. Suggestions prepare an editable draft without submitting or replacing an existing draft. Review and approval use the application's existing contracts.

## Do's and Don'ts

- Do keep default fonts and every optional font local, with their matching license files.
- Do preserve drafts, workflow behavior, review provenance, explicit approval and the existing Haskap symbol.
- Do base material brightness on the selected canvas instead of a hidden legacy theme setting.
- Do expose direct manipulation only in arrangement, with keyboard equivalents and reduced-motion treatment.
- Don't restore separate palette-mode controls or centralized layout-reorder settings lists.
- Don't treat a theme, background effect or layout preference as a backend permission or an approval action.

Workspace corner controls open visibility menus in arrangement mode; dragging from them still reorders. Eight allowlisted regions can be hidden locally without removing their DOM or drafts. A persistent header control lists hidden regions and restores one or all; it stays outside hideable surfaces. Hiding an open mobile sidebar closes its existing drawer first. Escape closes the visibility menu before leaving arrangement. Hidden regions use display:none and their controls leave the accessibility tree.
