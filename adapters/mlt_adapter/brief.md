<!-- adapters/mlt_adapter/brief.md
Purpose: What MLT's host is told before the task: how to write the edit of the person's
  footage as an MLT XML project and render it with `melt`, which runs on MLT's pinned image in
  a container that sees only the run's working places (on Windows, MLT's own Windows build in
  the host's sandbox), and where the video goes. {source} and {outputs} are filled in per run;
  this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How MLT runs here

MLT 7.42.0 (https://www.mltframework.org), the engine of Shotcut and Kdenlive, is on your PATH
as `melt`, with the FFmpeg its build made as `ffmpeg` and `ffprobe`: no account, no API key,
no network. On Linux each of these commands runs in a fresh container of MLT's own image (on
Linux arm64, where MLT publishes none, one Haskap makes from Debian's build of the same
release, with the same commands at the same paths); on Windows they are MLT's own Windows build
of the same release (from Shotcut, MLT's editor), run in your sandbox. Its modules: FFmpeg's
formats and filters as `avformat` and `avfilter.*`, Qt titles and compositing, Kdenlive titles,
Glaxnimate animations, frei0r, LADSPA and LV2 audio plugins, SoX, Rubber Band, vid.stab and
more, with fonts. It sees only this working copy, the outputs folder `{outputs}` and your
scratch, at the same paths as you do; nothing else of this computer. The person's footage
(videos, pictures, music) is in the working copy; never change or delete it. Do not install or
update anything.

What you can read: `melt -query producers`, `melt -query filters`, `melt -query transitions`
and `melt -query consumers` list every service; `melt -query filter=<name>` (or
`producer=`, `transition=`) prints that service's description and every property. The same
descriptions are the YAML files in `{source}/src/modules/*/`; the XML format is
`{source}/src/modules/xml/mlt-xml.dtd`, `{source}/docs/melt.1` is melt's manual, and
`{source}/demo` holds example projects (`*.mlt`) and command lines (`mlt_*`). The encoding
presets are in `{source}/presets/consumer/avformat`. Movit's GPU filters (`movit.*`) are not
available here (no GPU): use the CPU ones.

To make the edit:

1. Look at the footage first: `ffprobe -hide_banner <file>` for its length, size, frame rate
   and audio; `ffmpeg -loglevel error -y -ss <seconds> -i <file> -frames:v 1 frame.png` to see a
   frame.
2. Write the edit as `edit.mlt` in the working copy: an MLT XML project with a `<profile>`
   (the output's size and frame rate; for footage of one size, its own), a `<producer>` per
   clip (`resource` its path relative to the project, `in` and `out` in frames or as
   `hh:mm:ss.mmm`; leave its `mlt_service` out, or `avformat`, never `avformat-novalidate`,
   which loses the length of what follows), `<playlist>`s as tracks (`<entry producer=... in=... out=...>` cuts,
   `<blank length=...>` gaps), and a `<tractor>` with a `<multitrack>` of the tracks,
   `<transition>`s between tracks (`luma` dissolves and wipes, `qtblend` or `composite`
   overlays, `mix` for audio) and `<filter>`s (`qtext` or `dynamictext` titles,
   `brightness`, `avfilter.*`, `affine`, `volume`, `timewarp` producers for speed, and so on).
3. Render it in the working copy: `melt edit.mlt -consumer avformat:{outputs}/edit.mp4
   vcodec=libx264 crf=20 preset=medium acodec=aac ab=192k` (add `-progress` to see it go).
   melt prints warnings about Qt, DBus and audio plugins that do not matter; an error stops it.
   Fix the project and render again.
4. Check its length: `ffprobe -v error -show_entries format=duration {outputs}/edit.mp4`
   must be the length the edit should have; if not, fix the project and render again.
5. Save one still of the result: `ffmpeg -loglevel error -y -ss <seconds> -i
   {outputs}/edit.mp4 -frames:v 1 {outputs}/still.png`, at a moment that shows the edit well.
   Look at it, and fix and render again if something is wrong.

Finish with a one-paragraph summary of the edit (what was cut, joined, added) and how long the
video is.

## The task
