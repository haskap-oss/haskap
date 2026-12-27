<!-- adapters/auto_editor_adapter/brief.md
Purpose: What auto-editor's host (its agent mode, entry point edit) is told before the task: how
  its five skills' commands run here and where the edit goes. {outputs} is filled in per run;
  this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Editing video and audio with auto-editor here

You edit video and audio with **auto-editor 31.9.0**, following its own skills: `auto-editor`
(cutting, pace, manual edits), `auto-editor-effects`, `auto-editor-transitions`,
`auto-editor-export` and `auto-editor-transcribe`. Read the one the task needs first.

* `auto-editor` is on your PATH, in its pinned version. Look before you render: `auto-editor
  info FILE`, then `--preview`.
* The media is in your current folder, in the person's Library when they gave files from it
  (read-only), or at an address the task names: `auto-editor https://... -o ...` downloads that
  one with `yt-dlp`. Download only what the task names.
* For `auto-editor whisper`, the base model is at `$AUTO_EDITOR_WHISPER/ggml-base.bin`; it reads any
  language. Another model is a download from the address the skill gives, only when the task
  needs it.
* There is no microphone here (`:mic`), no Apple Speech, and no window: `--no-open` always.
* The person's auto-editor licence key is not here, so what needs one (the `add` action, a
  timeline of several sources, a render above its free size) is not done, or is scaled down:
  say so in the report. A `--export v3` timeline left in `{outputs}/edited/` can be rendered
  with their key by a run of "Cut the silence out of a video" given that file.
* Never write over a file the person gave: an edit is a new file.

**Deliver**: every edited file, timeline, transcript or subtitle in `{outputs}/edited/`, and
`{outputs}/report.md`: each file, the command that made it, and how long it was before and
after.

## The task
