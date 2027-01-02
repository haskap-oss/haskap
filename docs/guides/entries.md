# Catalog entries

A catalog entry is a popular open-source AI project that Haskap runs **unmodified**, through
an adapter written and tested ahead of time. The project does the work; Haskap gives it the
same controls as every other entry: a sandbox, your connections and limits, a check before
every command, checks on what it produced, your approval, and credit to the project.

`harness entries list` lists the 115 catalog entries in `adapters/index.yaml`; every
adapter folder is one of them, or a vendor program one needs (`tests/entries/
test_manifest_and_registry.py` checks no other is kept). The catalog puts each one on the shelf
(and group) its manifest names; within a group the cards are ordered by their GitHub stars, most first
(`config/entry-stars.json`), `adapters/index.yaml`'s order only where stars are not known.


| Entry | What it does | Licence | Listed |
|---|---|---|---|
| [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) v2.4.6 | A small coding agent: makes the change a task asks for (here, in a container or in your Modal account), alone or with you in its terminal, runs SWE-bench and ProgramBench on Haskap's container daemon, and shows its trajectories in its inspector | MIT (ttyd MIT, jless MIT, run unmodified) | Yes |
| [OpenHands](https://github.com/OpenHands/software-agent-sdk) SDK v1.62.0 | OpenHands' coding agent (its SDK's default agent: terminal, file editor, task tracker): makes the change a task asks for; each command checked by its own PreToolUse hook | MIT | Yes |
| [goose](https://github.com/aaif-goose/goose) v1.59.1 | Block's open-source coding agent, headless with its developer tools: makes the change a task asks for; every program it starts checked at the kernel | Apache-2.0 | Yes (Linux x86-64 and arm64) |
| [jcode](https://github.com/1jehuang/jcode) v1.11.7 | A coding agent built to run many at once: makes the change a task asks for, headless, and can start a team of its own agents for parts of it, all in one light process; every program it starts checked at the kernel | MIT | Yes (Linux x86-64 and arm64) |
| [pr-agent](https://github.com/The-PR-Agent/pr-agent) v0.50.0 | Review this change, describe it, suggest improvements to it, or answer a question about it: PR-Agent's review or description of the working copy's change (or a diff you give), written as files; or on your GitHub pull request or issue, your GitLab merge request, or your Bitbucket, Gitea, Azure DevOps or CodeCommit pull request or Gerrit change, posting only what you say yes to; a GitHub Enterprise Server on your organisation's own certificate authority (its certificate pasted in the account, trusted beside the usual ones) | MIT | Yes |
| [Codex CLI](https://github.com/openai/codex) 0.171.0 | OpenAI's coding agent, run as itself; reads your project's AGENTS.md, and with a task's `codex: --trust-project` line (your project marked trusted) its .codex/config.toml's MCP servers, hooks (command and MCP tool hooks), how-it-works settings and agent roles through Haskap's controls; its own terminal, goals, memories and pictures on Linux (see Coding agents) | Apache-2.0 | Yes |
| [Claude Code](https://github.com/anthropics/claude-code) 2.1.332 | Anthropic's coding agent, run as itself; your project's own Claude Code settings, hooks, MCP servers (one by https off this computer through the run's way out at its host alone), CLAUDE.md and CLAUDE.local.md, agents, commands and skills (their own hooks too) given through Haskap's controls (commands and skills by their own names) | Proprietary: pinned by its binary's hash, never copied | Yes |
| [OpenCode](https://github.com/anomalyco/opencode) v2.2.7 | An open-source coding agent for any provider, run as itself; also a host for skill packs; reads your project's AGENTS.md, its .opencode agents and commands (their shell blocks through Haskap's checked shell), its opencode.json's MCP servers through Haskap's checked server and its how-it-works settings, and loads its plugins, each file checked by Haskap as it loads; kept sessions, its own terminal and web page, your project's skills and formatters on Linux (see Coding agents) | MIT | Yes |
| [pi](https://github.com/earendil-works/pi) v0.85.1 | A minimal coding agent for any provider, run as itself; with a task's `pi: --approve` line your project's skills, prompt templates, system prompt files, extensions (each file checked by Haskap as it loads) and .pi/settings.json packages (installed from npm with no install script) and, on Linux, its other settings; its web search and page reading are Haskap's; kept sessions and its own terminal on Linux (see Coding agents); also an agent of Bernstein, Ralph and AI-Scientist-v3 (a task's `agent: pi` line) | MIT | Yes |
| [Gemini CLI](https://github.com/google-gemini/gemini-cli) v0.68.0 | Google's terminal coding agent, run as itself: on a Gemini API key through Gemini's own API, on every other connection its requests translated by Haskap's proxy; its web search and page reading are Haskap's, on every connection; your project's own MCP servers start through Haskap's checked server and its hooks and tool discovery and call commands run through Haskap's checked shell; on Linux its sessions are kept between runs and its own terminal opens on the run's page | Apache-2.0 | Yes |
| [Qwen Code](https://github.com/QwenLM/qwen-code) v0.27.2 | The Qwen team's terminal coding agent, run as itself through its OpenAI-compatible sign-in: forwarded on a provider that speaks Chat Completions, translated by Haskap's proxy on every other connection; its web search and page reading are Haskap's, on every connection; your project's own MCP servers (.qwen/settings.json, .mcp.json) start through Haskap's checked server; its tools.discoveryCommand and tools.callCommand run through Haskap's checked shell; on Linux its sessions and your own set-up of it are kept between runs, its own terminal and command line open on the run's page and its Web Shell in your browser | Apache-2.0 | Yes |
| [GitHub Copilot CLI](https://github.com/github/copilot-cli) v1.0.119 | GitHub's terminal coding agent, run as itself (Haskap's pinned binary of it) through its own custom-provider mode at Haskap's proxy: forwarded on a provider that speaks Chat Completions, translated on every other connection, re-hosted on the Copilot plan; offline (no sign-in or telemetry; GitHub's own MCP server on your token, once you connect GitHub), every command checked by its own PreToolUse hook; with a task's `copilot: --trust-folder` line your project's own MCP servers, started through Haskap's checked server, its hooks, run through Haskap's checked shell, its repository settings, its project language servers (each started through Haskap's checked server; off without the line) and its plugins from a marketplace (each marketplace pinned to the commit it had on first use, each plugin's hooks and servers run through Haskap's checks); with a task's `copilot: --experimental` line its extensions (your own from your Copilot folder, copied in, those you turned off kept off; a plugin's, one it writes for the run or its session, and with `copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true` your project's, as its headless run takes them), each file of their code, and code they build with `new Function` or vm, checked by Haskap as it loads (code run by `eval` is not), each in a Landlock domain of its own and never given the grant (one that asks for the grant's variable loads without it, as where it is unset) (the same in an orchestrator's sessions and Gas City's terminal, by the orchestrator's task's lines); also an agent of Bernstein and Ralph (a task's `agent: copilot` line), and of Gas City in its terminal | Non-free: GitHub Copilot CLI License, run as published, never copied | Yes (Linux) |
| [Kimi CLI](https://github.com/MoonshotAI/kimi-cli) 1.51.0 | Moonshot AI's terminal coding agent, run as itself from its own release wheel through its OpenAI-compatible provider at Haskap's proxy: forwarded on a provider that speaks Chat Completions, translated on every other connection, re-hosted on plans; telemetry and updates off, every command checked by its own PreToolUse hook, its grant kept in its own process; also an agent of Bernstein and of Gas City in its terminal (a task's `agent: kimi` line); its web interface (`kimi web`) and tracing visualizer (`kimi vis`) open from the run's page, and on Linux its own terminal does too, its sessions kept between runs, each session's worker holding the grant under Haskap's guard | Apache-2.0 | Yes (Linux) |
| [Roo Code CLI](https://github.com/RooCodeInc/Roo-Code) cli-v0.1.17 | Roo Code's agent in the terminal (its extension run headless), run as itself from its release (on Windows, which Roo Code publishes no build for, its same JavaScript on Node's Windows build with ripgrep's) through its Roo Code Router provider at Haskap's proxy: forwarded on a provider that speaks Chat Completions, translated on every other connection, re-hosted on plans; telemetry off, every command checked by Haskap's checked shell (its terminal shell), its grant kept in its own process; a project's own MCP servers start through Haskap's checked server (each program a server starts checked at exec on Linux), and its custom tools are checked by Haskap before it starts and loaded from Haskap's read-only copy, every file they load (their node_modules imports, a .ts tool's bundle) checked as it loads; kept sessions, its questions put to you and its own terminal on Linux (see Coding agents); also an agent of Ralph (a task's `agent: roo` line; with two connections, one per connection: `agent: roo, codex`) | Apache-2.0 | Yes (Linux, macOS Apple silicon, Windows x64) |
| [Aider](https://github.com/Aider-AI/aider) v0.86.2 | AI pair programming in the terminal, run as itself headless on the task, in its own terminal on Linux (its own options from `aider:` lines, its /help answering from its documentation, the pages a task names read in a pinned Chromium) or in its browser GUI; its model searches the web and reads pages with Haskap's own search and page reading; every program it starts checked at the kernel | Apache-2.0 (PyTorch BSD-3-Clause, Chrome Headless Shell BSD-3-Clause, pandoc GPL-2.0-or-later, run unmodified) | Yes |
| [Playwright Test](https://github.com/microsoft/playwright) v1.64.1 (tools pack) | Test my app in a browser: tests written and run against the app, headless or, on Linux, in a visible browser seen live on the run's page, with a report and screenshots, in Chrome and, on Linux, Firefox and WebKit (WebKit with every library it loads, so on any Linux with glibc 2.35 or newer: Ubuntu 22.04, Debian 12, Fedora 36); with Playwright's own planner, generator and healer agents, its test MCP server and its three skills (command-line browser, component tests, traces), and its UI mode in your browser | Apache-2.0 | Yes (Linux x86-64 and arm64) |
| [GPT Researcher](https://github.com/assafelovic/gpt-researcher) v3.7.0 | Researches a question on the web (through Haskap's search, each search recorded) and in the documents you give it, and writes a cited report; or answers it in a short paragraph with numbered citations (its `quick` way of working, which the Researcher agent uses); with a search engine on your own account when you name one; its agent mode has your coding agent change GPT Researcher itself in a copy, with its own development skill and tests | Apache-2.0 | Yes |
| [GPT Researcher MCP](https://github.com/assafelovic/gptr-mcp) v0.0.1 (skill pack) | Research the web with my coding agent: GPT Researcher's own MCP server (conduct_research, write_report and its sources and context) on GPT Researcher 0.17.0, its searches on your Tavily account, its models OpenAI's through Haskap's proxy | MIT (GPT Researcher Apache-2.0) | Yes (Linux) |
| [PaperQA](https://github.com/Future-House/paper-qa) v2026.08.12 | Answers a question from your papers and the web pages one search finds (through Haskap, within your run's limits), citing the passages it used | Apache-2.0 | Yes |
| [gitleaks](https://github.com/gitleaks/gitleaks) v8.30.1 | Finds leaked secrets in the working copy; secrets redacted | MIT | Yes |
| [opengrep](https://github.com/opengrep/opengrep) v1.33.1 | Matches the code against a pinned set of security rules (Python, JavaScript, TypeScript), and opengrep-rules' for the other languages where it is installed | LGPL-2.1-only, run unmodified | Yes |
| [opengrep-rules](https://github.com/opengrep/opengrep-rules) f1d2b56 (with opengrep v1.33.1) | Check my code with opengrep's community rules: about 2,000 rules for 30 languages and formats, findings as SARIF, can act as a check; once installed, the opengrep entry's runs use its rules for the languages its bundled set lacks | LGPL 2.1 with the Commons Clause · non-free (accepted before its rules are fetched) | Yes |
| [OSV-Scanner](https://github.com/google/osv-scanner) v2.7.0 | Known vulnerabilities in dependencies, from osv.dev's live database; its agent mode (audit) gives your coding agent OSV-Scanner's own MCP server (`experimental-mcp`: scan, advisory details, ignore instructions) and writes which vulnerabilities to fix first | Apache-2.0 | Yes |
| [Syft](https://github.com/anchore/syft) v1.57.2 | The working copy's packages as a software bill of materials (SPDX JSON and CycloneDX JSON), read from its lockfiles and manifests, or a container image's; converts an SBOM from your Library between formats (`convert`); attaches a signed SBOM to your registry image with your own cosign key or your key in AWS KMS, Google Cloud KMS, Azure Key Vault or HashiCorp Vault, after you say yes (`attest`); update check off, no vulnerability lookup | Apache-2.0 | Yes |
| [Trivy](https://github.com/aquasecurity/trivy) v0.76.2 | Insecure settings in Dockerfiles, Kubernetes manifests, Helm, Terraform and CloudFormation, by its built-in checks, offline; known vulnerabilities, secrets and licences in the working copy, an SBOM, a container image or a git repository, with its databases or your own Trivy server; a virtual machine's disk (from your Library or your AWS account), your Kubernetes cluster and its plugins (they share one folder for their databases, which no scan of Trivy's own and no check reads: a plugin you cannot trust could change what your other plugins report); a pin well after its March 2026 supply-chain compromise; can act as a check | Apache-2.0 | Yes |
| [lychee](https://github.com/lycheeverse/lychee) v0.24.2 | Broken links in the working copy's documents: between its own files, offline, or its web links too (public pages, within the run's web limit) | Apache-2.0 OR MIT | Yes |
| [ruff](https://github.com/astral-sh/ruff) 0.17.6 | Lint my Python: syntax errors, undefined names, unused imports and likely bugs (Ruff's defaults plus flake8-bugbear and Pylint's errors); can act as a check | MIT | Yes |
| [ShellCheck](https://github.com/koalaman/shellcheck) v0.11.0 | Lint my shell scripts: quoting, word splitting, portability and likely bugs; can act as a check | GPL-3.0-or-later, run unmodified | Yes |
| [typos](https://github.com/crate-ci/typos) v1.52.2 | Find misspellings in my code, docs and file names, from a dictionary of known ones; can act as a check | MIT OR Apache-2.0 | Yes |
| [Bandit](https://github.com/PyCQA/bandit) 1.9.4 | Check my Python for security mistakes: every Python file checked with all its plugins; can act as a check | Apache-2.0 | Yes |
| [GuardDog](https://github.com/DataDog/guarddog) v3.2.0 | Check my project's dependencies for malware: every dependency its dependency files name, downloaded from its registry, and each package the working copy holds, checked with its rules; can act as a check; its agent mode writes and tests a new detection rule for you, with its own rule-writing skill | Apache-2.0 | Yes |
| [mutmut](https://github.com/boxed/mutmut) 3.8.1 | How good are my tests? A mutation score and each mutant the tests miss, from the project's own tests run in a copy | BSD-3-Clause | Yes |
| [Pynguin](https://github.com/se2p/pynguin) 0.48.0 | Write unit tests for my Python, without a model or with the run's model assisting its search: pytest files for each module, added under tests/pynguin/ | MIT | Yes |
| [markdownlint-cli2](https://github.com/DavidAnson/markdownlint-cli2) v0.24.1 | Check my Markdown against markdownlint's rules; can act as a check | MIT (Node run unmodified) | Yes (Linux x86-64 and arm64) |
| [Vale](https://github.com/vale-cli/vale) v3.27.0 | Check the writing in my docs: Vale's rules and the Microsoft style (or Google, write-good, proselint, Readability, alex); can act as a check | MIT (Microsoft style MIT) | Yes |
| [Docling](https://github.com/docling-project/docling) v2.150.1 | Reads your documents (PDF with its layout, tables and scanned pages, Word, PowerPoint, Excel, HTML, Markdown, CSV, AsciiDoc…), web pages by URL, and audio and video, and writes each as Markdown, structured JSON or RAG chunks; it can also have your own Docling Serve server convert them, on your yes; its agent mode has your coding agent work with your documents through Docling's own MCP server and skill | MIT (its layout model Apache-2.0, TableFormer and CodeFormulaV2 CDLA-Permissive-2.0, Tesseract, RapidOCR and EasyOCR Apache-2.0, Whisper and Distil-Whisper MIT, Granite Speech Apache-2.0, Nemotron NVIDIA Open Model License / OpenMDW-1.1, Parakeet CC-BY-4.0, FFmpeg GPL-3.0-or-later) | Yes (Linux x86-64 and arm64) |
| [PDFMathTranslate](https://github.com/PDFMathTranslate/PDFMathTranslate) v1.9.11 | Translates a PDF into another language, keeping its layout, formulas and figures; its own HTTP API (entry point api: pdf2zh --flask with its Celery worker); its agent mode (agent) gives your coding agent its own MCP server (translate_pdf, with Google's translator) | AGPL-3.0 (copyleft; run unmodified, source kept beside it) | Yes |
| [D2](https://github.com/d2lang/d2) v0.9.0 | Draws diagrams written in D2 as SVG and PNG, with D2's icon library, or as you write them (`watch`) | MPL-2.0 | Yes |
| [Mermaid](https://github.com/mermaid-js/mermaid-cli) (mermaid-cli 12.2.0) | Draws diagrams written in Mermaid as SVG, PNG and PDF | MIT (Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64 and arm64) |
| [Graphviz](https://gitlab.com/graphviz/graphviz) 16.1.1 | Draws graphs written in DOT as SVG, PNG and PDF, with every Graphviz layout | EPL-2.0 (GTS LGPL-2.0-or-later) | Yes (Linux x86-64 and arm64; macOS on Apple silicon with Homebrew's libraries: `brew install libtool gts glib gettext pango cairo harfbuzz`) |
| [Spec Kit](https://github.com/github/spec-kit) v1.4.0 | Sets up your project for spec-driven development: templates, scripts and /speckit commands for any of its 43 coding-agent integrations, with its presets and extensions, and its own workflow engine run on your coding agent, its review gates asked of you; its own commands in a terminal | MIT | Yes |
| [Bernstein](https://github.com/sipyourdrink-ltd/bernstein) v3.24.1 | Its whole orchestration: a manager splits your goal into tasks, agents work on them side by side, each checked and merged; builders compete: several agents attempt the task in separate worktrees and the best is kept; its own commands and dashboard in a terminal | Apache-2.0 | Yes |
| [Gas City](https://github.com/gastownhall/gascity) v1.5.1 | Builders collaborate, Gas Town's successor: its Mayor files the task as beads, polecats work on them at once in their own worktrees, and its Refinery merges each into one change; or your own city in a terminal, with its Mayor, its commands and its dashboard | MIT (beads MIT; Dolt Apache-2.0; tmux, jq and lsof Debian 13 packages, unmodified) | Yes |
| [crewAI](https://github.com/crewAIInc/crewAI) 1.15.45 | Put a crew of agents on my task: a researcher, a reporting analyst and an editor who hand their work to each other (in order, or under crewAI's own manager, with its planner and memory on request) write a sourced text from the web through Haskap and your documents; or your own crewAI crew or flow runs from a copy of the working copy | MIT | Yes (Linux x86-64 and arm64, macOS on Apple silicon) |
| [godogen](https://github.com/htdt/godogen) 40542b6 (2026-10-16) | Turns a game idea into a playable game on Claude Code or Codex: Godot 4.7.2 (GDScript, exported for the web, or C#), Bevy, three.js or Babylon.js, each on a pinned toolchain | MIT (Godot, .NET, Node.js MIT; Rust MIT or Apache-2.0) | Yes |
| [Blender MCP](https://github.com/ahujasid/mcp-for-blender) 8f40787 (2.2.9) | Makes 3D models and scenes in a real Blender 5.2.4 on a virtual display; .glb, .blend and a preview | MIT (Blender GPL-2.0-or-later, run unmodified) | Yes |
| [Kokoro TTS](https://github.com/thewh1teagle/kokoro-onnx) (kokoro-onnx 0.6.1) | Read this aloud; give my characters voices | MIT; Kokoro-82M weights Apache-2.0 | Yes |
| [VideoLingo](https://github.com/Huanshere/VideoLingo) v3.2.0 | Subtitle, translate and dub a video: its speech recognised on this computer (Qwen3-ASR 0.6B), on your ElevenLabs account, or with MAI-Transcribe on your Azure Speech account or through OpenRouter on your OpenRouter API key (`recognition: mai`, `mai: openrouter`: through Haskap's proxy, within the run's spending limit at $0.10 an hour of audio); translated by the run's model in several steps, cut into timed subtitles burned into the video, and dubbed by Kokoro TTS on this computer, Microsoft Edge's voices, OpenAI's or your accounts' cloud voices, or your own GPT-SoVITS server on this computer (`tts: gpt_sovits`); its recognition on your own audio.cpp server too (`engine: audiocpp`); a video can be named by its address (yt-dlp); its own Streamlit page can be opened in your browser (entry point app) | Apache-2.0 (Qwen3-ASR Apache-2.0; spaCy's pipelines MIT, GPL-3.0, LGPL-LR and CC BY-SA; its FFmpeg build GPL-3.0) | Yes (Linux x86-64 and arm64) |
| [Ralph Orchestrator](https://github.com/mikeyobrien/ralph-orchestrator) v2.12.0 | Review this change: two reviewers review it independently (correctness; safety), then a coordinator weighs their verdicts into a report and a verdict (accept, revise or reject, with findings). Build in milestones: its own code-assist hats plan a task queue, build each milestone test-first, review each with a fresh-eyes critic and check the whole request, or your project's own hats, hooks and `ralph.yml` run, or another hat collection. Terminal: its own commands and live screen. Dashboard: its web page (both on Linux) | MIT | Yes |
| [Godot AI](https://github.com/hi-godot/godot-ai) v4.4.1 (skill pack) | Build Godot scenes in a live Godot 4.7.2 editor: scenes, nodes, scripts, materials, UI, animation, screenshots | MIT (Godot MIT) | Yes |
| [text-to-cad](https://github.com/earthtojake/text-to-cad) v0.11.10 (skill pack) | Design a part: a parametric build123d model built in its own CAD server, checked for machining, sheet metal, molding or printing when asked, exported as STEP, GLB and STL with a rendered view; and all eight of its skills: engineering drawings as PDFs, stress studies (netgen and CalculiX), KiCad boards (its headless kicad-cli, on Linux x86-64 and Apple silicon), slicing with the pinned OrcaSlicer (Linux), Blender renders (its module fetched from PyPI on first use), URDF, SRDF and MuJoCo robots, and SendCutSend preflight reports | MIT (build123d and OCP Apache-2.0, OpenCASCADE LGPL-2.1 with its exception; netgen LGPL-2.1, CalculiX GPL-2.0, KiCad GPL-3.0, OrcaSlicer AGPL-3.0, MuJoCo Apache-2.0, each run unmodified) | Yes |
| [ppt-master](https://github.com/hugohe3/ppt-master) v6.9.0 (skill pack) | Make a slide deck: a native, editable PowerPoint deck designed slide by slide as SVG and turned into PowerPoint shapes, text, charts and tables by its own scripts; each slide shown on the run page | MIT | Yes |
| [claude-seo](https://github.com/AgriciDaniel/claude-seo) v2.6.1 (skill pack) | Review a page's or a whole site's SEO with its 33 skills (its extensions' included) and 20 specialist agents: its own 47 on-page checks, its crawl, technical, content, schema, sitemap, AI-search, local and maps checks, its pinned headless Chrome for screenshots and rendering, Lighthouse on every page of a site (Unlighthouse), and Google, DataForSEO, Moz, Bing, Keywords Everywhere, Matomo, IndexNow, Ahrefs, Firecrawl, SE Ranking and Profound on your own accounts; a report with evidence and what was not checked | MIT | Yes |
| [auto-editor](https://github.com/WyattBlue/auto-editor) 31.9.0 | Cut the silence out of a video: cuts the parts quieter than a threshold (or without motion), keeping some padding, and writes the edited MP4, also of a video named by its address (`url: https://...`); no model; its agent mode edits video by your words with its own five skills (editing, transcripts, timelines for other editors...) | Unlicense (its builds link FFmpeg with x264 and x265, GPL; yt-dlp Unlicense, its build GPL-3.0-or-later; Deno MIT; all run unmodified) | Yes (Linux x86-64 and arm64) |
| [AIDE](https://github.com/WecoAI/aideml) v0.2.2 | Build a model for my data: drafts, runs, debugs and improves solution scripts, keeps the best with its journal and report; or its own web UI | MIT | Yes (Linux x86-64 and arm64) |
| [AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3) (commit df831388) | Run an exploratory study: from your task folder (its brief, evaluator and seed program), its circpack example, or just your words (its task drafting writes the task), its agents (Claude Code, Codex, OpenCode or pi) propose and test ideas, run baselines, ablations, the sealed final evaluation and post-hoc analyses, and write the paper with its references and its concept figure (Autoillustrate's editable draw.io diagram, restyled as a picture where a connection makes images), every agent in its own container on Haskap's container daemon, as it runs by default; a task's `agents: claude, pi` line runs its investigation alone with one of those agents drawn for each cycle; its run inspector opens in your browser on earlier runs' results | Apache-2.0 (needs Claude Code, Codex, OpenCode or pi) | Yes |
| [browser-use](https://github.com/browser-use/browser-use) 1.0.5 | Do this on a website for me: its model does the task in a real, headless browser by writing Python against the browser's DevTools Protocol, and answers with what it found or did; every page it opens is checked, counted and recorded, and a login, payment or purchase waits for your approval; its own CLI runs your Python in the same browser; a task's profile: <name> keeps its browser's logins and storage across runs; its agent mode (agent) gives your coding agent its own MCP server (browser_exec, its Python checked first, browser_screenshot, browser_feedback sent only on your yes), its skill and its CLI on Haskap's relay browser | MIT (Chrome Headless Shell run unmodified) | Yes (Linux x86-64) |
| [BambooAI](https://github.com/pgalko/BambooAI) v2.7.4 | Make figures from my data: answers a question about your data in a report whose numbers its own replay reproduces, with the figures the answer needs (PNG and the Plotly figure); searches through Haskap within your run's limits; its memory, threads and settings are kept apart for each project | MIT | Yes (Linux x86-64 and arm64, Windows x64) |
| [ShinkaEvolve](https://github.com/SakanaAI/ShinkaEvolve) v0.0.8 | Improve a measured result: evolves your program against your evaluator, keeps the best, its score (which Haskap measures again with your evaluator) and its own figures of how it got there; its agent mode sets a task up, runs it in steps and explains the result, with its own four skills | Apache-2.0 | Yes |
| [promptfoo](https://github.com/promptfoo/promptfoo) 0.125.1 | Refine against a rubric: grades results against your rubric with the run's model, or runs your promptfooconfig.yaml (its evals, red team and dataset generation; each provider it names on your own connection to it, its `ollama:` providers on your local model; its local Transformers.js models, its browser provider on your app, and its Claude Agent SDK, OpenAI Agents and Codex SDK agents, each agent's shell commands checked by Haskap first), on your Claude or ChatGPT plan through the plan's own client; its tests from Google Sheets (a private one on your Google service account), CSV files on your SharePoint site (your Entra app's certificate), Azure Blob Storage (az://: a SAS, your storage account's connection string or your Entra app) and Hugging Face datasets, and its results also to a Google Sheet its outputPath names (your service account); its viewer's and MCP server's evals read sheets, SharePoint files and Azure blobs (by a SAS in the address, your connection string or your Entra app) when the task says "remote tests: on"; scans model files and Hugging Face models for unsafe code (its scan-model, ModelAudit); its other commands on the evals it keeps (list, show, export, import, delete (delete eval all asks you first), validate, retry, share on your promptfoo Cloud account); can act as a check (the check says when code of your project is part of the eval, or when that cannot be told: such code runs inside promptfoo and could change the result; judge runs none); its own web viewer opens in your browser, on every eval of your project it has run (each project has its own, and a judge or a check starts with no earlier eval or answer); its agent mode (test) gives your coding agent its four skills (evals, provider setup, red-team setup and run), its command line and its own MCP server (13 of its tools; share_evaluation on your promptfoo Cloud account), on the same kept history of evals as its viewer | MIT | Yes |
| [axe-core](https://github.com/dequelabs/axe-core) v4.14.0 | Check how my pages work for everyone: accessibility violations of each page (its WCAG tags, rules, selectors and locale as the task's lines give them), and what needs a person's review; can act as a check | MPL-2.0 (Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64 and arm64) |
| [Lighthouse CI](https://github.com/GoogleChrome/lighthouse-ci) v0.16.1 | Check how my site performs and looks: Lighthouse's scores and full report for each page, asserted against its recommended preset or the site's own lighthouserc; uploads to your LHCI server, temporary-public-storage or a folder when asked (`lhci-upload:`); its own server (lhci server, entry point `server`) to open while it runs; can act as a check | Apache-2.0 (Lighthouse 13.6.0 Apache-2.0) | Yes (Linux x86-64 and arm64) |
| [DuckDB](https://github.com/duckdb/duckdb) v2.0.0 | Ask my data with SQL: your SQL over the CSV, Parquet, JSON, Excel, SQLite, Avro, Delta, Iceberg, Lance, Vortex and spatial files you give it, and over your own database servers (PostgreSQL, MySQL, SQL Server and others by ODBC, another DuckDB by quack), the answer as result.csv; or your database served to your other DuckDBs; no model. Its agent mode (ask) has your coding agent answer a question in plain words, with DuckDB's own agent mode | MIT | Yes (Linux x86-64 and arm64) |
| [MotherDuck](https://motherduck.com) (DuckDB v1.5.6 with MotherDuck's extension) | Ask my MotherDuck databases with SQL: your SQL on your MotherDuck databases and your data files together, on your MotherDuck account, the answer as result.csv; no model | MotherDuck Terms (non-free; accepted before it is installed) | Yes (Linux x86-64 and arm64) |
| [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) v17.14.1 | Make a scanned PDF searchable: a text layer added with Tesseract (English by default, 16 more languages installed, every other Tesseract language fetched on request) or RapidOCR, and the text on its own; no model service, offline | MPL-2.0 (Tesseract Apache-2.0, Leptonica BSD-2-Clause, fpdf2 and img2pdf LGPL-3.0; its helper programs unpaper GPL-2.0, pngquant GPL-3.0, Ghostscript AGPL-3.0, run unmodified) | Yes (Linux) |
| [Pandoc](https://github.com/jgm/pandoc) 3.14 | Convert my documents to Word, PDF, web, slides or e-book: any format it reads to any it writes (.docx, .html, .epub, pptx, odt, LaTeX, beamer, reveal.js, Typst...), or a PDF through LaTeX (pdflatex, xelatex, lualatex or latexmk: TinyTeX, pinned for Linux, macOS and Windows) or Typst; its pictures, citations, templates and filters; no model | GPL-2.0-or-later, run unmodified | Yes |
| [Excalidraw](https://github.com/excalidraw/cli) d1e716f (Excalidraw CLI 0.3.0, skill pack) | Draw an editable diagram: written as Mermaid, turned into an editable .excalidraw scene by Excalidraw's own CLI and rendered as SVG and PNG, offline | MIT (Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64 and arm64) |
| [Homelab Diagram](https://github.com/Goblinmine/homelab-diagram) v0.6.1 (skill pack) | Draw a map of my home network: its own MCP server's 18 tools on its editor, open in a headless browser in the sandbox, with five more that open, save and export its files; it asks for what your notes or device list leave out, checks the result for clashing addresses and broken links, and delivers a project file you can go on editing, a picture in the colours of your Haskap theme with your private details replaced, and a device list | MIT (Chrome Headless Shell run unmodified) | Yes |
| [MLT](https://github.com/mltframework/mlt) v7.42.0 (skill pack) | Edit my footage on a timeline: the edit written as an MLT XML project (tracks, cuts, transitions, filters, titles, audio mixing) and rendered to MP4 by MLT's `melt` on the MLT project's own image (by digest), offline | LGPL-2.1 (its image: FFmpeg, frei0r, Rubber Band and its audio plugins GPL, Qt 6 LGPL-3.0, run unmodified; on Linux arm64 an image Haskap assembles from Debian's own packages of the same release, each under its Debian licence) | Yes (Linux x86-64 and arm64) |
| [Penpot](https://github.com/penpot/penpot) 2.19.2 (skill pack) | Design a screen, post or flyer: each design built on a board in a real Penpot of its own, through Penpot's own MCP server, then every board exported by Penpot as PNG, SVG and PDF, with a .penpot file to keep editing; Penpot runs from its official images (by digest) on a private network for the run, offline | MPL-2.0, run unmodified (its images: PostgreSQL License, Valkey BSD-3-Clause, Node, nginx, OpenJDK and Chromium under their own free licences) | Yes (Linux x86-64 and arm64) |
| [Motion Canvas](https://github.com/motion-canvas/motion-canvas) v3.17.2 (skill pack) | Animate a video in code: the animation written as a Motion Canvas project in TypeScript (shapes, text, code, LaTeX, media, tweens) and rendered to MP4 by Motion Canvas's own editor in the pinned Chrome; or that editor in your browser (`editor`) | MIT (its FFmpeg build GPL-3.0; Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64 and arm64) |
| [HyperFrames](https://github.com/heygen-com/hyperframes) v0.9.85 (skill pack) | Make a video from HTML: the video written as an HTML composition (scenes, text, media and sound on a timeline, animated with CSS and GSAP), checked and rendered to MP4 by HyperFrames's own CLI in the pinned Chrome and FFmpeg; its Studio in your browser (`studio`); all 22 of its skills (its published ones, its house style for launch videos and its registry blocks), with HeyGen's media, renders and shares on your HeyGen account, HeyGen's hosted HyperFrames MCP server on your HeyGen sign-in, Figma through its MCP server on your Figma account, and page captures and its public registry through the public-web way out | Apache-2.0 (Chrome Headless Shell and Node run unmodified; sharp Apache-2.0 with libvips LGPL-3.0-or-later; FFmpeg GPL-3.0-or-later) | Yes (Linux x86-64 and arm64, macOS on Apple silicon) |
| [VHS](https://github.com/charmbracelet/vhs) v0.12.1 (skill pack) | Record a terminal demo: a tape written for the demo (what to type, the waits, the terminal's size, font and theme) and recorded by VHS in a real terminal as a GIF and an MP4, with stills, offline; or a tape made from what you type (`record`) | MIT (ttyd MIT; its FFmpeg build GPL-3.0; Chrome Headless Shell run unmodified) | Yes (Linux x86-64 and arm64) |
| [UI/UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) v2.15.0 (skill pack) | Make my app look professional: all seven of its skills (its design rules and its offline search of styles, palettes, font pairings and UX guidelines; logos, icons and identity; design systems; brand; banners; slides; shadcn/ui styling) | MIT | Yes |
| [Impeccable](https://github.com/pbakaus/impeccable) skill-v4.10.0 (skill pack, without its design hook, which checks each file as an agent edits it) | Design or polish my app's interface: its design director's playbooks (shape, critique, audit, polish, bolder, quieter, typography, layout, colour, motion, UX copy, responsive, hardening) and its craft floor, with its whole engine (installed from its release, pinned by sha256): live mode, variants, its detector, screenshots, saved reports, direction roll, image generation, the comp-led build, and its five sub-agents (finish reviewer, documenter, motion reviewer, asset producer, manual edit applier) as its host's own. Risk: High (it reaches Impeccable's service, Google Fonts and public pages) | Apache-2.0 (its engine Apache-2.0; Chrome Headless Shell BSD-3-Clause) | Yes |
| [Marketing Skills](https://github.com/coreyhaines31/marketingskills) v2.14.12 (skill pack) | Write marketing copy; fix my landing page; research competitors and growth (53 skills, web research through Haskap) | MIT | Yes |
| [Scientific Skills](https://github.com/K-Dense-AI/scientific-agent-skills) 2d2065f (skill pack) | All 177 of its scientific skills: writing and review, public databases, scientific Python (single-cell, chemistry, materials, astronomy, quantum, statistics, machine learning on the CPU), and labs, clouds and services on your own accounts; 174 under free licences and its three non-free parts, each kept apart under its own licence and asked about before a plan uses it: what-if-oracle (CC BY-NC-SA 4.0), deepspot-m (PolyForm Noncommercial 1.0.0; its gated weights on your Hugging Face token) and rowan (Rowan's terms; on your Rowan account) | MIT | Yes (Linux x86-64 and arm64, Windows x64; 28 skills not on Linux arm64, 16 not on Windows) |
| [Scientific Writer](https://github.com/K-Dense-AI/claude-scientific-writer) v2.9.1 (skill pack) | Write a paper, a grant proposal or a literature review, with LaTeX posters and slides, citation lookups, research lookups and pictures through OpenRouter, document conversion and clinical writing (19 skills, with paper-2-web where Paper2All is installed, and Word, PDF, PowerPoint and Excel skills where Anthropic Skills is) | MIT (TinyTeX: TeX Live's free licences) | Yes (Linux x86-64 and arm64) |
| [Paper2All](https://github.com/YuhangChen1/Paper2All) 0639654 (skill pack) | Turn a paper into a website or a poster: Scientific Writer's paper-2-web with Paper2All itself, fetched at install from its own repository once you accept that it has no licence: Paper2Web's project website from the paper's PDF (and its refiner), Paper2Poster's poster as PowerPoint and PNG at any size, AutoPR's posts for X and Xiaohongshu; docling, EasyOCR and Chromium pinned and offline; its models on your OpenRouter or OpenAI connection through Haskap. on an NVIDIA GPU also Paper2Video's narrated presentation video from the paper's LaTeX (its own environment and speech models, ElevenLabs on your account; not yet its talking head; on Linux) | No licence · non-free (fetched, never carried; Paper2Poster's utils MIT) | Yes (Linux x86-64, Windows x64) |
| [Academic Research Skills](https://github.com/Imbad0202/academic-research-skills) v3.24.3 (skill pack) | Research, write and review an academic paper: its research team, paper team and five-reviewer panel, the whole pipeline with a checkpoint at each stage (each asked of you) and integrity checks before and after review, checks by a second model family, and screening for a systematic review, as Markdown, DOCX and PDF (5 skills, 4 plugin agents, 16 commands such as `/ars-lit-review` and its 2 hooks) | CC BY-NC 4.0 · non-free (free for non-commercial use only; kept in `nonfree_upstream/`) | Yes |
| [PM Claude Skills](https://github.com/mohitagw15856/pm-claude-skills) v84.0.0 (skill pack) | Use the right PM skill for the task: all 1,386 skills of its library (specs, roadmaps, research, launches; red-team-review and assumption-audit, also Critics in Haskap's group chat; explain-simply, which explains a run), its own MCP server to search the library, its 4 sub-agents, 27 commands (start your task with one: `/prd`, `/red-team`) and hooks, and its command-line tool: its pipelines, missions and its council of models of two or more makers, on the providers you connected; its schedules (`nightwatch install`, a night shift on your project; `subscribe`, one skill again and again on a file that changes) started by Haskap at their times on the project they were set in, each result waiting for your decision, listed on its Setup with Turn off; its own playground in your browser, with your own skills (`private-skills/<name>/SKILL.md`, or `pm-skills: --private DIR`) beside its own, its API and its review sessions, on the run's page until you press Done (Linux; a model you try a skill with there is one you set in that page) | MIT | Yes |
| [Game Dev Skills](https://github.com/gamedev-skills/awesome-gamedev-agent-skills) c6ca6c4 (skill pack) | Design my game: genres, game docs, game jams, Phaser, three.js | Apache-2.0 | Yes |
| [Claude Code Game Studios](https://github.com/Donchitos/Claude-Code-Game-Studios) v1.3.0 (skill pack) | Make me a game I can play, then grow it: a brief and a playable browser game it plays and pictures first, or its studio of 49 agents (on every host) and 75 skills (the other 3 are old names that only point to these) | MIT | Yes |
| [Premortem](https://github.com/PabloNAX/premortem-skill) c43a394 (skill pack) | Is this a good plan? A pre-mortem critique | MIT | Yes |
| [Frontend Slides](https://github.com/zarazhangrui/frontend-slides) 9906a34 (skill pack) | Make a slide deck, with a PDF of it, or a link to it on your own Vercel account, when you ask | MIT (Playwright Apache-2.0) | Yes |
| [Superpowers](https://github.com/obra/superpowers) v7.0.2 (skill pack, without its start-up hook) | Plan, test first, debug systematically, verify before calling it done | MIT | Yes |
| [Matt Pocock Skills](https://github.com/mattpocock/skills) v1.3.2 (skill pack) | Sharpen my plan, then build it test-first: all 38 of its skills, the 27 its plugin ships and the 11 of its misc and in-progress buckets (an interview about the plan, specs and tickets as files or as issues on your connected GitHub or GitLab, test-first building, bug diagnosis, two-axis review, writing, a chief of staff, a handoff to a fresh agent, TypeScript set-ups on its pinned Node and pnpm), each flow its own entry point | MIT (Node.js, pnpm, GitHub CLI and GitLab CLI MIT) | Yes |
| [Sentry Skills](https://github.com/getsentry/skills) c6bfe45 (skill pack) | Review my change the way Sentry's engineers do: all 32 of its skills (code review, find bugs, security and GitHub Actions reviews, pull requests, iterate a PR until CI passes, docs, prompts, skills, and Sentry's own triage and SRED work) and its two sub-agents on Claude Code, with uv, gh, Node and a headless Chrome through Chrome DevTools MCP (pr-screenshots, browse-local-sentry's full devserver), and GitHub, Sentry, Linear and Notion on your own accounts; not browse-local-sentry's dev-ui mode, which needs your own signed-in Chrome | Apache-2.0 (security-review's references CC BY-SA 4.0, run unmodified) | Yes |
| [Claude Skills](https://github.com/jeffallan/claude-skills) v0.5.4 (skill pack) | Review my code and design my API like a senior engineer: its plugin whole (fullstack-dev-skills): all 72 of its skills (code and security review, architecture and API design, tests, docs, the-fool, language and framework experts), its sub-agents, its spec and ticket workflow's 13 slash commands (commands in sub-folders, as Claude Code reads them) and its ticket-guard hooks on the pinned uv and Python; GitHub (gh), Jira, Confluence and Linear on your own accounts | MIT | Yes |
| [Rust Anything](https://github.com/erkamyaman/rust-anything) v6.4.0 (skill pack) | Rewrite my code in Rust, checked against the original: its skill and its MCP server's 41 tools port TypeScript, JavaScript, Python, C, Go, Ruby, Java, Kotlin, PHP, C#, PowerShell and Swift one unit at a time, from one slow function to a whole app, recording what the original does and comparing the Rust with it until its gate passes; every language it ports is installed with it (Swift, 1.1 GB, when you say yes) | MIT | Yes (Linux and macOS; on Windows in this PC's Linux VM) |
| [gstack](https://github.com/garrytan/gstack) v1.104.1.0 (skill pack) | Plan, review, test and ship a change: all 62 of its skills on its own programs as its setup builds them (office hours and plan reviews, a staff engineer's review, QA and design reviews in its compiled browser on the pinned Bun and Playwright's Chrome, with a live view of its headed browser you open from the run's page, design systems and mockups through OpenAI's image tool, docs, a release engineer whose pull request text Haskap opens the pull request with once you approve it, gbrain pinned for its knowledge base, its state kept across runs), Claude Code, Codex and Gemini CLI as its second opinions, and GitHub, GitLab, Ubicloud, Supabase, ngrok and Capy on your own accounts; its import of your sign-ins to the sites you choose in its Setup from your browser on this computer (a run gets those sites' cookies alone, under its own key); its captain, which runs a crew of Capy threads on your Capy account through Haskap's bridge to Capy's API (Capy's own thread, subagent and Captain tools as MCP tools, and its execute programs run unmodified), merging their pull requests through merge trains, each merge, push and workflow run only after your yes on the run page, and its runaway-thread scan of that crew; and its self-update (gstack's newest release installed on this computer once you approve it, with a way back to the version Haskap ships); and on a Mac with Xcode, its iOS skills that test, fix and review your app on your iPhone or iPad plugged in (run natively, with the Seatbelt grants Xcode, codesign and devicectl need) | MIT (Bun MIT, gbrain MIT, Playwright Apache-2.0, FFmpeg GPL-3.0-or-later, GitHub CLI and GitLab CLI MIT; Chrome for Testing runs unmodified) | Yes |
| [Agent Skills by Addy Osmani](https://github.com/addyosmani/agent-skills) 0.6.18 (skill pack) | Build a change with a senior engineer's discipline: its 26 skills and 5 specialist agents on every host, from the specification to a go or no-go for shipping; its accessibility audit runs the pinned axe and pa11y, and its browser testing drives the pinned Chrome through Google's Chrome DevTools MCP server, on the project's own pages in the sandbox | MIT (axe MPL-2.0, pa11y LGPL-3.0, Chrome DevTools MCP Apache-2.0; Chrome Headless Shell and ChromeDriver run unmodified) | Yes |
| [Modern Web Guidance](https://github.com/GoogleChrome/modern-web-guidance) v1.0.2 (skill pack) | Google Chrome's web-platform best-practice skills: before writing HTML, CSS or client-side JavaScript, your coding agent searches standardized modern guidance (dialogs, forms, accessibility, Core Web Vitals, view transitions), with a Manifest V3 Chrome-extensions skill alongside; its bundled search CLI runs fully offline on the pinned Node | Apache-2.0 (guides derived from MDN, W3C, WHATWG and IETF, CC-BY-4.0) | Yes |
| [Anthropic Skills](https://github.com/anthropics/skills) e4bb5d9 (skill pack, all but doc-coauthoring, which has no licence) | Design a page or a poster; write an internal update; work with Word, PowerPoint, Excel and PDF files: its 18 skills (frontend-design, canvas-design (PDF or PNG, on its own Python with Pillow and reportlab), algorithmic-art, theme-factory, internal-comms, docx, pptx, xlsx, pdf and the rest), with the LibreOffice, pandoc and Node packages they need pinned | Apache-2.0 (each skill's own LICENSE.txt) | Yes |
| [PM Skills](https://github.com/phuryn/pm-skills) v2.3.0 (skill pack) | Write a PRD; plan my product: 69 product management skills (discovery, strategy, PRDs and stories, OKRs, research, analytics, go-to-market) and its 42 commands (start your task with one: `/write-prd`, `/discover`, `/plan-launch`). Its live polls and live Q&A run the room on the author's hosted service (AskOne) through its own MCP server once you sign in to your AskOne account in its Setup, and otherwise prepare the poll for you to run | MIT | Yes |
| [Knowledge Work](https://github.com/anthropics/knowledge-work-plugins) ac1fedc (skill pack) | Do my team's knowledge work with my own tools: all 22 plugins of the repository (bio-research, cowork-plugin-management, customer-support, data, design, engineering, enterprise-search, finance, human-resources, legal, marketing, operations, pdf-viewer, product-management, productivity, sales, small-business; partner-built apollo, brand-voice, common-room, slack, zoom-plugin), each whole under its own name: all 229 skills, their sub-agents and commands, every connector of their .mcp.json on your own accounts, the data and bio-research plugins' Python, Nextflow and Java, and PDF Viewer's own server | Apache-2.0 | Yes |
| [Cloud and DevOps Skills](https://github.com/wshobson/agents) 4220308 (skill pack) | Write my Kubernetes, Terraform or CI setup: all 91 of its plugins whole, with their 185 skills (cloud, Kubernetes, CI/CD, observability and incident response, and guides for the rest of software work), 199 agents and 103 commands (start your task with `/<plugin>:<command>`), its policy and signed-receipt hooks in a project that uses them, and its plugin-eval, written in your project, never applied to a cloud or cluster | MIT | Yes |
| [Trail of Bits Skills](https://github.com/trailofbits/skills) 149d7b2 (skill pack) | Review my code's security: all 97 of its skills (differential review, false-positive check, sharp edges, variant analysis, property-based testing, CVSS, triage and the rest), with the tools they run and second opinions from Codex and your own Antigravity | CC BY-SA 4.0 (free, copyleft; run unmodified) | Yes (aflpp, atheris, ossfuzz and ruzzy on Linux and macOS only) |
| [Cloudflare Security Audit](https://github.com/cloudflare/security-audit-skill) b76cf16 (skill pack) | Audit my codebase for security vulnerabilities: Cloudflare's source-first security-audit skill (guidance, diff review, unit review with second checks and cross-unit, lifecycle and variant passes, six-phase audit, threat model), its scripts on the pinned Node; its dependency check asks you before it sends package names to OSV | MIT | Yes |
| [Claude-BugHunter](https://github.com/elementalsouls/Claude-BugHunter) v2.1.0 (skill pack) | A bug-bounty and external red-team skill bundle: web and API vulnerability-class hunting (SQLi, SSRF, RCE, SSTI, IDOR, auth), enterprise platform attack chains, recon and OSINT, and triage, validation and reporting; its 15 slash commands (start a task with one: `/hunt`, `/recon`, `/report`), its `cbh` command (recon, surface, classify, triage, scope import) and its HackerOne tools, on your HackerOne account once you connect it, run on your coding agent against a target you confirm is your own; what it learned in a hunt is kept for the next on the same project, or, with the line `memory: all projects` in a task, for every hunt with that line (what it notes of one client can then be read in another's run) | MIT | Yes |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent) v0.23.3 | Nous Research's general agent: works in its terminal, files, a browser and the web, delegates to sub-agents, and keeps memories and skills from run to run | MIT | Yes |
| [Codex Security](https://github.com/openai/codex-security) npm-v0.8.3 | Scan my code for vulnerabilities: each finding validated with a model, reported as SARIF with severity and evidence; its other commands, its GitHub alert import, its SonarQube Cloud issue import and its Linear publication on your own accounts, and its Codex Security Cloud publication on your ChatGPT plan (each upload shown to you and sent only on your yes); and its $cloud-findings skill, reading your Codex Security Cloud findings, reports and scan status in Codex on your ChatGPT plan (reads only); its scan history is kept apart for each project | Apache-2.0 | Yes |
| [OWASP ZAP](https://github.com/zaproxy/zaproxy) v2.17.0 | Check my web app for vulnerabilities: ZAP's passive baseline scan (missing security headers, insecure cookies, information leaks), its full active scan, API scans and Automation Framework plans when you ask; or ZAP itself as a daemon (its API in your browser) or with its full desktop interface in your browser, reaching only your app; Proxy: point your own browser's HTTP and HTTPS proxy at the address the run's page shows (Copy address; also in zap-api.json; this computer's loopback, while the run lasts, also when the run is on a machine), trust zap-root-ca.pem from its outputs once (ZAP keeps the same root certificate for its later proxy runs here) (in a browser profile you keep for ZAP, removed afterwards), and the pages you open are reached on the public web, each connection recorded; `view: gui` shows ZAP's desktop in the preview | Apache-2.0 | Yes |
| [Strix](https://github.com/usestrix/strix) v1.7.1 | Test my app for security vulnerabilities: an AI penetration tester that runs tools against the target and reports each finding with evidence; its runs kept, each project's apart, so `strix: --resume <run name>` picks one up and its viewer (the `view` entry point) shows one in your browser; `strix: --config <file>` reads its config file, and `strix: --mcp-config <file>` gives its agents your own MCP servers | Apache-2.0 | Yes (Linux x86-64 and arm64) |
| [ARTEX](https://github.com/BaaRai/ARTEX) v0.7.1 | Test my app for security vulnerabilities (autonomous): an AI penetration tester that decomposes a goal into intents, runs real tools in per-task containers against the target, and reports each finding with the request and response that prove it; its multi-service appliance runs on a machine's own Docker, driven headless by Haskap | AGPL-3.0 | Yes (Linux x86-64 and arm64, on a machine) |
| [REA](https://github.com/morluto/rea) rea-agents-6.9.0 (skill pack) | Reverse-engineer this binary or app: REA's own skill and its analysis tools over MCP for native binaries, .NET assemblies, Android APKs, Electron apps, firmware and packet captures, in the sandbox only | MIT | Yes (Linux, macOS) |
| [Strudel](https://codeberg.org/uzu/strudel.git) @strudel/repl@1.3.0 (skill pack) | Make music with code: a Strudel pattern rendered to an audio file, with samples from GitHub, any public address, Shabda (freesound.org, and spoken words) or your own folder; or played live in your browser (`play`) | AGPL-3.0-or-later (run unmodified) | Yes |
| [Slidev](https://github.com/slidevjs/slidev) v53.1.0 (skill pack) | Make developer slides: a Slidev Markdown deck exported to PDF and PowerPoint and built as a web app; any Slidev theme or add-on from npm, installed as the deck asks for it (none of their install scripts run); pictures and embeds from any public address; and Slidev's own MCP server, which reads and edits the deck's slides; or edited, presented and recorded in your browser (`live`) | MIT | Yes |
| [Marp](https://github.com/marp-team/marp-cli) v4.5.1 (skill pack) | Make slides from Markdown: an HTML deck, a PDF and a PowerPoint file from Marp's Markdown; an editable PowerPoint when you ask for one, through LibreOffice; or your decks drawn as you write them (`server`) | MIT (LibreOffice MPL-2.0) | Yes |
| [Typst](https://github.com/typst/typst) v0.15.1 (skill pack) | Typeset a poster, report or CV: Typst markup compiled to PDF (or PNG or SVG pages) | Apache-2.0 | Yes |
| [CodeQL](https://github.com/github/codeql-cli-binaries) v2.27.5 (skill pack) | Find security bugs with CodeQL: a CodeQL database of the working copy, its security queries, each finding traced from source to sink | GitHub CodeQL Terms · non-free | Yes |
| [Android Skills](https://github.com/android/skills) v1.0.24 (skill pack) | Build apps for Android: Google's own agent skills (all 42, android-cli on Google's Android CLI pinned with the SDK, its usage reports off), run by Claude Code, Codex or OpenCode; needs Google's Android SDK (below) and your acceptance of its licence | Apache-2.0 · needs Android SDK | Yes (Linux x86-64 and arm64, Windows x64) |
| [Android SDK](https://dl.google.com/android/repository/repository2-3.xml) 2019-01-16 (vendor program) | Google's command-line tools, platform-tools, build-tools, platforms, NDK and CMake, with JDK 17 and Google's Android CLI 1.1.17205650: what Android Skills needs (and Game Dev Skills' Android export uses); no card of its own since 2026-11 | Android SDK License · non-free | No (a requirement) |
| [Unity CLI](https://unity.com/legal/terms-of-service) 2026-11-16 (skill pack) | Build a Unity game: Game Dev Skills' 9 unity-* skills, compiled, tested and built through Unity's own `unity` (1.1.0) with your own Unity editors and licence; an agent drives Unity only through the Unity CLI, as Unity's terms require | Unity Terms of Service · non-free | Yes (Linux x86-64 and arm64, Windows x64) |
| [Unreal Engine](https://web.archive.org/web/20260301073606id_/https://www.unrealengine.com/en-US/eula/unreal) 2026-03-01 (skill pack) | Build an Unreal Engine game: Game Dev Skills' 6 unreal-* skills with your own Unreal Engine (UnrealEditor-Cmd, RunUAT.sh), read-only where you installed it | Unreal Engine EULA · non-free | Yes (Linux x86-64) |
| [SteamCMD](https://raw.githubusercontent.com/OpenTermsArchive/contrib-versions/70b40b5ea16f152a30f852587da7a5057a2fd2ab/Steam/Terms%20of%20Service.md) 2026-09-10 (skill pack) | Publish games on Steam with Valve's SteamCMD on your own Steam account: Steamworks app and depot build scripts checked before any upload, uploads to a branch, beta branches and setting a build live, with the steam-publish skill | Steam Subscriber Agreement · non-free (the skill Apache-2.0) | Yes (Linux x86-64, Windows x64) |

## What every entry gets

The controls are the same for every entry. An adapter only decides *how* it delivers each
one; a manifest that does not say how is refused, so no entry can be listed with a control
missing.

| Control | How it is delivered today |
|---|---|
| Sandbox | Its own bubblewrap jail with no network of its own: it reads only its installation, its pinned source, its adapter and the run's places, and writes only the run's places. Your home folder is empty inside. No process in it, and nothing else Haskap starts for it (its X server, its browser, the agent on a machine), can write a core dump, which would hold its memory and tokens. |
| A container, a display, a GPU (when its manifest needs them) | A container entry runs on its pinned image (by sha256 digest, every layer checked; zstd layers decoded by Haskap's own pinned library, never the system's `zstd`) as the root of the same jail, thrown away after the run, and held to a memory limit (going over it ends the entry). A display is an Xvfb of its own, in a jail with no network, reachable only from the entry's jail, stopped when it ends. The GPU's device nodes are passed in when it is asked for (on an NVIDIA GPU, every /dev/nvidia* node, the GPU's own folder in /sys (read-only) and the driver's libraries from the system's /usr, with /dev/nvidia-uvm made first by the driver's nvidia-modprobe: CUDA does this itself on first use, which a sandbox cannot; a GPU layer, CUDA builds and NVIDIA's libraries, is downloaded only on a computer with an NVIDIA graphics card: with the entry, or on the first run given the card; one that compiles CUDA code (DiffDock's OpenFold) is built there by a pinned CUDA build toolchain (conda-forge's GCC 11.4 and NVIDIA's nvcc, each package by sha256) in the build sandbox; a skill pack's large models are downloaded the first time a run can use them, after you say yes on the run's page, and a model under a licence that is not free asks you to accept it then); a required GPU that is missing refuses the entry. An entry that starts containers of its own reaches a Haskap-served Docker-compatible socket: each container it starts is itself one of these sandboxes (a pinned image only, no network but the run's one way out, every command checked, a memory limit, torn down after the run). A skill pack's programs that run on its pinned images (MLT's `melt`) go through the same engine, each container with no network at all and seeing only its host's own writable places in the run, behind the host's own hidden and read-only folders. A skill pack whose host drives a server of its own (Penpot) gets a service stack: each of the server's programs in a container of its own pinned image, all on a private network of loopback alone that reaches nowhere, held together to one memory limit and torn down after the run; its host reaches only the server's MCP endpoint, through Haskap's gate outside the host's sandbox. |
| A browser (when its manifest needs one) | The pinned Chrome Headless Shell in a jail of its own (held to 3 GB of memory and 512 processes), which the entry reaches only through Haskap's browser relay on the browser's control channel. Every page the browser opens is checked against the same public-address rules as Haskap's fetch, counted against the run's page-visit limit (`harness host run` with `--max-pages N`, 20 by default; the run stops at the next one) and recorded with its URL, time and status, shown on the run page. A login, a payment or a purchase stops the run for your approval, every time, whatever your approval mode. The browser's network is only its own way out (public addresses, ports 80 and 443), and its downloads land only in the run's folder, recorded with their sha256. |
| Hosts of its own | An entry that must reach a service (a vulnerability database, a package registry) names those hosts. It reaches exactly them, on port 443, through the same single way out as the model proxy; every other target is refused and recorded on the run. Model providers' hosts can never be named. An account you signed in to in your browser (AskOne, Sentry, Linear...) works for as long as the run does: on Linux its sandbox holds only a placeholder, and Haskap puts the sign-in's token of that moment into each request on its way out, renewing it when it is about to end. |
| Your connections and limits | Its only way out is one Haskap opens for the run. Usually that is Haskap's model proxy: the entry holds a grant token, never a provider key or plan token, and every request is admitted and charged against the run's limits like any agent's. For a plan's own client on its own sign-in, it is an allow-list gate to that plan's hosts, with the run's request bound as its turn limit and its usage taken from what it reports. Grants expire unless kept alive and are revoked when the entry ends. Each revocation is in the run's records, with what the grant was for, how many requests it carried and why it ended. Tools a provider would run itself (its web search, code execution) are refused unless the entry is allowed them. |
| Web search | None, unless its manifest says it needs it (the host agents do: Claude Code, Codex and OpenCode are given Haskap's search and page reading as their web tools; `harness host run --no-search` turns both off for a run). Then every search goes through Haskap, on a grant of its own through the same single way out. There is no search limit: some workflows need search, and a per-run cap does not fit them (only a run started with `harness host run` and `--max-searches N` has one). Haskap's search service runs each search as one short turn of a connected plan's own client with its web search (the run's own plan, else a saved fallback, else a connected plan that can search). When no plan can, and Paid web search is on, it sends the search with one of your API keys, held to the run's spending limit ([research.md](research.md#paid-search)). No entry is given a search key. An entry whose manifest allows it may instead ask the provider to search (OpenAI's and Anthropic's `web_search` tools, on an API key): each request may start at most 5 searches, so its cost can be reserved under the run's spending limit, and they are counted from the answer. Each search is recorded in the run's `searches.jsonl` with its query and every result's link, and shown on the run page. It can also have Haskap open a result's page, within the run's fetch limit and never at a private or local address; each page's text is saved with the run. |
| Embeddings (when its manifest needs them) | Its embeddings requests (an OpenAI-compatible client's `/embeddings`) go to Haskap's proxy on its grant. One of OpenAI's own embedding models (text-embedding-3-small, -3-large, ada-002) goes to OpenAI on your OpenAI API key, reserved at its worst case and charged inside the run's spending limit. Anything else, on every connection (the plans, OpenRouter, a local model, other keys), is answered by Haskap's own embedding model (Qwen3-Embedding-0.6B, the one tool search uses, installed with the entry and checked by sha256) on this computer, free, with nothing sent anywhere; its vectors have 1024 values (fewer when asked), and the answer names it as the model. Each request is recorded with the run's requests. |
| A check before every command | Haskap's safety check sees every shell command before it runs, through the entry's own hooks or the command layer it is configured to use. An entry with neither is checked at the kernel: every program it starts is checked before it runs, and a refused one fails with "Operation not permitted". That check is made by a small program of its own (`harness/platform/linux/command-check`, shipped with the Linux app), started as the jail's parent and outside it, so a build that starts thousands of programs is not held up by Haskap's own Python; where it is not built (a checkout without Rust, a machine's kit, Windows' Docker engine), Haskap makes the same check in Python, with the same decisions and the same record. A download fed straight to a shell or interpreter (`curl … | sh`, `bash <(curl …)`) is always refused, with no model asked and no approval offered: download the file, then run it as its own command, which is checked on its own. Any other risky form (running a file downloaded this run, an install from a path or URL, a host not seen before) is decided by a small model on the run's own connection, asked through Haskap's proxy, on the run's budget, and recorded with the run's requests. If no model can answer, or its answer cannot be read, the command is refused. A refused command never runs, and the entry is told why. Every decision is in the run's `risk-checks.jsonl`, with the model that made it, and every program any entry starts is recorded in its `execve-audit.jsonl`. |
| Checks on results | The same small set of general checks for every entry. A code change is checked as a candidate (tests, regression check, secrets and dependencies, a review by another model family, the final decision). Every other result: the file is what it says it is; a reviewer from another model family reads it (the text, a PDF's text, pictures where its model takes them, otherwise each file's facts) with the task and the kill criteria, and gives an evidence-backed verdict, or the result fails; each quotation in a report must be in the source it cites; a result that claims a number is measured again with your own evaluator. If no model of another family is connected, the result (a code change too) is marked not reviewed and your approval says so; an unreviewed code change is applied only when you approve it yourself. Anything specialist (links, secrets, security, dependencies) is a catalog entry run as a check. |
| Pause, resume and stop | Stop ends the whole jail. A run pauses between steps, and inside a running entry too: the way out is held first (its grant at the proxy and every gate stop admitting new requests, which wait unsent rather than being refused), then the whole jail's process tree is stopped, so nothing new reaches a model while it is paused; resuming lets both go on. For an orchestrator (Gas City, a two-connection reviewer), every child (each polecat, tmux, the Dolt server, each agent's own jail) stops and continues together. A pause is capped (one hour by default) and its length is recorded; past the cap the entry is stopped. A resumed run takes a finished entry run up from its records instead of running it again. |
| Approval | Your approval mode, chosen from the chip by the send button, decides: ask every time (the default), approve when Haskap's checks pass, or full auto. Real-world actions (Very high risk) always ask. A project with a GitHub origin is never approved or published for you: publishing to GitHub (push, pull request, ready for review, merge) is each time your own step on the run page. |
| Credit | The run's graph shows the project, a link to its repository, the exact pinned version and its licence, with its area when it is not main ("CC BY-NC 4.0 · non-free", "MIT · needs Claude Code"). |

Everything is pinned and nothing updates itself, not even from upstream: a new version of an
entry arrives only in a new Haskap release, after its adapter is tested again.

### When a model does not do a step

A model can decline a step under its safety rules, say it cannot do that kind of work, or quietly
do something else than use the project it was told to use. Haskap notices, and gives that one step
to another model by the rules below (`harness/host/subcycle.py`).

**How it notices.** It reads the run's own records first, and the first that is clear decides:

1. the provider's refusal stop reason or policy code on a model request;
2. what the agent told Haskap: every agent that can ask you a question can also say that it cannot
   or will not do the work (the tool `cannot_do_this`: a reason from a short list, a sentence, what
   is done and what is left). Its words are data: it cannot choose a model, reach another agent or
   raise a limit;
3. a usage limit, an outage or an ended sign-in under a step that failed;
4. a short refusal as its whole answer, with nothing made, in any of Haskap's languages;
5. the project was never used, where the agent's record of its tool calls would show it
   (`harness/host/evidence.py`). Where no record can show it, Haskap says "not known" and never
   takes that as a reason by itself.

Only when these leave it unclear (a refusal inside a long answer or after files changed, something
promised that was not made) does a small connected model read the final answer, once, and pick one
word of the same short list (`harness/host/answer_reader.py`). That request counts in the run's
spending. A step that plainly did its work is never read.

**What it does:**

| Why | What happens |
| --- | --- |
| It would not use the project, or said it cannot do this kind of work | The next model on your own list does it: a saved agent's list, Haskap's, the run's second model and reviewers, your other agents' lists, then your other connected plans. A family that gave the same reason is skipped. After four models in all, or at the end of the list, you are asked |
| Safety, or no clear reason | One model of one other family, once, with exactly the same task. If that one does not do it either, you are asked. Haskap never tries your plans one after another, and never rewords, splits or softens a task or adds to it |
| A tool, access or a sign-in is missing | You are asked at once, since another model would miss it too. Once you say it is ready, the same model goes on from its work |
| A usage limit, an outage, an ended sign-in | The next model on your list goes on from the work done so far. With none left the step fails or pauses as before |

A refusal whose words speak of safety counts as safety, whatever reason came with it. A model paid
per use is taken only when it is on one of your lists.

**The next model starts clean.** The project is put back as it was when the step began, and what
the first model changed is kept in the run's folder (`host/set-aside/`), which the line in the Chat
names. Only a model cut off by a limit or an outage, and an agent that leads a team, is followed on
from its work.

**What you see.** Each move is one sentence in the run's Chat and on the step ("Codex would not use
Strix for this step, so Claude Opus 5.5 took it over"). When you are asked, the card says what each model said
and offers **Try** the next model (never after a refusal for safety), **Do it another way** (you say
what to do differently), **Skip this step** (where no later step needs it) and **Stop the run**. The
run waits for you however long it takes, also in Full auto or on a schedule, and notifies you. The
next steps go back to the model you chose, and so does the same step when it is visited again.

**A model you pick wins.** When the run is paused or cut off and you go on with another model
("Go on with …"), every step still to run takes it: also one Haskap had moved to another model or was
asking you about, one its plan had set a model for, and one that is sent back later. It may be a model
that declined the step before; that is your choice, and after it Haskap sends the step nowhere else for
safety by itself. Without a pick, resuming goes on with the model the step had been moved to.

It works the same in routes that run at once, for a team's members and its leader, on another
machine, in a **Fix it** round and for a check: a reviewer that declines gives its place to a
family that made none of the work, and a change is never passed without its review.

Each move is in Activity, in the run's `host/refusals.json` and in its audit log
(`host_step_moved`). Haskap remembers for 90 days which model did not do which entry's work in a
project, and says so when it plans that again. Settings, Memory lists it with the project, where you
can delete it.

**In a conversation** the same holds when Haskap or an agent you invited declines to answer
(`harness/haskap_agents/declined.py`): one other family for safety, the next model on its list when
it says it is not able to, one quiet line saying so, and the conversation stays on the model you
chose. Disagreeing with a plan, critical findings, a question, or saying that nothing in the catalog
fits is not declining.

## Free and non-free entries

Haskap follows Debian's model for entries whose licence is not free ([Debian Policy, chapter
2](https://www.debian.org/doc/debian-policy/ch-archive.html), and the [Debian Free Software
Guidelines](https://www.debian.org/social_contract)):

* **A written list decides, not the entry.** `harness/entries/areas.py` holds the free
  licences by SPDX id; an SPDX expression is read properly (`Apache-2.0 OR MIT` is free when
  either side is, `A AND B` only when both are). A licence not on the list is non-free until
  it is read and added by hand. As in the DFSG's point 6 (no discrimination against fields of
  endeavour), a licence for non-commercial use only is non-free.
* **Each entry is in one area, classified from its manifest.** *main*: its licence is free
  and it runs without anything non-free. *contrib*: its licence is free, but every way it can
  run needs a non-free entry (a skill pack whose only host is Claude Code, an orchestrator
  whose only agent is). *non-free*: its licence is not on the list. A manifest cannot set its
  own area. Today ten listed entries are non-free: Claude Code (proprietary), Academic
  Research Skills (CC BY-NC 4.0), opengrep-rules (the Commons Clause on the LGPL 2.1), Paper2All
  (no licence), and CodeQL, GitHub Copilot CLI, MotherDuck, SteamCMD, the Unity CLI and Unreal
  Engine (each under its vendor's own terms). A free entry's part under a licence that is not
  free (Scientific Skills' what-if-oracle, deepspot-m and rowan: its manifest's
  `nonfree_parts`) is kept apart in `nonfree_upstream/<entry>/<part>/` with its own record, shown
  with its own licence on the entry's card, and asked about before a plan uses the entry; the
  entry's own area is its own licence's. One is in contrib: Android Skills (Apache-2.0), every run of which needs
  Google's Android SDK. Every other listed entry is main.
* **A vendor's program an entry needs is no card of its own.** `adapters/index.yaml`'s
  `requirements` names them (the Android SDK), each with its own manifest, pins, licence and
  installation; the entry that needs it says so (`pack.requires`), installs it with itself
  (one already installed as pinned is kept, never fetched again), asks for its licence before
  it is installed, gives its tools to every run, and on its card says what runs what ("Android
  Skills, run by Claude Code, Codex or OpenCode. Needs Google's Android SDK and your acceptance
  of its licence."), with the program's terms under Needs. Uninstall takes it too unless another
  installed entry needs it. `replaced` maps an old id to the entry that replaced it
  (android-sdk: android-skills): what was saved under the old id (a plan, a workflow, a
  schedule, a request limit, a remembered licence answer, an accepted licence) is the new
  entry's, a plan's step says "(was Android SDK)", and a past run stays credited to what ran.* **The area is a label, not a shelf.** An entry stays on its shelf, in the same search. Its
  credit says the area beside the licence (`MIT`, `CC BY-NC 4.0 · non-free`, `MIT · needs
  Claude Code`), and View workflow adds what the licence allows in one sentence. `harness
  entries list`, `GET /api/catalog` and `GET /api/library` give the area too.
* **Main never requires contrib or non-free**, except as a non-default alternative. Haskap's
  own agent runs on a free program by default: Codex (Apache-2.0) on the ChatGPT plan, as that
  plan's own client, and on an OpenAI key, OpenRouter, the Kimi Platform and a local model's
  server, as a client of Haskap's proxy, which translates its requests to Chat Completions
  where the connection speaks only that; the Kimi Code CLI (MIT) on Kimi Code. On a GitHub
  Copilot plan it runs on that plan's own client, the GitHub Copilot CLI (GitHub's own licence,
  non-free, not a catalog entry), and a catalog entry with a model client of its own reaches
  Copilot re-hosted through it. Claude Code is
  one choice among the plans, and setup never requires it. Where it does run Haskap's agent:
  * **the Claude plan**: it is the plan's own client, and the plan needs it;
  * **two declared exceptions, for one reason: the connection speaks only Anthropic's
    Messages API**, and Haskap's proxy translates Codex's Responses requests only to Chat
    Completions, so Codex has no way to it. On an **Anthropic API key**, Claude Code is a
    client of Haskap's proxy; on the **GLM Coding Plan**, whose endpoint is Z.ai's
    Anthropic-compatible one, Claude Code runs with Z.ai's documented settings. Anthropic's
    and GLM's models stay usable on Codex through OpenRouter.

  `harness/haskap_agents/gateway.py` holds the API key's exception (`CLAUDE_CODE_ROUTES`), and
  `tests/haskap_agents/test_free_core.py` checks, for each kind of connection, which program
  runs Haskap's agent and that only these need Claude Code.
* **Non-free is not part of Haskap, but Haskap carries it** when its licence allows
  redistribution: its pinned source is kept apart in `nonfree_upstream/<id>/`, beside
  `catalog_upstream/` and `system_upstream/`, with the same record and tree hash
  (`scripts/upstream_import.py --non-free`, which refuses a free licence there, and a non-free
  one anywhere else). A binary-only program (Claude Code) is never carried: it is downloaded
  from its publisher, pinned by its hash. A source whose terms do not allow redistribution
  (Rowan's skill, under Rowan's own terms) keeps only its record in `nonfree_upstream/<id>/`:
  Haskap's mirror never copies it (`scripts/build_mirror.py`, PIN_REFUSALS), and each person's
  own install fetches it from its original repository at the pinned commit, accepted only at
  the record's tree hash.
* **Every entry ships its licence text word for word**, in its upstream folder (the tree hash
  covers it; an import without a licence file at its root is refused, unless it is imported in
  part from a repository that licenses each folder on its own and each folder kept carries its
  licence, as Anthropic Skills' skills each do).
* **Haskap asks before using an entry whose licence limits its use.** When a plan names one
  (free for non-commercial use only, or under a vendor's terms), Haskap's questions panel asks
  about that limit, for example "*id* is free for non-commercial use only. Is this work
  non-commercial?", with the free alternative when the catalog has one ("Use *alternative*
  instead"), and a typed answer always possible (`harness/entries/areas.py` `question`,
  `harness/haskap_agents/planner.py` `licence_question`). If the answer is no, or the person
  picks the alternative, the plan cannot use that entry and cannot start with it. In a
  conversation on a project, **Yes, and remember for <project>** keeps that yes for the
  project's later conversations (`harness/haskap_agents/licence_memory.py`); the plan shows it,
  and it can be forgotten from there. Claude Code is not asked about: it runs on your own plan
  or key, under its terms.

## Where an entry works

`harness entries list` shows each entry and, for every kind of connection, whether it works
on this computer or exactly what is missing. The rule is the owner's: **an entry works with
every connection Haskap offers and on every compute option, or it is not supported.** Where a
project does not do something on its own, its adapter makes it work. Today:

| | API key | OpenRouter | Claude plan | ChatGPT plan | Kimi Code, GLM plans | Local model |
|---|---|---|---|---|---|---|
| mini-swe-agent | Yes | Yes | Yes, re-hosted | Yes, re-hosted | Re-hosted; not yet run live | Yes; not yet run live |
| Codex CLI | Yes (OpenAI); translated on an Anthropic key and on a Chat Completions key (GLM, Kimi Platform, Qwen), not yet run live | Translated; not yet run live | Yes, re-hosted | Yes, as the plan's own client | Re-hosted; not yet run live | Translated; not yet run live |
| Claude Code | Yes (Anthropic); translated on an OpenAI key and on a Chat Completions key (GLM, Kimi Platform, Qwen), not yet run live | Translated; not yet run live | Yes, as the plan's own client | Yes, re-hosted | Re-hosted; not yet run live | Translated; not yet run live |
| OpenCode | Not yet run live | Not yet run live | Yes, re-hosted | Yes, re-hosted | Re-hosted; not yet run live | Not yet run live |
| pi | Not yet run live | Not yet run live | Re-hosted; not yet run live | Re-hosted; not yet run live | Re-hosted; not yet run live | Not yet run live |
| AIDE | Not yet run live (OpenAI models given a Haskap name) | Not yet run live | Yes, re-hosted | Yes, re-hosted (its OpenAI models under a Haskap name) | Re-hosted; not yet run live | Not yet run live |
| AI-Scientist-v3 | Claude Code (Anthropic key) or Codex (OpenAI key) agents, through the proxy; not yet run live | OpenCode, re-hosted; not yet run live | Yes, as Claude Code's own client (OpenCode re-hosted on a machine); not yet run live | Codex, relayed on the plan's token; not yet run live | OpenCode, re-hosted; not yet run live | OpenCode, re-hosted; not yet run live |
| GPT Researcher | Not yet run live (Anthropic key tested offline) | Not yet run live | Yes, re-hosted | Yes, re-hosted | Re-hosted; not yet run live | Not yet run live |
| PaperQA | Not yet run live | Not yet run live | Yes, re-hosted | Yes, re-hosted, on GPT-6.1 Sol (see below) | Re-hosted; not yet run live | Not yet run live |

"Not yet run live" means tested offline only: those connections are not connected here.
`tests/entries/test_routes_by_kind.py` checks each of them (an Anthropic key, an OpenAI key,
OpenRouter, the Kimi Code and GLM plans, a local model) offline for one entry of each kind:
Claude Code (Codex on the OpenAI key), mini-swe-agent, Marketing Skills on the host it
chooses, and Bernstein through the agent it chooses. Each request goes through the real
proxy to that route's stand-in (a provider, OpenRouter, a local server, or a plan's own
runtime faked for re-hosting), on a grant minted as a run mints it.

**On both plans, live.** On 2026-11-15 every entry that calls a model was run once on the
ChatGPT plan (GPT-6 Luna) with `scripts/live_entry.py`, and every
one passed every check; each one's requests are in its manifest's `usage` and the plan is in its
`tests.live`. The five skill packs that had never run live (Frontend Slides, Game Dev Skills,
Marketing Skills, Scientific Skills, Superpowers) were run on the Claude plan (Claude Haiku
5.5, 5 requests each). One fit between a project and a model, not Haskap: **PaperQA on the
ChatGPT plan, use GPT-6.1 Sol.** With GPT-6 Luna its own agent answered from the web pages its
search found and marked the answer unsure, in both of two runs (every request still went
through the proxy, on the plan, and was counted); with GPT-6.1 Sol it answered from the given
document, citing it (19 requests). AIDE's first run on GPT-6 Luna failed in AIDE's own reading
of the model's reply; its second passed every check, so it is listed as working.

Every combination marked Yes was run for real on 2026-11-14 or 2026-11-15 with
`scripts/live_entry.py`:

* the entry made its change;
* its requests were on the chosen connection and counted;
* Haskap refused a download piped into a shell;
* its grant was revoked at the end.

**Exceptions, on purpose, and only these.** A cell an entry does not support must be listed
in its manifest under `exceptions:` with a plain reason, which its page shows under "Where it
does not work, on purpose". `tests/entries/test_contract.py` holds every listed entry to every
other cell, and fails on an exception the adapter would in fact support. Today:

* None. Claude Code on the Claude plan runs on a machine too: Claude Code there holds only
  the run's grant, and Haskap's proxy here sends each of its own Messages API requests with
  your Claude sign-in, which never leaves this computer (requests in any other shape are
  refused unsent). A skill pack on the Claude plan on a machine runs on Claude Code the same
  way. Bernstein, Ralph Orchestrator, AI-Scientist-v3 and Gas City run their agents there
  through OpenCode, re-hosted on the plan.

Some refusals are not a cell, and each is declared and shown on the entry page too:

* **A second connection:** Ralph's terminal takes one (its agents open in Ralph's own sandbox),
  and on a machine an orchestrator takes one (with two, its agents each need a jail of their
  own, given only on this computer so far).
* **Platforms:** an entry runs on the platforms its programs are pinned for; on another computer
  the matrix says so. These were pinned on an x86-64 Linux computer: every hash is checked, but
  no run was made on such a computer yet. Linux arm64 (also the Linux VM of a Mac with Apple
  silicon): Anthropic Skills' qpdf, Poppler, Tesseract and browser, BambooAI, Excalidraw, Godot
  AI, godogen, Marp, markdownlint-cli2, Motion Canvas, OCRmyPDF, promptfoo, Scientific Writer,
  Slidev, Strudel, text-to-cad (without netgen and KiCad, published for none there), and
  Graphviz's acyclic, cluster and dijkstra. Macs and Windows: Anthropic Skills' LibreOffice,
  qpdf, Poppler, Tesseract and browser on a Mac, OrcaSlicer in text-to-cad on Windows,
  Kimi CLI on a Mac, promptfoo's `scan-model` and Kokoro's Chinese and Japanese on both, and Pynguin's Fandango on
  Windows.
  A pack skill that needs what is published or built for some of its entry's platforms alone
  names them (`platforms` in `pack.skills`: the 28 Scientific Skills skills not on Linux arm64
  and the 16 not on Windows): it is offered only there, and the entry's page lists such skills
  by platform, saying when this computer does not offer them.
* **Where it runs:** ARTEX runs only on a machine (`compute.local: false`, `compute.machine:
  true`): its multi-service appliance needs a machine's own real Docker, with several non-root
  users at once, which Haskap's single-UID daemon cannot give (`sandbox.needs:
  machine-appliance`). Like the platforms above, that is a declared category of where it runs, not
  a per-connection exception — it works on every connection on a machine, its card marks "Runs on
  a machine you add", and its page's This PC row says it runs on a machine you add. See the
  [machine-appliance RFC](../proposals/machine-appliance.md). Its `test-binaries` entry point adds
  ARTEX's optional Ghidra reverse-engineering sidecar (off in ARTEX's default deployment and in the
  plain `test`), so its `ghidra_*` tools can decompile and analyse native binaries a run finds; the
  sidecar image is pinned in `sandbox.appliance.optional_images` and pulled only for that entry
  point.

What this computer lacks is never counted as an adapter's gap: no machine set up here,
no Xvfb, a kernel without seccomp user notification. The matrix names it, and
`support.adapter_refusal` leaves it out.

An entry's sandbox needs are checked on this computer too: for example, `harness entries
list` says that a display needs Xvfb and how to install it. `harness entries install`
installs what can be installed: the entry's pinned image and the pinned Xvfb. An entry that
calls no model works on every connection.

What a coding agent keeps between runs is each project's own: a run of Claude Code, Codex, OpenCode,
Pi, Gemini CLI, Qwen Code, GitHub Copilot CLI, Kimi CLI, Roo Code CLI, Aider or goose is given the
sessions of the project it works on, and can neither read nor change another project's. A project is
its folder on your computer, so two clones are two projects. To go on with another project's session,
name it by its whole id: this project gets a copy of it. If you move or rename a project's folder, its
sessions wait for you to say so: a run asked to go on with the last session says where the project
was, and its page asks whether this folder is that project. **Yes, it is that project** gives the folder
that project's conversations and all else that entries keep for it, and its scheduled jobs start
there; until then they do not start. Say it only for the project itself: Haskap asks about a copy with the
same name too, and says whether it can tell that this is the same folder. It never decides by what is
in the folder, since a fork holds the same as its original. Nothing may be at the earlier place only
because its drive is not connected. The command is `harness entries moved <where it was> <where it is>`.
`harness entries apart <folder>` takes it back: the conversations are those of the project at the
earlier place again. A link that you leave at the earlier place, to the folder itself, says it too.

When another folder is at the project's own place, such as a fresh clone or a copy you put back, Haskap
takes it for another project until you say so: it begins with nothing, and what the project had stays
kept. The page of every run there asks whether it is that project until you answer, and the run goes on
meanwhile. **Yes, it is that project** gives the folder the conversations of the project that was there
last, from the next run on. After **No, it is another project** you can still say where the earlier project
went. After **Yes** the page of a run that began with nothing says that what was said in it is set aside,
and **No** brings it back. A project's own folder that comes back to its place is known without asking. On
the command line, `harness entries moved` in the folder asks the same, with the command for each answer.

Haskap tells the folders apart by when they were made, where the disk says it, from the first run after
this version on. On another disk every folder is made anew. When Haskap's own folder goes to one, Haskap
notes the project folders in it again at its first start there. A project folder that was replaced after its
last run and before that first start is taken for the project itself, with its conversations and scheduled
jobs.

Some other entries keep what they learned or found between runs, and there too each project has its own
(promptfoo's evals, for example). What such an entry had kept while all projects shared it goes to a project
only when Haskap's records show runs of the entry on no other project. Otherwise the project begins with
nothing, the run says so, and the entry's Setup offers "Use it here". Say yes only if you trust every project
the entry worked on.

Claude-BugHunter can also have one hunt memory for all projects: a run has it when its task has the line
`memory: all projects`. The line counts only in your own words: the task of a run you start, or a step's task as
it stands in the plan you started, also in a workflow you run at set times. It does not count in what another
step handed on, in what the leader of a team asks of a member, in a plan Haskap changed while the run went on,
in a teammate's step, or in a workflow that runs before a merge, whose steps are told the pull request's title
and files. The run then keeps to its own project's memory, and its outcome says so.

There are three ways an entry runs on a plan. Each is checked against that plan's rules in
[providers-policy.md](../models/providers-policy.md#catalog-entries-on-a-plan).

* **As the plan's own client.** Codex on the ChatGPT plan: Haskap's proxy sends its requests
  with the plan's token, which never enters its sandbox. Claude Code on the Claude plan: it
  uses its own sign-in, and its sandbox can reach only Anthropic, through an allow-list gate.
* **Re-hosted.** An entry whose model client is not the plan's own runs its own loop,
  prompts and tools unchanged: mini-swe-agent on either plan, Codex on the Claude plan,
  Claude Code on the ChatGPT plan. Its requests are answered by a session of the plan's own
  client (Claude Code or Codex) that has none of its own tools, only the entry's, offered by
  their own names over MCP. When the plan's model calls one, the call goes back to the entry,
  which runs it in its own sandbox under Haskap's command check. The entry's result answers
  the waiting call, and the same turn goes on. Chat Completions, Messages and the Responses
  API are all answered.
* **Translated.** Wherever the provider does not speak the entry's own protocol, Haskap's
  proxy translates: on OpenRouter, on a local model's server and on an API key whose provider
  speaks only Chat Completions (the GLM API, the Kimi Platform, the Qwen API), Codex's
  Responses requests and Claude Code's Messages requests are sent as Chat Completions; on an
  OpenAI key, Claude Code's as Chat Completions; on an Anthropic key, Codex's as Messages. Their
  answers are translated back, so the entry's own client runs unchanged on the run's model.
  So are errors: a prompt longer than the model's window is refused as the client's own
  provider says it, which Claude Code reads to compact. A client that does not know the run's
  model is told its context window (Claude Code for any model not Anthropic's, Codex for one
  below its 272,000-token fallback), so it compacts in time.
  `harness/providers/translation.py` is the one rule, and the support matrix holds every entry
  to it: a connection is supported only when the entry's client reaches every provider of it.

**AIDE on the ChatGPT plan.** AIDE sends any model named `gpt-*`, `o1`..`o9` or
`codex-mini-latest` to OpenAI's own address, whatever its base URL says. Its adapter gives it
the run's model under a name of Haskap's (`haskap-run-model`), which AIDE's own rule sends to
its OpenAI-compatible client at Haskap's proxy. The proxy reads that name back as the run's
model, on that run's grant alone (`LaunchPlan.model_names`); a name can stand only for the
run's own model. So AIDE works on the ChatGPT plan (re-hosted), on an OpenAI key, and with a
local model named `gpt-oss`.

## Coding agents

Besides the host agents (Claude Code, Codex, OpenCode) and mini-swe-agent, three coding agents
run on every connection, the plans re-hosted:

* **OpenHands:** its software-agent SDK's default agent, run as the SDK's own standalone
  example runs it. Its main repository is now a desktop app, and its CLI is no longer
  maintained. Each terminal command is checked first by the SDK's PreToolUse hook (Haskap's
  shared hook, told its shell tool is `terminal`). Its browser tool is offered, on the run's relay browser. It reads the project's own skills and AGENTS.md, and its sub-agents are offered with a `subagents: on` line. A `preset:` line picks another of its presets: `gemini`, `gpt5` (apply_patch for its edits) or `planning` (its read-only planning agent, whose PLAN.md is the run's report). A `tools:` line adds its other tools: `glob`, `grep`, `apply_patch`, `gemini` (its four file tools), `planning_file_editor`, `ask_oracle` (a second opinion from the run's model) and `tom` (its Tom agent's tom_consult and sleeptime_compute, on the run's model; it reads the conversations of the same project, and what it and OpenHands note about you is there in every project). `delegate`, which upstream keeps only to read old
  sessions, is the one tool not offered: its task tool (`subagents: on`) replaced it.
  * **Sub-agents:** `subagents: on` gives it OpenHands' own built-in ones (general-purpose,
    bash-runner, code-explorer, web-researcher) and those of your project (`.openhands/agents`).
    Their commands are checked like its own.
  * **Workflows:** with `tools: workflow` it can write a short script that gives parts of the work
    to many sub-agents at once. The script runs in a process of its own that can open no file, start
    no program and reach no network; only the sub-agents it asks for do the work (Linux).
  * **Child conversations:** with `tools: start_child_conversation` the run is on OpenHands' own
    agent server, inside the run's sandbox, and it can start agents that work beside it, each in a
    git worktree of its own when your project is a git repository. The run ends when all have
    ended; `child-conversations/` in its results holds what each answered and a patch of what it
    changed in its worktree (nothing of it is merged for you; its branch stays in the repository).
* **Claude Code on Linux** goes further than one headless turn. In a task:
  * **Its own options:** a `claude:` line takes its command line's own (`claude: --effort high
    --add-dir docs`, `--agent`, `--permission-mode plan`, `--system-prompt`, `--json-schema`,
    `--worktree` and the rest). One that Haskap decides (`--model`), that would turn a check off,
    or that needs your screen or claude.ai account is refused, with the reason.
  * **Sessions** are kept in the home Haskap keeps for it: `claude: --continue` goes on with the
    project's last one, and `claude: --resume <id>` with the one named; `--fork-session` branches it.
    The run's result names its id.
  * **Memory:** it keeps its notes about each project from run to run, as it does by itself. What its
    agents keep about you (`memory: user`) is there in every project.
  * **Plugins:** `claude: --plugin-dir <folder>` gives a plugin of your project, and the plugins its
    settings turn on (`enabledPlugins`) come from the marketplaces they name, each pinned the first
    time. Their hooks, tool servers, language servers and watchers start through Haskap's checks; a
    hooks module, which is code inside Claude Code itself, is not given. What a plugin keeps between
    runs (`${CLAUDE_PLUGIN_DATA}`) is each project's own.
  * **Workflow scripts, agents' memory, worktrees and tool servers of their own** work, and so do a
    skill's `!` lines, each checked first. `claude: CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` turns
    its agent teams on.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. It asks you there about what your settings do
    not allow; every command it runs, your own `!` lines too, is checked first; `/exit` ends the run.

  A saved agent's turn, a Claude Code an orchestrator drives, and Claude Code on Windows and on a Mac
  run without these.
* **OpenCode on Linux** does more too. In a task:
  * **Its own options:** an `opencode:` line takes those of `opencode run`: `--agent <name>`,
    `--file <file>`, `--worktree <name>` (its worktree is in the project's `.opencode/worktrees`,
    so what is done there is in the run's change), `--title`, `--thinking`, `--archived`, and
    `OPENCODE_FLAGS=<names>` for what its project is still making (its to-do tool, schedules,
    artifacts). One that Haskap decides (`--model`, `--auto`) is refused, with the reason.
  * **Sessions** are kept in the home Haskap keeps for it: `opencode: --continue` goes on with the
    project's last one, `opencode: --session <id>` with the one named, `--fork` branches it. The
    run's result names its id.
  * **Your project's skills** (`.opencode/skills`, `.agents/skills`, `.claude/skills`), **formatters**
    and `experimental` settings are given. A formatter, like any program OpenCode itself starts, is
    checked first and never sees the run's grant.
  * **Its Code Mode and its own tools** (sessions, worktrees, schedules while it is open) are on;
    pictures too, when a connection makes images. Web pages are read through Haskap.
  * **Its own terminal** (its `terminal` entry point) opens in your browser, with its undo and its
    questions: start it from the entry's page, then open the run's live preview. `opencode: --mini`
    opens its smaller one. Every command it runs, your own `!` lines too, is checked first; `/exit`
    ends the run.
  * **Its small model**, which names its sessions, is the run's own model;
    `opencode: --small-model <model>` takes another of the run's connection.
  * **Its own web page** (its `web` entry point) opens in your browser at an address of this computer's
    own while the run is open. The run's page shows the link that signs you in: it works once, and Enter
    there makes a new one. The page's sessions are the kept ones; an `opencode: --continue` line brings the
    last into this run's working copy. Files you give it from your Library are read there too. A command of the run cannot sign in to it, and each program the
    page starts, in its terminals or as a tool server you add there, is checked first and never sees the
    run's grant.

  A saved agent's turn, an OpenCode an orchestrator drives, and OpenCode on Windows and on a Mac
  run without these. This version of OpenCode runs no language servers.
* **pi on Linux** too. In a task:
  * **Its own options:** a `pi:` line takes those of its command line: `--thinking high`,
    `--tools read,grep`, `--exclude-tools`, `--system-prompt`, `--append-system-prompt`, `--name`,
    `--no-context-files`, a file or picture of your project it starts with (`pi: @shot.png`), and
    your project's own `--extension`, `--skill`, `--prompt-template` or `--theme` file. An
    extension's own options work with the line that loads it. One that Haskap decides (`--model`)
    is refused, with the reason.
  * **Sessions** are kept in the home Haskap keeps for it: `pi: --continue` goes on with the
    project's last one, `pi: --session <id>` with the one named, `pi: --fork <id>` branches it. The
    run's result names its id.
  * **Your project's settings:** with `pi: --approve` its `.pi/settings.json` is given too, but for
    what is the run's (its model, its shell, its npm, where sessions go).
    The pi an orchestrator runs is given them the same way, each session its own folder's.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. Every command it runs, your own `!` lines too,
    is checked first; `/quit` ends the run.

  A saved agent's turn, a pi an orchestrator drives, and pi on Windows and on a Mac run without
  the rest of these.

  It searches the web and reads pages with Haskap's own search and page reading, in every run of it
  and on every system: pi has no web tools of its own, so Haskap adds `search` and `fetch` to its
  tools. `pi: --tools` names the ones to keep, theirs too.
* **Roo Code CLI on Linux** too. In a task:
  * **Its own options:** a `roo:` line takes those of its command line: `--mode architect` (or a
    mode of your project's `.roomodes`), `--reasoning-effort high`, `--consecutive-mistake-limit`.
    One that Haskap decides (`--model`, `--terminal-shell`) is refused, with the reason.
  * **Sessions** are kept in the home Haskap keeps for it: `roo: --continue` goes on with the
    project's last one, `roo: --session-id <id>` with the one named. The run's result names its id.
  * **Questions:** when Roo Code asks something, you are asked on the run's page and it waits; with
    no answer it takes the first one it suggests.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. `roo: --require-approval` has it ask you before
    each step. Every command it runs is checked first; Ctrl+C twice ends the run.

  A saved agent's turn, a Roo Code an orchestrator drives, and Roo Code on Windows and on a Mac run
  without these.
* **Kimi CLI on Linux** too. In a task:
  * **Its own options:** a `kimi:` line takes those of its command line: `--plan`, `--thinking`,
    `--max-steps-per-turn 40`, `--skills-dir <folder>`, `--agent okabe`. One that Haskap decides
    (`--model`, `--config`) is refused, with the reason.
  * **Sessions** are kept in the home Haskap keeps for it: `kimi: --continue` goes on with the
    project's last one, `kimi: --session <id>` with the one named. Its web page and its visualizer
    list them too.
  * **Its web page** (its `web` entry point) opens from the run's page with a key good for one opening,
    kept in that browser from then on. A command of the run can neither open the page nor act in it.
  * **Your project's own parts:** `kimi: --plugin <folder>` gives a plugin's skills and tools,
    `kimi: --mcp-config-file <file>` its MCP servers, and `kimi: --agent-file <file>` an agent of
    your own. Each program these start is checked first and never holds the run's key. An agent file
    that names Python code of the project is refused: that code would run where the key is.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. Ctrl+X is its shell mode, `kimi: --yolo` has it
    stop asking you before each step. Every command is checked first; `/exit` ends the run.
* **Gemini CLI on Linux** too. In a task:
  * **Its own options:** a `gemini:` line takes those of its command line: `--approval-mode plan`,
    `--policy <file>`, `--worktree`. One that Haskap decides (`--model`, `--sandbox`) is refused,
    with the reason.
  * **Sessions and memory** are kept in the home Haskap keeps for it: `gemini: --continue` goes on
    with the project's last session, `gemini: --resume <id>` with the one named. What you ask it to
    remember is kept too.
  * **Extensions:** `gemini: --extensions <folder>` gives an extension of the project. Each program
    it starts is checked first and never holds the run's key.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. Every command is checked first, those you type
    after `!` too; `/quit` ends the run.
* **GitHub Copilot CLI on Linux** too. In a task:
  * **Its own options:** a `copilot:` line takes those of its command line: `--mode plan`,
    `--attachment <file>`, `--agent <name>`, `--share`. One that Haskap decides (`--model`) or that
    needs its GitHub sign-in is refused, with the reason.
  * **Sessions** are kept in the home Haskap keeps for it: `copilot: --continue` goes on with the
    last session, `copilot: --resume <id or name>` with the one named.
  * **Plugins:** `copilot: --plugin-dir <folder>` gives a plugin of the project. Its hooks and
    servers run through Haskap's checks and never hold the run's key.
  * **Your project's agents** (`.github/agents`, `.claude/agents`) work as without Haskap. The MCP
    servers an agent file brings are started, each through Haskap's checks, with a
    `copilot: --trust-folder` line; without it the agent runs without them and the run says so.
  * **GitHub's own MCP server** (repositories, issues, pull requests, workflow runs): connect
    GitHub on Copilot CLI's page. It reads what your token can see, and asks you, with all it
    would send, before it changes anything there. `copilot: --add-github-mcp-toolset <name>`,
    `--add-github-mcp-tool <name>` and `--enable-all-github-mcp-tools` give it more of the
    server's tools. Your token never enters the sandbox.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. Every command is checked first, those you type
    after `!` too; `/exit` ends the run. An agent whose file was written while it runs can be chosen
    there (`/agent`): what its MCP servers start is checked as it starts, and none sees the run's key.
* **Qwen Code on Linux** too. In a task:
  * **Its own options:** a `qwen:` line takes those of its command line: `--approval-mode plan`,
    `--max-session-turns 20`, `--json-schema <file>`, `--worktree`. One that Haskap decides
    (`--model`, `--sandbox`) is refused, with the reason.
  * **Sessions and memory** are kept in the home Haskap keeps for it: `qwen: --continue` goes on
    with the project's last session, `qwen: --resume <id>` with the one named, and
    `--fork-session` with a copy of it.
  * **Other models:** `qwen: --advisor <model>` and `--fallback-model <model>` take another model of
    the run's own connection.
  * **A project you trust:** `qwen: --trust-folder` gives its hooks and, with `--experimental-lsp`,
    its language servers (`.lsp.json`); `qwen: --extensions <folder>` gives an extension of the
    project. Each program these start is checked first and never holds the run's key. A chat channel
    an extension brings is left out, and the run's result says so: its code would run where the key
    is.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. `qwen: --resume` there lists the kept sessions.
    Every command is checked first, those you type after `!` too; `/quit` ends the run.
  * **Its Web Shell** (its `web` entry point) opens in your browser at an address of this computer's own
    while the run is open: its chats, files and terminal. The run's page shows the link, with the run's
    key in it, which no command of the run can read. Its kept sessions are listed there, and files you
    give it from your Library are read there too. It takes
    `--approval-mode`, `--experimental-lsp` and `--trust-folder` lines.
  * **Its own command line** (its `commands` entry point) opens in your browser: `mcp add`,
    `extensions install`, `hooks`, `memory`, `sessions`, `agents`, `board`, `review`, `daemon`,
    `sandbox`, and `qwen` itself, typed one after another; the task, when there is one, is the first.
    What you set up there (tool servers, extensions, settings, skills, `QWEN.md`) is kept, and its
    other runs have it. Every program these start is checked first and never holds the run's key.
    `auth`, `update` and `serve` are Haskap's to do, and say so.
  * **A remote MCP server** is reached once a task names it: `mcp: https://...` on a line of its own.
    From then on your runs reach that one without the line. One that needs you to sign in on its web
    page (Linear's, Notion's, Sentry's) is refused the first time, and the run's page has Connect: sign in
    in your own browser, start the run again, and every run of Qwen Code has its tools, its command line
    too (an `mcp:` line works there as well). The sign-in stays on your computer, outside the run, and is
    renewed by itself. A tool the server says only reads is used at once; before any other you see what it
    is given, and it is called only when you say yes. Disconnect is in Qwen Code's Setup. A service that
    takes only sign-ins of an OAuth app of your own then asks for that app's client ID. A message the
    server sends by itself between two requests (its list of tools changed) is seen in the next run.
  * **GitHub:** with your GitHub account connected (your own Enterprise Server too), it reviews a pull
    request by its number (`/review 12`, `qwen review`), `autofix-pr` works, and its commands have
    GitHub's own `gh`, and `git` for your repositories there. Your token stays on your computer, outside
    the run. Reading goes through; anything else (a review, a comment, a push with its commits) is shown
    to you first, and sent only when you say yes.
  * **Not there yet:** `batch`, which uses DashScope's own batch service with a key of its own: Haskap's
    connections do not carry it, and what it costs would not count in the run's limits.
  * Its messaging channels (`qwen channel`) are off until messaging from a phone is tested.
* **Aider** keeps its chats and has its own terminal too:
  * **Chats** are kept in the home Haskap keeps for it: `aider: --restore-chat-history` goes on with
    the project's last one, `aider: --session <id>` with the one named. The run's result names its
    id.
  * **Other models:** `aider: --weak-model <model>` (its commit messages and summaries) and
    `--editor-model <model>` (its architect mode's edits) take another model of the run's own
    connection.
  * **Its own terminal** (its `terminal` entry point, Linux only) opens in your browser: start it
    from the entry's page, then open the run's live preview. It asks you before each command it
    suggests, `aider: --yes-always` has it not ask. Every command is checked first, those you type
    after `!` too; `/exit` ends the run.
  * **The web:** Aider gives its model no tools, so Haskap has it ask in its replies: it writes what
    it wants searched for or which page to read, gets the answer as the next message and goes on with
    the task. In its terminal it asks you before each, as before it adds a page to its chat, and
    `/search <words>` there searches for you, beside Aider's own `/web <address>`.
* **Codex CLI on Linux** is driven through its own app server (`codex app-server`), the server its
  editor extension uses, so that what `codex exec` leaves out works too. In a task:
  * **Questions:** when Codex, or an MCP server it uses, needs an answer, it asks you on the run's
    page and waits.
  * **Goals:** a `codex: --goal` line makes the task its goal, and it goes on turn after turn until
    it is done, blocked or out of `codex: --goal-tokens <number>`. Codex can also set itself one.
  * **Sessions** are kept in the home Haskap keeps for it: `codex: --resume last` (or a session's
    id or name) goes on with one, `codex: --fork <id>` branches it.
  * **Memories** (off, as in Codex itself): with a `codex: --enable memories` line it is given what
    it learned in this project before, and at the end of the run it learns from sessions at least some
    hours old.
    That takes model requests of its own.
  * **Pictures:** its own image tool is on when a connection that makes images is; each picture is
    charged and limited as any image a run makes, and is among the run's results.
  * **Sub-agents:** on an OpenAI model that works in code mode (OpenAI key or ChatGPT plan) it uses
    their second version, as Codex itself does; elsewhere the first.
  * **Plugins of your project:** `codex: --plugin <folder>` gives a Codex plugin's skills, MCP
    servers and hooks, the servers and hooks through Haskap's checks. Its apps are not given: they
    need Codex signed in to ChatGPT, which never enters the sandbox.
  * **Its review model:** `codex: --review-model <model>` has its reviews (`/review`, and its
    `review` entry point) use another model of the run's own connection.
  * `codex: --image <file>` shows it a picture of the project, `codex: --output-schema <file>` has
    it answer as a JSON schema says, and `codex: --disable <feature>` turns one of these off.
  * **Its own terminal** (its `terminal` entry point) opens in your browser: start it from the
    entry's page, then open the run's live preview. Every command it runs, your own `!` lines too,
    is checked first; `/quit` ends the run. The lines above work there, but for `--goal` (use its
    `/goal`) and `--output-schema`. Only your page can type there or read it, no command of the run.

  A review, a Codex an orchestrator drives, and Codex on Windows and on a Mac run as `codex exec`
  without these. Codex's own browser and computer use belong to its desktop app and are not in the
  command line program.
* **goose:** its own release build, headless (`goose run`), with its default platform tools.
  It runs commands with no hook of its own, so every program it starts is checked at the
  kernel (execve-audit). It is started as itself, so a task that names a command is never
  checked as one. Its sessions are kept in the home Haskap keeps for it: a `session: <name>`
  line names a run's session, and a `resume: last` line (or `resume: <session name or id>`)
  continues one headless, as `goose run --resume` does.
  * **Its interactive chat** (`goose session`, its `terminal` entry point, Linux) opens in a
    terminal in your browser: start it from the entry's page, then open the run's live preview.
    You type in goose's own terminal, with its own commands (`/model`, `/mode`, `/extension`,
    `/edit`...), under the same sandbox, checks and limits as any run. Closing or reloading the
    page ends nothing; `/exit` ends the run. A task is optional: with one (or a `recipe:` line)
    it starts on that and goes on as a chat, and every line above works there too
    (`resume: last` continues a kept session). Only your page can type there or read it, no command of
    the run.
  * **MCP servers and plugins of your own** run in it on Linux: a recipe's own extensions, a
    `goose: --with-extension "<command>"` line, `/extension` in its chat, and the hooks and MCP
    servers of the project's plugins (`.agents/plugins`). goose there holds no model grant for
    them to read: Haskap's relay in the jail adds it to goose's own requests alone, and every
    program they start is checked as goose's are. That holds too where Bernstein or Spec Kit
    runs goose as its agent. A remote server is reached only when an
    `mcp:` line of yours names it; one of its own settings is, once a line named it. On Windows such a program is refused.
  * **Its command line** (its `commands` entry point, Linux) opens in your browser: `goose
    configure`, `goose plugin install`, `goose skills list`, `goose session list` and `export`,
    `goose recipe`, `goose schedule`, and `@goose <words>`, which has seen the commands you typed.
    What you set there, and the plugins and skills you add, are in its other runs too. A key typed
    into `goose configure` is not kept: models are connected in Haskap.
  * **Schedules:** `goose schedule add`, or its own schedule tool in a chat, keeps a recipe with its
    times. Haskap starts each one as a run of its own on that project, also when goose is closed;
    its Setup lists them, each with Turn off. A job waits until you turn it on again when a run
    changed it or a file it names; its page says which. A file only its instructions name, such as
    a journal it keeps, its own runs may write without that.
  * **Its server** (its `serve` entry point, Linux) gives goose to an editor or to goose's own app
    on this computer. The run's page shows the address and the key to enter there. It closes with
    the run.
  * **Extensions in a container** (Linux): a `goose: --container <image>` line runs its extensions, its
    own built-in ones too, in a container of that image on Haskap's own container daemon, with the
    working copy at its own path. The daemon starts with the run and ends with it; your own Docker is
    outside the sandbox, so a container already running there cannot be named. The image comes from
    Docker Hub, GitHub, GitLab or Quay, or from the registry its name gives. goose's shell and file
    tools stay in the run's sandbox, as goose itself has it. In its command line the container is
    called `haskap-goose` (`goose session --container haskap-goose`).
  * Its Telegram gateway is off until messaging from a phone is tested.
* **jcode:** its own release build, headless (`jcode run`), its model through a provider profile
  of its own at Haskap's proxy. Its own tool hook lets a call through when the hook fails, so
  Haskap does not rely on it: every program jcode starts is checked at the kernel (execve-audit),
  and its shell is Haskap's, which also puts the command line jcode hands over in a variable back
  where that check sees all of it.
  * **Its own agents** (its swarm) are offered: it starts them for parts of the task when it sees
    fit, or with an `effort: swarm` line sets out to. They share one more process in the same
    sandbox, on the run's model and within its limits. Each more of them takes about 1.5 MB: a
    run with twelve waiting on the model took 87 MB in all on Linux (24 December 2026).
  * **Its sessions and its memory** of a project are kept for that project's runs; what it
    remembers of you is there in every project. A `resume: last` line (or `resume: <session id>`,
    named at the end of each run) continues one in the new working copy, on the run's model.
  * An `effort:` line sets how hard it thinks (`low`, `high`...), a `video:` line gives it a clip
    from the working copy or your Library, and an `mcp:` line a remote MCP server of yours. The
    project's own servers (`.jcode/mcp.json`, `.mcp.json`, `.claude/mcp.json`) start through
    Haskap's checked server.
  * **Its browser tool** works in the browser Haskap runs for the run (its relay: every page
    checked, counted and recorded; a login, a payment or a purchase waits for you). Upstream it
    drives your own browser through an extension, Browser Agent Bridge: here the same extension's
    own two scripts, pinned and unchanged, run on Haskap's browser, so each action (open, read,
    click, type, fill in, upload, picture, frames, forks, parallel tabs, scouting, batches) answers
    as upstream's does. What it downloads it can read during the run.
  * **Your own browser**, with a `browser: mine` line (or `browser: mine firefox`): its browser tool
    then works in the browser you connected to jcode yourself, once, with its own `jcode browser
    setup` (its extension and its small program, on this computer). The sandbox never reaches that
    browser: Haskap does each action for it. It asks you once a run whether jcode may use your
    browser and read its pages, and then before each thing that opens, clicks, types, fills in,
    runs or uploads, with every word of it; you can allow everything on one site for the run.
    There its login filling from your Bitwarden vault works as upstream's.
  * **Its mail and calendar tools** work once you connect your Google account on jcode's page (your
    own OAuth client, as jcode's own sign-in uses; what you leave out on Google's page is not
    offered). The sandbox never holds that sign-in: Haskap does each request outside it. Searching
    and reading go straight through. Before each email it sends, each draft, deletion, label and
    calendar change you see it whole (every recipient, the text, each attachment's name and size)
    and say yes or no; label changes, drafts, moves to the trash and events that email nobody you
    can also allow for the rest of the run. Until you connect it, the two tools are off.
  * **Its report to its maintainer** (`maintainer_feedback`): Haskap shows you exactly what it
    would send to jcode's service, and sends it only on your yes.
  * **Your Mac** (`macos_computer_use`; upstream has this tool on a Mac only): jcode can look at your
    screen, click, type and work your apps. Its sandbox cannot, so Haskap has the pinned jcode do
    each allowed action outside it. It asks once a run whether jcode may look, and then before each
    thing that changes something, with every word of it; you can allow all but its scripts for the
    run, and each AppleScript is always shown. macOS itself asks you to let Haskap record the screen
    and control the computer. Not yet tried on a Mac.
  * **Its wake-ups** (its schedule tool) go on working after the run ends. Upstream a server of
    jcode's stays running to fire them; here Haskap does, while it is open (one missed while it was
    closed fires when it opens). At its time Haskap starts a run of jcode's `wake` entry point in the
    same session (or a new one, as jcode set it), on a new copy of the project it was set in, and
    what it changes waits for your decision. These runs have a spending limit of their own, on
    jcode's Setup, which lists each wake-up with Turn off. A later run can list and cancel them.
  * **jcode on jcode itself:** its `selfdev` entry point gives it a copy of its own source at the
    pinned commit and the tools it builds itself with (Rust 1.99.1, fetched the first time, as the
    source is); what it changed is kept as a patch. A checkout of jcode, or of Jcode Desktop, as
    your project does the same with the entry point `change`, as jcode itself switches it on there.
    Its Rust packages are fetched outside its sandbox, which itself builds offline. The jcode Haskap
    pins is never changed: when a run built one, you are asked whether jcode's later runs use it,
    and it is forgotten on jcode's Setup. Reloading a running jcode has no meaning here (none stays
    running), and Jcode Desktop's own window is not opened.
  * **Its own terminal screen** (the entry point `terminal`; Linux only): `jcode` as it is on your
    computer, in a page of your browser that you type in, with its commands, its session list, its
    agents and its pictures and diagrams. It works on the working copy in the same sandbox: every
    tool above works there, a line you begin with `!` is checked as its own commands are, and
    nothing it starts can read the run's grant. Only your page can type there or read it, no command
    of the run. A page you close or reload ends nothing; `/quit` does, and the session is kept. A file it opens for you to edit opens in this computer's own
    editor (nano, vim...), there. Once you leave it, jcode reads the conversation through on the run's
    model and keeps what is worth remembering, as it does anywhere; its screen says so and closes
    when it has.
  * **Its voice**, on that screen (Linux only). `/voice` or Ctrl+Space turns what you say into words
    once you connect your Nari Labs account on jcode's page. `/jarvis`, or a "jarvis: on" line, has it
    speak its replies: in the voice of a speech service you connect (any that takes OpenAI's speech
    request, one on this computer too), or else with this computer's espeak-ng or Haskap's own voice.
    With "jarvis: always" it listens all the time while its screen is open and is told what was meant
    for it by TypeSafe's Jev, once connected; "jarvis: screen" lets it know which windows are open, on
    the Niri desktop. Haskap asks once a run before it uses the microphone, before the speakers and
    before the windows; it records nothing while the computer is locked when it always listens. The
    sandbox has no sound: Haskap records and plays outside it, and asks your speech service and
    TypeSafe there with your keys; only jcode's screen can have it do so, not a command it runs.
    jcode's own program speaks to Nari Labs itself, over a connection Haskap passes on as it is: your
    Nari key is in the process of jcode's screen alone, which neither a command nor any tool of its
    model can read. This needs Linux 5.19 or newer, and a run on this computer. A jcode that a run
    built itself is not given that key, so it cannot listen; it can speak.
  * **Its Jev decisions**, in every run once you connect TypeSafe: they pick the memories a task needs
    (without them jcode has its memories but no search in them) and take over parts of its browser work.
  * **Its ambient mode:** the `ambient` entry point has it look after a project in the background. It
    is off until you start it on that project (with words of your own for it, if you like). It then
    merges and corrects its memories, reads what the last sessions did, does small work it thinks you
    want, and says itself when it wants to look again: at the soonest in 5 minutes, and in 2 hours
    when it names no time, as jcode's own. Haskap starts that next cycle as a run of its own on the
    project as it is then, on its scheduled jobs' spending limit, while no other jcode run is going;
    each change waits for you. Before it changes code it asks for your permission, with its plan. What
    it tells you comes as a notification in Haskap, and to your Telegram, a Discord channel, your
    phone through ntfy, or your email, once you connect them on jcode's page. Its Setup lists each
    project it looks after, with its next time and Turn off.
    Such a cycle searches the web through Haskap and reads pages in its browser; jcode gives it no
    MCP servers. What you write back in Telegram, Discord or by email does not reach it: you answer
    in Haskap.
  * **Its desktop helpers** (Linux only), each off until you switch it on in jcode's Setup, **On your
    desktop**. They need your Nari Labs account, as its voice does, and run while Haskap does.
    * **Talk key:** hold it in any window and speak; let it go, and your words are sent to the jcode
      screen that is open (the one that listens all the time, else the one opened last). A
      notification names that screen and stays while your microphone records; without something
      visible, on a locked computer or before your yes to the microphone in that run, nothing is
      recorded. Your desktop asks you which keys (KDE, GNOME 48 or newer, Hyprland), and tells Haskap
      of those alone. The Copilot key, Fn and Right Shift are keys no desktop gives an app: Haskap
      reads them from the keyboard you choose, if your account already may. That right (the group
      `input`) lets every program you start read every key you press, passwords too; Haskap neither
      asks you for it nor changes it. With no screen open, the key can open one that listens all the
      time, when you switched that on.
    * **Icon:** in the status area while a jcode screen with voice is open; it says whether it
      records, and a click pauses it or goes on. GNOME shows it with its AppIndicator extension.
    * **Waybar meter:** jcode's own, and its count of sessions, fed by Haskap. The Setup shows the
      lines for your Waybar settings; Haskap does not change them.
    The meter, the icon and a click are for one screen at a time. If you run a jcode of your own with
    its `companion` on the same key, both would hear it: give one of them another key.
    Haskap's web search and page reading take the place of its own two. Its telemetry, update checks and transcript sharing
    are off. On Windows it is not offered: it
    starts commands through cmd.exe itself, where Haskap has no shell of its own to put.
* **mini-swe-agent:** its own agent on the task, every command checked first by its
  environment class. Its commands run in the working copy; a first task line `environment:
  docker IMAGE` runs them in a container of that image on Haskap's container daemon, the working
  copy at its own path in it (Linux), and `environment: modal IMAGE` in a sandbox in your own
  Modal account: you connect Modal in the entry's Setup, each run asks you before it starts one,
  your working copy is sent there, and what the agent changed is brought back before the sandbox
  is ended. Its `terminal` entry point opens it with you at it, in a terminal in your browser
  (Linux): it asks before each command, `/u` lets you type the commands, `/y` lets it go on by
  itself, Ctrl-C interrupts it, and it takes a next task when it is done. Its `swebench` entry point runs mini-extra's SWE-bench (`swebench:` lines
  give its options: `--subset verified --split test --slice 0:5 -w 2`, or `-i <instance>` for
  one instance), each instance in its own container on Haskap's container daemon, every
  command checked before it runs there; its datasets come from the Hugging Face Hub or a
  dataset folder of the working copy, its images from Docker Hub, and its predictions
  (preds.json) and trajectories are the run's outputs. Each run's trajectories are kept for its
  project, and its `inspect` entry point opens those in its inspector, its terminal UI, in a
  terminal in your browser (Linux). `config: swebench_modal` runs each instance in your Modal
  account instead. Its `programbench` entry point runs mini-extra's ProgramBench (`programbench:`
  lines: `--slice 0:5`, `--filter`, `-w 2`, `--redo-existing`); its containers ask for 20 CPUs
  and 60 GB each, as that benchmark's rules say (`set: environment.run_args=[...]` changes it).
* **Hermes Agent:** its `terminal` entry point opens it in a terminal in your browser (Linux): talk
  to it, or start with one of its other commands, a line `command: sessions list`, and type the
  next ones there. A line you type
  after `!` is checked first, as its own commands are. In a task and in the terminal, a first line
  `options:` gives its own chat options (`--resume latest`, `--continue NAME`, `--skills NAME`,
  `--toolsets`, `--reasoning high`, `--image FILE`, `--max-turns`, `--worktree`, `--checkpoints`;
  `--tui` in the terminal), and `environment:` says where its commands, files and code work: the
  working copy, `docker IMAGE` (a container on Haskap's container daemon, Linux), or `modal` and
  `daytona` (a sandbox in your own account, connected in Setup: each run asks you before it starts
  one, sends your working copy there and brings back what changed). Without an image its own
  sandbox image is used. `advisors: MODEL, MODEL` is its Mixture of Agents: other models of your
  connection that read what you asked and advise the run's model, once for each thing you ask, or as
  `advice: every step` or `advice: every 3 steps` says; each of their requests counts in the run's
  limits.
  Python packages it installs with `pip` stay with your project: its commands and code there find them
  in later runs, another project's do not. An extra of its own is for every project, whether you add it
  in Setup or one of its tools installs it in a run; for the second, Haskap installs it once more, from
  Hermes Agent's own lock file, before its next run.
  Its `batch` entry point is its own batch runner: it answers many prompts side by side, each with
  an agent of its own, and keeps each whole conversation with its tool calls (`trajectories.jsonl`)
  and statistics of its tools (`statistics.json`). The prompts are the lines of the task, or the
  file of your project a line `prompts: FILE.jsonl` names (each line a prompt, or its own object
  with a `prompt` and, for a container, its `image`). `options:` gives its own options
  (`--num_workers 4`, `--batch_size 10`, `--distribution research` for which tools each prompt gets,
  `--max_turns 10`, `--run_name NAME`, `--resume`, `--max_samples`, `--reasoning_effort`,
  `--ephemeral_system_prompt`, `--prefill_messages_file`); its work is kept in your project's
  `data/NAME`, where `--resume` goes on with it. With `environment:` each prompt has an empty
  container or sandbox of its own. It leaves out, as it always does, a conversation in which the
  model showed no reasoning.
* **Strix:** its agents' commands run in its own containers on Haskap's container engine, each
  checked first. `strix:` lines give its options; a file one names (`--config`, `--mcp-config`,
  `--target-list`, `--instruction-file`, `--workspace-file PATH[:DEST]`) is a file of the working
  copy or of your Library, and your other Library files are put in its workspace. A tool server of
  your `--mcp-config` that is a program is checked before it starts and runs in the run's sandbox,
  in your working copy, where it can read neither the run's grant nor your keys; the addresses the
  file names are reached for that run. Its `interactive` entry point is its terminal interface
  in your browser. Only your page can type there or read it, no command or tool server of the
  run; the page can be closed and opened again, and quitting Strix there ends the run. `view` is
  its own web viewer (`strix view`) on a kept test or one still running (`run: NAME`, else the
  newest). It is not signed in to Strix's paid cloud (`strix cloud`), which runs tests on
  Strix's computers and not here.
* **pr-agent:** its plain-diff mode on the working copy's change (read with git settings that
  run nothing of the repository's own) or on a diff you give. It runs no command and posts
  nothing: its review or description is written as files, and Haskap publishes when you ask.
  Its `changelog`, `docs` and `labels` entry points run its update_changelog, add_docs and
  generate_labels tools on its local git provider: the working copy's committed branch against
  its base (`base:`, else main or master), from a clone that runs nothing of the repository's
  own; a working copy with uncommitted changes is refused, as pr-agent's own local mode does.
  Its `github` entry point runs its own CLI on your GitHub pull request or issue
  (`command: --pr_url=<url> review`, describe, improve, ask, update_changelog, add_docs,
  generate_labels; `--issue_url=<url> similar_issue`) on your GitHub account, reaching
  api.github.com alone (and your Jira Cloud site, for its Jira ticket context, with your Jira
  account). Each write it would make (a comment, the title and description, labels, a review
  and its suggestions, a changelog commit) is shown to you first and goes out only on your
  "Post it"; `post: no` is a dry run, and what it would have posted is in its outputs.
  similar_issue keeps its LanceDB index in the entry's home and makes its embeddings through
  Haskap's proxy.

## A local model

Settings → Models → **Local model** works one of two ways:

  Its `pull-request` entry point does the same on your other code hosts, the one the URL names
  among those you connected: a merge request on gitlab.com or your own GitLab, a pull request on
  Bitbucket Cloud or your Data Center server, on gitea.com or your own Gitea or Forgejo, on Azure
  DevOps or your own server, or on AWS CodeCommit, or a Gerrit change
  (`command: --pr_url=<url> review`, the change's page or `<project>:refs/changes/NN/<change>/<patchset>`)
  over ssh with a key you give it. A server of your own is reached on its own port and, with its
  certificate pasted in the account, its own certificate authority. Every write waits for your
  "Post it" there too. (Its Gitea client is Haskap's own: the package pr-agent uses names no licence.
  Tested on Linux.)
* **Haskap runs it for you.** Pick a runtime (llama.cpp, Ollama or vLLM) and Install it, then
  Download one of its pinned models. Each model says its size, the memory it needs, whether it
  fits this computer and its licence. Haskap starts the model server when a request needs it.
* **Your own server.** Give the address of a server you run on this computer or your network,
  anything that serves the OpenAI Chat Completions API and its model list (for example
  `http://127.0.0.1:8080/v1` or Ollama's `http://127.0.0.1:11434/v1`), the names of the models
  it serves, and a key only if the server was started with one. Connect reads the server's
  model list and says which named models it does not list. No model is called to check it.

* **Through Haskap's proxy, like every connection.** An entry holds a grant token, never the
  server's key. Each request is admitted on the run's grant, counted against its request,
  token and context limits, refused unsent once the grant ends, and recorded in the run's
  `proxy.jsonl` with its model (`local/<name>`). It is priced at $0: the server bills nobody.
  The proxy follows no redirect from it and sends it nothing but the request.
* **Its family is the weights', never "local".** The family rule exists so a result is never
  reviewed by its builder's family, and running a model on your own computer does not change
  who trained it. So a local model's family is read from its name: gpt-oss is OpenAI's, GLM is
  Z.ai's, Kimi Moonshot's, Qwen Alibaba's, Llama Meta's, Mistral and Devstral Mistral's, Gemma
  Google's, DeepSeek DeepSeek's, Phi Microsoft's (`harness.providers.local_models.family`). A
  name Haskap cannot read has the unknown family, and separation is never assumed for it: its
  results are marked not reviewed unless a model of a known other family reviews them.
* **Where it is offered:** every entry's support matrix, the planner's connection choices (each
  model you named), and runs from an entry's page.

## Machines

Every entry runs on a machine (Settings → Machines, [docs/guides/machines.md](machines.md)) with the
same controls as here, in an Incus instance of its own there that has no network device. Its
pinned installation is shipped into the instance, spooled on disk, and kept by digest: the
instance checks each archive's sha256 and each tree's digest before use, and again on every run.
It runs in the same jail, built by the same code, with its jail's root read-only where it is
here, and its model requests, its own hosts' way out and its safety checks come back here
through Incus proxy devices and an SSH reverse tunnel, so the machine never holds a key or plan
token. The kernel-level exec check runs there and asks the same safety check. What it wrote is
pulled back with Incus's file pull, checked against the fingerprints the instance gave, and its
outputs are checked here.

What an entry keeps between runs (its sessions, its memory) is sent along, and only what the run
changed there is put back: what other runs kept here meanwhile stays. Of a session that went on on both
sides the agent has both where it can, and of a setting changed on both, the one here counts. What
cannot be put together is kept in `from-machines/` in the entry's folder under `entry-homes`, and the
outcome names it.

What only some entries need is given there too:

* **A virtual display:** an Xvfb of its own in the instance, in a jail with no network,
  reachable only through its socket bound into the entry's jail, stopped when it ends. Blender
  MCP, godogen, Godot AI and text-to-cad use it.
* **A memory and process limit** (Gas City's 8 GB and 768 tasks, a container entry's): the
  instance's own limits.
* **The GPU:** an Incus GPU device, when the machine has one.
* **A browser** (browser-use): it stays on this computer with its relay and its way out, and
  the entry's jail there reaches the relay through the tunnel home, so every page is checked,
  counted and recorded here.
* **A container daemon** (AI-Scientist-v3's containers, Trail of Bits Skills' Docker and kind
  steps): the pinned rootless Podman shipped like any tree and started there, in a sandbox of
  its own, before the jail (the same settings as on this computer); its image store is the
  machine's own for the entry, its way out and the run's service sockets are the jail's own
  tunnels home, and what its containers write in the run's places comes back with the rest.
* **The container engine** (Strix's and ZAP's containers, MLT's `melt`): Haskap's own engine,
  started there by the machine's agent before the jail, with the same settings as on this
  computer. Its pinned images are pulled there by digest into the entry's own image store,
  kept between its runs. The pull goes through a pull gate home, since the instance has no
  network: the gate fetches only manifests and blobs of the pinned repositories by digest,
  plus an anonymous token from the realm their registry named, and the machine checks every
  byte against its digest. Each container is a sandbox on its pinned image. Strix's and ZAP's
  reach out only through the run's own way out, and MLT's have no network at all, seeing only
  the machine's copies of the run's places behind the host's own covers. Every command is
  checked by the run's safety check here, through the tunnel home, before it runs. Each one is
  held to its memory limit in a scope there, or by the instance's own limits.
* **A service stack** (Penpot): the same stack, started there before the jail. Its images are
  pulled as the engine's are, into the pack's own store. Its MCP gate runs there beside it,
  bound into the host's jail, and every code call is checked by the run's safety check here.
  Its egress stays here: the gate for the hosts its manifest names, reached through the tunnel
  home and recorded with the stack's events. Its end jobs export into the machine's copy of
  the outputs folder before it is torn down, and that copy comes home with the rest.

Not given on a machine yet: a container root. Claude Code on the Claude plan runs there
relayed (its sign-in stays here; see above). Tested
against this computer as the machine (`tests/entries/test_remote_entry.py`, which also runs
the whole Incus path through a stand-in Incus client, and `tests/entries/test_remote_entries.py`,
which runs the real gitleaks, opengrep, lychee, D2, Graphviz, Mermaid, Docling, Spec Kit,
axe-core and Lighthouse CI there; MLT's and Penpot's own tests run their real images there
too).

## Research entries and web search


* **GPT Researcher** searches the web through Haskap's search service, its documented
  retriever plugin setting pointed at it. Each search is recorded with its query and result
  links; there is no search limit. Its plugin then has Haskap open
  each result's page, so it reads the full page (once the run's fetches are used up, or for a
  page that cannot be opened, it gets the search's own title and snippet instead). A search
  that fails gives it no results, and it writes the report from what it has. With documents
  given too it researches both (`hybrid`); with no search connection it reads only your
  documents, through the plugin that searches nothing. It ranks passages by keyword instead
  of embeddings. It reads PDF, text, HTML, Markdown, Word, PowerPoint, CSV, Excel and EPUB.
  The task's first lines set its report (`report: detailed_report`, `deep` for its deep
  research, `outline_report`, `resource_report`...), its tone (`tone: analytical`), its
  query domains (`domains: nature.com,nih.gov`) and its keyless academic retrievers
  (`pubmed: on`, `semantic-scholar: on`, `openalex: on`, beside `arxiv: on`). The rest of its
  configuration is there by plain names (`language: french`, `words: 3000`, `citations: MLA`,
  `rounds: 5`, `results: 8`, `subtopics: 4`, `curate: on`, `effort: high`, `temperature: 0.2`,
  `breadth: 4` and `depth: 3` of its deep research, `role: ...`, `mcp: deep`) or its own
  (`setting: SIMILARITY_THRESHOLD=0.5`), but for the settings Haskap makes for the run. `url:
  https://...` lines have it read those pages (through its one way out, to their hosts alone; with
  `also-search: on`, the web too). `search-with: serper` has it search with an engine on your own
  account instead of Haskap's search (`tavily`, `brave`, `serpapi`, `serper`, `searchapi`, `bocha`,
  `groundroute`, `crw`, and `xquik` or `getxapi` for posts on X; several with commas between, `haskap`
  among them to keep Haskap's too), and `context: jev` has TypeSafe's Jev pick its passages on
  your account; each key stays outside the sandbox. (Its Exa, Google and Bing retrievers are not
  there: Exa's needs a package outside its requirements, Bing's API is retired, and Google's was
  left out as Google is ending it. For a SearXNG of your own, choose it as Haskap's web search in
  Settings.) Its multi-agent mode takes `search-with:`, `tone:` and those settings too,
  and with `review: on` shows you its plan of sections and changes it on your words. It asks MCP servers you give it too (the `mcp` input, or an ```` ```mcp ````
  block of the task: GPT Researcher's own server configs, or `{"mcpServers": ...}`): its
  command line takes none, so its adapter's shim hands them to its `GPTResearcher`
  (`mcp_configs`). A local server's command is checked by Haskap's safety check before its MCP
  client starts it in the sandbox; a remote one (https or wss, port 443) is reached through
  its one way out, which then allows exactly those hosts (`network.input_hosts`), recorded as
  `hosts_allowed` with each connection counted. Its risk is High for this: an MCP server's
  tools do whatever that server does. Run live on the Claude plan on 2026-11-14 with limits of 3 searches and 3
  pages: 3 searches ran and 2 more were refused unsent, 3 pages were opened (two PDFs), and
  the quote check found both of the report's quotations, one a sentence of a page it had
  read. Its quick answer (the `quick` entry point) is the same research through its Python
  API with one round of queries, its short answer asked for with its documented custom prompt;
  a page is read once in a run and several at once, and its planner is shown the beginning of
  each page, so long pages do not overflow a small model's context. Run live on the Claude plan
  on 2026-11-24: five answers, two model requests each, one of them on a live search (2
  searches, 5 pages, 23 seconds).
* **PaperQA**'s local, Zotero and Qdrant extras: `embedding: st-all-MiniLM-L6-v2` (or
  `hybrid-st-…`) embeds on the CPU with its local extra (sentence-transformers, its pinned model
  fetched the first time; nothing is sent). A `zotero:` line (`zotero: q="protein folding"
  limit=20`, `collection="My thesis"`, or `on` for the first 25) adds the papers of your Zotero
  library with your Zotero account, each PDF downloaded once and kept. A `qdrant:` line keeps
  its passages' vectors in Qdrant: `qdrant: local` (kept in its home across runs) or `qdrant:
  https://<cluster>.cloud.qdrant.io [collection]` with your Qdrant account's key. With either
  line it answers through its Docs API, as its README shows, rather than its agent. It also
  embeds with `embedding: st-all-MiniLM-L12-v2`, st-all-mpnet-base-v2, st-all-distilroberta-v1,
  st-paraphrase-multilingual-MiniLM-L12-v2 or -mpnet-base-v2; and uses `qdrant: server` (your
  Qdrant server), `zotero: desktop` (Zotero desktop on this computer), and its nemotron reader
  on your own nemotron-parse server, each on its account.
* **PaperQA** uses its preset's own embeddings (dense text-embedding-3-small by default; a
  first task line `embedding: sparse`, `embedding: hybrid-text-embedding-3-large` or another
  model's name chooses), through Haskap's embeddings route: OpenAI's own models on your
  OpenAI API key, and on every other connection Haskap's own embedding model on this computer
  (free, nothing sent). It looks up no paper details online unless asked (`details: on`).
  On the ChatGPT plan, use a model that follows its agent's steps: GPT-6.1 Sol answered from
  the given document; GPT-6 Luna answered from the web pages and marked it unsure.
  It reads PDF, text, Markdown and HTML, and Word, PowerPoint and Excel files. A first task
  line `reader: pypdf` (the default), `pypdf-enhanced`, `pymupdf`, `docling` or `nemotron`
  picks one of its own PDF readers, and `paperqa: parsing.reader_config...` passes that
  reader's own options. Docling runs on the CPU from a layer of its own, its pinned models
  fetched the first time it is used. nemotron-parse uses your NVIDIA API key on NVIDIA's API,
  another https server or DGX Cloud Lepton, or your AWS credentials for your own SageMaker
  endpoint (NVIDIA ended its hosted nemotron-parse on 2026-11-16).
  It runs as its project's own release wheels of the
  pinned commit; the test suite checks those wheels match that commit's source byte for
  byte. Its report is written by a small program that calls its documented Python API,
  because its command line only prints the answer. With web search, that program first
  searches once for the question through Haskap's search service and has Haskap open the
  pages found (within the run's search and fetch limits), and writes each page as a text
  paper (`web-<n>.txt`, naming its title and link) in a copy of its papers folder, so
  PaperQA, unmodified, answers from them with its own citations. The report lists which
  file is which page. Run live on the Claude plan on 2026-11-14 with 1 search and 3 pages:
  it answered from the three pages, citing each, in 15 model requests.

Neither runs commands, and neither needs an embeddings connection.

**Opening pages.** An entry with a search grant can ask Haskap to open a page: one request
on the same grant and way out, fetched by Haskap's own process under the research fetch's
rules (http and https only; every address the name resolves to must be public, so private,
local, loopback, link-local and cloud metadata addresses are refused, each redirect checked
the same; no cookie or credential sent; size and time capped). A search engine's results
page is refused. Pages have no limit unless a run is started with one
(`harness host run --max-fetches N`); a refused page does not count. A page of up to 5 MB is read, in 30
seconds, or up to 120 when it is asked for longer. Its text is saved in the run
folder (`pages/<sha256>.txt`) and recorded in `searches.jsonl` with its link, the link it
ended at, when, and the sha256 of the page and of its text.

## Installing entries

`./setup.sh` installs Haskap, the parts it needs, the most popular catalog entries
(`harness/entries/stars.py`: an entry with at least 20,000 GitHub stars, and the most-starred
of each group, from `config/entry-stars.json`, which `scripts/entry_stars.py` writes from
GitHub's public API) and the entries Haskap's own agents need
(`harness/haskap_agents/agent_entries.py`), saying how many and their total size before it starts and counting each
as it installs. Entries already installed are kept. `./setup.sh --required-only` installs
none; `./setup.sh install entries:popular` installs them later. The Catalog orders each
group's cards by the same stars, most first; an entry not installed is greyed, with
**Install**. Every other entry is installed when you want it. Three ways, one
installer (`harness/entries/install.py`: the pinned version only, its source checked against
its tree hash, every dependency and download against its pinned hash):

* **The Catalog.** A card for an entry that is not installed says "Not installed · about
  2.1 GB" and has **Install** beside View workflow and View graph. The install runs in the
  background (`POST /api/catalog/<id>/install`, `harness/entries/install_queue.py`), one at a
  time and queued in the order asked, with a thin bar and its percent or phase on the card
  ("Installing Godogen… 40% · Installing its Python packages"). An install that fails says
  why in plain words, with **Try again**. Before an entry is queued, and again when its turn
  comes, the free space where entries are installed is checked against its size (and those
  waiting before it), with room to unpack and 1 GB to spare; without room it is refused with
  the numbers.
* **Haskap's question.** `list_entries`, `read_entry`, `list_agents` and `search_tools` tell
  Haskap whether each entry is installed and, when not, its size. A plan that uses an entry
  that is not installed is recorded only after the person answered Haskap's install question
  in the questions panel: "Godogen isn't installed yet (about 2.1 GB). Install it?", with
  **Install it**, **Plan with what's installed** and a typed answer (no skipping; × rejects
  the questions). **Install it** starts the same install as the Catalog's, and Haskap waits
  for it before it plans: its working box says "Waiting for Godogen to install 40%", no model
  is asked meanwhile, and Stop ends the wait (Retry waits again). Once it is installed Haskap
  proposes the plan with it; if the install fails, Haskap says why and plans without it.
  **Plan with what's installed** has Haskap plan again with entries that are installed. An
  entry whose install is already under way needs no question: the plan is proposed at once,
  its step shows the install's progress ("Installing Godogen… 40%"), and Start run waits until
  it is installed.
* **A terminal.** `./setup.sh install entry:<id>` installs one entry; `./setup.sh install
  entries:all` installs every entry not installed yet, one after another, each only when there
  is room. `harness entries install <id>` installs one too.

An installed entry whose installation is its own has **Uninstall** on its card and in View
workflow, asked inline first with the space it frees; afterwards its card says Not installed
with Install again. A skill pack has nothing to install beyond its pinned source; until that is fetched it
is not installed either.

**An entry that left the catalog.** A new Haskap release may drop an entry. Nothing of it is
removed for you: a plan, workflow or saved agent that names it says it is not in the catalog and
does not start, a past run keeps its records, and the Catalog page's **No longer in the catalog**
names each one that left an installation or its own vendor sign-in on this computer, with the
space it takes and **Remove** (`harness/entries/leftovers.py`).

**Sizes.** `config/entry-sizes.json` holds each entry's size once installed: its
installation, its pinned source and its pinned container images, a file shared between them
counted once. It is measured from the copies installed on a computer, with the date measured,
by `scripts/entry_sizes.py`; an entry not installed there is measured from an earlier pin of
it when one is, else its size is unknown and the file says why (a lockfile pins hashes, not
sizes, and an image's size is known only once it is pulled). Every entry is measured before it
ships, so every card says a size, installed or not (`tests/entries/test_install_queue.py`
checks it). An entry whose appliance runs on a machine's own Docker (ARTEX) has a second figure,
what its images take there, said beside its own ("about 23 MB · about 9.5 GB on its machine")
and never counted in this computer's space. On 24 December 2026, all 116 (the 115 entries and
the Android SDK) had been measured (about 178 GB in all). Run the script again after a pin
changes, then `scripts/install_sizes.py`.

**Files installations share are kept once.** Many entries install the same files (the same
torch, numpy or Node packages, the same pinned runtime). After each installation is made,
`harness/entries/shared_files.py` looks each of its files up by its content in a store beside
the installations (`toolchains/.shared-files/`, named by sha256 and mode). Where the file system
makes copy-on-write clones (btrfs, XFS, APFS), the store keeps a clone of the first file of a
content and each later one becomes a clone of it: every file stays a file of its own. On Linux
elsewhere (ext4), the first file becomes the store's and each later one a hard link to it. Nothing
an entry runs changes: the bytes are compared before, and each file keeps its name and mode.
Removing an entry removes only its own names; a file another installation still uses stays, and
the store keeps nothing that no installation uses. `harness entries share` does the same for
what was installed before (its pinned toolchains too: Node, uv, the entries' Pythons, the pinned
tools), and `HASKAP_SHARE_FILES=0` turns it off. Measured with nine entries (browser-use and its
MCP server, mini-SWE-agent, PR-Agent, promptfoo and its MCP server, Gemini CLI, Qwen Code and
Marp) and their toolchains, the 8.9 GB they took became 5.2 GB (the entries alone: 7.8 GB to
4.3 GB). The sizes above are each entry's alone, so entries installed together take less, and
Uninstall can free less than its card says. Why a hard link here is safe, and what a process
confined by Landlock alone can still change about one (its mode and times), is in
[security.md](../reference/security.md#jails).

## Using an entry

Ask Haskap in the conversation: it proposes a plan naming the entries, and the plan's run
shows beside the conversation with its progress, results and your decision. A skill pack's
View workflow also has **Use it**: Ask Haskap to use it, Make an agent with it, or Add to a
workflow.

A PDF result is shown on the run page as pictures of its pages, drawn by pdf.js in a sealed
frame: no network, nothing in the PDF runs, and its links cannot be followed. Download keeps
the file itself; a PDF the viewer cannot read (one with a password, say) says so beside its
download. It has no text to select or search, and it shows the first 500 pages.

```sh
harness entries list               # every entry, where it works, whether installed
harness entries check              # every pinned source unchanged?
harness entries install <entry>    # install one exactly as pinned
harness entries moved <old> <new>  # a project's folder was moved: its sessions go on there
harness entries moved              # asks which earlier project this folder is, if it may be one
harness entries apart <folder>     # it is a project of its own after all
./setup.sh install entry:<entry>   # the same, after checking there is room
./setup.sh install entries:all     # every entry not installed yet
```

**Docling's convert calls no hosted model.** It reads PDFs through its standard pipeline with its
own small task models, pinned and run offline on the CPU: its layout model (docling-layout-heron,
Apache-2.0), TableFormer (accurate, or fast with `tables: fast`; CDLA-Permissive-2.0), and for
scanned pages and pictures of text the command-line Tesseract (the pins OCRmyPDF uses), or
the engine an `ocr-engine:` line names: tesserocr, RapidOCR (ONNX Runtime, PP-OCRv6), EasyOCR
or `auto`, each on the models Docling fetches by default, pinned by sha256; `ocr-option:
psm=6` passes an engine option as its CLI's --ocr-option does. `ocr-engine: kserve_v2_ocr`
reads scanned pages with the OCR model on your own KServe v2 inference server (Triton or
KServe), over gRPC or HTTP, from your KServe OCR server account (its address, protocol, model
and token); only that server's host and port are reached, through the run's way out.
RapidOCR's and EasyOCR's other
models (RapidOCR's Korean, Latin, East Slavic, Thai, Greek, Arabic, Cyrillic, Devanagari, Tamil,
Telugu and Kannada recognizers and its tiny and medium sizes, `ocr-option: model_size=tiny`;
EasyOCR's 17 other recognition models, `ocr-option: recog_network=latin_g1`) are fetched the
first time a task's language or option needs one. OCR is in English unless the task
says `language: deu` (or `deu+eng`; another engine's own codes, or `iso:de`). `enrich: code,
formula, picture-classes` runs its enrichment models: CodeFormulaV2 (about 640 MB, fetched the
first time it is asked for) reads code blocks and formulas as text and LaTeX, and its picture
classifier names each picture's kind. Audio and video go through its ASR pipeline with the model
an `asr-model:` line names, by its CLI's names (native Whisper tiny by default; `whisper_small`,
Distil-Whisper `whisper_distil_small_en_native`, WhisperS2T `whisper_tiny_s2t`, its Transformers
models `whisper_tiny_transformers`, `granite_speech_5_0_2b`, `nemotron_3_5_asr_streaming`,
`parakeet_ctc_1_1b`...; each fetched the first time; `asr-language:`, `asr-timestamps:`,
`asr-speakers:` as its CLI's) and the pinned FFmpeg; a video's frames are kept too
(`video-sampling-mode: scene`, `video-frame-interval: 5`), and `video-diarization: on` labels
each phrase with its speaker (Resemblyzer). `url: https://…` lines have Docling fetch web pages and documents
itself, on the public web through the run's way out. `outputs: md, chunks` also writes each
document's chunks as JSON lines (its HybridChunker on the all-MiniLM-L6-v2 tokenizer, or the one
a `chunks-tokenizer:` line names: eleven pinned, any other fetched from huggingface.co through
the run's way out; or `chunks-type: hierarchical`). PyTorch is the CPU-only build. Its `describe` entry point describes
each picture in words with the run's model: Docling's own API picture description, sent to
Haskap's proxy with the run's grant token (re-hosted on the plans), each picture one request
within the run's limits; the descriptions are in its Markdown and JSON. Its `vlm` entry point
converts with its VLM pipeline instead: each page of a PDF or image read by the run's model (a
vision model), through Docling's own OpenAI-compatible API options at Haskap's proxy. With an NVIDIA graphics card Docling runs on the GPU: PyTorch's CUDA 12.8 builds, installed beside it on Linux, are used only when the run is given an NVIDIA GPU on this computer; otherwise the CPU, as before. On a machine it runs on the CPU.
Its `service` entry point has your own Docling Serve server convert the documents, with Docling's own
client: connect the server on its page (its address, `http://` on your own network or `https://`,
its API key, your own CA's certificate when it has one, and the address of the file storage it hands
results out from, when it does). Every run asks you first, with the server's address, every document's
name and size, every web address the server would fetch and every setting it would be given (in parts, when it is long); on your
yes a sender of Haskap's sends them from a jail of its own that reaches that server alone, so the
run's own jail never holds the address, the key or a way there. `url:`, `ocr:`, `ocr-engine:`,
`language:`, `tables:` and `enrich:` lines set it as they do here, `service-option: page_range=[1,3]` gives
any other option of the server's by its own name, and `service-timeout:` how many seconds one document
may take. In its agent mode the agent's `docling convert-remote` goes the same way. It runs on this
computer only (Haskap reads the documents here to send them).

**PDFMathTranslate** translates the PDFs of a documents folder, else those in its
workspace, into the language the task names ("into French", "to: fr"; from English unless
it says "from …"). It writes the translated PDF and a bilingual version (`-mono.pdf`,
`-dual.pdf`) as its results, checked as PDFs. Its layout model and fonts are pinned by
sha256 and used offline. A `service:` line picks another of its translators: google, bing,
deepl, azure, tencent, azure-openai, silicon and modelscope (on your accounts; the last three take
a model, `silicon:<model>`), deeplx, anythingllm and dify (your own servers, at the address their
account gives), qwen-mt (Alibaba's translation models, on your Qwen connection), or argos, Argos Translate offline: its package for the
language pair (Argos's codes: zh, zt for Traditional Chinese, pb for Brazilian Portuguese) is
pinned by sha256 and fetched into Haskap's data store the first time a run asks for it, then
used with no network, its sentences split by MiniSBD. Its gemini, zhipu, deepseek, grok, groq,
ollama, xinference and openailiked translators ask a model as the run's does, so choose that model
for the run instead. On its own page (the app entry point) an
`argos: en-de, de-en` line has those pairs ready.

**D2** draws the `.d2` files it is given, or the d2 code blocks in the task, as SVG and
PNG (a `formats:` line adds PDF, PowerPoint, GIF and its ASCII art as `txt`), with its own
layout engines and fonts; `d2:` lines give its options (`--layout elk`, `--theme 200`,
`--sketch`, `--pad`...). It fetches the images its diagrams name (its own icon library or any
public page) through the run's way out, each recorded. Its `fmt` entry point formats the
working copy's `.d2` files with D2's own formatter (the change is its result), and `validate`
checks that each one compiles, naming each that does not in D2's words. To draw a diagram
from a description, use an agent step that writes the D2 source, followed by D2. Its `watch`
entry point opens a diagram in your browser (see [pages you work in](#pages-you-work-in)).

**Mermaid and Graphviz** draw the `.mmd`/`.mermaid` or `.dot`/`.gv` files they are given,
or the mermaid or dot code blocks in the task, as SVG, PNG and PDF (a `formats:` line picks
others: Graphviz's json, xdot, eps, jpg, cmapx and the rest of its `-T`). `mermaid:` lines
give mmdc's options (`-t dark`, `-b transparent`, `-s 2`, `-c` and `-C` files of the working
copy; its securityLevel stays strict) and `graphviz:` lines dot's (`-Kneato`,
`-Grankdir=LR`). Graphviz's own graph tools from its pinned build can come first: each
`pipe:` line (`pipe: unflatten -l 3`, `pipe: tred`, `pipe: gvpr -c -f prog.gvpr`, a gvpr
program of the working copy) runs on every source in turn, and dot draws what they made (kept
as `<name>.piped.gv`). With a `markdown: on` line Mermaid uses its own Markdown mode: each Markdown
file of the working copy that holds mermaid blocks is written again with every block drawn as
a picture beside it (SVG, or PNG when `formats:` asks for it). Mermaid draws in the pinned Chrome Headless Shell, without Chrome's own
sandbox (which cannot start inside Haskap's); Haskap's sandbox confines it. Graphviz runs the
project's own Ubuntu 22.04 build with every library it loads beside it, so it starts on any
Linux with glibc 2.35 or newer (Ubuntu 22.04, Debian 12, Fedora 36) and draws the same there,
with this computer's fonts; on Linux arm64 Debian's packages use this computer's cairo and
pango. Each dot is held to a memory and time limit. A PostScript picture in a node (`image=`
with an .eps file) is left out of the drawing and named: this release's own Ghostscript plugin
stops dot at every one.

**DuckDB** runs the SQL the task holds against the data folder you give it (CSV, Parquet,
JSON), in memory (or in a database kept across runs, named by a `database:` line), and writes
the last statement's answer as `result.csv`; the files its SQL writes where it runs (`COPY ...
TO 'out.parquet'`, `EXPORT DATABASE`) are kept as `files/`. `database: old/shop.duckdb` opens a
DuckDB file of your data instead, to read. A `format:` line writes the rows another way (`json`,
`jsonl`, `tsv`, `markdown`, `html`, `latex`, `table`, `box`, `line`, `insert`, `quote`), and
`duckdb:` lines give its command line's other options (`duckdb: -nullvalue NA -noheader`). Its
`format` entry point lays SQL out with DuckDB's own formatter: every `.sql` file of your project, or
the SQL the task holds. Its httpfs, aws and azure
extensions read remote files (https, S3, Azure, Hugging Face) and its postgres and mysql
scanners reach servers, through the run's way out. It attaches Iceberg REST catalogs (`ATTACH
'warehouse' AS cat (TYPE iceberg, ENDPOINT 'https://…')`: Polaris, Lakekeeper, R2 Data Catalog,
S3 Tables, Glue) and Unity Catalog ones (`CREATE SECRET (TYPE uc, TOKEN …, ENDPOINT …)` then
`ATTACH 'cat' (TYPE uc_catalog)`) on the hosts your SQL names, on port 443. Its project's own
command-line build runs offline with its extension settings fixed before your SQL. Your own
`SET` and `PRAGMA` at the very top of the SQL (`threads`, `memory_limit`, `TimeZone`, and on
MotherDuck its `motherduck_*` settings) run first and take effect; SQL that changes which
extensions, repositories or signatures DuckDB trusts still fails, wherever it is. It reads the
data folder only. Its extensions that work on local files
with no account are pinned in its installation, each by sha256 for each platform: httpfs,
aws, azure, the postgres and mysql scanners, unity_catalog and ui, and avro, delta, ducklake,
encodings, excel, fts, iceberg, inet, lance, spatial, sqlite_scanner, tpcds, tpch, vortex, vss,
odbc_scanner and quack. A known one loads when a query needs it (reading an `.xlsx` file), or
with `LOAD spatial;` in the SQL; nothing is ever installed or downloaded, and DuckDB checks
each one's signature as it loads it. Its `ui` entry point opens DuckDB's own local web UI
(its ui extension's notebooks, its pages from ui.duckdb.org through the run's way out) while it
runs, from the run's page, over the same data folder and, with a `database:` line, the database
kept across runs; its notebooks are kept across runs too. Your own PostgreSQL and MySQL
servers are accounts on its page (postgres: host, port, database, user, password, SSL mode, as
libpq reads them; mysql: host, port, database, user, password): `ATTACH '' AS pg (TYPE
postgres)` or `ATTACH '' AS my (TYPE mysql)` then connects with them, and the run's way out
reaches exactly that host on its port (127.0.0.1 for one on this computer). Its ODBC scanner
reaches the server of your odbc account: `FROM odbc_query(getvariable('server'), 'SELECT ...')`,
or `odbc_copy` to write there. On Linux it uses FreeTDS's driver (SQL Server, Sybase), pinned
with the unixODBC driver manager; for another database, put its ODBC driver (a `.so` that needs
no other library) in your data folder and name the file in the account. On Windows it uses that
computer's own SQL Server driver; on a Mac it needs a driver manager Haskap does not pin, so it
does not load there. quack connects two DuckDBs: with your quack account, `ATTACH 'quack:' AS far
(TYPE quack)` reads and writes the database another DuckDB of yours serves; and the `serve` entry
point serves one here (a `database:` line's, or what your SQL makes, such as views over your
files) to your other DuckDBs until you stop it, on the token of your quack-server account: on this
computer alone, or on your network by HTTPS when the account's address says so. Whoever has that
token can read and change all of that database. A `CREATE PERSISTENT SECRET` in the page is there
again in the page's and the server's later runs; one in the server's SQL is there again in the
server's later runs on the same project alone, and where both have one of the same name the page's is
used. Settings > Memory lists them by name, type and address, never the value, and forgets one you do
not know. What earlier versions of Haskap kept for the page could be written by any run: your
notebooks, the certificate and the plain settings of the start file (`~/.duckdbrc`) are copied from
it, the rest is put aside and not used, and the secrets stored then wait in Settings > Memory until
you say yes to each ("Use it in later runs"). `serve` works on Linux and Windows on this
computer (a Mac's sandbox and a machine carry no connection in). Its `ask` entry point is its agent mode:
your coding agent (Claude Code, Codex or OpenCode) gets `duckdb` as a command, in the agent mode
DuckDB 2 has for coding agents (compact tables, errors as JSON), on the same pinned extensions, and
answers your question about your files, or your PostgreSQL or MySQL servers, in `answer.md`
with the SQL behind it in `answer.sql`. The agent's commands never hold those servers' passwords:
Haskap puts them in on the run's way out. (Your ODBC and quack servers are for its own runs, since
the agent could read their logins.) MotherDuck is an entry of its own
(below).

**ShinkaEvolve** is set by the task's first lines, each a setting of its own: `generations:`,
`max_cost: 5` (its own cap in dollars, 1 without the line; `none` for no cap of its own, while the
run's spending limit still holds), `models: a, b` for the models it evolves with and `bandit:` for how it
chooses among them, `meta_models:`, `novelty_models:` and `prompt_models:` for its advice, its novelty
judge and its prompt evolution (your connection serves every one of them), `embedding:` for the model
its novelty search compares programs with (`off` for no such search), `evaluation_jobs:`,
`proposal_jobs:` and `db_workers:`, `config:` for a file of settings, `set: evo.…=`, `set: db.…=` and
`set: job.…=` for any other, `resume: on` to go on from its last run of this task (or `resume:
20261227-101500` from the one of that name) and `debug: on` to keep its full log. The first program may
be in any language it knows. Each run ends with its own figures: the family tree of its programs, the
score by program, by cost and by time, what it spent, its model calls and how busy its workers were.
(Its Slurm and conda jobs are not there: a run's sandbox has no cluster and no conda.)

**MotherDuck** runs your SQL as DuckDB does (above), from DuckDB v1.5.6, the newest DuckDB
MotherDuck supports, with MotherDuck's DuckDB extension: `ATTACH 'md:'` attaches your MotherDuck
databases on your token (its MotherDuck account), and your SQL can join them with your files.
Its extension is not open source: MotherDuck's terms of service license it to its customers,
so it is installed only once you read and accept those terms in its Setup. The extension and
the build of MotherDuck's code it loads are pinned in its installation and loaded offline;
none is downloaded. Its `ui` entry point is DuckDB's local web UI, as above. Without a token,
MotherDuck offers its own web sign-in link; a token is the way for runs. MotherDuck's use is
billed to your account, outside your spending limit.

**OCRmyPDF** makes the PDFs and images it is given searchable: each page's picture is read by
Tesseract and a text layer added beneath it (`searchable.pdf`), with the text on its own
(`text.txt`). English is the default. Sixteen more languages are installed (German, French,
Spanish, Italian, Portuguese, Dutch, Polish, Russian, Ukrainian, Turkish, Japanese, Simplified
and Traditional Chinese, Korean, Arabic, Hindi); every other language and script of the pinned
tessdata_fast commit is fetched the first time a task line `language: afr` (or `deu+eng`,
`script/Latin`) asks for it. `engine: rapidocr` reads with RapidOCR instead (its PP-OCR models,
the others it needs fetched once). A task line `output: pdfa` (or `pdfa-1`, `pdfa-2`, `pdfa-3`,
`auto`) asks for PDF/A, made by OCRmyPDF's own internal backend unless an `ocrmypdf:` line names
`--pdfa-backend` or a Ghostscript-only option; `output: none` writes the text alone. Its optional
steps work as upstream: `ocrmypdf: --clean` (unpaper), `--optimize 3` (jbig2 and pngquant),
`--rasterizer ghostscript`. Tesseract, jbig2enc, pngquant and Ghostscript are
conda-forge's builds, pinned by their packages' sha256 with every library they load, so they start
on any x86-64 Linux, and run unmodified as separate programs (Ghostscript is AGPL-3.0); unpaper is
built from its release's source with conda-forge's FFmpeg libraries. On Linux arm64 they are
Debian 13's, with their libraries (glibc 2.38 or newer). On Windows, Tesseract
and Ghostscript are their projects' own Windows builds, and unpaper, jbig2enc and pngquant
MSYS2's, with the libraries they load (for unpaper, MSYS2's FFmpeg 9.1 and what it loads). A PDF
that already has text is said so (`mode: skip`, `redo` or `force` says what to do with it).

**Pandoc** converts documents between its formats. Its `docx`, `html` and `epub` entry points turn the working copy's Markdown (or the file a `file:` line names, in any format it reads) into a Word document, a standalone HTML page or an EPUB book; its `convert` entry point writes any format it has (`to: pptx`, `odt`, `latex`, `beamer`, `revealjs`, `typst`, `man`, `jats`...), or a PDF as pandoc makes one: through LaTeX with pdflatex, its default, or the `--pdf-engine` a `pandoc:` line names (`xelatex`, `lualatex`, `latexmk`: TinyTeX v2026.11, pinned, with the packages pandoc's default template uses and every babel language; Latin Modern fonts; SVG pictures made PDF by rsvg-convert, on Linux), or `typst` (Typst, pinned beside it). On a Mac and on Windows its engines are TinyTeX's and Typst's own builds for them, with the same added packages and TinyTeX's formats as it ships them: hyphenation for English and French only, which a PDF of other languages says. `from:` names its reader, `url:` a page it fetches itself, and `pandoc:` lines give any other of its options (`--toc`, `--citeproc --bibliography refs.bib`, `--template`, `--reference-doc`, `--lua-filter`...); its output and log are the run's. It puts a document's own pictures in and fetches remote ones; every program it starts (a filter, its PDF engine) is checked first. Its JSON log of warnings is kept as `pandoc-log.json`.

**Syft** lists the working copy's packages from its lockfiles and manifests as `sbom.spdx.json` and `sbom.cdx.json`; its `image` entry point lists a container image archive's from your Library. A `formats:` line adds its other formats (`syft-json`, `table`, `spdx-tag-value`, `cyclonedx-xml`, `purls`...), and `syft:` lines its other options (`--select-catalogers`, `--exclude`, `--enrich all`, whose licence look-ups reach Go's proxy, Maven Central, npm and PyPI). Its update check is off. In a person's own run its `.syft.yaml` is read; as a check it is given a configuration file of its own.

**Trivy** has an entry point for each of its scans. `scan` is its misconfiguration scan (`trivy config`) with the checks built into the pinned release, offline. `fs` finds known vulnerabilities in the working copy's dependencies and secrets in its files (and misconfigurations and licences when a `trivy: --scanners ...` line asks), `sbom` an SBOM's from your Library, `image` a container image's, an archive from your Library or one an `image:` line names, pulled from its registry (private ones on your container registry login, given to that run and that registry only; a registry on your own network, even at a private address, reached on its own port; ghcr.io on your GitHub account), and `repo` a git repository's on the web (a `url:` line): their vulnerability databases come from GitHub's registry and are kept across runs in its home. With your own Trivy server connected (a `trivy server` on this computer, your network or the web: its address and token), its fs, repo, sbom and image scans run in Trivy's client mode against it: the server's database matches the vulnerabilities and none is downloaded, while its misconfiguration and secret scans stay in the run, as Trivy's client mode does; it reaches that server's host on its port alone, and a `server: off` line scans without it.
`vm` scans a virtual machine's disk image from your Library, or on your AWS account the machine image an `ami:` line names or the snapshot an `ebs:` line names (with a `region:` line), read through AWS's own API.
`k8s` scans your Kubernetes cluster on the kubeconfig your Kubernetes account holds, reaching that cluster's server alone: its workloads' and roles' settings, and its images' vulnerabilities and secrets. Trivy's node check starts a short job on each node, so it is asked about first (left out, or with `nodes: no`, the rest is still scanned); images it could not scan are listed in `not-scanned.txt`. A kubeconfig whose sign-in is a program (`exec:`, as EKS, GKE and AKS write it) is refused with how to give a token instead: that program would run with your cloud sign-in.
`plugin` runs one of Trivy's plugins: a `plugin:` line names it (from Trivy's plugin index, or its address) with its arguments, and a `scan: fs` or `scan: config` line gives it Trivy's own result to write. A plugin is its author's program and is not pinned by Haskap, so it runs with the working copy read-only, in a home of its own, and with none of your accounts.
`trivy:` lines give its other options (`--severity`, `--skip-dirs`, `--compliance`...). A `formats:` line adds its other reports to `reports/` (HTML, JUnit, GitLab, ASFF, a table, JSON, or a CycloneDX/SPDX SBOM of what it scanned), and a `template:` line uses your own template. Telemetry is off. What it finds in the layers of an image is kept for that scan alone, as an image could otherwise have findings left out of your later scans; `--cache-backend fs` on the `trivy:` line keeps it, and the run says so. In a person's own run the working copy's `trivy.yaml` and `.trivyignore` are read; as a check they are not, though an inline `# trivy:ignore:<id>` comment in a scanned file is part of Trivy's own file format and is still honoured. The pin (v0.76.2) postdates the March 2026 compromise of Trivy's v0.69.4 release and `trivy-action` tags; its sha256 is upstream's checksums file's and was also computed here.

**Spec Kit** runs `specify init` on the working copy: `.specify/` (templates, scripts,
constitution) and its /speckit commands for the agent the task names (`integration: claude`,
the default, or any other of its own integrations: `copilot`, `gemini`, `qwen`,
`cursor-agent`, `generic` with `integration-options: --commands-dir ...`, and the rest).
Task lines give init's other options (`preset:`, `extension:`, one a line,
`integration-options:`, `trust-extension-urls: yes`, `trust-integration: yes`, `script: sh|ps|py`,
`allow-symlinks: yes`), and
`specify:` lines run its further commands after it, in order (`specify: extension add jira`,
`specify: workflow add bugfix`, its preset, integration, bundle, artifact and event commands). Its
catalogs and downloads are reached on GitHub, and on the addresses a `catalog-hosts: a.example.com`
line names, for that run alone. Its result is a code change, checked and
approved like any other. Its init calls no model; every program it starts is checked first.

**Spec Kit's workflows.** Its `workflow` entry point runs spec-kit's own workflow engine
(`specify workflow run`). The default is its bundled full cycle, `speckit`: specify, a review
gate, plan, a review gate, tasks, implement. A `workflow:` line names another: `bugfix`,
`assess`, one added with `specify workflow add`, or a `.yml` file in the working copy. The
task's text is the workflow's first required input (speckit's spec). `input: name=value`
lines give its other inputs, and `resume: <run id>` resumes a run paused at a gate. Each
prompt and command step runs your coding agent as Haskap hosts it, with that agent's own
controls, on the run's connection and model. The agent is the one the step's integration
names, else the project's, else the one your connection uses: Claude Code, Codex, OpenCode,
pi, Gemini CLI, Qwen Code, GitHub Copilot CLI, Kimi CLI or goose. Claude Code and Codex are offered
spec-kit's skills from the working copy after Haskap checks and records them; Gemini CLI, Qwen
Code and Copilot CLI read spec-kit's commands or skills as they would without Haskap; pi, Kimi
CLI, OpenCode and goose are given spec-kit's commands as their own (OpenCode's command filled
in as OpenCode fills one, each shell interpolation in it checked first; goose's recipe with the
MCP servers and sub-recipes it names, on Windows only one that starts no program of its own).
Each review gate
appears as a question on the run page, with the gate's options as the choices. Your choice is
typed into the gate; if no answer comes, the gate takes its own reject. Every other program it
starts, such as its shell steps, runs without the run's grant, and each is checked first. A
workflow's `github` step (a label on an issue or a pull request) works on the GitHub account you
connect on Spec Kit's page: you are asked before the label is put on, and no command of the
workflow can read your token. A working copy not yet set up is set up by init first.

**Spec Kit in a terminal** (entry point `terminal`, Linux only) opens its own commands in your browser:
init with its own questions for a project not yet set up, then any command you type
(`workflow run speckit -i spec="..."`, `extension search`, `integration list`). Its workflows run the
same hosted agents, and you answer their gates at spec-kit's own prompt. `self upgrade` is refused
(Haskap keeps the version it checked), and `mcp`, an experiment of upstream's whose one command is
`version`, serves a program and not a person.

**Using Spec Kit's commands in a later step.** A host workflow's agent step can be offered
the skills Spec Kit (or any earlier step) wrote into the working copy, by naming them:
`"skills_from_workspace": ["speckit-*"]`. Haskap copies only the named skills' text (SKILL.md
folders, or command files offered as skills of the same name) into the step's own folder,
read-only. It offers them to Claude Code, Codex or OpenCode as it offers a skill pack's.

Never offered: settings, hooks, MCP servers, scripts or links. A skill that would change a
control (its hooks, tools, model or agent, or inline shell) stops the step. So does a name
that matches nothing. The run records each file offered with its sha256.

**OpenCode** is the third host agent. It is its project's own release build, with the
ripgrep it pins. Every shell command passes Haskap's check through Haskap's OpenCode
plugin, which uses OpenCode's documented tool hook. Its own web and question tools are
removed; Haskap's web tools and its own sub-agents are offered (below). It can host the skill
packs that need only skills.

**The host agents' web search and sub-agents.** Claude Code, Codex and OpenCode search the web
and read pages through Haskap, and they can run their own sub-agents.

* **Web search and pages.** Their own web tools stay off. Each is given Haskap's search and
  page reading as MCP tools (Claude Code's `mcp__haskap-web__search` and `…__fetch`, the same
  for Codex, `haskap-web_search` and `haskap-web_fetch` in OpenCode). Searches and pages go
  through the run's one way out, and each one is recorded with the run. Searches have no
  limit, and neither have pages, unless the run is started with one (`--max-searches`, `--max-fetches`).
  A search gives up to 20 results. A page comes back as Markdown with the whole address of each link, or as
  plain text or HTML when asked; text files of any kind and PDFs are read too. With no search connection, it can still read pages. Turn
  both off for a run with `harness host run --no-search`. A skill pack run on a host gets the same tools.
* **Sub-agents.** Claude Code's Agent tool, Codex's multi-agent tools (`spawn_agent`,
  `wait_agent`: one level deep, at most four at once) and OpenCode's
  `subagent` tool are on. Each sub-agent runs in its parent's process, so it has exactly its
  parent's controls and nothing extra: the same jail, the same command check (a sub-agent's
  risky command is refused like its parent's), the same way out, grant and budget, and the
  run's model (a sub-agent cannot pick another: Claude Code is told the run's model for its
  sub-agents, and Codex's catalogue names only the run's model, the proxy reading any other
  name as it). A project's own Codex agent roles are given with its `codex: --trust-project`
  line (Linux): what each is told, never another model; no other can be added. Claude Code's requests and its sub-agents' are counted together by Haskap's
  meter outside the jail, and past the run's bound (60 requests) Haskap stops it. Tested in
  the jail for all three (`tests/entries/test_host_subagents.py`). Superpowers' sub-agent
  skills (dispatching parallel agents, requesting a code review, sub-agent-driven
  development) are offered.

**Playwright Test** is a tools pack. The host agent writes Playwright tests, and
Playwright starts the app in the same jail and runs the tests in a pinned headless
Chrome (on Linux also Firefox and WebKit). You get Playwright's report and screenshots. No
digest is published for those browser builds; Chrome's sha256 is the one seen at both
Playwright's and Google's download hosts, Firefox's and WebKit's the one seen at
Playwright's.

On Linux a browser can also be visible: `--headed`, `headless: false`, `--debug`,
`playwright codegen` and `playwright-cli open --headed` draw on a virtual display of the run, and
the run's live preview shows that display as it changes (a port from 7700), where you can click, type
and paste. The display is shared by the run's windows; the page names each, so you can bring one to
the front. The test program, not Haskap, decides how long a browser stays open. Firefox and Chrome
with a window also load the computer's own desktop libraries (GTK 3, Cairo, Pango, CUPS), which a
desktop Linux has; WebKit's are in the entry. Where the virtual display cannot be given, the entry
runs headless as before.

Its entry point `ui` is Playwright's UI mode with no agent and no model: its page opens in your browser
over your project's tests, where you pick, run and watch them, step through each action and turn on
its watch. A `playwright:` line in the task gives it `playwright test`'s own options (`playwright:
--headed --project=firefox`). **Edit files** on its bar changes a test beside it, and **Done** ends the
run with your changes as its result.

**Orchestrators.** An entry that starts coding agents itself names them in its manifest
(`agents`). Their pinned installations are read-only in its jail. It runs them by name
from its PATH, through a wrapper that gives each exactly the flags and environment its
own adapter gives it:

* the model through Haskap's proxy on the run's grant, or on the Claude plan, Claude
  Code's own sign-in through the gate;
* the PreToolUse command check;
* none of the person's settings;
* Haskap's own search and page reading as its web tools, as the agent's own runs have them, when
  the orchestrator's run may search: each search and page is recorded and counts in the
  orchestrator's run (Aider, which gives its model no tools, asks for them in its replies). The
  grant for them reaches no command.

A command the orchestrator itself runs for the person (Bernstein's test command) passes
the same check first.

Each agent session an orchestrator starts is given its own folder's project configuration,
read as the session starts: a worktree's own, or a change a session made there in the next
session there. It goes through the same controls the agent's own entry gives a working copy's.
Its MCP servers start through Haskap's checked server, its hooks run through Haskap's checked
shell, and its settings are given under the orchestrator's. Gemini CLI, Qwen Code and OpenCode
load a folder's configuration as their headless runs do. GitHub Copilot CLI, pi and Codex load
it only with the task's own trust line (`copilot: --trust-folder`, `pi: --approve`,
`codex: --trust-project`), as without Haskap they load it only in a folder they trust. A project's OpenCode plugin packages
(npm or git entries in its opencode.json "plugins") are installed by Haskap before the run,
with the pinned npm and no install scripts, git only over https at the commit the entry names,
through the run's way out, each checked as it loads; a trusted project's pi git packages are
cloned the same way. In an orchestrator's sessions each session gets its own folder's plugins
and packages, checked as they load, on this computer. With Codex or GitHub Copilot CLI as Gas
City's terminal agent, the working copy's own Codex or Copilot configuration is no longer
refused or lost: it stays covered in each folder and is never checked out there, and each
session in a worktree is given it through Haskap's controls, read from the working copy as the
city's rig commits it. A Copilot CLI session gets a Copilot
home of its own with its folder's hooks and repository settings; its plugins and project
language servers are not given there. A Copilot CLI session in any orchestrator, Gas City's
terminal too, is given its extensions with the task's `copilot: --experimental` line (your
own from your Copilot folder too, copied in), each file of their code, and code they build
from a string (`new Function`, vm, a worker's `eval: true`; not `eval` itself), checked by
Haskap as it loads and each run in a Landlock domain of its own, never given the grant. A
headless session loads a project's own (.github/extensions) only with
`copilot: GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true` too, as its -p run does. Gas City's
terminal loads them in its trusted folders, each launch approved by its `--allow-all`, as
Copilot CLI's own terminal does with that flag in a folder it trusts. For
Claude Code, a setting both Gas City's city and the project set keeps the city's, as Claude
Code keeps its own flag settings'. What a session is not given is named in the run's outcome. A task's trust lines are Haskap's to read: the orchestrator is given its task
without them, so no agent finds them in its prompt. Claude Code's sessions also read their
folder's CLAUDE.local.md, and reach the working copy's MCP servers by https at their hosts
alone, through the run's way out (port 443, each connection recorded). A change a session makes
to its folder's settings reaches the next session there, not the running one: Claude Code
reloads a changed settings file, but Haskap gives a project's settings as Claude Code's flag
settings, which it never reloads. Your Library's folder is given to Claude Code as a folder it
may work in, not as an added project folder, so a CLAUDE.md there is not read as your project's
instructions.
Gas City's Codex and Copilot CLI terminals are given none of it.

An orchestrator cannot loosen these controls. Any option it passes that would replace a
control the agent's adapter set (settings sources, permission mode, tool lists, MCP
servers, Codex config overrides) is dropped before the agent starts.

Ralph Orchestrator's reviewers and coordinator are its "hats", and each hat names the agent
it runs on. The review reads the working copy read-only. The change it reviews is:

* the diff it is given; or else
* the uncommitted changes; or else
* the last commit.

It reads the change with git, and nothing of the repository's own (filters, hooks)
runs.

On Windows x64, for which its project publishes no build, Haskap builds the pinned source,
unmodified, as it installs, with Rust's own Windows toolchain and Haskap's Windows stand-ins
for the Unix calls Ralph makes (its file locks, signals, process groups and worktree links), so
its tasks, memories, loop lock, parallel loops and `loops stop` work there as on Linux
([Windows](../install/windows.md)). An entry's build is given such files of its adapter by its
manifest's `adapter_files`, which its steps name as `{adapter}`; their content is part of the
installation's pin.

A run can give Ralph a second connection, so its reviewers come from two model families:
for example, one reviewer on the Claude plan through Claude Code and the other on the
ChatGPT plan through Codex.

* **Who runs where:** the coordinator and the first reviewer use the run's own connection.
  The second reviewer uses the second connection. To put the coordinator on the other
  family, swap the two.
* **Controls:** each connection's agent has exactly its own adapter's controls, on a grant
  of its own. Both grants spend on the run's one budget and count toward its request bound,
  and both are revoked when it ends.
* **A sandbox each:** each agent runs in a jail of its own holding only its own
  connection's grant and its own way out; Ralph's own jail holds neither and has no
  network, and the agents share only the change, the working copy (read-only) and the review
  folder.
* **What is recorded:** the run's records say which agent used which connection and model.
* **How to ask for it:** `harness host run --second-model ROUTE/MODEL`, or a plan's second
  connection for a step whose entry takes two. Two connections that the same agent would serve are
  refused.

Ralph's build, terminal and dashboard work in your project with its own configuration: its
`ralph.yml`, its hat files, its `.ralph` folder, its lifecycle hooks, script hats and gates.
Haskap gives Ralph that configuration with two things changed. Each backend it names is an
agent of the run's (one the run does not hold is replaced by the run's own, and Ralph's log says
so). Each command Ralph itself would run goes through Haskap's safety check and runs without the
run's grant.

The first lines of a build's task may say:

* `hats:` one of Ralph's built-in collections (`debug`, `research`, `autoresearch`,
  `pdd-to-code-assist`, `review`, `wave-review`, `hatless-baseline`, `code-assist`,
  `code-assist-multimodel`), a file of the project, a web address, or `none`. Without it the project's own hats
  run, or `code-assist` where it has none. `code-assist-multimodel` runs on Claude Code; its
  hats keep their own Claude models on the Claude plan and use the run's model elsewhere.
* `config:` a configuration file of the project, or a web address, in place of `ralph.yml`. Haskap
  reads a web address before the run starts (Ralph's sandbox does not reach it), and what it would
  have Ralph run is checked as your project's own is.
* `iterations:` how many turns its loop may take: the project's own `max_iterations`, else 12.
* `resume: on` goes on from where the project's last run ended. Ralph's state is kept per
  project outside the working copy; a project's own files in `.ralph` stay where they are.
* `questions:` `on` lets its hats ask you on the run's page, `telegram` through your own bot
  (connected in this entry's Setup; only the people you allow there reach it), `off` never. A
  project whose configuration turns them on (`RObot`) needs no line.
* `options:` any other option of `ralph run`.

The terminal takes Ralph's commands one after another (`command:` gives the first): `run` with
its live screen, `plan` and `code-task` in your agent's own terminal, `hats`, `loops`, `events`,
`hooks`, `bot` and the rest. The dashboard is Ralph's own web page, built when it is installed.
Ralph's published program keeps the dashboard's tasks as a list and does not run them: it runs
the hat collections you make there. A web address typed in the terminal (`run -c https://...`) is
read by Haskap too. The backends Haskap has no agent for (Kiro, Forge, Amp and OMP) are not given,
unless you name one as a custom command your project holds.

`plan --teams` and `code-task --teams`, typed in the terminal, give Claude Code helper agents of its
own (its agent teams). They run in the same Claude Code, so each has its lead's sandbox, command
check, grant, spending limit and model, whatever model the lead names, and their requests are counted
with the lead's. A helper cannot add others to the team. None is started in the cloud, and a message
goes only to the team, never to another session of yours. The run's graph shows them at work, and you
keep what each was asked for and what it reported (`team/`). Without `--teams` there are none, and with another agent
than Claude Code (`agent: claude` picks it) Ralph has no teams. Under the other orchestrators, and in
Ralph's review, build and dashboard, an agent has no helpers of its own: there the orchestrator starts
and bounds each agent itself.

An orchestrator can also drive its agents interactively, as Gas City does in tmux. Each
interactive session then gets the same controls as a headless one:

* **Hooks:** the hooks its workflow needs come from its adapter, merged after Haskap's
  own, and only for events that cannot allow a tool.
* **Worktrees:** each worktree is trusted by a session that sends no prompt.
* **Requests:** each agent's requests are counted from its own transcript and held to the
  run's bound.
* **Limits:** the whole city runs in a scope of its own held to its memory and to 768
  processes and threads.
* **Every role:** Gas City runs with its own Gastown pack, each role on the run's model: its
  Mayor is given the task as a bead (`gc sling`) and told how to file it (`gc session nudge`);
  it files the beads and slings them to the rig's polecats, each polecat hands its branch to
  the Refinery, and the Refinery merges it into main. Its supervisor runs in the jail, and its
  Claude hooks come from its pinned source, each run by the pinned gc's own path. Unless the
  task asks for the full crew, its Deacon, Boot and dogs are suspended and their orders skipped
  (their patrols make model requests for as long as the city runs). Its agents are Claude Code, or a task's named one: Codex's
  terminal (the ChatGPT plan), OpenCode, pi, Gemini CLI, GitHub Copilot CLI or Kimi CLI, each
  in its terminal in a tmux pane, Kimi CLI as Gas City's ACP server, its default for it
  (OpenCode kept off that transport, since `opencode acp` is not what Haskap offers it). Each session's PATH has Gas City's own gc and beads
  after the agent's own. On the ChatGPT plan its agents are Codex's terminal with Haskap's
  checked shell (below), on this computer and on a machine; on a machine on the Claude plan
  they are OpenCode's terminal, re-hosted on the plan.
* **What a Gas City task may say,** each on a first line of its own: `beads: N` and `polecats: N`
  (or `any`: as many beads as its Mayor finds right, the pack's own five polecats; two of each
  when you say nothing), `crew: full` (the Deacon, Boot, the dogs and every order at work too),
  `var: NAME=VALUE` (a variable of its formulas, `lint_command`, `build_command`,
  `setup_command` and `integration_branch_auto_land` for example; a command is checked before
  the city starts) and `pack: FOLDER` (your project's own Gas City pack: its agents, named
  sessions, formulas, orders, skills, fragments, scripts, commands (`gc own ...`, an imported
  pack's by its own name), doctor checks and their fixes, services, overlay folders and MCP
  servers, beside the Gastown pack). Every command line of a pack, and every program of it (its
  orders', its formulas' check scripts, its commands, doctor checks and services among them), runs
  through Haskap's checked shell, without the run's grant. Its MCP servers work with Claude Code,
  Gemini CLI and OpenCode (Gas City gives them to no other agent a pack works with here); an agent
  of another kind is told where its skills are in its prompt, as Gas City gives it none. The
  packs it imports may be folders of your project or public git repositories read over https: Haskap
  fetches those before the city starts, from public addresses alone and with none of your git
  settings or passwords, picks the version as Gas City does, and keeps to that commit on later runs
  (`gascity-packs/pins.json` in Haskap's data; remove a line to have it chosen again). An overlay's
  Claude Code settings reach each session through Haskap's controls, as a project's own do. What
  would start a program Haskap does not start itself, or needs to be reached from outside (its own
  providers, runtimes and webhooks, an agent's start command), is refused by name before the city
  starts.
* **An agent of your Gas City pack may be another coding agent** than the city's: `provider` in its
  `agent.toml` (`claude`, `codex`, `gemini`, `opencode`, `pi`, `copilot` or `kimi`), each only where
  it is installed and works on one of the run's connections (a run may hold a second one, as the
  ChatGPT plan beside the Claude plan). The plan and the run's log say which agent each is. It runs
  in a jail of its own, shown in the city's pane, on a grant of its own within the run's one spending
  limit; it can write its own folder, the city's rig and the repository its branches are pushed to,
  and reads your working copy and the pack, never the city's sign-in or grant. `gc` and `bd` run for
  it in the city, each command checked first; they can change beads, messages and the city's running
  state, and cannot change its settings or reach its supervisor's web interface, so it cannot have
  the city start a program of its choice that way. So such an agent needs a folder of its own
  (`work_dir`, or the rig's), and this needs Linux 6.7 or newer, on this computer, not a machine.
* **A pack in a Codex or Copilot CLI city,** or with such an agent: their terminals open only in
  folders Haskap has covered first, so each of their agents' folders is worked out before the city
  starts, by Gas City's own rules. An agent whose folders cannot be (any number of sessions with a
  folder each, a `work_dir` that is more than names filled in, one outside the city) is refused by
  its name, with what to write instead (`max_active_sessions`, for example). So is an overlay that
  would land where Haskap covers the folder.
* **Your own city** (its entry point `city`, Linux only) opens in a terminal in your browser: its
  Mayor's session first, then Gas City's own commands (`session attach`, `sling`, `bd`, `mail`,
  `formula`, `order`, `events`), with its dashboard in the live preview. What the Refinery
  merges is put in your working copy as it is merged, what was changed in the rig's own folder
  when you leave, and the project's beads, mail and memories are there the next time.
  What you keep for a Gas City or a `bd` of your own (`.gc`, `.beads`) the city is not given, and it stays as it is; what an agent
  writes below `.gc` does not come back. Nor do new files that an agent leaves in `.claude`, `.codex`, `.gemini`, `.opencode`
  or `.github/hooks` of a worktree of its own, where Gas City has git leave them out of its commits: the run names
  them, and they are in `left-by-agents/` of its outputs.
* **GitHub Copilot CLI's and Kimi CLI's terminals:** Copilot CLI runs only in the city's work
  folders, each trusted in advance (so it asks nothing). What a trusted folder would load that
  starts programs outside the check (workspace MCP and language servers, repository settings
  and plugins) is covered there and above it, and a working copy that has any of it is
  refused. Its bash and its `SHELL` are Haskap's checked shell: every command line it runs (its
  tool's, a project's hooks', its `!` lines) is checked when it runs, but its own user hooks'
  (Haskap's check, Gas City's from its pinned source), and a lone `$` is refused. With the
  task's `copilot: --experimental` line its extensions load there, each file checked as it
  loads (above). `/extensions manage` and `/extensions mode` cannot save a choice, as its
  settings are Haskap's and read-only, and Copilot CLI applies a choice only once it is saved:
  the terminal says it failed ("Failed to update extensions", "Failed to set extension mode")
  and nothing changes for the session. To keep an extension off, turn it off in your own
  Copilot CLI (your settings' `extensions.disabledExtensions`, which Haskap carries into the
  run); to keep them all off, leave out the `copilot: --experimental` line. Kimi CLI runs as
  Gas City's ACP server (`kimi acp`): Haskap's launcher starts it inside its grant guard with its
  terminal's controls as every session's defaults. The city's own `.claude/settings.json`, which Gas City merges into its Claude Code agents'
  settings, is read-only in the jail; its hooks run through Haskap's checked shell and its deny
  and ask rules are kept. Gas City's hooks for both
  come from its pinned source, run by the pinned gc.
* **Codex's terminal, only with a checked shell:** Codex's interactive terminal has a
  `!command` shell escape with no hook, which cannot be turned off. It runs that command, and
  every other, through the user's login shell from `/etc/passwd`. So an orchestrator's
  interactive Codex runs only in a jail whose login shell is Haskap's checked shell
  (`LaunchPlan.login_shell`; the broker binds a passwd naming it, only that exact program,
  sealed; on a machine the passwd is written there for the machine's own user, and the check
  asks home through the run's tunnel). Each command line is checked by the run's
  safety check before it runs, and refused with none to ask (no socket). An allowed line
  runs in bash with no profile, rc file or `BASH_ENV`. The terminal gets `codex exec`'s
  controls, less the exec-only ones, made another way: its configuration file read-only,
  its rules folder empty, each folder it works in without a `.codex` of its own, its shell
  snapshot off. The model's tool commands are then checked twice (by the hook, then the
  shell). Anywhere else only `codex exec` is started.

**Media entries run on this computer.**

* **Kokoro TTS** runs its pinned int8 weights on the CPU, with no model connection and no
  network; with an NVIDIA graphics card it runs on the GPU (onnxruntime-gpu, installed beside it
  on Linux, used only when the run is given an NVIDIA GPU on this computer; on a machine, the
  CPU). A text written as `Name: line` gets one voice per character. It also reads Mandarin
  Chinese and Japanese (`language: zh` / `language: ja`) through misaki's G2P, as kokoro-onnx's
  own examples do (on a Mac and on Windows pinned, not yet run there); Japanese needs the UniDic
  dictionary (526 MB), which Haskap fetches, checked by its sha256, the first time a Japanese
  text is read. `model: fp32` (or `fp16`) reads with kokoro-onnx's full- (or half-) precision
  export instead, fetched the first time it is asked for. It reads Hebrew (`language: he`)
  through renikud's G2P and the kokoro-hebrew-nc model, as its examples/hebrew.py does, only for
  non-commercial work.

**browser-use** does a task on websites in a real, headless browser: its model writes Python in
a persistent REPL against the browser's DevTools Protocol (browser-harness's helpers and raw
CDP), and answers with what it found or did (`result.md`, with its own record in `run.json`).

* **Its browser** is the pinned Chrome Headless Shell, in a jail of its own, which browser-use
  reaches only through Haskap's browser relay (`harness.runtime.browser_relay`). The relay is
  the browser's only client, on its control channel, so it sees each page, not just a host:
  * each page is checked against the same public-address rules as Haskap's fetch before it
    is sent: private, local, loopback, link-local and metadata addresses are refused, whether
    the agent asks for them or the page goes there itself;
  * each counts against the run's page-visit limit, and the run stops at the next one;
  * each is recorded with its URL, time and HTTP status (`browser.jsonl`), and the run page
    lists them.
* **Logins, payments and purchases wait for you.** A form or button with a filled password
  field, filled card fields, or a button or link that buys, checks out, places an order, pays
  or donates is held before anything is sent. A request carrying a password or card field,
  or a POST to a checkout, order or payment address, is held too. The run stops until you
  answer on the run page (Approve or Decline) or with `harness host approve-action <run>
  --decision approve|decline`, whatever your approval mode. Approved, the action is done as
  it was asked; declined, nothing is sent and the page says so.
* **Its CLI** (entry point `cli`): browser-use's own `browser-use` runs the Python your task
  gives (the whole task, or its ```python block) as `browser-use <<'PY'` does, in its
  persistent session with browser-harness's helpers (new_tab, page_info, js, cdp,
  capture_screenshot...), on the same browser behind the relay; no model. What it printed is
  `output.txt`, and the files its Python wrote (screenshots among them) are kept. A first
  line `command: <its arguments>` runs one of its own commands instead (`--doctor`,
  `--version`, `--help`, `skill show`; `login` and `feedback` as below); `install` and
  `--update`, which would change the pinned program, are refused. 1.0.5 has no `-p` task mode (its agent runs
  are the library's: the browse entry point) and no terminal UI.
* **Profiles:** a task line `profile: <name>` (on either entry point) keeps its browser's
  profile, its user_data_dir with its cookies, logins, storage and history, across runs
  under that name, in the home Haskap keeps for it. Only the browser's own jail is given it,
  never the entry's; one run at a time uses a profile.
* **Browser Use Cloud:** its CLI signs in to Browser Use Cloud with your Browser Use Cloud
  account (connect its API key on browser-use's page; `command: login` checks it, `command:
  auth status` shows it, `command: logout` signs out). `command: feedback "what happened"`
  sends your feedback to the Browser Use team only after you say yes to exactly what it will
  send; your answer is kept in feedback.json. A task line `browser: cloud` runs a Browser Use Cloud browser on
  that account (with `cloud-profile:`, `cloud-proxy:`, `cloud-timeout:`, `captcha-solver: off`),
  as does `start_remote_daemon()` in its CLI's Python (stopped when the run ends); it is reached
  only at the address Browser Use gives it, each connection recorded, and its pages run on
  Browser Use's servers, outside the relay's checks and login/payment holds.
* **What else holds:**
  * the Python its model writes runs inside its jail, and every program it starts is checked
    at the kernel;
  * its jail reaches only Haskap's proxy and the relay;
  * the browser's own network is only its way out, to public addresses on ports 80 and 443;
  * the relay refuses the commands that would reach past the browser (exposing the protocol,
    opening a port, ignoring certificate errors, closing it, uploading a file from outside
    the run).
* **Downloads** land only in the run's folder, each recorded with its sha256 (one over 100 MB
  is cancelled), and are handed on as its `downloads` outputs. Running one later is checked as
  running any download is.
* **Its model** is the run's, through Haskap's proxy: its OpenAI-compatible client on every
  connection, re-hosted on the plans, and Pydantic AI's Anthropic model on an Anthropic key.
* **Off by its own settings:** its telemetry and its update check. Its own web search needs a
  Browser Use key and is off.
* **Its task** may start with `steps: N` (its model turns, 25 by default), `timeout: MINUTES`
  (its time for one task, 28 minutes unless you say) and its own options, and with:
  * `answer-schema: FILE.json`, a JSON schema among the run's Library files: its answer also comes
    in that shape, in `answer.json`;
  * `tools-file: FILE.py`, your own browser-use tools (functions marked `@tools.action` of a
    `Tools()`), also a Library file. Its model may call them. They run in a process of their own
    without the run's model key, and reach only the addresses on a `tools-hosts: api.example.com`
    line. They may import what browser-use's environment has;
  * `chat: on`: after each answer it asks on the run's page what to do next, and goes on in the same
    browser until you end the chat;
  * with `browser: cloud`, `live-view: on` (Browser Use Cloud's own live view of the browser).
* **Your own Chrome:** a first task line `browser: chrome` has it work in the Chrome you have open, with your
  sign-ins (its `Browser(kind="chrome")`; on either entry point, on this computer, on Linux so far):
  * Turn it on once in Chrome: open `chrome://inspect/#remote-debugging` and tick "Allow remote debugging for
    this browser instance" (Chrome 144 or newer). Haskap asks you to while it is off. Chrome then asks you itself
    each time a run connects, whatever your approval mode.
  * Your approval mode decides what Haskap asks. In Ask and Checks pass it asks once whether the run may use your
    Chrome, and then before each change, with what it is: an address it opens, a click, typing, JavaScript that
    changes something, a file it gives a page, a tab of yours it closes. You may allow a whole site for the run.
    In Full auto it asks none of that.
  * A login, a payment, a purchase, your browser's cookies and what a site may do (your camera, your location)
    are asked in every mode.
  * Reading asks nothing: once allowed, it can read every page open there as you see it, and what a page's own
    scripts can read there (some sites leave a cookie open to them).
  * Refused in every mode: closing the browser, its settings and extension pages, its download folder, files that
    are not the run's, and addresses Haskap opens nowhere (a page you have open yourself stays open to it).
  * What you do in Chrome yourself meanwhile is not asked about or counted. Downloads go to your own download
    folder. Tabs it opened and left empty are closed at the end, the others stay.
  * Once you go on in such a tab to a file of yours or a page of Chrome's settings, it has nothing of it.
  * Not seen: what a site's shared background worker sends (a SharedWorker), and the first request of a window a
    page opens. A login is still held in the page where you would press the button.
  * Not offered: another profile than the one that is open (`Browser(kind="chrome", profile="Work")`), its
    JavaScript debugger, and runs on other machines.
* **Run live** on 2026-11-15, one page through the relay each time: on the Claude plan, 5
  requests on claude-haiku-5-5; on the ChatGPT plan, 3 requests on gpt-6-luna.

The relay is not browser-use's own. Any entry that drives Chrome over CDP gets the same by
declaring `sandbox.needs: [browser]` and its pinned `sandbox.browser`. On a machine the
browser and the relay stay on this computer, and the jail there reaches them through the tunnel
home.

**BambooAI** answers a question about your data (CSV, TSV, JSON, Parquet or Excel; the first
file of its `data` folder, else of its working copy, with the next three as its auxiliary
datasets) in a report, with the figures the answer needs. It has two entry points:

* **analyse** (headless): the PDF, Word, Markdown and text files of your Library are attached
  to its thread as documents its analyst reads and quotes; a task line `prompts: <file>` gives
  its own custom prompts file from the working copy; and its analyst recalls the memory its
  web app builds (kept in the home Haskap keeps for it).
* **app**: its own web app (`bambooai serve`), opened from the run's page while it runs, where
  you chat with its analyst, ask follow-up questions and keep threads, datasets, documents and
  memory across runs in that home. Every seat of every tier, and each user's own seats already
  there (their other settings kept), runs on the run's model through Haskap's proxy, its
  kernel on this computer inside the sandbox.

* **How it runs:** its own library, headless (`pd_agent_converse`), every seat (Analyst,
  Figures, Rewriter, Reviewer and the rest) on the run's model through Haskap's proxy,
  re-hosted on the plans. A first task line `mode: quick|deep|adaptive` sets how far it goes.
* **What still holds:** the cells its model writes run unchecked in its own kernel inside the
  sandbox; every program a cell or BambooAI starts is checked at the kernel first (its kernel's
  Python worker, and the browser its figure export brings, which the run's safety check is
  asked about). The sandbox reaches no network of its own; its web app alone reaches its data
  sources Intervals.icu and Endura (with the key you save in it) and SweatStack (on your account).
* **Search:** its analyst's searches go through Haskap's search service and fetch, within the
  run's limits, or with a `search: gemini` line through its own Gemini search, paid by your Gemini
  API key within the run's spending limit.
* **What it writes:** `report.md` (its numbers reproduced by its own replay of the cells),
  `figures/figure-<n>.png` and the Plotly figure as JSON, `analysis.py` (the reproduction
  script) and `results.txt`. An Anthropic model on an API key runs on its own Anthropic client
  (anthropic 2.8.0, MIT, pinned and hash-locked with its 80 other wheels), at Haskap's proxy
  with the grant token; every other connection uses its OpenAI-compatible client. Run live on
  the Claude plan on 2026-11-15: 5 model requests, one figure, its replay reproduced the
  result.

**Bernstein** (`adapters/bernstein_adapter/`) runs the pinned Bernstein, unmodified, with three
entry points. Its agents are any one of Haskap's hosted coding agents, or two of them (`agent: a, b`:
Bernstein gives each task to one by its own routing), in Bernstein's own git worktrees.

* **compete:** several agents attempt the task at once; the best attempt on the tests, then a
  review, is kept. First task lines: `attempts: N` (3 unless said), `review: off`, `timeout: 60m`
  (what one attempt, and its tests, may take: 30 minutes unless said).
* **orchestrate:** its whole orchestration (`bernstein run`): a manager agent splits the goal into
  tasks at Bernstein's task server, agents work on them side by side, Bernstein's janitor checks each
  one's completion signals and merges its branch, and tries a failed one again. `plan: plan.yaml`
  runs a plan file, with no manager; `bernstein.yaml` in the project is read as Bernstein reads it;
  `options: ...` passes any other option of `bernstein run` (`--workflow governed`, `--cells 2`,
  `--max-cost-usd 5`...); `timeout: 12h` how long it may take (8 hours unless said). It works on a copy of the working copy, kept with Bernstein's state in the
  home Haskap keeps for the project, so `resume: on` goes on from the last run; what was merged is
  put in the working copy at the end. While it runs, Bernstein's own web page (`/ui/`) is the run's
  live preview. It writes `orchestration.json` and Bernstein's `retrospective.md`. A task
  whose work Bernstein did not merge, or not all of it (a quality gate of the project's that it did not pass, a change
  that does not go together with another's, files its agent had not committed), does not count as done: the run names it
  with the reason, and that work is a patch in `not-merged/`.
* **terminal** (Linux): Bernstein's own commands on that kept project, in the run's live preview:
  `run --goal "..."` opens its live dashboard, and `status`, `plan`, `approve`, `cost`, `recap`,
  `replay` and the rest work as in your own terminal.
* **What its processes start** (`shim/haskap_bernstein_guard.py`): its agents through their
  wrappers; git without the project's hooks; every other command (a completion signal the manager
  wrote, a quality gate, the project's tests) only after Haskap's check, without the grant and in a
  Landlock domain of its own.
* **`options: --auto-pr`** (or `run --auto-pr` typed in the terminal) opens a pull request of what was
  merged, once you have seen it and said yes. At the end of the run Haskap, on this computer, makes
  each of Bernstein's commits again by the GitHub account you connected to Haskap, on the commit the
  run started from, looks for passwords and keys in every one of them, and shows you the repository,
  the branch, the title, the text, the commits and the whole change. On your yes it makes that one new
  branch and opens the pull request into the repository's default branch; on a no, nothing is sent and
  the work stays in your working copy. The run holds no GitHub token, and no command an agent runs can
  ask for it. The commit the run started from must be on that default branch on GitHub, and your account
  must be allowed to push there; a run on another machine opens none.
* **Off and why:** its container, Docker and remote sandboxes (its agents already run in Haskap's
  sandbox, where no container starts); its other GitHub commands (`bernstein pr` and the like), and its
  Slack, Discord and cloud commands (they act on your accounts with a token the run does not hold).
* **goose and Aider** each work in a sandbox of their own, on the same worktrees. goose reports to
  Bernstein's task server through one socket that leads there alone; Aider runs no commands, so
  Haskap reports a task for it once it has committed its work, and alone it needs a plan
  (`plan: plan.yaml`), as it cannot file the tasks of a goal.

**crewAI** runs crewAI's own library headless (`shim/haskap_crewai_run.py`), and its own command
line in a terminal (`shim/haskap_crewai_cli.py`), with three entry points:

* **report:** the crew of `adapters/crewai_adapter/crew/` (a JSON crew project, crewAI's own
  layout): a Senior Researcher with Haskap's search and page tools (and, given documents, crewAI's
  knowledge over them and its file tool), a Reporting Analyst, and an Editor who may ask a
  coworker (crewAI's own delegation tools). First task lines `process: hierarchical` (crewAI's
  own manager hands out each task), `planning: on` (its planner) and `memory: on` (its memory).
  It writes `report.md`; a report that names none of the sources it had fails.
* **run:** the person's own crewAI project from the working copy (a JSON crew, a Python crew with
  its YAML files, a declarative or a Python flow, a standalone agent; `project: folder` on the
  first line names one in a subfolder, `flow: Name` one of several flows), found as crewAI's own command line finds it, in a copy in the run's scratch with
  its `.env` files left out. The task is what the crew works on (given to its one missing
  placeholder, or to one named topic, request, task, question...), or its inputs as JSON. It
  writes `result.md`, `result.json` for a structured result, and each file the crew wrote under
  `made/`. The packages the project declares (or its lockfile pins) are installed for the run, and
  its own `.venv` (Python 3.12) is added after crewAI's packages for its imports.
  `files: a.pdf, b.png` gives files of the project with the task (crewAI's own input files:
  pictures, PDFs, sound, video, text, spreadsheets). A conversational flow takes the task as its
  message; with `chat: on` it, or an agent, goes on talking with you on the run's page.
* **terminal:** crewAI's own commands in a terminal in the run's live preview (Linux), on a copy
  of the working copy: `run` opens its run screen, `chat` talks with a crew that has a `chat_llm`,
  `memory` and `checkpoint` open theirs, and `train`, `test`, `replay`, `flow`, `create` and the
  rest work as in your own terminal. What it made is kept when you type `exit`.
* **Models:** every model a crew names is the run's: crewAI's `llm_overlay` maps every model to
  its OpenAI-compatible client at Haskap's proxy on the run's grant, and a before-call hook (its
  own hooks) gives a model a project built itself the same address; plans are re-hosted. Its
  structured answers (its planner's, its memory's, `output_pydantic`) hold on every connection:
  through its own transport interceptor, each such request also says the schema in words, the
  JSON schema field is left out where the connection has none (plans, Kimi, GLM) or after a
  provider refused it, and JSON wrapped in prose or a code fence is given to crewAI as the JSON.
* **Memory and knowledge:** its embedder (OpenAI's by default) is answered on loopback in its
  jail by a small pinned model (potion-base-8M, MIT, 30 MB), so they need no account. Each
  project's storage, checkpoints and trained agents are kept in the home Haskap keeps for it.
* **Its own commands:** a `command:` line runs one of crewAI's on your project instead of a
  kickoff: `train N`, `test N`, `replay <task id>`, `resume`, `tasks`, `plot`, or one that needs no
  screen of its own (`checkpoint list`, `reset-memories`, `create`, `flow`...). A `models: a, b`
  line lets your crew's agents, manager and function-calling LLM use different models that your
  connection serves.
* **Its web tools and accounts:** your own project's tools and remote MCP servers reach the public
  web through the run's way out, each connection recorded, on your own accounts for their services
  (Tavily, Brave, Exa, Firecrawl, Browserbase, E2B and others, connected in its Setup). Its
  enterprise tools, integrations and automations run on your CrewAI AMP account.
* **Asking you:** a task's `human_input`, a flow's `@human_feedback` and `flow.ask()` ask on the
  run's page; with no answer the run stops (it never answers for you).
* **Off and why:** its telemetry, tracing and version check (its own settings, and its jail does
  not reach them); the commands that work on your CrewAI AMP account (`login`, `deploy`, `org`,
  `triggers`, `enterprise`, `eval`, `traces`, publishing or installing tools and skills there):
  they need crewAI's own sign-in, a token your project's code could read in the same process.
  Other providers' clients (`litellm`, `anthropic`, `google-genai`) are not installed: every model
  is the run's anyway. An extra your project names (`crewai[a2a]`, `crewai[mem0]`...) is installed
  with its packages.
* **Licences:** crewAI is MIT. Its PDF reader (crewai-tools' PDF search and knowledge) uses
  PyMuPDF, which is AGPL-3.0 (or Artifex's commercial licence) with the MuPDF it is built from:
  a free, strong copyleft licence, so crewAI stays in main. It is installed unchanged, named in
  `THIRD_PARTY_NOTICES.md`, and its source is mirrored with the pin (Mirror, below). The card
  and View workflow show the entry's own licence; they have no place for a dependency's.
* **What still holds:** its own crew runs no command or code of its model's (crewAI removed its
  code interpreter). A project's Python runs unchecked in its process inside the sandbox; every
  program it starts is checked at the kernel first; its jail reaches only Haskap's proxy and, for
  your own project, the public web and its services through the run's way out. Agents that hand work to each other without end stop at the run's request limit (recommended
  100).

**AIDE** runs the Python its model writes inside its own process, so a script is not
checked before it runs. With an NVIDIA graphics card AIDE runs on the GPU: PyTorch's CUDA 12.8 builds, installed beside it on Linux, are used only when the run is given an NVIDIA GPU on this computer; otherwise the CPU, as before. On a machine it runs on the CPU.

* **What still holds:** every program a script starts is checked at the kernel, the
  sandbox has no network, and the model is reached only through Haskap's proxy.
* **Its environment:** its agent requirements, CPU-only: scikit-learn, LightGBM, XGBoost,
  statsmodels, PyTorch 2.9.0 with torchvision and torchaudio as the PyTorch project's own
  CPU-only builds, transformers, timm, fastai, lightning, optuna and the rest its prompt names,
  each hash-locked; bayespy and gym, published only as source, built from their sdists at
  install (bayespy 0.6.2: its own pin, 0.5.1, cannot be imported beside its scipy pin).
  Pretrained weights are not available (no network).
* **Its web UI:** the `webui` entry point opens its own Streamlit app from the run's page:
  upload data (or load its example), give the goal, metric and steps, and watch its tree,
  best solution, journal and validation plot. Its models are the run's, through Haskap's
  proxy; its sidebar's key fields are not needed (they show the run's grant, masked). Each
  experiment's logs are kept in the run's outputs.
* **What it writes:** `best_solution.py` into the workspace, with its journal and report.
* **Models:** AIDE sends OpenAI and Gemini models straight to their own APIs, so it runs
  only on Claude and other OpenAI-compatible models. On an OpenAI-compatible model it
  writes no report (an upstream bug in v0.2.2).
* **The task:** may start with `steps:`, `drafts:` and `timeout:` lines.

**Pinned data.** An entry's weights, models and fonts are part of its pin (`install.data`:
URL at a pinned revision, size, sha256). They are fetched and checked when it is
installed, and stored once on disk however many entries use them. An entry is not shown
as installed until all of its data is there.

**OSV-Scanner is the exception to "no network".** It asks osv.dev (and deps.dev and Maven
Central, to resolve manifests) through its allow-list. Its findings are therefore
osv.dev's at the time of the run, and your dependency names and versions are sent there.
Its call analysis also reaches Go's module proxy and checksum database (proxy.golang.org,
sum.golang.org) for a go.mod's modules, and on request crates.io (index.crates.io,
static.crates.io) and Maven Central's repo1.maven.org. Go's call analysis is on by default,
with a Go 1.27.4 pinned with it. Rust's (`osv-scanner: --call-analysis=rust`) builds a copy of
your project in the run's scratch with a pinned Rust 1.100.0, fetched the first time you ask,
and is never run as a check because it runs the project's build scripts.

Its scan and fix read your private registries too, on the accounts you connect on its page: your
Maven repository (`--data-source native` is set for it; Maven Central stays in use when your
`pom.xml` names your repository itself), your Go module proxy, your npm registry (its fix of a
`package.json` or `package-lock.json`, with `--data-source native`; which packages come from it is
what your project's `.npmrc` says, else the scopes you give, else every package), your Cargo
registry (Rust's call analysis, a sparse index or a git one, under the name your project's
`.cargo/config.toml` or `Cargo.toml` gives it), and private Go modules and git
dependencies on GitHub, GitHub Enterprise Server, GitLab, Bitbucket, Gitea and Azure DevOps. A
`hosts:` line names other servers of yours that ask for no login (a repository a `pom.xml` names),
and a `go-private:` line the modules Go takes from their own repositories (`github.com/acme/*`;
without one, those of your project's own owner and of your own servers). Because Rust's call
analysis runs the project's build scripts, each key stays outside the sandbox: the sandbox has a
placeholder, and Haskap puts the key in requests that read from that account's own server, never
in one that publishes or pushes. An npm lockfile is scanned without asking any registry (it names
every version), so a scan alone needs no npm account. Go signs in to a module proxy at an https:// address only.
Its agent mode is given none of these accounts.

**Tools that call no model run the same way:**

* the working copy, read-only;
* no network (OSV-Scanner reaches osv.dev, see above), and no key or token;
* results checked by their kind (a scanner's findings must be a SARIF 2.1.0 log; lychee's
  broken links are also written as one);
* each can run as a check of a result or the working copy (see "Entries as checks" below).

Each scanner uses only the rules and settings pinned with Haskap. The scanned
repository's own ignore files, configuration and inline allow comments are not honoured.

Installing one downloads the project's own release build for your computer and checks it
against its pinned sha256 before unpacking it. The sha256 comes from the project's
published checksums, or for opengrep from its release signature (ruff's from its `.sha256`
files; ShellCheck and typos publish none, so theirs is the hash of the release as it was read
when pinned). Nothing downloaded runs
while installing (`install.method: release`).

**Reading the public web.** An entry that must read arbitrary public pages itself declares
`network.web: public` in its manifest. It is never on by default. Today these use it:

* lychee's `check-web`;
* axe-core and Lighthouse CI: pages named by `url:` lines in the task, what any page loads,
  and your own running app its `target` input names (a loopback or private address, through the
  same way out: `network.target: app`);
* Mermaid: pictures a diagram names.

Its jail gets a network of its own that needs no proxy setting (`harness.platform.linux.netjail`,
rootless, with ip and nft). In it:

* every connection to ports 80 and 443 is redirected to an in-jail relay, which takes it to
  the run's gate through the jail's one bound socket;
* every DNS query is redirected the same way, and the host's resolver service is hidden;
* anything else meant for outside loopback is refused at once, and the namespace has no
  interface but loopback;
* the program runs in a user namespace of its own inside it, so it cannot change those
  routes or redirections.

The gate (`harness.entries.way_out`) applies the rules of Haskap's fetch and the browser relay:

* public addresses only: private, local, loopback, link-local and cloud metadata addresses
  are refused, and a name that resolves to one is refused already at lookup;
* ports 80 and 443 only;
* each connection is checked on its own, so each redirect is too;
* each connection counts against the run's web limit: 100, or the number the entry's manifest says
  its runs need (`network.web_connections`: AI-Scientist-v3's paper looks up its references one by
  one), or yours (`harness host run` with `--max-web N`). The one past the limit is refused, and
  the run stops;
* every connection, allowed or refused, is recorded in the run's `hosts.jsonl` with the name
  its client gave, and the run page lists the sites reached.

It works the same way on a machine (the network is made there), which needs ip and nft.
It is not given to a container entry yet.

**Code-quality tools** run with no model, each in its own jail with no network:

* **Bandit** checks every Python file with all its plugins, its findings as SARIF. A `-b`
  baseline (a JSON report of an earlier run, in the working copy, or the one its `.bandit`
  names) leaves out the issues it already lists. Its `baseline` entry point is Bandit's own
  bandit-baseline: it reports only the issues the working copy's last commit adds to its
  parent's, run on a clone of the working copy so its resets touch nothing, with its json, txt
  or html report in `reports/`.
* **markdownlint-cli2** checks every Markdown file with markdownlint's default rules, or in a
  person's own run in the working copy itself by the project's configuration as it reads it:
  its `.markdownlint-cli2.*` and `.markdownlint.*` files in every folder (`.cjs` and `.mjs`
  ones too), with the custom rules, markdown-it plugins and output formatters they name (a
  formatter's report goes into the run's outputs, `reports/`): its own files, packages from
  its node_modules, and packages it has not installed (those a `.cjs` or `.mjs` file needs are learnt by running it
  in the jail first), which its pinned npm installs from
  npm's registry (no install script runs) into the run's scratch. Acting as a check it lints
  a copy of the Markdown by Haskap's configuration alone, loads none and reaches no network.
* **ruff** checks every Python file by the project's own ruff settings, or, with none, a rule
  set of Haskap's own: its defaults (E4, E7, E9 and F) plus flake8-bugbear (B, without B008
  and B905) and Pylint's errors (PLE). Its `fix` and `format` entry points apply its fixes
  and its formatter to a copy of the working copy, the change their result. Its `graph` entry
  point maps the working copy's imports (`ruff analyze graph`, as graph.json; `ruff:
  --direction dependents` for the files that import each file).
* **ShellCheck** checks every shell script as ShellCheck itself tells one (a `.sh`, `.bash`,
  `.bats`, `.dash` or `.ksh` file, or a file whose first line is a sh, bash, bats, dash, ash,
  ksh or busybox sh shebang: Bats test files among them), every severity; its `fix` entry
  point applies its own fixes (its `--format=diff`).
* **typos** checks the words and file names of the working copy with its own dictionary;
  its `fix` entry point corrects them (`--write-changes`).
* **gitleaks** scans every file for secrets (`scan`), or every commit of the git history
  (`history`), each secret redacted.

Each tool's own options come from the task's lines named after it (`ruff: --select E,F,UP
--line-length 100`, `typos: --locale en-gb`, `shellcheck: -x --enable=all`, `gitleaks:
--max-archive-depth 3`); the run's report and its format are Haskap's. A `formats:` line adds
a tool's other reports to `reports/` beside its SARIF findings: ruff's (json, json-lines, junit,
gitlab, github, pylint, rdjson, azure, grouped, concise, full), gitleaks' (json, csv, junit, its
basic, leet, myspace, w98 and wxp HTML templates, and `template` with a `template:` line naming
your own), Bandit's (csv, custom with `bandit: --msg-template`, html, json, screen, txt, xml,
yaml) and Opengrep's (json, text, gitlab-sast, gitlab-secrets, junit-xml, emacs, vim).
* **Vale** checks every file of a format it reads with its own rules and the pinned Microsoft
  style, every alert reported (suggestions as notes): Markdown, MDX, MyST, Quarto,
  reStructuredText, AsciiDoc, DITA, Org, HTML, Typst, notebooks, text, and the comments of
  source code. The programs it reads them through are pinned beside it: Docutils' rst2html,
  Asciidoctor on Ruby, the DITA Open Toolkit on Java, xsltproc, typst2vast, and its own
  tree-sitter grammars. XML is read through the transform a project's own .vale.ini names
  (Transform), so Haskap's own configuration leaves it out. A task line `styles: Google,
  write-good` picks others it has pinned: Google, write-good, proselint, Readability and
  alex. A project whose .vale.ini names packages (Packages) has them fetched first by Vale's
  own `vale sync` (its package library on GitHub, or the URL each names) into a copy of the
  project in the run's scratch, never as a check. Its `fix` entry point applies each alert's
  one unambiguous fix (`vale fix --apply`) to the working copy; its `metrics` entry point
  lists each file's word, sentence and markup counts (`vale ls-metrics`).
* **GuardDog** runs both of its modes:
  * its `verify` of each dependency file it reads (requirements.txt, package.json, go.mod,
    Cargo.lock, Gemfile.lock, GitHub workflows): each dependency is downloaded from its
    registry and checked with its source-code and metadata rules. It reaches only the
    registries its manifest names, through the run's way out. Its WHOIS look-ups (its domain
    rules: a maintainer's email domain registered recently or expired) reach WHOIS servers
    on port 43 through the same way out: only names of WHOIS servers are looked up for it,
    and port 43 reaches only their addresses, each look-up and connection recorded. Its lists of
    popular packages are kept between runs and refreshed by GuardDog itself once 30 days old;
  * its scan of each package the working copy holds (node_modules, an environment's
    site-packages, package archives), under its own kernel-level sandbox, with threat rules
    as errors and capability rules as notes;
  * its scan of a registry package or archive a `package:` line names (`package: crates serde
    1.0.0`, `package: rubygems rake`, `package: pypi https://.../x.whl`; an archive's http URL too, or an S3 path, `package: npm
    s3://bucket/dist/x.tgz`, on your AWS account, a bucket in any region, or on your S3-compatible server (MinIO, R2)
    whose address the account gives), each by its own
    `guarddog <ecosystem> scan`.
  `guarddog:` lines give its rule choice (`--rules`, `--exclude-rules`), its npm verify's
  `--include-dev-dependencies`, `--zip-password` (an encrypted archive) and `--metadata <file>`
  (one package's metadata, for its metadata rules), and its documented settings as `NAME=value`
  (`GUARDDOG_VERIFY_EXHAUSTIVE_DEPENDENCIES=true`, `GUARDDOG_PARALLELISM=4`,
  `GUARDDOG_MAX_FILE_COUNT=...`).

  Lockfiles its verify does not read (package-lock.json, poetry.lock, uv.lock and others) are
  listed in its report as not checked. Its `rules` entry point (its agent mode, below) writes and
  tests a detection rule of your own in a copy of GuardDog, with GuardDog's rule-writing skill.
* **mutmut** runs the project's own tests against small deliberate bugs in its code, in a
  copy of the working copy, with the project's own mutmut settings. Its result is the
  mutation score its badge command computes, and a report with each mutant the tests missed
  as a diff. It stops if the project's tests fail before any mutant is tried. Its `browse`
  entry point opens `mutmut browse`, its terminal UI over its last results, in a terminal in
  your browser: retest a mutant, its function or its module, see the tests that run
  one, or apply one, which becomes the run's change to the working copy. On Linux only your page
  can type there or read it, no test of the project; on Windows it opens in ttyd's own terminal,
  which a program of the run could reach too.
* **Pynguin** writes pytest files for each module the task names (`module: calc`, and
  `seconds: N` for its search), else the project's own modules (at most 10, 60 seconds
  each). It imports the code it tests from a copy, and its tests are added under
  `tests/pynguin/` as a code change. Its `generate-with-model` entry point uses its own
  model-assisted search (LLDYNAMOSA): the run's model is asked, through Haskap's proxy on the
  run's grant, for tests of the targets still uncovered before the search and each time it
  stalls, at most four times a module. The module's source goes to the model.

In a person's own run, ruff, typos, ShellCheck and gitleaks read the project's own settings
and inline "ignore" comments as they would without Haskap. The linters and scanners can act
as checks, and then the checked project's own settings and inline "ignore" comments are not
honoured, so what is checked cannot loosen the check: Bandit's `# nosec`
and `.bandit`, ruff's configuration files and `# noqa` comments, typos' `_typos.toml`,
ShellCheck's `.shellcheckrc` (its own `# shellcheck disable=` comments have no option to
ignore them, so they are honoured), markdownlint's configuration files and disable comments, and Vale's
`.vale.ini` and `<!-- vale off -->` comments. (The prose tools read a copy of the
project's prose, where Haskap's configuration is the only one.) mutmut and Pynguin run the
project's own code, so every program it starts is checked at the kernel before it runs. A
project's own `.venv` (Python 3.12) is offered to mutmut's tests for their dependencies,
read-only.

**Skill packs.** A skill pack is a set of skills (SKILL.md folders) from a popular
repository, unmodified at a pinned commit.

* **How it runs:** on a host agent, Claude Code, Codex or OpenCode, which does the work under that
  host's adapter and the same controls, with the host's web tools and sub-agents.
* **Which skills it gets:** the pack's skills are bound read-only and are the only skills
  offered. Claude Code gets them as a plugin folder, Codex in `$CODEX_HOME/skills` and
  OpenCode in its skills setting. That folder is read-only to the host, so it cannot add a
  skill while it runs, and no host's own skills apply. Codex sees none of the working copy's
  skills: its `.agents/skills` and `.codex/skills` are empty and read-only to it (their files
  stay in the working copy, unchanged), and it reads no parent folder's.
* **Commands:** a skill's inline shell is off, so every command passes Haskap's check.
* **A Claude Code plugin's parts are read as Claude Code reads them**
  (`harness/entries/packs.py`): a slash command in a sub-folder of `commands/` is
  `<plugin>:<folder>:<name>` and a command's `name:` replaces its last part (Claude Skills'
  `/fullstack-dev-skills:spec:create`), and what else is in that folder (its YAML companion
  files) is not a command; an agent whose front matter does not parse, or comes after an HTML
  comment, loads unmodified with every field ignored, named after its file (Sentry Skills'
  code-simplifier and senpai), so it has its host's tools and the run's model; a skill whose
  SKILL.md name is not a plain name is offered under its folder's name (Zoom's ui-toolkit,
  named "ui-toolkit/web"). Each command a plugin's hook runs is checked by Haskap first.
* **Where it works:** wherever one of its hosts does, using the plan's own client first.
* **Credit:** names the pack's repository and commit.
* **Skills that need the web or an account** are offered: they reach the web through Haskap, and a
  service on your own account, connected in the pack's Setup, its key kept out of the skill's text.
  Each says what it does without one.
* **Risk:** each pack's risk is Low (instructions only; `R0` in its manifest) or Medium (it may run scripts it
  bundles, each one checked; `R1`).
* **Large repositories:** one can be imported in part with
  `scripts/upstream_import.py --keep PATH`; the record lists the paths kept.

**Packs that bring an engine.** A skill pack may also give its host agent:

* pinned programs, read-only on its PATH;
* MCP servers, of which only the named tools are offered (a tool that runs code is
  checked by Haskap before the code runs);
* a brief placed before the task;
* its programs' own settings (`pack.env`, such as a telemetry switch, and `pack.platform_env`
  for one platform alone), which may never set one of Haskap's or a control's (PATH, HOME,
  proxies, keys, Haskap's own); a pack whose Git pushes with the person's account sets Git's
  four author and committer variables to `{person:name}` and `{person:email}`, and to nothing else;
* its own hash-locked Python environment first on its PATH (`pack.python`), so the
  `python3` its scripts are run with has their pinned packages;
* Haskap's web tools (`network.fetch: haskap`, or `search: haskap` for search too): an
  MCP server in its jail whose `fetch` reads one public page through Haskap's fetch, on the
  run's page limit, recorded and saved, and can save the page as served in the working
  copy; the host's own web tools stay off;
* a virtual display;
* hosts of its own (`network.hosts`), reached by its tools through its host's one way out,
  beside the host's own, each connection recorded in the run's `hosts.jsonl` and counted;
* libraries its tools' builds link against (`pack.libraries`, folders of its read-only
  installation), named to its host's builds as `PKG_CONFIG_PATH` and `LIBRARY_PATH` after
  the host's own, never where programs are loaded from;
* a brief per entry point (an entry point's `brief`), for a pack whose entry points set its
  engine up differently (godogen's targets);
* Haskap's own shims in its adapter folder as commands (`pack.adapter_tools`), for a pack with
  MCP servers, whose adapter folder its host's jail reads: browser-use's agent mode's `browser-use`,
  browser-use's own CLI on its pinned environment at the relay's browser; and such shims on some
  platforms only (`pack.platform_adapter_tools`): a program its source's scripts call that such
  a computer lacks (godogen's `rsync` on Windows), given whether or not it has MCP servers;
* its install where its skills name it (`pack.home_links`): a link under its host's jail home to
  a folder of its read-only installation (gstack's skills run `~/.claude/skills/gstack/bin/...`),
  never a home's own settings or keys;
* a project of its pinned source built at install on its own pinned Bun (`install.bun_builds`):
  a copy of the source, its packages from the project's own `bun.lock` (`bun install
  --frozen-lockfile --ignore-scripts --production`, each package by its integrity hash), then
  the project's own build steps offline (gstack's `bun run build`: its compiled browser, PDF and
  design tools), the source itself left byte for byte; or a project fetched as a pinned
  download (`installed: true`: gstack's gbrain, from its source archive by sha256), built where
  it is; a step may copy in a file of its adapter (`{adapter}/<file>`, part of the pin);
* more variables naming its kept checkout (`pack.checkout.env_also`: gbrain's `GBRAIN_HOME`
  beside gstack's `GSTACK_STATE_ROOT`);
* Gemini CLI as a client of its scripts (`pack.clients: [gemini-cli]`): the gemini-cli entry's
  pinned Gemini CLI as `gemini` under Haskap's controls, on the pack's `gemini` tool route (the
  person's Gemini API key), where that entry is installed; and a run's own pull request text
  (`pull-request.md` in a step's outputs: its first heading the title, the rest the body), which
  Haskap opens the pull request with (`harness/host/publish.py`);
* Google's Antigravity as a client of its scripts (`pack.clients: [antigravity]`): `agy -p`,
  each request answered by a turn of the person's own signed-in Antigravity CLI in its own
  sandbox outside the run's (Settings, Models), on the pack's `antigravity` tool route. It reads
  the project it was started in and answers; it changes nothing and runs no command. Without
  that sign-in it says it is not signed in (Trail of Bits Skills' `second-opinion` then reports
  that review as skipped).

godogen, Blender MCP, Godot AI, text-to-cad, ppt-master, claude-seo, Excalidraw and Homelab Diagram work
this way, on Claude Code, Codex or OpenCode.

**godogen's targets.** Besides Godot with GDScript (`make-game`, exported for the web), each
of godogen's other engines is an entry point with a brief of its own, on a toolchain pinned in
its installation:

* **Godot C#** (`make-game-csharp`): Godot 4.7.2's .NET build as `godot-mono`, the .NET 9 SDK
  (9.0.319) as `dotnet`; it delivers the project and a screenshot of it running.
* **Bevy** (`make-game-bevy`): Rust 1.99.1 (`cargo`, `rustc`, `rustfmt`), with the ALSA and
  libudev files Bevy links against on Linux (conda-forge's builds, pinned) named to Cargo
  by the brief's setting; Cargo runs four compiler jobs at a time. It delivers the project and
  a frame from its offscreen capture.
* **three.js and Babylon.js** (`make-game-threejs`, `make-game-babylon`): Node.js 24.21.0 and
  the Chrome Headless Shell for captures (WebGL in software); each delivers a playable web
  build made by Vite with relative paths. Babylon.js's Havok physics works as godogen's guide
  uses it (`@babylonjs/havok` from npm, MIT, its engine a WebAssembly binary).

The game's own libraries (Bevy's crates, three.js or Babylon.js and Vite, Godot's C#
packages) install at build time from the package registries the pack declares as its hosts
(index.crates.io, static.crates.io, registry.npmjs.org, api.nuget.org: the owner's decision),
through its host's one way out, each connection recorded and every install command checked.

**godogen's asset-gen.** Its asset-gen skill is published with the runtime by godogen's own
publish.sh for the host the run is on, as upstream publishes it for each: `--agent claude`
writes `CLAUDE.md` and `.claude/skills/asset-gen`, and on Codex `--agent codex` writes
`AGENTS.md` and `.agents/skills/asset-gen`, where Codex finds skills; a host that does not list
it reads its `SKILL.md` there. It is rendered for the run's engine and godogen_assets checkout,
so the briefs publish it rather than offering the pinned template as a pack skill. Its cloud
backends are the person's own (Gemini through Haskap's Gemini route; xAI and Tripo on their
accounts in its Setup) and its local ones are godogen_assets' (below).

**godogen's local generators.** godogen_assets, godogen's author's own local generators, has
no licence, so it is not part of Godogen's installation: Godogen installs and runs without it,
its asset-gen on the paid APIs. Godogen's Setup offers it under Optional downloads: it says that godogen_assets has no licence
(its author has given no one permission to use, change or share it, so you use it at your own
discretion), and Haskap downloads it only once you turn it on, then keeps it. The first Godogen
run asks about it once on its page and does not wait: that run goes on with the paid APIs, a
yes is downloaded by the next run, and "Not now" is not asked again (Setup can turn it on any
time).
After that Haskap keeps a writable copy of godogen_assets (pinned at d637eba8) for the pack, as
its setup makes one, each part's environment where its launcher looks, its tools on the agent's
PATH, and records it for godogen's publish.sh. On any computer, `mia-rig` (rigging a humanoid
model with Make-It-Animatable, on the CPU), `lipsync` (a speaking mouth and a lip-synced clip,
with Rhubarb and MediaPipe) and `asset-blender` (its checks in Blender 4.5) work; their
environments are installed and Blender and Rhubarb downloaded on the first run after you say
yes, and Make-It-Animatable's weights (2.4 GB) after you say yes to them. On a computer with an
NVIDIA graphics card, `qwen-image` (Qwen-Image-2.1, under the Qwen Research License: research
use only, asked when it is downloaded) and `qwen-tts` (Qwen3-TTS 1.7B) work too: their CUDA
environments only on such a computer, their weights (33 GB, 9 GB) downloaded the first time a
run there can use them, after you say yes; qwen-image quantizes its model once into that copy.
Its other tools work too once you have said yes: `add-moves` and `grip-prop` (moves and held
props for a rigged character) and `stable-audio` (sound effects and ambience loops with Stable
Audio 3, whose model is downloaded with your own Hugging Face account once that account accepts
its licence on the model's page; connect it in Godogen's Setup) on any computer; `gen3d`
(textured 3D models from an image, TRELLIS.2) and `gen-moves` (new moves from text, Kimodo with
Meta's Llama 3 as its text encoder, under the Meta Llama 3 Community License, asked when it is
downloaded) on a computer with an NVIDIA graphics card, their weights (about 17 GB and 18 GB)
downloaded after you say yes.
Kimodo's own viewer (its web page and SOMA characters) works offline too: its page is built
when the motion part is installed, and SOMA-X's body model (0.87 GB) is downloaded with
godogen_assets' other files.

**Optional downloads.** An entry's large downloads, and those under terms of their own
(Qwen-Image-2.1's research-only licence, godogen_assets' having no licence, Paper2All's marker
models), are listed in its Setup under Optional downloads, each with what it adds, its size and
its terms, and a Turn on or Turn off. Your answer is kept (who answered, when, and where), so a
run asks about one at most once, on its page, and never waits for the answer: it goes on
without it, and a yes is downloaded by the next run that can use it. Terms that change are
asked about again.

**Marketing Skills** offers all 53 of its skills. Those that research the web (competitor
profiles, SEO and AI-search audits, prospecting, app-store listings) use their host's web
search and page reading, which are Haskap's. reverse-engineer-marketing's own collector
(`teardown.mjs`: sitemaps, the Wayback Machine, public job boards and ad libraries) runs on
the pack's pinned Node.js through the public-web way out, each connection recorded and
counted against the run's web limit. Each skill's optional connectors work on your own accounts,
connected in its Setup: its 67 command-line tools (ads platforms, analytics, SEO data, email, CRM,
Firecrawl) and the AIsa and Composio MCP servers; the skills say how they work without them. image makes its pictures with OpenAI's image models through
Haskap's proxy (paid by your OpenAI API key, within the run's spending limit) or in code, and
video makes its videos in code (Remotion or Hyperframes) or with the AI video, avatar and voice
services it names (HeyGen, Synthesia, Runway, Kling, fal.ai, Replicate, ElevenLabs) on your own
account with each.

**Scientific Writer** offers all 19 of its skills under a free licence: its writing skills, LaTeX posters and slides on its pinned TinyTeX (TeX Live 2026, with tikzposter,
beamerposter, a0poster, pgfplots, qrcode and the rest from TeX Live 2025's frozen archive, and
baposter from its project's archived repository, in a TeX tree of its own; fonts it draws go to its host's home), pdftoppm for slide pictures,
citation lookups (CrossRef, DataCite, doi.org, PubMed, arXiv, its declared hosts), markitdown,
and clinical decision support, reports and treatment plans. Its scripts' Python is a
hash-locked environment first on its host's PATH. research-lookup, generate-image and
scientific-schematics call OpenRouter through Haskap's proxy on the run's OpenRouter connection,
within its spending limit; no key enters the jail. scholar-evaluation has no front matter of its
own, so Haskap derives its name and description from its first heading and paragraph. paper-2-web runs Paper2All where the
Paper2All entry is installed (it has no licence, which you accept in its Setup; it is fetched
from its own repository, never carried): websites, posters and posts, its programs given to
this pack's runs as a companion's. Left out: K-Dense's copy of document-skills (Anthropic's
proprietary licence forbids copying it). In its place it offers the same four
skills as Anthropic now publishes them under Apache-2.0, docx, pdf, pptx and xlsx, read from
Anthropic Skills' own pinned source wherever Anthropic Skills is installed, with its programs
(LibreOffice, pandoc, Node with docx and pptxgenjs, qpdf, Poppler, Tesseract) and their Python
modules in this pack's own environment.

**Academic Research Skills** (non-free: CC BY-NC 4.0, kept in `nonfree_upstream/`, and
Haskap asks before a plan uses it) offers its five skills, unmodified at v3.24.3: Deep
Research, Academic Paper, Academic Paper Reviewer, Academic Pipeline and SR-Screener, one
entry point each (`research`, `write`, `review`, `pipeline`, `screen`), one brief naming the
skill each starts. Its plugin is given whole on Claude Code, Codex and OpenCode: its four plugin
agents, its 16 commands (start your task with one, `/ars-lit-review <topic>`) and its two hooks
(the start-up announce and the write-scope guard, which can only refuse a write), beside
Haskap's own hooks (manifest `pack.plugins`; `harness/entries/packs.py` refuses a plugin agent that
sets hooks, MCP servers or a permission mode, and a hook that is not a command of the
plugin's own; a model one names is the run's). On Codex and OpenCode the hooks run through
`adapters/_shared/injail/plugin_hooks.py`, which gives them each event as Claude Code words it.
On Windows its hooks run in the jail too: its start-up announce is a bash
script BusyBox's shell cannot run, so the pack pins MSYS2's bash, runtime and the coreutils its
scripts call (by sha256) for them. On Claude Code its systematic review screening runs its
generated Workflow scripts through the Workflow tool, on the run's model; on Codex and OpenCode,
which have no such tool, it starts one sub-agent per batch, as its skill says. Its checkpoints, its dialogue modes
and its consent questions are asked of you on the run's page, and the run waits; an answer the task
already gives is taken first, and a question nobody answers ends the run there with it in the
report. In the pipeline the run goes on past each answered checkpoint, as ARS does by default, and
a task that begins `resume_from_passport=<hash>` goes on from an earlier run's Material Passport.
Its searches and pages go through Haskap, and its Semantic Scholar lookups (a public API with no
key) through Haskap's fetch, on the run's limits; its scripts that call an index themselves
reach Crossref, OpenAlex, arXiv, Semantic Scholar, doi.org, hdl.handle.net and PubMed's
E-utilities and nothing else, each connection recorded, at your own rate once you connect a
Semantic Scholar or OpenAlex key. Its cross-model verification is on
(`ARS_CROSS_MODEL`): a second model family, OpenAI's or Gemini's, checks citations, criticism and
decisions through Haskap's proxy, paid by your API key for it within the run's spending limit, and
only after you agree to what is sent; on the ChatGPT plan its Codex transport works too. It writes
Markdown, DOCX with its pinned Pandoc and PDF with its pinned Tectonic, which fetches ARS's `apa7`
class and the other TeX packages from its versioned bundle; TeX Gyre faces stand in for Times New
Roman and Courier New, which are Microsoft's.

**Scientific Skills** offers all 174 skills it imports (three more, whose licences are not free, are
entries of their own). Their scripts run on one hash-locked scientific Python environment (451
wheels, PyTorch on the CPU), on 46 more environments of its own where a skill needs another stack or
a service's SDK (built from source in the install's jail on the pinned Zig where it must be), and
its LaTeX skills on the same TinyTeX as Scientific Writer's. Its programs are pinned by sha256:
Temurin JDK 17 (pathml's Bio-Formats, Nextflow, OMERO's importer), Nextflow 26.04.6 with nf-core
tools and nf-test, bcftools 1.24 and RELION 5.0.1 with MPICH (built from source), pz, and Pi on Node
24. On Linux x86-64 the other programs its skills call are installed too, on the agent's PATH: GNU
Octave 11.3.0 with gnuplot (matlab's code runs in it; MATLAB itself is proprietary and needs your
own licence), R 4.5.3 with Seurat, SingleCellExperiment, zellkonverter and what MAGeCK's PDF reports
load (scanpy's `.rds` files become `.h5ad`), MAFFT, IQ-TREE, FastTree, trimAl, BLAST+, FastQC,
fastp, Trim Galore, Salmon, STAR, featureCounts, samtools, bedtools, dcm2niix, ExifTool, FFmpeg,
ImageMagick, LibreOffice, Pandoc, Poppler's tools and ripgrep; and Plotly's figures are saved as
pictures by Kaleido on a pinned browser. On every platform it has MultiQC, PDBFixer, Parallel's
`parallel-cli` and the Arbor project's `arbor`. (None of the programs above on Linux arm64 or
Windows.) QIIME 2, CellProfiler, TileDB-VCF and Nextflow's `-profile docker` run their projects' own
images on Haskap's container daemon (rootless Podman, Linux). On Windows x64 it runs TinyTeX's and
poppler-windows' Windows builds, uv, pz and Node as their projects build them for Windows, and its
main environment and 41 of its others hash-locked for Windows too (PyTorch's Windows CPU wheels); 16
skills are not offered there, each for want of a Windows build it needs: pysam, deeptools and geniml
(htslib, pyBigWig and BiocPy's iranges publish none), cellxgene-census and pytdc (TileDB-SOMA is
Linux's and macOS's), mageck (its setup runs `make` and installs Linux programs), pathml (its Java
bridge is built against a Linux JDK), omero-integration (Glencoe's IcePy wheel is Linux's),
diffdock, pufferlib and relion (Linux builds and archives), nextflow (a bash launcher that needs
WSL) and the four container skills (no container daemon on Windows). Its public databases are read
through the public-web way out. Its services (Benchling, DNAnexus, Latch, OMERO, TileDB Cloud, Open
Notebook, Paperzilla, Zotero and 15 more) use the person's own accounts, connected in its Setup; an
OMERO server is reached on its Ice port (4064, or the one its account names) and an Open Notebook at
a `localhost` address too. autoskill reads the person's own Screenpipe (port 3030) and drafts on
their LM Studio (port 1234) on this computer, each reached from its host's sandbox through Haskap's
way out on that port alone, or on the run's model; its environment and embedding model are pinned.
fictiv and ginkgo-cloud-lab quote and order in the person's own Fictiv and Ginkgo Cloud Lab accounts
in Haskap's browser: the person signs in, or types a new card, themselves in its live view, opened
from the run's page; their sign-in is kept for later runs, and every sign-in, payment and order
waits for their Allow. DiffDock's sequence-only path (ESMFold) runs on an NVIDIA graphics card, as
upstream's code does: its environment.yml's CUDA 11.7 stack (PyTorch 1.13.1+cu117, OpenFold built
with NVIDIA's nvcc on Haskap's pinned CUDA build toolchain) is installed only on a computer with
one, and the ESMFold and ESM-2 3B weights (8.4 GB) are downloaded the first time a run there can use
them, after you say yes on the run's page.

**Its three skills whose own licences are not free** are features of this entry all the same,
each a non-free part of it (`nonfree_parts`): kept apart in
`nonfree_upstream/scientific-skills/<part>/` at the same commit, each with its own record and
licence, shown with its own licence on the entry's card, and asked about before a plan uses the
entry ("scientific-skills/<part>"; a "no" keeps the plan from using the entry). **what-if-oracle**
(CC BY-NC-SA 4.0) is instructions only. **deepspot-m** (PolyForm Noncommercial 1.0.0) runs on
its own environment (deepspotm 1.0.0 on PyTorch on the CPU) and the histolab one for slide
tiling; its weights are gated by their authors, so a run downloads them with your own approved
Hugging Face token (connected in the Setup) at the revision its skill pins, kept in the entry's
model cache, each file checked, also the first time, against what Hugging Face lists for that revision.
What its other skills download from the Hugging Face Hub (transformers', hugging-science's,
esm's models and datasets) is kept there too, between runs on the same project, as your own
Hugging Face cache keeps it (`cache: keep_other_downloads`): a run on one project is never given what
a run on another left there. It is shown and cleared with it in its Setup. **rowan** (Rowan's own terms) runs on its own environment (rowan-python 3.2.0) and
drives Rowan's hosted service with your own Rowan API key, connected in the Setup; its
workflows spend your Rowan credits, billed to your account, outside your spending limit. Its
skill is never carried or mirrored: each install fetches it from K-Dense's repository at the
pinned commit. They run where the entry is installed: Linux x86-64 and Linux arm64 (and so a
Mac's Linux VM), as they did as entries of their own.

**Linux arm64 too.** Its main environment and the others are locked for both Linux platforms
(`scripts/merge_locks.py`: Linux x86-64's pins exactly, each Linux arm64 pin that differs with
its marker), with each platform's own TinyTeX, pdftoppm, uv, JDK, GNU Make, pz and Node, and
bcftools built on both. What is published or built for Linux x86-64 alone stays there and is
never trimmed from it: the 28 skills that need it (twelve main-environment packages with no
Linux arm64 wheel, the environments of diffdock, esm, phylogenetics, pytdc, tellurium,
torchdrug, omero-integration and pufferlib, bids' bidscoin and neuropixels-analysis' ibllib,
RELION's build, and the amd64-only images of qiime2-amplicon, cellprofiler, tiledbvcf and
pacsomatic) name Linux x86-64 as their platform (a pack skill's `platforms`), are offered only
there, and the entry's page says how many and which.

**Blender MCP's Poly Haven library.** Its tools `search_assets` and `import_asset` with
`source: "polyhaven"` find and import Poly Haven's free CC0 HDRIs, PBR textures and models.
The add-on's own Poly Haven setting is turned on at startup, and it reaches only
api.polyhaven.com, dl.polyhaven.org and cdn.polyhaven.com, as the pack's declared hosts.
Sketchfab, Poly Pizza and its generators of models and worlds (Hyper3D Rodin, on hyper3d.ai or
fal.ai, Hunyuan3D, Meshy, Tripo, World Labs, or all through MCP for Blender Premium) work on your
own accounts, connected in its Setup; each is off until you connect it.

**text-to-cad** gives its host all eight of its skills and its `cad` command, with its warm CAD
server started inside the jail.

* **Installed pinned:** its usual `curl ... | sh` setup is refused here. Its engine is the
  project's own wheels of the release in a hash-locked Python 3.13 environment, whose Python
  and skills are checked byte for byte against the pinned source.
* **Offline:** its telemetry, version check and automatic updates are off by its own
  settings (`CAD_TELEMETRY=0`, `DO_NOT_TRACK=1`, `CAD_UPDATE_CHECK=0`).
* **Checks:** its own manufacturing checks, then Haskap's general checks (the files are what
  they say, a reviewer of another family looks at the rendered view, the GLB in the 3D
  viewer). Its MCP server offers only its viewer tools.
* **No MCP tool runs code:** none of the ten tools its server lists (its viewer tabs and the
  viewer page's own) takes code, as its jailed test checks; a model's code runs only through
  `cad run`, each call checked.

**Frontend Slides' last step** is its own two scripts, unmodified. Its PDF export runs on the
pinned Playwright and browser in the jail. Its sharing puts a deck on your own Vercel account
(connect it in the entry's Setup): the deck's files are handed to Haskap, you are asked with the
list of them (and again when a site of that name is there already), and on your yes Haskap puts
those same bytes online and gives the deck's link. Your token and a way to Vercel are never in
the jail; `.env` files are never sent. The deck stays online until you delete its project on
Vercel.

**An own client's agent mode.** browser-use, promptfoo, PDFMathTranslate, OSV-Scanner, GuardDog,
auto-editor, ShinkaEvolve, Docling, DuckDB and GPT Researcher are
programs of their own whose projects also give a coding agent their tools: one entry each, its
own entry points run its program and its agent-mode entry point (one that `uses` a host's) runs
on Claude Code, Codex or OpenCode with the project's MCP server or skills,
delivering its hosts' controls (the manifest's `pack.controls`) beside the entry's own.
browser-use's agent mode's server drives the run's relay browser (its host's run is
given the browser); with your Browser Use Cloud account connected, its browser_login and cloud browsers
(start_remote_daemon) are offered too; its browser_feedback asks you first, with exactly what
would be sent, and on your yes Haskap sends it with browser-use's own feedback command from a
jail of its own that reaches only the Browser Use team's PostHog. promptfoo's agent mode offers every tool but share_evaluation,
which it offers with your promptfoo Cloud account connected; its telemetry and update check are
off, and its sharing and remote generation too unless that account is connected; its providers reach their models through the
run's tool routes and interception, as promptfoo's own runs' do; its history of evals is kept
between runs for each project, and its viewer shows it.
GuardDog's, ShinkaEvolve's and GPT Researcher's skills work in a writable copy of their project in
the run's scratch, with its own command line and tests; the pinned source stays as it is.
Docling's offers its MCP server's tools on this computer and its skill, on the same pinned models
as its own conversions. auto-editor's edits in the working copy, and like its own cut downloads a
video by its address on Linux and Windows (on a Mac only in its own cut). The models
ShinkaEvolve's and GPT Researcher's programs call themselves go through the run's tool routes.
The accounts only an entry's own runs use (`pack.accounts_apart`: Docling's KServe OCR server and
Docling Serve, GPT Researcher's ModelsLab, search engines and Jev, ShinkaEvolve's W&B, auto-editor's licence key) are never given to its agent mode, not even as a stand-in
(Docling's agent's `docling convert-remote` asks Haskap to send, and Haskap asks you).

**GPT Researcher MCP** gives its host gptr-mcp's server as `mcp run server.py` starts it, on
GPT Researcher 0.17.0 (what its requirements.txt installs), with GPT Researcher's own defaults:
Tavily (your account, required), OpenAI's models through its tool route, the pages read from
the public web. Its stdout carries only the protocol (GPT Researcher's own prints go to
stderr). **PDFMathTranslate's agent mode** gives pdf2zh's `--mcp` server, the entry's environment,
layout model and fonts; its host copies each PDF into the outputs folder and translates it
there.

**OSV-Scanner's agent mode** gives its host OSV-Scanner 2.7.0's own MCP server
(`osv-scanner experimental-mcp`, over stdio), from the entry's own pinned release binaries.

* **Its tools, all offered:** `scan_vulnerable_dependencies`, `get_vulnerability_details`
  and `ignore_vulnerability`. None takes code. Its host writes `vulnerabilities.md`, and
  changes the working copy only when the task asks.
* **Its hosts:** the entry's own allow-list (api.osv.dev, api.deps.dev, repo.maven.apache.org among them),
  on 443 through its host's one way out, each connection recorded.
* **As upstream has it:** its scan reads `ignore_glob_patterns` but does not apply them. It
  asks for Go call analysis, which it runs with the pinned Go 1.27.4 its host is given on
  Linux (its hosts then include proxy.golang.org and sum.golang.org); its report lists the
  vulnerabilities whose code the project calls and counts the rest. When osv.dev cannot be
  reached, its scan says "No issues found" (the failure is only in its log). Its brief has the
  host check with `get_vulnerability_details` before it reports nothing found.

**ppt-master** gives its host its presentation skill and its own Python (hash-locked
wheels: python-pptx, skia-pathops, uharfbuzz, edge-tts, flask and the rest).

* **You confirm:** it takes its own route (its Default one unless the task asks for another), and
  its confirmation stops are asked of you on the run's page; one nobody answers takes its
  recommended values, and the report says which.
* **Everything is in:** narration (edge-tts), AI pictures (its OpenAI backend at Haskap's
  image route, paid by your OpenAI or OpenRouter key; its Gemini, OpenRouter, Zhipu and Qwen ones
  on those keys; its fal.ai, Black Forest Labs, Ideogram, Stability AI, Replicate, SiliconFlow,
  MiniMax, ModelScope, Tencent and Volcengine ones on your own accounts), picture search and page fetching (through the
  public-web way out), and its local web editor (opened through the run's live preview).
  Its PDF and notebook converters are in too (PyMuPDF 1.x, AGPL-3.0, installed unchanged;
  nbconvert). Risk: Medium.
* **The deck** is a new `deck` result kind, checked to be a PowerPoint file. The run page
  shows each slide as a picture, and the reviewer of another family is shown them with
  their words. No pinned program among Haskap's toolchains draws a PowerPoint deck, so the
  pictures are Haskap's own light preview (standard library only, run confined): layout,
  colours, shapes, PNG pictures and words, not PowerPoint's exact drawing.

**claude-seo** reviews a page or audits a site:

* **A page** (`audit-page`): its host reads the page with Haskap's fetch tool, which saves
  it as served. claude-seo's own renderer then opens it in its browser when scripts write the
  page's words, and its checks run on the page a visitor gets. The report says what is missing
  from the page as served.
* **A site** (`audit-site`): its seo-audit skill crawls the site with claude-seo's own
  scripts, through the public-web way out, up to its own 500 pages. Its scripts refuse a proxy at
  a loopback address, and need none there.
* **Specialists:** each part of an audit goes to one of its 20 specialist agents (technical,
  content, schema, sitemap, AI search, search experience, hreflang, images, visual and the rest),
  given on every host.
* **Its browser** is the pinned Chrome Headless Shell, for its screenshots, rendering and visual
  checks.
* **Its services** work on your own accounts, connected in its Setup: Google (PageSpeed Insights and
  the Chrome UX Report on an API key, Search Console and GA4 on a service account), DataForSEO
  (its MCP server too), Moz, Bing Webmaster, Keywords Everywhere, Matomo and IndexNow. Its Gemini
  pictures are paid by your Gemini API key, within the run's spending limit. Without one, each
  skill does what its free tier does.
* **Its extensions** are installed too. Unlighthouse runs Lighthouse on every page of a site and
  needs no account. Ahrefs and Firecrawl (their MCP servers), SE Ranking and Profound work once
  you connect your key in its Setup.
* **Kept between runs:** its page snapshots, so its drift skill can compare a page with the last
  time, and its own settings, for each project apart. A run in the Linux VM, and one on another
  machine started from Windows, keep their own there.
  What it kept for all your projects together before is treated so: the stored pages are copied to
  each project once; for addresses and keys, each project's first run asks you, and shows you which
  address goes with which service. An account you connected in its Setup is always used before what
  these files say. DataForSEO's daily limit counts what all your projects
  spent that day, on all your computers that Haskap runs it on; you can set one for all of them in its Setup, with DataForSEO's account. Once it is
  reached it holds until midnight, and raising it there lets work go on the same day.
* **Its hook** checks the structured data (JSON-LD) in each file the agent edits, on Claude Code,
  Codex and OpenCode.
* **Google Ads' Keyword Planner** (keyword ideas, search volumes, bids) works once you sign in to
  Google in its Setup, with your developer token and customer ID. Haskap makes the script's requests
  itself, on this computer. They only read, and your sign-in never enters the run.
* **Known sites:** a host the run already read through Haskap's fetch counts as known to the
  run's safety check, for its first-seen-host rule only.

**Excalidraw** gives its host Excalidraw's own CLI. Its host writes the diagram as Mermaid,
the CLI turns it into an editable `.excalidraw` scene (open it in Excalidraw to keep editing)
and renders it as SVG and PNG in the pinned Chrome Headless Shell. Its Excalidraw+ features
(sharing, its API) work once you connect your Excalidraw+ key in its Setup; its update notice is
off. Its renders use Excalidraw's own fonts, Chinese, Japanese and Korean included, from a
pinned copy in its installation, with nothing fetched.

**Homelab Diagram** gives its host the project's own MCP server on its own editor. The project
means that server for a tab you have open; here Haskap's wrapper
(`adapters/homelab_diagram_adapter/shim/serve.py`) starts the pinned server in the sandbox, opens
the editor in the pinned Chrome Headless Shell, and passes the project's tools on unchanged. What
the editor keeps at its buttons (opening and saving a project, exporting the picture and the list,
importing a device list) are five more tools that press them.

* **Its pictures are in your theme.** The project draws in one dark theme. Its adapter
  (`shim/theme.py`) gives each exported picture the background, words and lines of the theme you
  use in Haskap, light or dark; each network keeps its own hue, made darker on a light page. In
  Haskap's page the SVG follows when you change your theme later. The downloaded file has the
  colours of the time it was made. Colours you chose in the editor stay, and you can ask for the
  editor's own.
* **It asks you:** the project's own interview, a few questions at a time through the run's page,
  after it has read the task and the files you gave. It cannot scan your network or sign in to a
  device.
* **What you get:** `network.homelab.json`, with every detail, opens in the project's editor (its
  download, or its online version) to go on editing; `network.png` and `network.svg` have your
  domain, Wi-Fi names and public addresses replaced; `network.csv` lists the devices. A picture
  with the real names is made only when you ask for it.
* **It reaches** only cdn.jsdelivr.net and raw.githubusercontent.com, for the logos the editor
  draws.

**MLT** gives its host programs that run on the project's own image, pinned
by digest, rather than in the host's sandbox (`pack.container_tools`): `melt` with its
`ffmpeg` and `ffprobe` (MLT 7.42.0). Each is a link on
the host's PATH to Haskap's container tool, which asks Haskap's container engine (the one
Strix uses) for a container of the pack's image: it sees only the host's own writable places
in the run (the working copy, the outputs and the scratch, never the plan's sign-in), with
the host's hidden folders kept empty and its read-only ones read-only, and the pack's own
read-only files the manifest names; it has no network and none of Haskap's environment; the
command is checked by Haskap's command check before it runs, as the host's own command was;
it is held to the pack's memory limit and removed after. MLT's host writes the edit of the
footage in the working copy as an
MLT XML project and renders it with `melt`, under the image's own Xvfb for its Qt titles;
Movit's GPU filters are not given (no GPU). Both run on a machine too, where the same
engine runs there (see Machines above). On Windows, where Haskap runs no containers, its
`melt`, `ffmpeg` and `ffprobe` are MLT's own Windows build of the same release, from Shotcut
26.10.5's official zip (pinned by sha256), run in the host's own sandbox
(`install.platform_method`, `sandbox.platform_needs`).

**Penpot** gives its host a real Penpot 2.19.2 of its own for the run, and Penpot's own MCP
server. Penpot is a self-hosted server, so it runs as a service stack (`sandbox.stack`,
`harness/runtime/service_stack.py`):

* **Its programs:** Penpot's official frontend, backend, exporter and MCP server images and its
  compose's PostgreSQL 15 and Valkey 8.1, each pinned by digest, each in a container of its
  own as its image's own user, with its compose's settings. They share a private network of
  loopback alone (a network namespace of its own with no other interface), whose one way out is
  the run's gate to the three hosts below; its telemetry is off. The whole stack is held to one memory limit (5120 MB) and torn down
  after the run.
* **Set up for the run:** a step in Penpot's exporter image makes a local account in that
  instance with Penpot's own API (a random password, never kept), turns on its MCP
  integration, makes its MCP token and a design file. A browser (the exporter image's own
  Chromium) keeps the file open in Penpot's workspace, where Penpot's bundled MCP plugin
  connects to its MCP server.
* **Its host's way in:** only the MCP server's endpoint, through Haskap's gate outside the
  host's sandbox (`harness/entries/stack_gate.py`), reached by Haskap's bridge as the host's
  MCP server. It lets through only Penpot's four tools (its overview, its API's documentation,
  `execute_code` and `export_shape`). Every `execute_code` call is shown to Haskap's command
  check as the JavaScript it is before Penpot runs it, so a refused one never reaches Penpot.
  The gate adds the token itself, so the host never holds it.
* **What it makes:** when the host finishes, Penpot's own exporter exports every top-level
  board of every page as PNG, SVG and PDF, and the file as a `.penpot` file, into the outputs.
* **Fonts and templates:** its Google Fonts catalogue and the dashboard's templates are fetched
  from fonts.googleapis.com, fonts.gstatic.com and raw.githubusercontent.com alone, through the
  run's gate, each connection recorded. Pictures come from the working copy.
* **Not started:** its admin console (instance administration) and its mail.

**Motion Canvas** gives its host Motion Canvas 3.17.2, its Vite and the pinned Chrome. Its host
writes the animation as a Motion Canvas project in the working copy and renders it the way
Motion Canvas's own end-to-end test does: Vite serves its editor, the editor opens in the
pinned Chrome at `?render` and renders by itself, and its FFmpeg exporter writes the MP4. Its
LaTeX is MathJax, offline. It reaches only Google Fonts, for the fonts its editor and a
project load; its editor's update check is refused.

**HyperFrames** gives its host HyperFrames 0.9.85 (its CLI, with its render engine), the pinned
Chrome Headless Shell and the pinned FFmpeg. Its host writes the video as an HTML composition
in the working copy, runs `hyperframes lint`, `check` and `snapshot` on it, and renders it with
`hyperframes render`: Chrome draws each frame and FFmpeg encodes the MP4. The brief sets
HyperFrames's own `HYPERFRAMES_BROWSER_PATH`, `HYPERFRAMES_FFMPEG_PATH` and
`HYPERFRAMES_FFPROBE_PATH` to the pinned programs, and its telemetry, update check and
downloads are off (`pack.env`). A render fetches nothing: the GSAP script a composition names by
its usual address is served by the renderer, and fonts and pictures must be files in the project.
Its skills reach the public web through the run's way out: `capture` of a page, `add` from its
registry, HeyGen on your account and Figma through its MCP server on yours.

**VHS** gives its host VHS 0.12.1 with its pinned ttyd, Chrome Headless Shell and FFmpeg. Its
host writes a tape for the demo in the working copy and runs `vhs` on it: VHS plays the tape
in ttyd, a real terminal served on the jail's own loopback, takes each frame from the pinned
Chrome and joins them with FFmpeg into a GIF and an MP4, with stills of chosen moments. It
has no network. When you ask for a link, its `vhs publish` asks you first, with the recording's
name and size; on your yes Haskap uploads it to vhs.charm.sh (Charm's service, where anyone with
the link can see it) from a sandbox of its own, and tells you the link. What a tape types runs in VHS's own shell, which its host's hooks never see, so the
pack asks for the exec check over its host's whole sandbox too (`pack.exec_check`): every
program a typed command starts is checked by Haskap's command check before it runs, and a
refused one fails with the reason on the recording, and is recorded.

**UI/UX Pro Max** gives its host all seven of its skills. ui-ux-pro-max holds its rules for layout, colour,
typography and accessibility, and its search tool (Python's standard library only) searches
its own data of styles, palettes, font pairings and UX guidelines, run offline. The others are
design (logos, icons, identity, slides, banners, social images), design-system (tokens,
components), brand, banner-design, slides and ui-styling (shadcn/ui components, through
shadcn's own CLI). banner-design and design name skills for AI pictures and screenshots that
are not in the repository, so without them a banner is written as HTML and CSS.

**Godot AI** offers its editor tools in a Godot 4.7.2 editor on the virtual display:
scenes, nodes, scripts, materials, UI, animation and the project, running the game, its own
test runner for `res://tests` suites (`test_run`, `test_manage`), the editor's tools
(`editor_manage`: selection, monitors, logs, quitting, and GDScript evaluated in the running
game), other add-ons' tools (`custom_manage`), reloading its plugin and screenshots.

* **Checked first:** every script or file it writes, every piece of code it has the running
  game evaluate and every call into another add-on's tool is checked by Haskap as GDScript
  before Godot sees it.
* **Your AI apps** (`client_manage`): ask for it in the task, and Godot AI's own set-up connects
  an AI app on your computer (Claude Code, Codex, Cursor, VS Code and about 20 others) to your own
  Godot editor, or takes it out again. The run page shows you the file and the exact change first;
  Haskap writes it once you say yes, and keeps the old file beside it as `<file>.backup`. For Zed,
  Qoder and ZCode, Godot AI gives you the text to add by hand. The app starts Godot AI with
  [uv](https://docs.astral.sh/uv/), which it needs on your computer. The run itself never sees your files.
* **Its update:** ask for it in the task, and Haskap installs Godot AI's newest release on this computer
  once you say yes. The next runs use it only once Haskap has started the new version here and its editor
  has answered; until then, and if it does not start, they keep the version you have. Its Setup can
  take you back to the version Haskap ships.
* Telemetry and update checks are off in a run. It works wherever Claude Code or Codex does, given a
  virtual display; both plans have been run live.

Install sizes:

* godogen: 3.9 GB on disk with its five targets' toolchains, its generators' weights apart.
* Blender MCP: a 385 MB download; 1.3 GB on disk.
* text-to-cad: 1.8 GB on disk.
* ppt-master: 380 MB on disk; claude-seo, with its browser and its extensions' programs: 1.6 GB.

### Pages you work in

Seven entries also open the project's own interactive page (VHS: a terminal) for you to work in,
with no agent and no model. Start one from the entry's page in the catalog; it runs in the run's
sandbox on the working copy, and opens as the run's live preview (Linux). **Done**, at the page's
edge, ends the run: what you changed is then the run's change, waiting for your decision like any
other. The bar with Done is Haskap's own, put in front of the project's page as it passes, never in
its files (`adapters/_shared/page.py`). **Edit files** on the bar opens the working copy's text
files that the page draws, for the projects whose page has no editor of its own; saving one draws
the page again.

| Entry point | What opens | Lines the task may have |
|---|---|---|
| Marp `server` | Marp's server on the decks: each as it is shown, drawn again at each save, with its PDF, PowerPoint, pictures and notes | `marp: <options>` |
| Slidev `live` | The deck in Slidev: its slide and notes editor, drawing, presenter view, recording and export | `deck: talk.md`, `slidev: <options>` (`slidev: --remote=secret` asks that password for the presenter's page) |
| Strudel `play` | Strudel's live editor: play, change while it plays, its visuals, saved to the pattern's file | `pattern: song.js` |
| Motion Canvas `editor` | Its editor: playback, time events, settings, rendering | `project: src/project.ts` |
| HyperFrames `studio` | Its Studio: the timeline, each element's settings, the code | `project: <folder>`, `hyperframes: <options>` |
| D2 `watch` | The diagram, drawn again at each save | `file: diagram.d2`, `d2: <options>` |
| VHS `record` | A terminal; what you type becomes a tape | `tape: demo.tape`, `shell: zsh` |

With an empty working copy each starts from the project's own template. The page is reached from
this computer only, so Slidev's `--tunnel`, `--bind` and `--port` are refused with that reason.
Strudel's sound and the visuals are made by your own browser, which fetches its samples itself. Its
live editor has no Mondo notation, which Strudel's own embeddable editor does not carry either.

## Workflows on the LangGraph host

`harness host run <workflow> --repo PATH --model route/model` runs a workflow made of:

* entry steps;
* host-agent turns (Claude Code or Codex given a task);
* your decisions;
* Haskap's checks.

Edges join the steps and are taken according to each step's outcome. Every loop has a
bound. Each step gets the same controls as any entry and is admitted on the run's
allowance.

The run keeps a checkpoint in its folder, so it resumes where it stopped after any of:

* `harness host pause`;
* a decision (`harness host resume <id> --decision approve|revise|reject`);
* a crash.

Finished steps are not run again. `harness host back <id> --step ID` goes back to one of them, in a new
run that keeps what was done before it ([workflows.md](workflows.md#going-back-to-a-step)).

**Checks.** A check of a code change runs Haskap's candidate checks (`harness/host/checks.py`):

* the tests in the sandbox;
* fail-to-pass;
* protected paths;
* secrets and dependencies;
* an independent review by a model of another family (a Claude Code or Codex turn on that
  plan);
* Haskap's final decision.

Give them with the check's `tests`, `fail_to_pass`, `protected` and `reviewers` fields,
or with the run's `--test-command`, `--fail-to-pass`, `--protected` and `--reviewer`. In
the window, the protected paths are **Files it may not change** on the plan's card, above
**Start run**: a file, folder or pattern (`tests/**`, `*.lock`) on each line, for any run of a
plan that changes your project, also where two agents try a step at the same time. It begins
with what you gave last for that project (kept with the project you chose, in
`ui-target.json` of Haskap's state folder), and an emptied box protects nothing. An entry that
matches no file the run would begin with (what your project has committed) is named under the
box at once; that is a note, and the run can start all the same. When a run changes one, the
check's result names the file and the entry it falls under. `package-lock.json` is only the one
at the top of the project; `**/package-lock.json` is the one in every folder, and `.` is the
whole project. When a protected file is a link to another file of the project, that file is
protected too. A [workflow at set times or before
merging](workflows.md#before-merging) has the same box. An entry that starts by itself on your
project (a job it scheduled, a wake-up it set) may not change what the run it goes on from may
not, nor what your last list for the project names. The run's **Workflow** tab says which
files those are and where the list is from. With no reviewer named, the review falls back as
every result's does (below). If no model of another family is connected, the other checks still
decide, the change is marked not reviewed, and only you can approve it: no approval mode applies
it for you.

Every other result (a report, a document, data, slides, a picture, sound, a video, a
diagram, a 3D model, a game build) gets Haskap's general checks:

* **The file is what it says.** Each output still exists, is unchanged, and is valid for its
  kind.
* **A reviewer from another model family.** One request, on the first model of the check's
  `reviewers`, the run's `--reviewer`, its second connection, its own connection or a
  connected plan whose family made none of the result. It is sent through Haskap's proxy on
  a grant of its own, on the run's budget, and recorded with the run's requests. It is given
  the task, the check's `kill_criteria`, and what it can judge: the text, a PDF's text,
  pictures where its model takes them (also on a plan, answered by the plan's own client),
  otherwise each file's facts (size, format, a picture's size, a sound's length, a 3D
  model's contents). Its verdict must quote what it saw; anything else is asked for once
  more and then counts as no review, and the check fails. If no model of another family is
  connected, the result is marked not reviewed: the run page and your approval say so, and
  "approve when Haskap's checks pass" asks you instead.
* **Quotations in reports.** Every quotation a report makes (GPT Researcher, PaperQA and any
  other report) must be in the source it cites, among the documents it worked from. Each
  one not found is listed with the source it claims. A quotation citing a web page is
  looked for in that page as the run fetched and saved it before the report was written
  (its saved text must still have its recorded sha256); the check itself fetches nothing,
  so a quotation citing a page the run never fetched fails, saying so. A quotation citing
  nothing may be found in those pages too.
* **Measuring again.** A check's `measure` re-runs the evaluator you name (its path in the
  repository and its sha256; it is read from the run's base, never from the result) on a
  fresh copy of the result in the sandbox, and compares what it prints with the number the
  result claims, within the `tolerance` you give: `{"of": "aide", "evaluator": "eval.py",
  "sha256": "…", "command": "python eval.py", "claim": {"pattern": "scored ([0-9.]+)"},
  "tolerance": 0.001}`.

**Entries as checks.** An entry point whose manifest declares `check: {findings: <output>}`
(gitleaks, Opengrep, OSV-Scanner, lychee, Trivy, ruff, ShellCheck and typos today) can run as a check:
`{"type": "entry", "entry": "lychee", "entry_point": "check", "check": {"of": ["report"],
"fail_at": "warning"}}`. It checks the outputs of the steps in `of`, or the working copy when
`of` is empty. Its SARIF findings decide: any finding at `fail_at` or above (error, warning
or note; warning by default) fails it, and its outcome is `passed` or `failed`. Its findings
are on the run page. Haskap can add such a step to a plan or to a workflow of its own.

The run page lists Haskap's checks of its results in a section of their own: each check,
how it ended, and the first of what it found.

**Approval.** Your approval mode applies to every decision step. You choose it from the chip
by the send button (Ask, Checks pass, Full auto); a choice is saved at once. A change applies
to every run whose checks finish from then on, runs under way included; a run already waiting
for you still waits. Real-world actions, such as a live trade or a payment (Very high risk),
always ask, whatever the mode, and Haskap never publishes to GitHub for you: a project with a
GitHub origin is always yours to approve. Help has the same, under Your approval mode. An approved
change becomes the branch `haskap/<run id>` in your repository, as commits by you
([Commit author](workflows.md#publishing)); your checked-out branch
and files are not touched. An approval never stands in for a failed check, or for a
change made after the check.

**Publishing to GitHub.** For a project with a GitHub origin, the run page (Publish to
GitHub) and `harness host publish <id> status|push|open_pr|mark_ready|merge` publish the
approved change, one step at a time and only when you press it and confirm:

* **Push** makes the final commit from exactly the tree Haskap's checks passed, on the run's
  base, by your connected GitHub account (its public email, else its noreply address), and
  pushes it to `haskap/<run id>` (or a branch you name). Nothing is force-pushed, a branch
  holding other work is never overwritten, and the default branch is never the head. When the
  base branch has moved past the run's base, it waits for you to accept exactly that head.
* **Open the pull request** (a draft unless you say otherwise) with a title and description
  drafted from the run's records and editable before you open it: what was asked, which
  catalog entries did the work with their credit and pinned versions, what Haskap's checks
  found, and what it cost (dollars, model requests by model, searches). No @mention or
  reference in the task's text is left live. An open pull request of this run is adopted,
  never opened twice.
* **Mark ready for review**, then **Merge** with the method you choose, only when every
  precondition a merge needs holds (open, at the approved commit, not a draft, no
  conflicts, checks passing, the required reviews given, GitHub's branch rules); what GitHub
  does not show is refused unless you accept exactly that unknown. The branch is kept unless
  you ask to delete it.

Each step is recorded in the run's `host/publish/journal.jsonl` and as a `host_published`
event, and a retry reuses what exists. The approval mode never publishes.

**Before and after a run.**
* **Before Start:** a plan's Start run (and `harness host estimate
  <workflow> --model R/M`) gives an estimate, for example "Usually 15–25 requests on
  claude-haiku-5-5 (median 18, from 6 runs: your runs), plus Haskap's own: 1 request for a
  review of the result by another model family".
  * It comes from your own runs of the same entry, entry point and model, else the same model
    family. With none, it uses what Haskap's tests measured ("Haskap's tests").
  * The steps of a plan are added up.
  * Dollars are shown on connections billed per token. Plans have no price per request, so
    they show requests, and the plan's usage windows when the plan last reported them.
* **After it runs:** the run page shows the estimate against what the run used.
* **When a run stops and needs you:** a short card says what happened, why (failing tests by
  name, a check that did not pass, reviewers who disagree, a refused risky command, a limit,
  a failed step, a result not reviewed) and your options. Haskap writes it from the run's own
  records, so it costs nothing.
  * **Explain this** asks a small model on the run's connection for more, at the level you
    choose (short, detailed, for a beginner). It counts against the run's spending limit and
    goes through Haskap's proxy, on a grant of its own (`harness host explain <id>`). If it
    cannot answer, it says so.

**Budget.** A step your allowance can't cover pauses the run:
`harness host resume <id> --max-usd N` raises the allowance and runs the step.
`harness host list` shows every host run.

**Pause and machines.** `harness host pause <id>` holds an entry that is running (its
model requests and its whole sandbox) until `harness host resume <id>` withdraws the
pause. `harness host run … --machine NAME` runs every entry step on a machine
(Settings → Machines), with the same controls. A step can name its own: `"machine": "NAME"`, or
`"machine": "local"` for this computer. `harness host resume <id> --machine NAME|local`
moves the steps still to run, and the run page's Resume offers the same choice.
`harness host machines` lists the machines and whether each can take entries now. A
machine that is not saved, or has not passed its connection test with bubblewrap and
python3, is refused before anything starts.

Other commands:

* `harness host import` and `harness host export` read and write Open Agent Spec.

## Haskap's own agents

Haskap owns one agent of its own, called Haskap. It is a catalog host agent with a short skill
file (`harness/haskap_agents/skills/task_planner.md`) and Haskap's tools. The tools only read
the catalog and propose; it runs nothing. It plans the task and makes the workflow that runs
it. There is no separate Designer: making a workflow from a plan happens in the same
conversation.

**Planning in the conversation box.** What you type in the conversation box goes to the Task
Planner, on Haskap's model (Agent profiles). On a plan it runs on the plan's own
client. On an API key, OpenRouter or a local model's server it runs on Codex through
Haskap's proxy (on an Anthropic key on Claude Code, the one exception: see "Free and non-free
entries"): the proxy holds the key, and the conversation keeps to a spending limit of its own ($2 to start; Approve
the larger budget doubles it). On Kimi Code reached by its membership key it does not run; it
says to use Kimi's sign-in.

The conversation box is the conversation's chat box: Send, or Stop while Haskap
answers (its message is kept to retry). A message can bring what it starts from:

* **Files you attach** (with any message), checked as before (none still being read, a partly read one only once
  you confirm). The planner gets them as reference material, never as instructions: their
  text, pictures as images, and two read-only readers (`read_document`, `query_data`) over
  copies of them.
* **A workflow of yours:** the plan starts from it, keeps its order, and
  says which of its steps no catalog entry can do.

Planner conversations are listed in the sidebar with the runs of
their plans, and are kept across a restart; a turn a restart cut off is kept to retry.

**Choosing between entries that are close.** Some entries serve the same need: Strix, ARTEX,
OWASP ZAP and Claude-BugHunter all test a running app. Before it plans, Haskap sets such entries
side by side (`compare_entries`) and weighs them in this order:

1. which one fits what you have and want;
2. how fast or how thorough you want it, from your request or your answer about how far to take it;
3. whether it is installed, and the accounts it needs are connected;
4. how long it really took: the median of your own finished runs of that entry point and how many
   there were, or "not measured". Haskap never makes up a time;
5. what is going on now: the runs under way and the steps that work or wait in each, how many steps
   work on each of your plans against how many may (Settings, Models), the entries being
   installed, and the memory free on this PC and on each machine you added.

With room for both, two entries that find different things can run at the same time as routes. The plan
says in a sentence, among its assumptions, why it uses this entry and not the near one, and offers the
near one as an alternative when it would do too: Use this instead switches to it.

When nothing in the catalog fits a part of the job, the plan says so on its card, with the step that
does it instead (usually a coding agent). It is kept as data too, in the plan's task:

```json
"no_entry_fits": [{"need": "Tune the violin sample", "why": "No entry edits audio samples", "step": 2}]
```

`step` is left out when no step does it, and the whole list when every need has its entry.

Its Proposed plan shows:

* the goal;
* the workflow that runs it, as its graph or its text (**Graph** and **Text**; the choice is kept in
  the browser, for every plan and run): the steps in order, then Haskap's checks, then your
  decision. The text has each step's entry, with its repository, version and licence, its model and
  time, with steps that run at the same time and an agent's team indented under a heading; the
  graph has them in the panel of a card you press, and Download workflow in its toolbar (the
  `haskap-host/1` file `harness host run` takes). What must be done or known before starting (an
  install, a step that does not work on this connection, where a step runs) is on the step in the
  text, and on a line under the graph that names the step. When the steps in order are not enough (a loop, a host agent's turn, a look of
  yours part way, a measured claim), Haskap makes a workflow of its own for that version of the
  plan, using only the plan's entries, and it is offered first. A new version of the plan replaces
  it;
* the connection every step works on, a second connection for a step whose entry takes two,
  where it runs (this computer, or a machine every step can run on), what it works on,
  and the spending limit;
* how your approval mode decides.

Adjust plan asks the planner for a change, and a revised plan is a new version. Start run runs
the plan on the LangGraph host: each step in its own sandbox, then Haskap's checks, then your
decision. Asking for changes runs the steps again, at most three times. A plan revised after you read it is never started
unseen.

When a turn of Haskap cannot finish, the conversation says why where the reply
would have been, and keeps your message. If your plan has reached its usage limit, it says
when the limit resets. Retry this saved message answers once it has; until then a retry
sends nothing. If the plan gave no reset time, Try again allows one attempt. A conversation
keeps to a number of model requests; at that number it pauses before sending, and Approve the larger budget doubles it for that
conversation. Stop, shown while the planner works, ends the turn; retry it when you are
ready. While your plan is at a known limit, the conversation box says so and a first
message waits.

`scripts/live_plan_flow.py <route/model>` checks this flow live, once.

Guests in a planning chat are catalog skills run on a host agent. They advise and give a
verdict card, and cannot change the task or start a run. Each guest starts cold: it sees
only the task, the plan, the alternatives, the facts Haskap verified about the project (see
[Project memory](#project-memory)) and your message, on a model family other than the
planner's where one is connected. A guest whose plan is at its usage limit says so on its
card, with when the limit resets in your own time; Retry asks it again once it has, and
nothing is sent while the limit stands.

## Project memory

Haskap remembers a few things about each project between runs. You see and change all of it in
Settings, Memory.

**What it keeps:**

* What Haskap checked itself, read from a finished run's own records:
  * the test command that passed;
  * the build files it found at the run's start;
  * the protected paths;
  * which of its checks passed or failed, and why.
* Your decisions on a run (approve, reject, ask for changes), with the reason you typed.
* What you ask Haskap to remember. It keeps only your own words, from a message of
  yours that asks it to remember. You can also add a note in Settings.

It never keeps what an agent says about itself or its work.

Each fact shows:

* where it came from (a run, or a conversation and its message);
* the commit it was true for;
* the files it is about.

When one of those files changes, the fact is marked out of date and given to no one. You can
edit or delete any fact, or say an out-of-date one is still true.

**Who is given it:**

* **Haskap** is the only reader. Each step of its plan names the facts it needs, and
  Haskap adds their text to that step's task.
* **Guests** (the Critic, the Reviewer) start fresh on purpose, so they get only the facts
  Haskap checked, never your decisions or notes. Settings, Memory can give them those too.
* **An entry step** on your project gets a short notes file, in the
  form it already reads, outside the working copy:
  * Claude Code: a CLAUDE.md, added with its `--append-system-prompt-file`;
  * Codex: its own `$CODEX_HOME/AGENTS.md`;
  * OpenCode: an AGENTS.md named in its `instructions` setting;
  * any other entry: the notes go before its task.

The notes are never in the change you approve, its candidate or a published branch. Your own
CLAUDE.md and AGENTS.md are never changed.

**Settings, Memory:**

* memory on or off for the project;
* on or off for new projects (on by default);
* what guests get;
* which kinds of fact are kept;
* the project's facts, and the models that did not do a step there.

Among its questions before a plan, Haskap can ask whether to use what it remembers about the
project; the answer shows on the plan as **Project memory**. A run started without memory is
given nothing, and nothing is kept from it.

Memory is kept on this computer, in SQLite in Haskap's data folder (`memory/memory.sqlite3`).
No model provider is asked to write or read it. `scripts/live_memory.py <route/model>` checks it live with the Task
Planner, once.

### How Haskap's memory finds things

When a project has more facts than a reader is given, and when Haskap searches its conversations
(`search_memory`), it looks for what the request **means**, in any language: "the price shows
19.989999" finds "Amounts are stored as integer cents". It uses the search model Haskap already
installs to search its catalog (Qwen3-Embedding-0.6B), on this computer and with no network, and
adds a little weight for shared words, so that a name both hold settles what comes first
(`harness/memory/meaning.py`). Where that model is not installed, as on a Mac, or the computer has
too little memory free for it, Haskap goes by words alone.

A text is read by the model once, when it is first searched. The first search of a long
conversation takes at most about 20 seconds; what it did not get to is read behind it, and found by
its words until then. Later searches take a fraction of a second. **Delete permanently** deletes
the texts and what the model made of them.

**Tested against Hindsight.** Before keeping this, we compared it on 24 December 2026 with
[Hindsight](https://github.com/vectorize-io/hindsight) 1.4.1, an open-source memory engine, on the
same texts. Each figure says how often what was asked for was among the first five found:

| | Words alone (before) | Hindsight | Haskap now |
| --- | --- | --- | --- |
| Project facts: 45 questions on 50 facts, 12 of them in other languages | 36% | 62% | 96% |
| Old conversations: 30 questions of LongMemEval, each on about 500 messages | 77% | 97% | 97% |

On that computer (its processor alone) Hindsight took about 15 seconds for each search of 500
messages, Haskap about 0.1. Hindsight read the 500 messages faster: under 20 seconds, where Haskap
needs about four minutes behind the first search. Hindsight needs a further 2.8 GB on disk and 2 GB of
memory; Haskap uses the model it already has.

What this does not show: the questions on project facts were written by us. Hindsight ran without a
language model, so without the facts it can draw out of a conversation and sum up, which would use
your plan or cost money. And these figures say what was found, not how well an agent then answered.
On old conversations Hindsight did slightly better where several messages were needed (88% of them
among the first five, Haskap 85%). It is not used, because it finds project facts less often and old
messages about as often, for the extra download and time.

## Stepping in, live signals, deliverables and modifiers

Four parts of the adapter contract are the same for every entry: where Haskap (the one agent)
or you can step in, what the run page sees while an entry works, what it ends with, and how
one run can go differently without changing its workflow.

**Injection points** (`harness/entries/injection.py`). Every entry has these:

* **Before and after it.** Another agent or entry can be put into the workflow there
  (`injection.insert`). Put after a step, it passes the work on, or sends it back to that step
  with what it said, at most the times you say (a reviewing agent's `revise`, an entry run as
  a check's `failed`). The step's failure still goes where it went.
* **While it works.** A note you or Haskap write goes into that step's next model request
  through Haskap's proxy, as a user message of its own marked as a note given through Haskap
  (`harness/entries/steering.py`). The client keeps its own history, which never holds the
  note, so each later request of the same conversation has it put back where it was given. A
  request without tools after one with tools (a title, a summary) does not take it, and a
  request refused unsent gives it back. The proxy's row of the request that carried it names
  it (`steering`), and the run's records keep an `adapter_steering` event with its text, who
  wrote it, when, and the request id. One step can also be held and let go on its own
  (`harness host hold <run> --step S [--off]`, or the run page): its way out first, then its
  whole jail, as a pause holds the run.
* **Between its own steps and inside it**, where its manifest declares points:
  `injection.between` (after one of its graph's steps: when its live signals show it has
  finished that step, Haskap holds it, so you or Haskap can look, write a note and let it go
  on) and `injection.inside` (a hook, a tool call or an MCP server's call of the project's
  own). On the Claude plan Claude Code's requests go through its own sign-in, not Haskap's
  proxy, so a note reaches it as a user turn of its own session: it reads its turns as
  stream-json from Haskap's session program (`adapters/_shared/injail/session_notes.py`), which
  gives the task first and each note as it is written, asked from the run's risk socket, and
  closes its input once it has taken every message (`--replay-user-messages`) and finished.
  Its PreToolUse hook still checks each command. Run live on 2026-11-18 (Claude Haiku 5.5): the
  note was taken in the turn it was in, and it did what the note asked. Through the proxy
  (Codex and mini-swe-agent on the ChatGPT plan, the same day) the note arrived in the next
  request, and Codex did what it asked.

**It asks you, and waits** (`harness/entries/ask_person.py`). An entry can ask you a question
in the middle of its run and wait for your answer, for its own back-and-forth modes (Academic
Research Skills' Socratic dialogues and its consent questions, a skill that says to check with
the user). Every run has a socket for it, bound into its jail at `/run/haskap-ask.sock`; its
tool, `ask_person` (`adapters/_shared/injail/haskap_ask_mcp.py`), is given to Claude Code,
Codex, OpenCode, Gemini CLI, Qwen Code, Kimi CLI, Copilot CLI, Goose, Roo CLI, jcode, OpenHands and
Hermes Agent as the MCP server `haskap-ask` (with `cannot_do_this`:
[When a model does not do a step](#when-a-model-does-not-do-a-step)), and works as a command for an
entry's own program (`--ask "..." [--choice ...]`). The question, with choices or not, is a
question card on the run page (answer with a choice, your own words, or a choice with a note;
or `harness host answer <run> --choice <n>`, `--text <words>`, or both). While it waits:

* the run is held as a pause holds it: its model requests wait unsent at the proxy and its
  whole jail is stopped; its grants are kept alive, and the time does not count against its
  time limit;
  An entry that shows a page of its own (a live preview or a terminal) goes on instead, so the
  person can look at that page to answer; its agent waits for the tool's answer all the same;
* your answer is given back to the tool as your own words and recorded: an `adapter_question`
  event (asked, then answered, unanswered or withdrawn, with the answer) and the run folder's
  `questions/done/<id>.json`;
* if you also press Pause, it stays paused after you answer, until you resume it;
* with no answer within the hour (`HASKAP_ENTRY_QUESTION_MAX_S`), the tool is told none came
  and the run goes on; the entry's own instructions say what an unanswered question means, and
  Haskap's briefs say never to answer for you;
* Stop ends it as always; a question still waiting is withdrawn, and recorded so.

Each host's own limit on one MCP tool call is set past that hour (Claude Code's
`MCP_TOOL_TIMEOUT`, Codex's `tool_timeout_sec`, Hermes Agent's `timeout`; OpenCode's own is 12
hours).

Where a note cannot reach an entry while it runs, its manifest says so under
`injection.exceptions` with a plain reason. Today these are Bernstein and Ralph
Orchestrator on the Claude plan, whose Claude Code agents use their own sign-in.
`tests/entries/test_injection.py` holds every listed entry to this both ways, as connections
are. An entry that calls no model takes no note; it can still be held. The graph marks each
point on its step or move (`inject` on graph nodes and edges, and `injection`).

**Live signals** (`harness/entries/signals.py`, `GET /api/entry-runs/<id>/live?after=`). The
run has one stream, made from its own records (`audit.jsonl`, `proxy.jsonl`,
`risk-checks.jsonl`, `execve-audit.jsonl`, `searches.jsonl`, `browser.jsonl`). It holds:

* every model request: its connection, model, tokens in and out, and how long it took;
* every tool call the adapter can see: a program its jail started, a search or a page, one of
  the project's own log lines;
* every command check, allowed or refused, and why;
* every file written or changed in its outputs or working copy: its path, size, and lines
  added and removed;
* every one of Haskap's checks and its verdict;
* every steering note.

A page that opens a run is given the last 500 of them first (`?want=newest`), so it shows at once where
even a very long run stands. It then asks for everything before them, a part at a time (`?before=`).

Files and log lines are what only a running entry's run sees, so they are recorded as
`adapter_signal` events. Each event is mapped to a step of the entry's own graph by the rules
its manifest declares (`signals:`), so each step goes Planned, Working, Done:

```yaml
signals:
  rules:                                        # the first that matches decides
    - {step: bash, command: "."}                # a command (or a program's line) by pattern
    - {step: melt, tool: [melt]}                # a tool or program by name
    - {step: still, output: "still.png"}        # a file it writes (outputs/, or workspace/...)
    - {step: rules, log: "leaks found"}         # one of its own log lines (only these are sent)
    - {step: safety, model: true, second: true} # its second connection's model requests
    - {step: coordinator, model: true, after: safety}   # once that step has worked
    - {step: agent, model: true}                # its model requests
    - {step: critic, asks: "You are the critic"} # a request whose instructions say this
    - {step: writer, told: "when you open agents/writer.md"} # its host agent says so
    - {step: tidy, unseen: "It prints nothing between writing and tidying."} # nothing shows it
  entry_points: {review: [...]}                 # rules of its own for an entry point
```

Each adapter says in its own manifest how each step of its graph is seen; Haskap's core knows
only the kinds of signal. A skill pack runs through a coding agent, so its steps are that
agent's own work: `told` gives, in the pack's words, when each begins, Haskap adds the list to
the pack's brief, and the agent says so with the tool `starting_step`
(`adapters/_shared/ask_tool.py`, on every host that has Haskap's ask tools). A project whose
agents have their own instructions is followed by `asks`, a pattern of a model request's
instructions, read as it passes Haskap's proxy. A step nothing can show says why (`unseen`), and
the graph shows it as **Not seen** once the run ends, not as not reached. Steps working at the
same time are all shown working. Every adapter in the catalog says this of every step of every entry
point, in its own manifest; Haskap guesses nothing for it. `tests/entries/test_told_steps.py` checks
each one and names the steps left out.

What no rule names goes to the step working now (its first agent step to begin with). The
cursor `after` gives only what is new. Log lines are sent only on this computer so far.

**Deliverables** (`harness/host/deliverables.py`, `GET /api/entry-runs/<id>/deliverables`).
What an entry ends with is a deliverable:

* one per declared output of a step, grouped by the entry that made it, in the workflow's
  order;
* a set when it is many files of one output (24 sprites are one deliverable of 24 items),
  with its progress while the step runs, from the files written so far;
* its version (each time the step ran), with the earlier versions listed behind it;
* whether Haskap can show it (a document, an image, a video, a sound, a build, a code change,
  a findings table, a 3D model) or only offer it to download;
* the verdict of Haskap's check of it.

With each step come what its agent said as it ended and, where it built a web page, that page
as it left it (`harness/host/sites.py`), which the person's browser shows on an address of its
own (`harness/ui/site_view.py`).

**Modifiers** (`harness/host/modifiers.py`). A modifier changes how one run goes, for the
whole run or one step, without changing its workflow. Haskap attaches them from your answers
(`harness host run --modifiers JSON|@FILE`). They are kept with the run (`host/run.json`, a
`host_modifiers` event), never in a saved workflow. The registry is closed:

| Modifier | Scope | What it does |
|---|---|---|
| `spread_reviewers` | run | Reviews by models of other families than the builders' (attached when Spread models is on for the plan: the switch on its card, off until the person turns it on, with a `model` for each step Spread placed on another family; harness/haskap_agents/spread.py) |
| `model` | step | The step's model |
| `spending_cap` | step | At most $N or N model requests (`max_requests`, or `"none"`, wins over the person's choice for the entry, higher or lower: [Model requests per run](../models/billing-and-limits.md#model-requests-per-run)): past it a request is refused unsent and the entry stopped (on Claude Code's own sign-in, by Haskap's meter) |
| `time_limit` | step | The step stops after N seconds |
| `checkpoint` | step | Asks you before the step, or holds it after one of its entry's declared own steps (`after_own`) |
| `approval_mode` | run | This run's approval mode; real-world actions (Very high risk), a change no other family reviewed and a GitHub project's change still always ask |
| `tests_must_pass` | run or step | The test command and the tests that must fail before and pass after |
| `deliverables_to` | run | A branch (its name may be given), a pull request (a branch, ready for you to open it), a folder in your home folder, or only the run |
| `machine` | step | The machine the step runs on, or this PC |

Each entry honours each modifier, or it does not apply to it by what its manifest says (a
model for an entry that calls none, tests for one that changes no files), or its manifest
declares an exception with its reason (`modifiers.exceptions`). Today none does. A dollar cap is
refused for a step on a plan's own client, whose requests have no price: cap its requests.
`tests/entries/test_modifiers.py` holds every listed
entry to this both ways, so Haskap never offers a modifier an entry cannot honour.

## Extracting an entry's agents

An entry's agents are offered to Haskap (`list_agents`) only once their extraction is complete. To
extract them, run `.venv/bin/python scripts/extract_entry.py <id> all`. It needs the entry
installed and bubblewrap, but no model or key.

It writes `adapters/<id>_adapter/extraction/<id>.<entry point>.agentspec.json`, an Open
Agent Spec document holding:

* the project's prompts;
* its tools, with full schemas;
* its model settings;
* its exact loop and branch conditions;
* typed inputs and outputs;
* the repository, commit, licence and notice, and whether anything was modified.

It shows the document is complete by running three things on every case in
`fidelity.yaml`, which must agree:

* the original entry;
* an instrumented copy of it, whose `patches/` add only recorder calls, and whose upstream
  tests must give the same results;
* the extracted agent.

Every reachable branch must be taken. The result is in `fidelity-report.json`. People only
ever run the original.

**When an entry's instrumented copy cannot be built** (Codex CLI is Rust), its
`extraction.yaml` says `method: wire` and why. The extraction then goes like this:

* `scripts/extract_entry.py <id> capture` records the first request the original sends for
  each model (`wire/`).
* The spec is built from the source and checked against these captures.
* The fidelity suite runs the original and the extracted agent against the same scripted
  model. It compares every request they send (prompts, input items, tools and settings),
  their exits, their last messages and their files.
* Branches are read from the original's traffic, and every reachable branch must be taken.

### Running an extracted agent in a workflow

A host workflow runs an extracted agent as an `extracted` step:
`{type: extracted, entry: <id>, agent: <spec id>, task: ...}`. It runs in its entry's own
jail, with everything the entry run gives the original: its grant on the run's proxy, its
one way out, Haskap's check of every command, the run's spending limits, and its outputs
collected and checked by kind. The step is credited to the entry's pinned version, and the
run records each file staged into the jail with its sha256.

* mini-swe-agent's agent runs on the entry's own Python, with its own LiteLLM.
* Codex CLI's agent runs on the system's python3 with Haskap's executor of its turn and three
  pure-Python libraries (Jinja2, MarkupSafe, PyYAML) copied from Haskap's pinned environment.
  Its requests stream to the run's proxy. Patches and code-mode scripts run through the
  pinned binary. Images it looks at (`view_image`, and a script's `image()`) are scaled to the
  model's limits as Codex scales them, by Haskap's own Python and Pillow in the jail. One of
  your machines is sent both (about 125 MB) with its first run there, and keeps them. Every
  command, including one inside a script, is checked through Codex's own PreToolUse hook, and
  the agent does not start without it. Its commands never see the grant token. It writes the
  entry's `summary` output and its trajectory to the step's `record/` folder.

A workflow cannot change Codex's settings: the step's model is its model.

## Full functionality

Every entry is meant to work with all of its features. Haskap's controls sit at the
sandbox's walls (files, network, commands, limits), not inside a project. A feature that
was left out comes back in one of these ways:

* through a declared host, recorded through the run's way out;
* through the public-web way out (`network.web: public`), for an entry that reads arbitrary
  public pages;
* through a pinned, open-source toolchain or data file;
* through the run's AI connection (a Claude or ChatGPT plan, an API key, OpenRouter or a
  local model server), for a feature that needs a language model;
* through Haskap's own services: the host agents' web search and pages are Haskap's search
  and fetch, and their own sub-agents run under their parent's controls (the host agents'
  web search and sub-agents, above).

These are the only features that stay out, or are offered only under a condition, because
offering them freely would break a rule:

* **Local models beyond a tool's own small built-in ones** (the owner allows those, such as
  PDFMathTranslate's and Docling's layout models):
  * goose's own local inference is offered: on the Local connection, an `inference: goose` line has goose run your picked
    GGUF model in its own process.
* **Software that is not open source, under terms that keep it out:**
  * Game Dev Skills' Unity and Unreal skills are offered, on the person's own installs: the
    Unity CLI entry (Unity's terms, accepted in its Setup; agents only through the Unity CLI)
    with their editors folder, and the Unreal Engine entry (Epic's EULA, accepted in its Setup)
    with their engine folder, each bound read-only at its own path (pack.own_programs). SteamCMD
    (Valve's Steam Subscriber Agreement) gives steam-publish, and its Steam sign-in is given to
    Game Dev Skills' and Claude Code Game Studios' runs too; SteamCMD's own program files, and the
    packages and settings Unity starts with, are kept for each project apart. Its Roblox and Defold skills are
    offered. Unity's sign-in, in its Setup: in your browser (on any
    device), then Unity Personal if you accept its terms, or a service account or a licence
    serial.
* **Non-commercial only, on the person's word:**
  * spaCy's Italian and Greek pipelines (CC BY-NC-SA 3.0): VideoLingo uses them when the task
    says `non-commercial: yes` (each fetched once, by sha256); otherwise it splits sentences in
    those languages by their punctuation, its own way for a language without a pipeline.
  * Kokoro TTS's Hebrew model (kokoro-hebrew-nc, trained on SASPEECH, whose terms allow
    non-commercial use only): Kokoro reads Hebrew only when the task says
    `non-commercial: yes` (fetched once, by sha256); otherwise it refuses, quoting those terms.
* **What Haskap does in their place:**
  * self-updates (text-to-cad's install script, Typst's `typst update`), which
    would replace a pinned program: a newer release comes as a new pin in Haskap's catalog.

## How an entry is built

Each entry has two folders:

```
catalog_upstream/<id>/                  the upstream source, unmodified, at the pinned commit
  .haskap-upstream.json    repository, commit, tag, licence, and a hash of the whole tree
adapters/<id>_adapter/
  manifest.yaml            what it is, how it is installed, its entry points, routes, controls
  runner.py                the command to start and how to read its exit (two methods)
  shim/                    what runs inside its jail (a hook, an environment class)
  requirements.lock        its dependencies, every one hash-pinned
  accounts.yaml            the services only it uses: what the person fills in, where the key goes
adapters/_shared/          what many adapters use (accounts.yaml: the services several of them use)
```

Everything about one project is in those two folders. Haskap's own code holds only what is the same
for every entry: the sandbox, the limits, stopping and passing notes on, and drawing its graph. The one
exception is a coding agent other entries run on (Claude Code, Codex, OpenCode and the like): Haskap
starts those itself, so its code names them.

**Moving a pin.** An entry moves to a newer upstream release only as a new pin, in a Haskap
release: `catalog_upstream/<id>/` is fetched at the new commit and its tree hash recorded, its
lockfiles are made again with every package hash-pinned, the adapter is read against the release
(its options, configuration, hosts, tools, hooks, and its self-update and telemetry switches),
and its tests, and its live run where it has one, are run again. A known vulnerability in one of
its dependencies is fixed the same way, faithful to upstream: upstream's own update first where
the lockfile mirrors upstream's, otherwise an override recorded in the adapter. Nothing updates
an entry by itself: [Security](../reference/security.md#what-is-enforced) says why.

To add one:

A browser is declared in the manifest's `sandbox`: `needs: [browser]` and `browser:` the
pinned Chrome Headless Shell's path in its installation. The broker starts it with the relay
for each launch and gives the entry `HASKAP_BROWSER_CDP`, the relay's address in its jail, for
its CDP client (browser-use's `Browser(cdp_url=...)`).

A skill pack whose tools run commands its host's hooks never see (a VHS tape's typed commands,
run in VHS's own shell) sets `pack.exec_check: true`: its host keeps its own hooks, and every
program started in the host's jail is also checked at the kernel (the `execve-audit` check)
before it runs, refused unless Haskap's command check allows it.

An entry installed otherwise on one platform names that platform's way in its manifest, read
when the manifest is read on that platform: `install.platform_method` (its install method
there, such as `release` for a pack whose programs run on a container image on Linux, `none`
there) and `sandbox.platform_needs` (its sandbox needs there, `[]` for none, its container
tools and engine images left out with the container engine). Its release then names only the
platforms installed as one, and `pack.platform_tools` gives that platform's programs. MLT's
manifest is the example: MLT's image on Linux, Shotcut's build of the same melt on Windows.

A skill pack whose host drives a self-hosted server declares it as a service stack:
`needs: [service-stack]` and `stack:` in its `sandbox`, with the server's pinned images, its
steps in order (each a program of one image, the user it runs as, its settings, the adapter's
folders it reads, the stack's shared volumes, and when it is ready: a loopback port that
accepts, a file in the run's state folder, or a job's end), its `end` jobs (which alone may
write the outputs folder), its memory limit and its MCP server (its port, the tools its host
may call, the tools that run code and their language, and the token file and parameter the
gate adds). Every address in its settings must be the stack's own loopback; a "{secret}" is a
random secret made for the run. Penpot's manifest is the example.

A limit of model requests that makes sense for most runs is declared as `limits: {requests: N}`
(`per: agent` for an orchestrator that gives the number to each of its agents' turns, with no
total of its own). It is what Recommended means for the entry, never a cap: a runner whose client
takes a limit gives it `harness.entries.contract.request_bound(ctx)` (the number in force, or
None for no limit) and keeps no number of its own, and Haskap holds a number the person chose
whatever the runner does
([Model requests per run](../models/billing-and-limits.md#model-requests-per-run)).

Web search is declared in the manifest's `network`: `search: haskap` for an entry that needs
Haskap's search service (it is given `HASKAP_SEARCH_URL` and `HASKAP_SEARCH_TOKEN` through
`adapters/_shared/search_env.py`), and `hosted_search: true` for one whose Messages or
Responses requests may ask the provider to search. Either needs `controls.search:
recorded` (every search recorded in the run's Activity, with no search limit); an entry with
neither delivers it as `blocked`. The control was `search_cap` (`run-limit` or `blocked`)
until web search lost its search limit; a manifest that still says `search_cap` is refused
with that message. The entry page's support matrix
says, for each connection, whether it can search there and how.

Pinned sources live in two folders. `catalog_upstream/<id>/` holds the catalog entries' sources
(every entry with an adapter, listed or not). `system_upstream/<id>/` holds the sources of the
open-source projects Haskap itself runs on, which are not catalog entries: the voice engine
(sherpa-onnx), the workflow host (LangGraph), FFmpeg (the commit of the build Haskap's pinned
wheel carries), the machines layer (Incus, and ansible-core, which sets a machine up), and
Haskap's conversation memory (LangMem). Haskap runs their pinned builds (`config/toolchains.yaml`,
`requirements.lock`); their source is kept so it is always at hand, unmodified, under its own
licence. The same tree hash checks both folders. Haskap's own Python environment does not
install any catalog entry: the OpenHands entry, for one, runs from `catalog_upstream/openhands`
on its own locked packages in its own installation, as every entry does.
One id names one pinned source: a project that is both (Kokoro is a catalog entry, and the
voice does not use it) is kept only where it is used.

1. Import the upstream source at an exact commit:
   `scripts/upstream_import.py <id> <repo> <commit> --licence <SPDX> --tag <tag>`
   (`--system` imports into `system_upstream/` instead).
   The tree hash makes any later edit visible; `harness entries check` and the test suite
   check it.
2. Write a hash-locked lockfile (wheels only; no install scripts run) and the manifest. Every
   control must name how it is delivered; every connection kind must be routed. Name its
   catalog shelf (`shelf:`, and `group:` on a shelf with groups; below), say what it is chosen by
   when others serve the same need (`choose:`; below), and draw its graph (`graph:`; below).
3. Write `runner.py`: `prepare` returns the command, environment, working directory and what
   it reads and writes; `interpret` says how it ended. Set everything through the project's
   documented options and environment; never patch it.
4. A service it uses that no other entry does goes in its `accounts.yaml`
   (`harness/entries/adapter_accounts.py` says what each line means); the manifest's `accounts:`
   names it. Say how each step of its graph is seen (`signals:`) and where Haskap can hold it between
   two of them (`injection.between`): [Live signals](#stepping-in-live-signals-deliverables-and-modifiers).
5. Run `.venv/bin/python scripts/join_catalog.py <id>`. It lists the entry in `adapters/index.yaml` and
   writes everything else outside its folder that names it: the counts in the README and this guide,
   its row above, its third-party notice, its skills for tool search, its size and its stars. Then it
   says what is left for you. Install it with `harness entries install <id>` first, so its size is
   measured, and verify it for real in its jail with `scripts/verify_entry.py <id>`.

### Its parts on other systems

Haskap is developed and tested on Linux, so an entry's pin can move there before anyone has looked
at its Mac and Windows parts. Under `upstream:`, its manifest records the pin those parts were made
for: `other_systems:`, the first 12 characters of the commit (the tag when there is no commit),
once for all of them or per platform (`{darwin-arm64: "…", windows-x64: "…"}`). It says what the
parts were made for, not that somebody ran them on a real Mac or PC.

* **When you move a pin on Linux, leave that line as it is.** `scripts/upstream_import.py` says
  which systems are now behind. There, the entry runs in the [Linux VM](machines.md#this-macs-linux-vm)
  where that is set up and can hold it, and otherwise natively as before, with a plain notice.
* **When you have looked at the parts of a system**, run
  `scripts/other_systems.py checked <id> [macos|windows]`, which writes the line.
* **To see what waits**, run `scripts/other_systems.py`.

Haskap's own tools work the same way in `config/toolchains.yaml`: when only the Linux download
moves, each platform left behind states the `version` it stays on in its own block.
`tests/installation/test_pin_versions.py` fails until it does. `tests/platform/test_every_system.py`
checks on Linux, for every entry, that each system runs it, runs it in the VM, or says why not.

On real Macs and Windows PCs, GitHub checks once a week that the apps build and start and that the
Linux VM works (`.github/workflows/other-systems-weekly.yml`, once it is on the default branch; it
can also be started by hand there). Linux work never waits for it. Its last job sums up which
system failed and at which step.

### Its shelf

Shelves are chosen by hand, never guessed from an entry's words, outputs or risk tier
(`harness/entries/shelves.py`). Put `shelf:` (and `group:` where the shelf has groups) right
after `kind:`; a listed entry without a shelf is refused. Then list its id in
`adapters/index.yaml` under its shelf and group's comment, where it should appear on the
shelf.

| `shelf` | Title | `group` (only on the shelves that have groups) |
|---|---|---|
| `software` | Build software | `coding-agents` Coding agents, `skills` Skills for your coding agent, `teams` Teams of agents, `testing` Testing |
| `content` | Create content | `video` Video, `audio` Voice, podcasts and music, `slides` Slides, `diagrams` Diagrams, `design-copy` Design and copy |
| `games` | Games and 3D | none |
| `research` | Research and science | none |
| `docs` | Documents and data | none |
| `secure` | Secure it | none |
| `quality` | Review docs, pages and changes | `docs` Docs and writing, `pages` Web pages and changes, `lint` Code and scripts |

### What it is chosen by

The needs more than one entry serves are listed in `harness/entries/overlaps.py`. An entry that
serves one says, right after its shelf, what tells it apart from the others that do:

```yaml
choose:
  for: [app-security]            # the needs it serves, by their names in overlaps.py
  best_at: >-                    # what it does better than the others, in one or two sentences
    ...
  instead:                       # when another entry is the better choice, by its id
    - {entry: zaproxy, when: "a first passive check is enough: it needs no model"}
  takes:                         # what costs time that the manifest's other fields do not say
    - "Its docs give minutes for quick, 1 to 4 hours for deep"
  sources: [manifest.yaml, README.md, docs/usage/scan-modes.mdx]
```

Each fact is taken from its `sources`: files of its pinned source, or `manifest.yaml` for what this
adapter does. Leave out what has no source, and write no time you measured nowhere. Do not repeat
what the comparison reads from the manifest itself: where it runs, the containers it starts, its
memory, its GPU, its size, its accounts and which entry points call no model. Only a model reads these
facts, so they stay in English. When a pin moves, read them against the new release too.

`tests/entries/test_choose_facts.py` fails for a listed entry without them unless it is one of the
test's explicit exceptions (`ALONE`: nothing in the catalog is like it), for a need that only one entry
serves, and for an alternative that is not in the catalog.

### Its graph

Each entry's page and its card's **View graph** draw the entry's own steps, at a high level,
inside the ring Haskap puts around every entry. You write only the entry's own steps, in its
manifest's `graph:` section; the ring is made from the entry point, the same for every entry,
and is never written by hand:

* **Uses**: the entry point's inputs (and a copy of your files, or your files read only, from
  `sandbox.workspace`);
* the entry's own steps (yours);
* **Results checked**: one card for all the checks its outputs' kinds call for, listed in its details, as a run checks them (every
  result checked; a change to your files gets the change checks; anything else a second
  review by another model family, and a report's quotations checked against their sources);
* **Your decision**: your approval, when the checks pass;
* **Deliverables**: the entry point's outputs, to the run's Deliverables (the Workspace panel's tab).

Every entry listed in `adapters/index.yaml` has its graph: tests/entries/test_entry_graph.py
fails for a listed entry without `graph:` unless it is one of the test's explicit exceptions
(`NOT_DRAWN_YET`, each with why; none today). An entry without `graph:` shows View graph
disabled with "Its graph is not drawn yet".

**Read the project first.** Draw what the pinned upstream code and its own prompts actually
do (`catalog_upstream/<id>/`: its README, its agent definitions, its loop, its CLI), plus what this
adapter's brief or shim tells it. Do not invent agents: a project that is one agent working
through stages is one agent card and its tool steps, not a team. Five to ten steps is
usually right; leave out what Haskap does around it (the sandbox, the proxy, the command
check), which is the ring's job.

```yaml
graph:
  rows:                       # stages, in order
    - id: plan                # lower-case letters, digits and dashes
      label: Plan             # the stage's name, for whoever reads the manifest
      steps:                  # this stage's steps
        - id: planner
          kind: agent         # agent | tool | check
          label: Planner      # short: about 16 characters on a tool or check
          note: Its own step  # optional line under the label
          does: Turns the task into a plan of scenes.   # its details, one sentence
    - id: write
      label: Write
      steps:
        - {id: writer, kind: agent, label: Writer}
        - id: figures
          kind: tool
          label: Figures
          when: When the plan asks for figures.  # runs only on this condition
          when_tag: If figures                    # optional short form on the card
    - id: review
      label: Review
      steps:
        - {id: critic, kind: check, label: Critic}
  loops:                      # rounds over consecutive rows
    - {id: rounds, rows: [write, review], rounds: 3}        # "Up to 3 rounds"
    # or, with no fixed count: {id: rounds, rows: [...], label: Rounds until it plays right}
    # one step that repeats on its own (a part at a time, a try again):
    - {id: tries, repeats: figures, rounds: 3, label: Up to 3 tries a figure}
  edges:
    - {from: planner, to: [writer, figures]}                 # to one step or several
    - {from: writer, to: critic}
    - {from: figures, to: critic}
    - {from: critic, to: writer, back: true, label: "Not good yet: write again, up to 3 rounds"}
    - {from: critic, to: end, label: When it is good}       # on to Haskap's checks
  entry_points:               # optional: a whole graph of its own for an entry point
    other-point: {rows: [...], loops: [...], edges: [...]}   # that works differently
```

What each part means:

* `kind`: `agent` is one of the project's agents (or its one agent at a stage of its work),
  `tool` is a program step of the project's own (a build, a render, an
  export, its publisher); `check` is the project's own check of its work (its build gate,
  its tests). All are drawn as cards; keep their labels short and put the rest
  in `note`. An agent's `note` defaults to "<its name>'s own step".
* The moves say the order the steps are drawn in (`_ordered` in `harness/entries/entry_graph.py`):
  steps of one row with no move between them stand side by side in a region (at the same time, or
  alternatives: only those that apply, when each has a `when`). A move within one
  row is allowed (a screenshot, then the agent judges it).
* A step no move reaches starts after **Uses**; a step with no move on leads to **Haskap
  checks**, as does a move `to: end` (give it a label when it says when).
* `back: true` is a move back to an earlier step in a round: both steps in one loop's rows,
  never forward, and it must say why (`label`). Every loop has at least one.
* A step whose only moves are back into its round leads nowhere else. That is how an agent's
  own loop is written: the agent decides, a tool runs, back to the agent, until it
  answers (its tools move only `back:` to it, and it moves `to: end` with when it stops). It is
  drawn as the agent with its tools in one region:

  ```yaml
  rows:
    - {id: think, label: Decide, steps: [{id: agent, kind: agent, label: Its agent}]}
    - id: act
      label: Act
      steps: [{id: shell, kind: tool, label: Shell}, {id: files, kind: tool, label: Files}]
  loops: [{id: turns, rows: [think, act], rounds: 60}]
  edges:
    - {from: agent, to: [shell, files]}
    - {from: shell, to: agent, back: true, label: Its output}
    - {from: files, to: agent, back: true, label: Its output}
    - {from: agent, to: end, label: When it answers with no tool call}
  ```

  So that every round has a way out, from every step some move must lead on to the end.
* `rounds: N` when the project bounds its rounds; else `label:` in the project's own terms
  for when they end.
* `repeats: <step>` is one step that repeats on its own: a part at a time (VideoLingo's translation, a chunk at a time), a try
  again (lychee's and Lighthouse's retries). Its words are drawn as a mark on that step's card,
  so the step can stay in its row beside others; it
  has no rows of its own and no move back. Say how many times (`rounds: N`, "Up to N
  times") or until what (`label:`); its label is drawn on the card, so it is short (36
  characters at most), and the rest goes in the step's `does`. Do not leave a repeat in a
  note or in `does` alone.
* `when:` is the step's rule in a sentence beginning "When"; the card shows "If ..." (or
  `when_tag`).
* `entry_points:` keys are entry point ids; any other entry point is drawn from the shared
  graph above. YAML anchors (`&name`, `*name`) save repeating shared rows and edges
  (godogen's manifest does).

Everything is checked when the manifest loads, and a mistake is a manifest error: an unknown
field, a duplicate id, a move to or from a step it does not have, a loop over rows it does
not have or that are not consecutive, a row in two loops, a loop over rows that also
repeats a step, a repeat of a step it does not have or of one step twice, a repeat's label
over 36 characters, a move back outside one loop or with no reason, a loop over rows with no
move back, forward moves that come back round, a step from which no move ever leads on to
the end, or an `entry_points` key that is not one of its entry points. Check it drew as you
meant with
`GET /api/catalog/<id>/graph` (`?entry_point=<id>`) or on its page. Godogen's
(`adapters/godogen_adapter/manifest.yaml`) is the worked example: one agent following
godogen's runtime, its build check and a look at the running game in rounds until it plays
right, then its export, with its own graph for each target whose build and delivery differ.

## Mirror

A pin only helps while its original is there. If an upstream repository is deleted or
force-pushed, or a release file or dated build is pruned, a fresh install of that version
would break for good. Haskap's mirror covers that. It is built locally and is not published yet.

* **Building it.** `scripts/build_mirror.py` plans by default (`--dry-run`). It reports
  what would be mirrored and its size, asking hosts for sizes without downloading anything.
  `--build --out DIR` writes the mirror to a folder outside the repository
  (`/var/tmp/haskap-mirror` by default), and `--only ID ...` limits a run to some entries.
  It never pushes anything. The folder holds:
  * `upstream-mirror.git`: one bare repository with each entry's (and each
    `system_upstream/` project's) exact pinned commit and its original history, fetched from upstream unchanged. Each pin has an annotated tag
    `<id>/<commit12>` whose message names the original repository, authors, licence and
    pinned tag, says the copy is unmodified and kept only so the pin stays installable,
    and claims no authorship.
  * `files/<sha256>`: the at-risk release files (GitHub release assets, dated builds,
    vendor downloads, Hugging Face files, TeX archive files, Ubuntu .debs), each under its
    sha256.
  * `manifest.json`: every item's name, sha256, size, original URL and licence, plus a
    per-item licence table.
* **Licences.** Every item is decided by its licence:
  * Permanent registries (PyPI, npm, crates.io, NuGet, conda-forge) are listed but not copied.
  * Anything whose terms forbid redistribution is recorded with the reason, in the manifest
    and in its entry's tag message, and nothing of it is copied. Today that is Claude
    Code, Chrome Headless Shell (Google's Chrome for Testing build) and Google Chrome.
  * Undecided items are held, with nothing copied. None is held today.
  * A copyleft item records where its corresponding source is. Where upstream publishes the
    source at a fixed address, it is mirrored beside the binary: Ubuntu source packages
    through their `.dsc`, and Blender's source archive.
  * A strong copyleft package an entry's Python lockfile installs from PyPI (listed, not
    copied) has its corresponding source mirrored with the pin, each archive by its sha256
    (`REGISTRY_SOURCES`): PyMuPDF (AGPL-3.0) and the MuPDF it is built from, for every
    version the catalog pins, and for PyMuPDF 2.0 also its wheel, the only published copy of
    its layout and 4llm code. pymupdf4llm and pymupdf-layout 2.0 are empty packages whose code
    is in PyMuPDF 2.0 (`EMPTY_PACKAGES`, each by its wheel's sha256). A lockfile that moves to
    a version whose source is not pinned there fails `tests/entries/test_mirror.py`.
* **Falling back to it.** Set the mirror with `HASKAP_MIRROR` (or `base:` in
  `config/mirror.yaml`). Its parts can also be set on their own with `HASKAP_MIRROR_FILES`
  and `HASKAP_MIRROR_GIT`, for a host that serves them apart. No mirror is set by default.
  * The installers always try the original first: the upstream fetch
    (`harness/entries/upstream.py`), release and data downloads (`harness/entries/install.py`),
    and Node, uv, npm packages and FFmpeg (`harness/runtime/toolchain_install.py`).
  * They ask the mirror only when the original cannot serve the pinned item: it is gone,
    returns a 404, the commit is not found, or the file is different.
  * The mirror's copy is checked against the same sha256, size or tree hash, so it can
    never substitute anything.
  * The installation's marker records which source served each item (`fetched_from`). A
    toolchain records it in `.haskap-fetched-from.json`.

## Open questions

* **Claude Code's sign-in in its sandbox.** On the Claude plan, Claude Code needs its own
  sign-in, so the folder holding it is in its sandbox, where commands it runs could read it.
  The sandbox can reach only Anthropic, and a code change is still checked for secrets
  before it can be approved. This is the same exposure as running Claude Code yourself.
* **OSV data is live: decided.** OSV-Scanner queries osv.dev at run time through its
  allow-list (api.osv.dev, api.deps.dev, repo.maven.apache.org). The scanner binary stays
  pinned.
* **Large upstream sources: decided.** The repository keeps only each entry's pin record
  (`catalog_upstream/<id>/.haskap-upstream.json`, and `system_upstream/<id>/` for Haskap's
  own), never the source. A project that is both a catalog entry and a part of Haskap itself
  (Homelab Diagram, which draws the map of your machines) has a record in each, at one commit. `scripts/upstream_restore.py` (`--system` for Haskap's own), or
  `harness entries install` for a single entry, fetches the source at the pinned commit
  (only the recorded paths, for a partial import). The source is accepted only when its
  tree hash equals the record's, so every copy anywhere is the one that was imported. If
  an upstream repository disappears, the source comes from Haskap's mirror once one is
  published and set (see "Mirror" above), checked by the same tree hash.
* A writing step done by an entry still has its step's model describe the commit afterwards
  (how every writing step reports today); that should come from the entry's own outcome.

