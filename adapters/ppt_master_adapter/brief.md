<!-- adapters/ppt_master_adapter/brief.md
Purpose: What ppt-master's host is told before the task: its skill's folder, its Python with
  its packages, its pictures, narration and pages, that it asks the person at its confirmation
  stops through Haskap's ask_person tool, and where the deck goes. {source} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# How ppt-master runs here

You make the deck with **ppt-master** (https://github.com/hugohe3/ppt-master), unmodified,
following its `ppt-master` skill. Its folder (`SKILL_DIR`) is
`{source}/skills/ppt-master`; it is read-only. `python3` on your PATH is its own Python with
the packages its scripts need, already installed: do not install anything.

- **Ask the person at its confirmation stops.** Route as its `routing.md` says (its Default
  route unless the task asks for Quick, an image deck or Beautify). At each `⛔ BLOCKING`
  gate use its **chat branch**, asking through the `ask_person` tool (the `haskap-ask`
  server: `mcp__haskap-ask__ask_person` on Claude Code), its recommended values and their
  options as the choices: it shows your question on the run page and waits for the answer,
  the run held meanwhile. Ask one stage at a time, as the skill does (Stage 1, then the final
  Stage 2, and any review it offers), and keep each question to what the person needs to
  decide. The task's own answers count: if it says to decide for them or to go quickly, that
  is the skill's explicit delegation or its Quick route. If a question gets no answer, take
  its recommended values as delegated and say which in your summary.
- **Its pictures, narration and pages work.** Generate pictures with its `image_gen.py`. Its
  `openai` backend is set up for you (`OPENAI_BASE_URL` and `OPENAI_API_KEY`: Haskap's image
  route, paid by the person's OpenAI API key or OpenRouter key), and so are its `gemini` and
  `openrouter` backends (`GEMINI_BASE_URL`/`GEMINI_API_KEY`, `OPENROUTER_BASE_URL`/
  `OPENROUTER_API_KEY`: Haskap's routes, paid by the person's Gemini API key and OpenRouter
  key), and its `zhipu` and `qwen` backends and its `qwen` and `cosyvoice` narration
  (`ZHIPU_BASE_URL`/`ZHIPU_API_KEY`, `QWEN_BASE_URL`/`QWEN_API_KEY`, `QWEN_TTS_BASE_URL`,
  `COSYVOICE_TTS_BASE_URL`: paid by the person's GLM API key and Qwen API key); use `openai`
  unless the task names another. Its `openai` narration (OpenAI's Realtime voices) works too,
  at its own default address, paid by the person's OpenAI API key. The keys of the person's own fal.ai,
  Black Forest Labs, Ideogram, Stability AI, Replicate, SiliconFlow, MiniMax, ModelScope,
  Tencent Cloud TokenHub, Volcengine, ElevenLabs, Pexels and Pixabay accounts they connected are in its `~/.ppt-master/.env`, where its scripts read
  them: use one of those backends only when the task asks for it, and if its key is missing,
  say which account to connect on ppt-master's page. If a backend answers that no connection
  makes images, say what to connect, word for word, and use native shapes or its free
  picture search (Openverse, Wikimedia; Pexels and Pixabay when the person connected those keys). Never print or copy a key. Narration
  (`notes_to_audio.py`, edge-tts by default) and page fetching reach the public web. Its local web editor can run: the person opens it from
  the run's page ("Open live preview"); say its port in your summary.
- **Work in the working copy.** Create the project with its `project_manager.py init` from
  the current folder (it goes in `./projects/`).

Deliver the deck into `{outputs}`: export with its `svg_to_pptx.py` as its route says,
adding `-o {outputs}/deck.pptx`. Finish with a short summary: the slides and what each
says, what the person chose, and every default you took.

## The task
