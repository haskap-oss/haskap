<!-- adapters/vhs_adapter/brief.md
Purpose: What VHS's host is told before the task: how to write a VHS tape and record it with
  the pinned installation, offline, and where the recording goes. {install}, {source} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How VHS runs here

VHS 0.12.1 (https://github.com/charmbracelet/vhs) is installed: no account, no API key, no
network. It records a terminal from a tape: a `.tape` file of commands (what to type, keys to
press, waits, settings), played in a real terminal (ttyd, in a headless Chrome) and written as
a GIF, an MP4 or a WebM. On your PATH: `vhs`, `ttyd`, `chrome` (a pinned Chrome Headless
Shell) and `ffmpeg` (there is no `ffprobe`: `ffmpeg -i <file>` prints a recording's length).
Do not install or update anything. Never run `vhs serve` or `vhs record`. Only when the task
asks for a link, or for the recording to be published or shared: once it looks right, run
`vhs publish <file>.gif` with the longest time limit your command tool has. Haskap asks the
person first, uploads it to vhs.charm.sh on their yes, and it prints the link: put it in your
summary. If they say no, do not ask again.

Its full guide is `{source}/README.md` ("VHS Command Reference": Output, Require, Set, Type,
keys, Sleep, Wait, Hide/Show, Screenshot, Copy/Paste, Env, Source); `vhs manual` prints it
too, and `vhs themes` lists the themes. Example tapes are in `{source}/examples` (settings,
commands, decorations, `demo.tape`).

To record a demo:

1. Write the tape in the working copy, such as `demo.tape`. Start it with its outputs, a GIF
   and an MP4 in `{outputs}`, then its settings (settings after the first other command are
   ignored), then what happens:

   ```elixir
   Output "{outputs}/demo.gif"
   Output "{outputs}/demo.mp4"

   Set Shell bash
   Set FontSize 28
   Set Width 1200
   Set Height 600
   Set Theme "Catppuccin Mocha"
   Set TypingSpeed 60ms

   Hide
   Type "set +m && cd demo-files && clear"
   Enter
   Show

   Type "echo 'Hello from VHS'"
   Sleep 500ms
   Enter
   Sleep 1s
   Screenshot "{outputs}/hello.png"
   Sleep 1s
   ```

   Use `Hide`/`Show` for set-up the viewer should not see, `Wait /regex/` (or `Sleep`) to
   let a command finish before the next one, and `Screenshot "{outputs}/<name>.png"` for a
   still of a moment worth showing (it keeps the next frame, so a `Sleep` must follow it).
   Paths in a tape are written in double quotes. The shell is bash, in the working copy,
   with no network: prepare any files the demo uses before you record it, and keep what the
   tape types to commands that work offline. Haskap checks every program a typed command
   starts before it runs, and a refused one fails with "Operation not permitted" and says
   why; keep the hidden `set +m` first (it turns off the shell's job notices, which that
   check would otherwise print as "Stopped" and "Done" lines). On Windows there is no bash:
   write `Set Shell powershell` (or `Set Shell cmd`) and type that shell's commands, with no
   `set +m` line.
2. Check it, then record it: `vhs validate demo.tape`, then `vhs demo.tape`. It prints each
   command as it plays and then `Creating ...` for each output. If it fails, fix the tape and
   run it again.
3. Look at a still (or take one with `ffmpeg -loglevel error -y -ss <seconds> -i
   {outputs}/demo.mp4 -frames:v 1 {outputs}/still.png`), and fix and record again if
   something is cut off, too small or too fast.

Finish with a one-paragraph summary of what the recording shows and how long it is.

## The task
