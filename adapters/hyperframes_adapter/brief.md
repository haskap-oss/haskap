<!-- adapters/hyperframes_adapter/brief.md
Purpose: What HyperFrames's host is told before the task: how to write a HyperFrames composition
  with the pinned installation and render it with HyperFrames's own CLI in the pinned Chrome,
  what its skills reach (the public web, HeyGen and Figma on the person's accounts), and where
  the video goes. {install}, {source} and {outputs} are filled in per run; this
  comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How HyperFrames runs here

HyperFrames 0.9.85 (https://hyperframes.heygen.com) is installed, with all of its skills. A
video is an HTML page (a composition) whose elements carry `data-start` and `data-duration` and
are animated with a paused GSAP timeline; `hyperframes render` seeks the page to each frame in
Chrome and has FFmpeg encode them. Do not install or update anything: never run npm or npx (a
skill's `npx hyperframes <command>` is `hyperframes <command>` here) and never `upgrade`. Its
guides are in `{source}/skills/hyperframes/SKILL.md` and `{source}/skills/hyperframes/references/`
(start with `format.md`), the commands in `{source}/skills/hyperframes-cli/SKILL.md`, its house
style for launch videos in `{source}/.claude/skills/`, and its registry's pinned copy in
`{source}/registry/`. On your PATH: `node`, `hyperframes`, `ffmpeg`, `ffprobe` and `chromium` (a
pinned Chrome Headless Shell).

The public web is reachable (each connection recorded): `capture` a page the task names,
`add` from its public registry, logos and public footage, as its skills say. HeyGen (media-use's
catalog, voices, images and generated video, `cloud` renders and `share`) works when the person
connected their HeyGen account: `HEYGEN_API_KEY` is then set and `hyperframes auth status` says
so; never run `auth login` or ask for a key, and without it use what needs no account and say
what was left out. Figma's MCP server is one of your tools when the person connected Figma. The
server `hyperframes-hosted` is among them when they signed in to HeyGen's hosted HyperFrames
(`{source}/docs/guides/mcp.mdx`): it makes, revises and renders a video on HeyGen's computers, in
their account and on their credits. Use it only when the task asks for the hosted HyperFrames or
for a render at HeyGen; make every other video here. When it gives a finished video's link, fetch
it to `{outputs}/video.mp4` and keep its composition's id in your summary. A
render itself uses no web fonts, scripts or pictures from the web: `gsap` is provided by the
renderer when the page names its usual script address
(`https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js`), and a font is a system font or a
file in the project. Do not send its usage note (`hyperframes events`): its usage reports are
off here.

Before any `hyperframes` command, in the same shell command, set the three pinned programs:

```sh
export HYPERFRAMES_BROWSER_PATH=$(command -v chromium) HYPERFRAMES_FFMPEG_PATH=$(command -v ffmpeg) HYPERFRAMES_FFPROBE_PATH=$(command -v ffprobe)
```

To make a video:

1. Make a project folder `video` in the working copy. Write `video/index.html`: the root
   element with `data-composition-id="main"`, `data-start="0"`, `data-duration` (seconds),
   `data-width` and `data-height` (1920 and 1080, unless the task asks for another size), the
   scenes and their elements with `data-start` and `data-duration`, and a script that registers
   a paused GSAP timeline in `window.__timelines["main"]`. Pictures, clips and sound the task
   gives go in the folder and are referred to by relative paths.
2. In `video`, run `hyperframes lint` and then `hyperframes check --json`, and fix every
   error they report.
3. Run `hyperframes snapshot` and look at the pictures it writes (under
   `.hyperframes/artifacts/snapshots/`): that is how you see the video. Fix what is wrong.
4. Render it in `video`: `hyperframes render --quality draft -o {outputs}/video.mp4` (while
   iterating; `--quality looks` for the final one). A short video renders in a minute or
   two: run it in the foreground. If it fails, its message says what to fix.
5. Save one still of it: `ffmpeg -loglevel error -y -ss <seconds> -i {outputs}/video.mp4
   -frames:v 1 {outputs}/still.png`, at a moment that shows it well. Look at it, and fix and
   render again if something is wrong.

Finish with a one-paragraph summary of what the video shows and how long it is.

## The task
