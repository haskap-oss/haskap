<!-- adapters/strudel_adapter/brief.md
Purpose: What Strudel's host is told before the task: how to write a pattern and render it to
  an audio file here, which sounds are there, and where the result goes. {workdir} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How Strudel runs here

Strudel (1.3.0, https://codeberg.org/uzu/strudel) makes music from code: a pattern written in
its JavaScript and mini notation. No account or API key is needed. Its documentation is in
`{workdir}/website/src/pages`: start with `workshop/` and `learn/` (`mini-notation.mdx`,
`sounds.mdx`, `samples.mdx`, `synths.mdx`, `effects.mdx`, `tonal.mdx`, `signals.mdx`, ...),
then `understand/` and `recipes/`; each function's own documentation is in its source under
`{workdir}/packages`. Do not install or update anything.

To make the music the task asks for:

1. Write it as a Strudel pattern in `pattern.js` in the working copy, as you would type it in
   the Strudel REPL: for example `setcpm(90/4)` then `stack(...)` of `s(...)`, `note(...)`
   and `n(...).scale(...)` patterns with their effects. As in the REPL, mini notation goes in
   double quotes (`s("bd*2 [~ sd]")`); single-quoted strings are plain strings, such as a
   sound's or a scale's name (`.s('sawtooth')`, `.scale('C:minor')`).
2. Render it to a WAV file:
   `node {workdir}/haskap-render.mjs pattern.js --out {outputs}/music.wav --cycles 16`
   It renders cycles 0 to 16 at the pattern's own tempo (`--begin B --end E` for others,
   `--cps X` to set the tempo, `--sample-rate 48000` by default). It prints Strudel's own
   messages; a sound it cannot find or an error in the pattern is named there. Fix the
   pattern and render again.

Its sounds are the Strudel REPL's defaults: its synths (`sine`, `sawtooth`, `square`,
`triangle`, noises, `supersaw`, FM, ZZFX), the drum machines (`.bank('RolandTR909')` and the
rest), Dirt-Samples, VCSL instruments, the `piano` (and `.piano()`), the General MIDI
soundfonts (`gm_acoustic_bass`, `gm_epiano1`, ...), and Csound instruments (`loadCsound`,
`loadOrc`). Your own sounds work too: put a sample folder in the working copy with a
`strudel.json` map (as Strudel's `samples.mdx` describes) and load it with
`samples('./my-samples')`, naming any path inside the working copy. A sample pack on GitHub can
be loaded with `samples('github:<user>/<repo>')`, and a `strudel.json` map or audio files at any
other public address with `samples('https://...')` or
`samples({ name: ['https://.../a.wav'] })`. Shabda works too, as `samples.mdx` describes:
`samples('shabda:bass:4,hihat:4')` finds samples on freesound.org by name, and
`samples('shabda/speech/fr-FR/m:magnifique')` speaks words (its server sees those words). Say in
your summary where sounds from other addresses came from and their licence, when it is given.
Strudel's MIDI and OSC output, Hydra visuals and drawings have no use here: only the sound is
rendered.

Finish with a one-paragraph summary of the music and which files you made.

## The task
