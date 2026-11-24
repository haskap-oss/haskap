# Catalog entries

A catalog entry is a popular open-source AI project that Haskap runs **unmodified**, through
an adapter written and tested ahead of time. The project does the work; Haskap gives it the
same controls as every other entry: a sandbox, your connections and limits, a check before
every command, checks on what it produced, your approval, and credit to the project.

`harness entries list` lists the 97 catalog entries in `adapters/index.yaml`; the table below
also names four of the six adapters kept but not listed. The other two are gastown, replaced on
the teams shelf by its successor Gas City (its polecats would be Codex's interactive terminal on
the ChatGPT plan), and ai-scientist-v3, which is not in `adapters/index.yaml`. The catalog puts each listed one on the shelf (and group) its
manifest names; within a group the cards are ordered by their GitHub stars, most first
(`config/entry-stars.json`), `adapters/index.yaml`'s order only where stars are not known.


| Entry | What it does | Licence | Listed |
|---|---|---|---|
| [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) v2.4.6 | A small coding agent: makes the change a task asks for | MIT | Yes |
| [OpenHands](https://github.com/OpenHands/software-agent-sdk) SDK v1.62.0 | OpenHands' coding agent (its SDK's default agent: terminal, file editor, task tracker): makes the change a task asks for; each command checked by its own PreToolUse hook | MIT | Yes |
| [goose](https://github.com/aaif-goose/goose) v1.59.1 | Block's open-source coding agent, headless with its developer tools: makes the change a task asks for; every program it starts checked at the kernel | Apache-2.0 | Yes (Linux x86-64 and arm64) |
| [pr-agent](https://github.com/The-PR-Agent/pr-agent) v0.50.0 | Review this change, describe it, suggest improvements to it, or answer a question about it: PR-Agent's review or description of the working copy's change (or a diff you give), written as files, never posted | MIT | Yes |
| [Codex CLI](https://github.com/openai/codex) 0.171.0 | OpenAI's coding agent, run as itself | Apache-2.0 | Yes |
| [Claude Code](https://github.com/anthropics/claude-code) 2.1.328 | Anthropic's coding agent, run as itself | Proprietary: pinned by its binary's hash, never copied | Yes |
| [OpenCode](https://github.com/anomalyco/opencode) v2.2.7 | An open-source coding agent for any provider, run as itself; also a host for skill packs | MIT | Yes |
| [Playwright Test](https://github.com/microsoft/playwright) v1.64.1 (tools pack) | Test my app in a browser: tests written and run headless against the app, with a report and screenshots | Apache-2.0 | Yes (Linux x86-64 and arm64) |
| [GPT Researcher](https://github.com/assafelovic/gpt-researcher) v3.7.0 | Researches a question on the web (through Haskap's search, each search recorded) and in the documents you give it, and writes a cited report; or answers it in a short paragraph with numbered citations (its `quick` way of working, which the Researcher agent uses) | Apache-2.0 | Yes |
| [PaperQA](https://github.com/Future-House/paper-qa) v2026.08.12 | Answers a question from your papers and the web pages one search finds (through Haskap, within your run's limits), citing the passages it used | Apache-2.0 | Yes |
| [gitleaks](https://github.com/gitleaks/gitleaks) v8.30.1 | Finds leaked secrets in the working copy; secrets redacted | MIT | Yes |
| [opengrep](https://github.com/opengrep/opengrep) v1.33.1 | Matches the code against a pinned set of security rules | LGPL-2.1-only, run unmodified | Yes |
| [OSV-Scanner](https://github.com/google/osv-scanner) v2.7.0 | Known vulnerabilities in dependencies, from osv.dev's live database | Apache-2.0 | Yes |
| [Syft](https://github.com/anchore/syft) v1.57.2 | The working copy's packages as a software bill of materials (SPDX JSON and CycloneDX JSON), read from its lockfiles and manifests; offline, update check off, no vulnerability lookup | Apache-2.0 | Yes |
| [Trivy](https://github.com/aquasecurity/trivy) v0.76.2 | Insecure settings in Dockerfiles, Kubernetes manifests, Helm, Terraform and CloudFormation: its built-in misconfiguration checks only, offline (no database or check update); a pin well after its March 2026 supply-chain compromise; can act as a check | Apache-2.0 | Yes |
| [lychee](https://github.com/lycheeverse/lychee) v0.24.2 | Broken links in the working copy's documents: between its own files, offline, or its web links too (public pages, within the run's web limit) | Apache-2.0 OR MIT | Yes |
| [ruff](https://github.com/astral-sh/ruff) 0.17.6 | Lint my Python: syntax errors, undefined names, unused imports and likely bugs (Ruff's defaults plus flake8-bugbear and Pylint's errors); can act as a check | MIT | Yes |
| [ShellCheck](https://github.com/koalaman/shellcheck) v0.11.0 | Lint my shell scripts: quoting, word splitting, portability and likely bugs; can act as a check | GPL-3.0-or-later, run unmodified | Yes |
| [typos](https://github.com/crate-ci/typos) v1.52.2 | Find misspellings in my code, docs and file names, from a dictionary of known ones; can act as a check | MIT OR Apache-2.0 | Yes |
| [Bandit](https://github.com/PyCQA/bandit) 1.9.4 | Check my Python for security mistakes: every Python file checked with all its plugins; can act as a check | Apache-2.0 | Yes |
| [GuardDog](https://github.com/DataDog/guarddog) v3.2.0 | Check my project's dependencies for malware: every dependency its dependency files name, downloaded from its registry, and each package the working copy holds, checked with its rules; can act as a check | Apache-2.0 | Yes |
| [mutmut](https://github.com/boxed/mutmut) 3.8.1 | How good are my tests? A mutation score and each mutant the tests miss, from the project's own tests run in a copy | BSD-3-Clause | Yes |
| [Pynguin](https://github.com/se2p/pynguin) 0.48.0 | Write unit tests for my Python, without a model or with the run's model assisting its search: pytest files for each module, added under tests/pynguin/ | MIT | Yes |
| [markdownlint-cli2](https://github.com/DavidAnson/markdownlint-cli2) v0.24.1 | Check my Markdown against markdownlint's rules; can act as a check | MIT (Node run unmodified) | Yes (Linux x86-64) |
| [Vale](https://github.com/vale-cli/vale) v3.27.0 | Check the writing in my docs: Vale's rules and the Microsoft style (or Google, write-good, proselint, Readability, alex); can act as a check | MIT (Microsoft style MIT) | Yes |
| [Docling](https://github.com/docling-project/docling) v2.150.1 | Reads your documents (PDF with its layout, tables and scanned pages, Word, PowerPoint, Excel, HTML, Markdown, CSV, AsciiDoc) and writes each as Markdown and structured JSON | MIT (its layout model Apache-2.0, TableFormer CDLA-Permissive-2.0, Tesseract Apache-2.0) | Yes |
| [PDFMathTranslate](https://github.com/PDFMathTranslate/PDFMathTranslate) v1.9.11 | Translates a PDF into another language, keeping its layout, formulas and figures | AGPL-3.0 (copyleft; run unmodified, source kept beside it) | Yes |
| [D2](https://github.com/d2lang/d2) v0.9.0 | Draws diagrams written in D2 as SVG and PNG, with D2's icon library | MPL-2.0 | Yes |
| [Mermaid](https://github.com/mermaid-js/mermaid-cli) (mermaid-cli 12.2.0) | Draws diagrams written in Mermaid as SVG, PNG and PDF | MIT (Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64 and arm64) |
| [Graphviz](https://gitlab.com/graphviz/graphviz) 16.1.1 | Draws graphs written in DOT as SVG, PNG and PDF, with every Graphviz layout | EPL-2.0 (GTS LGPL-2.0-or-later) | Yes (Linux x86-64; built for Ubuntu 26.04) |
| [Spec Kit](https://github.com/github/spec-kit) v1.4.0 | Sets up your project for spec-driven development: templates, scripts and /speckit commands for Claude Code, Codex or OpenCode | MIT | Yes |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) v0.7.1 | Analyses a stock with a team of analyst agents and rates it (research and testing, not financial advice; places no orders) | Apache-2.0 | No: kept, not listed (finance is not Haskap's) |
| [zipline-reloaded](https://github.com/stefan-jansen/zipline-reloaded) 3.2.1 | Backtest my trading strategy on my price data: your zipline algorithm on your daily CSV files, offline, with its return, Sharpe and Sortino ratios, drawdown, every trade and a chart (research and testing, not financial advice; places no orders) | Apache-2.0 (its dependencies BSD, MIT, Apache-2.0 and PSF) | No: kept, not listed (finance is not Haskap's) |
| [Bernstein](https://github.com/sipyourdrink-ltd/bernstein) v3.24.1 | Builders compete: several agents attempt the task in separate worktrees; the best attempt on the tests, then a review, is kept | Apache-2.0 | Yes |
| [Gas City](https://github.com/gastownhall/gascity) v1.5.1 | Builders collaborate, Gas Town's successor: its Mayor files the task as beads, polecats work on them at once in their own worktrees, and its Refinery merges each into one change | MIT (beads MIT; Dolt Apache-2.0; tmux, jq and lsof Ubuntu packages, unmodified) | Yes |
| [crewAI](https://github.com/crewAIInc/crewAI) 1.15.45 | Put a crew of agents on my task: a researcher, a reporting analyst and an editor who hand their work to each other (in order, or under crewAI's own manager, with its planner and memory on request) write a sourced text from the web through Haskap and your documents; or your own crewAI crew or flow runs from a copy of the working copy | MIT | Yes (Linux x86-64 and arm64, macOS on Apple silicon) |
| [godogen](https://github.com/htdt/godogen) 40542b6 (2026-10-16) | Turns a game idea into a playable game on Claude Code or Codex: Godot 4.7.2 (GDScript, exported for the web, or C#), Bevy, three.js or Babylon.js, each on a pinned toolchain | MIT (Godot, .NET, Node.js MIT; Rust MIT or Apache-2.0) | Yes |
| [Blender MCP](https://github.com/ahujasid/mcp-for-blender) 8f40787 (2.2.9) | Makes 3D models and scenes in a real Blender 5.2.4 on a virtual display; .glb, .blend and a preview | MIT (Blender GPL-2.0-or-later, run unmodified) | Yes |
| [Kokoro TTS](https://github.com/thewh1teagle/kokoro-onnx) (kokoro-onnx 0.6.1) | Read this aloud; give my characters voices | MIT; Kokoro-82M weights Apache-2.0 | Yes |
| [VideoLingo](https://github.com/Huanshere/VideoLingo) v3.2.0 | Subtitle, translate and dub a video: its speech recognised on this computer (Qwen3-ASR 0.6B), translated by the run's model in several steps, cut into timed subtitles burned into the video, and dubbed by Kokoro TTS on this computer | Apache-2.0 (Qwen3-ASR Apache-2.0; spaCy's pipelines MIT, GPL-3.0, LGPL-LR and CC BY-SA; its FFmpeg build GPL-3.0) | Yes (Linux x86-64) |
| [Ralph Orchestrator](https://github.com/mikeyobrien/ralph-orchestrator) v2.12.0 | Review this change: two reviewers review it independently (correctness; safety), then a coordinator weighs their verdicts into a report and a verdict (accept, revise or reject, with findings). Build in milestones: its own code-assist hats plan a task queue, build each milestone test-first, review each with a fresh-eyes critic and check the whole request | MIT | Yes |
| [Godot AI](https://github.com/hi-godot/godot-ai) v4.4.1 (skill pack) | Build Godot scenes in a live Godot 4.7.2 editor: scenes, nodes, scripts, materials, UI, animation, screenshots | MIT (Godot MIT) | Yes |
| [text-to-cad](https://github.com/earthtojake/text-to-cad) v0.11.10 (skill pack) | Design a part: a parametric build123d model built in its own CAD server, checked for machining, sheet metal, molding or printing when asked, exported as STEP, GLB and STL with a rendered view | MIT (build123d and OCP Apache-2.0, OpenCASCADE LGPL-2.1 with its exception) | Yes |
| [ppt-master](https://github.com/hugohe3/ppt-master) v6.9.0 (skill pack) | Make a slide deck: a native, editable PowerPoint deck designed slide by slide as SVG and turned into PowerPoint shapes, text, charts and tables by its own scripts; each slide shown on the run page | MIT | Yes |
| [claude-seo](https://github.com/AgriciDaniel/claude-seo) v2.6.1 (skill pack, 10 skills) | Review a page's SEO: the page read through Haskap's fetch, claude-seo's own 47 on-page checks and HTML parser run on it, a report with evidence and what was not checked | MIT | Yes |
| [auto-editor](https://github.com/WyattBlue/auto-editor) 31.9.0 | Cut the silence out of a video: cuts the parts quieter than a threshold (or without motion), keeping some padding, and writes the edited MP4; no model | Unlicense (its builds link FFmpeg with x264 and x265, GPL, run unmodified) | Yes (Linux x86-64 and arm64) |
| [AIDE](https://github.com/WecoAI/aideml) v0.2.2 | Build a model for my data: drafts, runs, debugs and improves solution scripts, keeps the best with its journal and report | MIT | Yes |
| [browser-use](https://github.com/browser-use/browser-use) 1.0.5 | Do this on a website for me: its model does the task in a real, headless browser by writing Python against the browser's DevTools Protocol, and answers with what it found or did; every page it opens is checked, counted and recorded, and a login, payment or purchase waits for your approval | MIT (Chrome Headless Shell run unmodified) | Yes (Linux x86-64) |
| [BambooAI](https://github.com/pgalko/BambooAI) v2.7.4 | Make figures from my data: answers a question about your data in a report whose numbers its own replay reproduces, with the figures the answer needs (PNG and the Plotly figure); searches through Haskap within your run's limits | MIT | Yes |
| [ShinkaEvolve](https://github.com/SakanaAI/ShinkaEvolve) v0.0.8 | Improve a measured result: evolves your program against your evaluator, keeps the best and its score (which Haskap measures again with your evaluator) | Apache-2.0 | Yes |
| [promptfoo](https://github.com/promptfoo/promptfoo) 0.125.1 | Refine against a rubric: grades results against your rubric with the run's model, or runs your promptfooconfig.yaml; can act as a check | MIT | Yes (Linux x86-64) |
| [axe-core](https://github.com/dequelabs/axe-core) v4.14.0 | Check how my pages work for everyone: accessibility violations of each page, offline; can act as a check | MPL-2.0 (Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64) |
| [Lighthouse CI](https://github.com/GoogleChrome/lighthouse-ci) v0.16.1 | Check how my site performs and looks: Lighthouse's scores for each page, asserted against its recommended preset, offline; can act as a check | Apache-2.0 (Lighthouse 13.6.0 Apache-2.0) | Yes (Linux x86-64) |
| [DuckDB](https://github.com/duckdb/duckdb) v2.0.0 | Ask my data with SQL: your SQL over the CSV, Parquet, JSON, Excel, SQLite, Avro, Delta, Iceberg, Lance, Vortex and spatial files you give it, the answer as result.csv; no model, offline | MIT | Yes (Linux x86-64 and arm64) |
| [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) v17.14.1 | Make a scanned PDF searchable: a text layer added with Tesseract 5.5.0 (English by default, 16 more languages on request), and the text on its own; no model, offline | MPL-2.0 (Tesseract Apache-2.0, Leptonica BSD-2-Clause, fpdf2 and img2pdf LGPL-3.0) | Yes (Linux x86-64) |
| [Pandoc](https://github.com/jgm/pandoc) 3.14 | Turn my Markdown into a Word, web or e-book document: the working copy's Markdown (or a file the task names) as .docx, one standalone .html page or .epub; in pandoc's own sandbox mode (nothing fetched, no filter run), no PDF, no model | GPL-2.0-or-later, run unmodified | Yes |
| [Excalidraw](https://github.com/excalidraw/cli) d1e716f (Excalidraw CLI 0.3.0, skill pack) | Draw an editable diagram: written as Mermaid, turned into an editable .excalidraw scene by Excalidraw's own CLI and rendered as SVG and PNG, offline | MIT (Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64) |
| [MLT](https://github.com/mltframework/mlt) v7.42.0 (skill pack) | Edit my footage on a timeline: the edit written as an MLT XML project (tracks, cuts, transitions, filters, titles, audio mixing) and rendered to MP4 by MLT's `melt` on the MLT project's own image (by digest), offline | LGPL-2.1 (its image: FFmpeg, frei0r, Rubber Band and its audio plugins GPL, Qt 6 LGPL-3.0, run unmodified) | Yes (Linux x86-64, on this computer) |
| [Penpot](https://github.com/penpot/penpot) 2.19.2 (skill pack) | Design a screen, post or flyer: each design built on a board in a real Penpot of its own, through Penpot's own MCP server, then every board exported by Penpot as PNG, SVG and PDF, with a .penpot file to keep editing; Penpot runs from its official images (by digest) on a private network for the run, offline | MPL-2.0, run unmodified (its images: PostgreSQL License, Valkey BSD-3-Clause, Node, nginx, OpenJDK and Chromium under their own free licences) | Yes (Linux x86-64, on this computer) |
| [Motion Canvas](https://github.com/motion-canvas/motion-canvas) v3.17.2 (skill pack) | Animate a video in code: the animation written as a Motion Canvas project in TypeScript (shapes, text, code, LaTeX, media, tweens) and rendered to MP4 by Motion Canvas's own editor in the pinned Chrome | MIT (its FFmpeg build GPL-3.0; Chrome Headless Shell and Node run unmodified) | Yes (Linux x86-64) |
| [HyperFrames](https://github.com/heygen-com/hyperframes) v0.9.85 (skill pack) | Make a video from HTML: the video written as an HTML composition (scenes, text, media and sound on a timeline, animated with CSS and GSAP), checked and rendered to MP4 by HyperFrames's own CLI in the pinned Chrome and FFmpeg | Apache-2.0 (Chrome Headless Shell and Node run unmodified; FFmpeg GPL-3.0-or-later) | Yes (Linux x86-64) |
| [VHS](https://github.com/charmbracelet/vhs) v0.12.1 (skill pack) | Record a terminal demo: a tape written for the demo (what to type, the waits, the terminal's size, font and theme) and recorded by VHS in a real terminal as a GIF and an MP4, with stills, offline | MIT (ttyd MIT; its FFmpeg build GPL-3.0; Chrome Headless Shell run unmodified) | Yes (Linux x86-64) |
| [UI/UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) v2.15.0 (skill pack, part) | Make my app look professional: its design rules and its offline search of styles, palettes, font pairings and UX guidelines | MIT | Yes |
| [Impeccable](https://github.com/pbakaus/impeccable) skill-v4.10.0 (skill pack, part) | Design or polish my app's interface: its design director's playbooks (shape, critique, audit, polish, bolder, quieter, typography, layout, colour, motion, UX copy, responsive, hardening) and its craft floor, with its whole engine (installed from its release, pinned by sha256): live mode, variants, its detector, screenshots, saved reports, direction roll, image generation and the comp-led build. Risk: High (it reaches Impeccable's service, Google Fonts and public pages) | Apache-2.0 (its engine Apache-2.0; Chrome Headless Shell BSD-3-Clause) | Yes |
| [Marketing Skills](https://github.com/coreyhaines31/marketingskills) v2.14.12 (skill pack) | Write marketing copy; fix my landing page; research competitors and growth (53 skills, web research through Haskap) | MIT | Yes |
| [Scientific Skills](https://github.com/K-Dense-AI/scientific-agent-skills) 2d2065f (skill pack, its account-free part) | 155 scientific skills: writing and review, public databases, and scientific Python (single-cell, chemistry, materials, astronomy, quantum, statistics, machine learning on the CPU) | MIT | Yes (Linux x86-64) |
| [Scientific Writer](https://github.com/K-Dense-AI/claude-scientific-writer) v2.9.1 (skill pack, its account-free part) | Write a paper, a grant proposal or a literature review, with LaTeX posters and slides, citation lookups, document conversion and clinical writing (18 skills) | MIT (TinyTeX: TeX Live's free licences) | Yes (Linux x86-64) |
| [Academic Research Skills](https://github.com/Imbad0202/academic-research-skills) v3.24.3 (skill pack) | Research, write and review an academic paper: its research team, paper team and five-reviewer panel, the whole pipeline with a checkpoint at each stage and integrity checks before and after review, and screening for a systematic review (5 skills; on Claude Code also its plugin agents and hooks) | CC BY-NC 4.0 · non-free (free for non-commercial use only; kept in `nonfree_upstream/`) | Yes |
| [Legal (Knowledge Work)](https://github.com/anthropics/knowledge-work-plugins) e91a134 (skill pack, part) | Review a contract or an NDA: playbook review, NDA triage, legal risk, compliance checks, legal responses and briefs, vendor checks (7 skills; not legal advice) | Apache-2.0 | No: kept, not listed (finance is not Haskap's) |
| [Finance (Knowledge Work)](https://github.com/anthropics/knowledge-work-plugins) e91a134 (skill pack, part) | Close the books: journal entries, reconciliations, variance analysis, financial statements, close management, audit support, SOX testing (8 skills) | Apache-2.0 | No: kept, not listed (finance is not Haskap's) |
| [Plan Critique](https://github.com/mohitagw15856/pm-claude-skills) v84.0.0 (skill pack, part) | Red-team my plan: hostile expert personas and a ranked list of risks and fixes, and an audit of its assumptions; also Critics in Haskap's group chat | MIT | Yes |
| [Explain Simply](https://github.com/mohitagw15856/pm-claude-skills) v84.0.0 (skill pack, part) | Explain this in plain words: the gist in one sentence, a plain version with an everyday comparison, why it matters to you, and where the simple version cuts a corner; also the Explainer in Haskap's group chat and a run's "Explain this" | MIT | Yes |
| [Game Dev Skills](https://github.com/gamedev-skills/awesome-gamedev-agent-skills) c6ca6c4 (skill pack) | Design my game: genres, game docs, game jams, Phaser, three.js | Apache-2.0 | Yes |
| [Claude Code Game Studios](https://github.com/Donchitos/Claude-Code-Game-Studios) v1.3.0 (skill pack, part) | Make me a game I can play, then grow it: a brief and a playable browser game it plays and pictures first, or its studio of 49 agents (on every host) and 73 skills | MIT | Yes |
| [Premortem](https://github.com/PabloNAX/premortem-skill) c43a394 (skill pack) | Is this a good plan? A pre-mortem critique | MIT | Yes |
| [Frontend Slides](https://github.com/zarazhangrui/frontend-slides) 9906a34 (skill pack) | Make a slide deck | MIT | Yes |
| [Superpowers](https://github.com/obra/superpowers) v7.0.2 (skill pack, part) | Plan, test first, debug systematically, verify before calling it done | MIT | Yes |
| [Matt Pocock Skills](https://github.com/mattpocock/skills) v1.3.2 (skill pack) | Sharpen my plan, then build it test-first: the 27 skills its plugin ships (an interview about the plan, specs and tickets as files, test-first building, bug diagnosis, two-axis review), each flow its own entry point | MIT | Yes |
| [Agent Skills by Addy Osmani](https://github.com/addyosmani/agent-skills) 0.6.18 (skill pack) | Build a change with a senior engineer's discipline: its 26 skills and 5 specialist agents on every host, from the specification to a go or no-go for shipping | MIT | Yes |
| [Anthropic Skills](https://github.com/anthropics/skills) e4bb5d9 (skill pack, part) | Design a page or a poster; write an internal update; work with Word, PowerPoint, Excel and PDF files: its 18 skills (frontend-design, canvas-design (PDF or PNG, on its own Python with Pillow and reportlab), algorithmic-art, theme-factory, internal-comms, docx, pptx, xlsx, pdf and the rest), with the LibreOffice, pandoc and Node packages they need pinned | Apache-2.0 (each skill's own LICENSE.txt) | Yes |
| [PM Skills](https://github.com/phuryn/pm-skills) v2.3.0 (skill pack, part) | Write a PRD; plan my product: 69 product management skills (discovery, strategy, PRDs and stories, OKRs, research, analytics, go-to-market). Its live polls and live Q&A prepare the poll for you to run on the author's hosted service (AskOne); the run does not run it there | MIT | Yes |
| [Knowledge Work Data](https://github.com/anthropics/knowledge-work-plugins) 0e0fcac (skill pack, part) | Analyse my data and chart it: all 10 data skills on the files in your project, with its own Python (pandas, scipy, statsmodels, matplotlib, seaborn, plotly, DuckDB); no connector given | Apache-2.0 | Yes |
| [Cloud and DevOps Skills](https://github.com/wshobson/agents) 4220308 (skill pack) | Write my Kubernetes, Terraform or CI setup: all 185 skills of its plugins (cloud, Kubernetes, CI/CD, observability and incident response, and its other plugins' guides), written in your project, never applied to a cloud or cluster | MIT | Yes |
| [Trail of Bits Skills](https://github.com/trailofbits/skills) 149d7b2 (skill pack) | Review my code's security: all 97 of its skills (differential review, false-positive check, sharp edges, variant analysis, property-based testing, CVSS, triage and the rest), with the tools they run | CC BY-SA 4.0 (free, copyleft; run unmodified) | Yes |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent) v0.23.3 | Nous Research's general agent: works in its terminal, files, a browser and the web, delegates to sub-agents, and keeps memories and skills from run to run | MIT | Yes |
| [Codex Security](https://github.com/openai/codex-security) npm-v0.8.3 | Scan my code for vulnerabilities: each finding validated with a model, reported as SARIF with severity and evidence | Apache-2.0 | Yes |
| [OWASP ZAP](https://github.com/zaproxy/zaproxy) v2.17.0 | Check my web app for vulnerabilities: ZAP's passive baseline scan (missing security headers, insecure cookies, information leaks), no active attacks | Apache-2.0 | Yes |
| [Strix](https://github.com/usestrix/strix) v1.7.1 | Test my app for security vulnerabilities: an AI penetration tester that runs tools against the target and reports each finding with evidence | Apache-2.0 | Yes |
| [REA](https://github.com/morluto/rea) rea-agents-6.9.0 (skill pack) | Reverse-engineer this binary or app: REA's analysis tools over MCP for native binaries, .NET assemblies, Android APKs, Electron apps, firmware and packet captures, in the sandbox only | MIT | Yes |
| [Strudel](https://codeberg.org/uzu/strudel.git) @strudel/repl@1.3.0 (skill pack) | Make music with code: a Strudel pattern rendered to an audio file | AGPL-3.0-or-later (run unmodified) | Yes |
| [Slidev](https://github.com/slidevjs/slidev) v53.1.0 (skill pack) | Make developer slides: a Slidev Markdown deck exported to PDF and PowerPoint and built as a web app | MIT | Yes |
| [Marp](https://github.com/marp-team/marp-cli) v4.5.1 (skill pack) | Make slides from Markdown: an HTML deck, a PDF and a PowerPoint file from Marp's Markdown | MIT | Yes |
| [Typst](https://github.com/typst/typst) v0.15.1 (skill pack) | Typeset a poster, report or CV: Typst markup compiled to PDF (or PNG or SVG pages) | Apache-2.0 | Yes |
| [CodeQL](https://github.com/github/codeql-cli-binaries) v2.27.5 (skill pack) | Find security bugs with CodeQL: a CodeQL database of the working copy, its security queries, each finding traced from source to sink | GitHub CodeQL Terms · non-free | Yes |
| [Android Skills](https://github.com/android/skills) v1.0.24 (skill pack) | Build apps for Android: Google's own agent skills (41 of 42), run by Claude Code, Codex or OpenCode; needs Google's Android SDK (below) and your acceptance of its licence | Apache-2.0 · needs Android SDK | Yes |
| [Android SDK](https://dl.google.com/android/repository/repository2-3.xml) 2019-01-16 (vendor program) | Google's command-line tools, platform-tools, build-tools, platforms, NDK and CMake, with JDK 17: what Android Skills needs (and Game Dev Skills' Android export uses); no card of its own since 2026-11 | Android SDK License · non-free | No (a requirement) || [What-If Oracle](https://github.com/K-Dense-AI/scientific-agent-skills) 2d2065f (skill pack, part) | Stress-test a research plan with scenarios | CC BY-NC-SA 4.0 · non-free | Yes |
| [DeepSpot-M](https://github.com/K-Dense-AI/scientific-agent-skills) 2d2065f (skill pack, part) | Predict spatial gene expression from H&E slides | PolyForm Noncommercial 1.0.0 · non-free | Yes |
| [Rowan](https://github.com/K-Dense-AI/scientific-agent-skills) 2d2065f (skill pack, part) | Run computational chemistry on Rowan | Rowan Terms · non-free | Yes |

## What every entry gets

The controls are the same for every entry. An adapter only decides *how* it delivers each
one; a manifest that does not say how is refused, so no entry can be listed with a control
missing.

| Control | How it is delivered today |
|---|---|
| Sandbox | Its own bubblewrap jail with no network of its own: it reads only its installation, its pinned source, its adapter and the run's places, and writes only the run's places. Your home folder is empty inside. No process in it, and nothing else Haskap starts for it (its X server, its browser, the agent on a machine), can write a core dump, which would hold its memory and tokens. |
| A container, a display, a GPU (when its manifest needs them) | A container entry runs on its pinned image (by sha256 digest, every layer checked; zstd layers decoded by Haskap's own pinned library, never the system's `zstd`) as the root of the same jail, thrown away after the run, and held to a memory limit (going over it ends the entry). A display is an Xvfb of its own, in a jail with no network, reachable only from the entry's jail, stopped when it ends. The GPU's device nodes are passed in when it is asked for; a required GPU that is missing refuses the entry. An entry that starts containers of its own reaches a Haskap-served Docker-compatible socket: each container it starts is itself one of these sandboxes (a pinned image only, no network but the run's one way out, every command checked, a memory limit, torn down after the run). A skill pack's programs that run on its pinned images (MLT's `melt`) go through the same engine, each container with no network at all and seeing only its host's own writable places in the run, behind the host's own hidden and read-only folders. A skill pack whose host drives a server of its own (Penpot) gets a service stack: each of the server's programs in a container of its own pinned image, all on a private network of loopback alone that reaches nowhere, held together to one memory limit and torn down after the run; its host reaches only the server's MCP endpoint, through Haskap's gate outside the host's sandbox. |
| A browser (when its manifest needs one) | The pinned Chrome Headless Shell in a jail of its own (held to 3 GB of memory and 512 processes), which the entry reaches only through Haskap's browser relay on the browser's control channel. Every page the browser opens is checked against the same public-address rules as Haskap's fetch, counted against the run's page-visit limit (`harness host run` with `--max-pages N`, 20 by default; the run stops at the next one) and recorded with its URL, time and status, shown on the run page. A login, a payment or a purchase stops the run for your approval, every time, whatever your approval mode. The browser's network is only its own way out (public addresses, ports 80 and 443), and its downloads land only in the run's folder, recorded with their sha256. |
| Hosts of its own | An entry that must reach a service (a vulnerability database, a package registry) names those hosts. It reaches exactly them, on port 443, through the same single way out as the model proxy; every other target is refused and recorded on the run. Model providers' hosts can never be named. |
| Your connections and limits | Its only way out is one Haskap opens for the run. Usually that is Haskap's model proxy: the entry holds a grant token, never a provider key or plan token, and every request is admitted and charged against the run's limits like any agent's. For a plan's own client on its own sign-in, it is an allow-list gate to that plan's hosts, with the run's request bound as its turn limit and its usage taken from what it reports. Grants expire unless kept alive and are revoked when the entry ends. Each revocation is in the run's records, with what the grant was for, how many requests it carried and why it ended. Tools a provider would run itself (its web search, code execution) are refused unless the entry is allowed them. |
| Web search | None, unless its manifest says it needs it (the host agents do: Claude Code, Codex and OpenCode are given Haskap's search and page reading as their web tools; `harness host run --no-search` turns both off for a run). Then every search goes through Haskap, on a grant of its own through the same single way out. There is no search limit: some workflows need search, and a per-run cap does not fit them (only a run started with `harness host run` and `--max-searches N` has one). Haskap's search service runs each search as one short turn of a connected plan's own client with its web search (the run's own plan, else a saved fallback, else a connected plan that can search). When no plan can, and Paid web search is on, it sends the search with one of your API keys, held to the run's spending limit ([research.md](research.md#paid-search)). No entry is given a search key. An entry whose manifest allows it may instead ask the provider to search (OpenAI's and Anthropic's `web_search` tools, on an API key): each request may start at most 5 searches, so its cost can be reserved under the run's spending limit, and they are counted from the answer. Each search is recorded in the run's `searches.jsonl` with its query and every result's link, and shown on the run page. It can also have Haskap open a result's page, within the run's fetch limit and never at a private or local address; each page's text is saved with the run. |
| A check before every command | Haskap's safety check sees every shell command before it runs, through the entry's own hooks or the command layer it is configured to use. An entry with neither is checked at the kernel: every program it starts is checked before it runs, and a refused one fails with "Operation not permitted". A download fed straight to a shell or interpreter (`curl … | sh`, `bash <(curl …)`) is always refused, with no model asked and no approval offered: download the file, then run it as its own command, which is checked on its own. Any other risky form (running a file downloaded this run, an install from a path or URL, a host not seen before) is decided by a small model on the run's own connection, asked through Haskap's proxy, on the run's budget, and recorded with the run's requests. If no model can answer, or its answer cannot be read, the command is refused. A refused command never runs, and the entry is told why. Every decision is in the run's `risk-checks.jsonl`, with the model that made it, and every program any entry starts is recorded in its `execve-audit.jsonl`. |
| Checks on results | The same small set of general checks for every entry. A code change is a candidate like a builder's (tests, regression check, secrets and dependencies, a review by another model family, the final decision). Every other result: the file is what it says it is; a reviewer from another model family reads it (the text, a PDF's text, pictures where its model takes them, otherwise each file's facts) with the task and the kill criteria, and gives an evidence-backed verdict, or the result fails; each quotation in a report must be in the source it cites; a result that claims a number is measured again with your own evaluator. If no model of another family is connected, the result (a code change too) is marked not reviewed and your approval says so; an unreviewed code change is applied only when you approve it yourself. Anything specialist (links, secrets, security, dependencies) is a catalog entry run as a check. |
| Pause, resume and stop | Stop ends the whole jail. A run pauses between steps, and inside a running entry too: the way out is held first (its grant at the proxy and every gate stop admitting new requests, which wait unsent rather than being refused), then the whole jail's process tree is stopped, so nothing new reaches a model while it is paused; resuming lets both go on. For an orchestrator (Gas Town, a two-connection reviewer), every child (each polecat, tmux, the Dolt server, each agent's own jail) stops and continues together. A pause is capped (one hour by default) and its length is recorded; past the cap the entry is stopped. A resumed run takes a finished entry run up from its records instead of running it again. |
| Approval | Your approval mode, chosen from the chip by the send button, decides: ask every time (the default), approve when Haskap's checks pass, or full auto. Real-world actions (Very high risk) always ask. A project with a GitHub origin is never approved or published for you: publishing to GitHub (push, pull request, ready for review, merge) is each time your own step on the run page. |
| Credit | The run's graph shows the project, a link to its repository, the exact pinned version and its licence, with its area when it is not main ("CC BY-NC 4.0 · non-free", "MIT · needs Claude Code"). |

Everything is pinned and nothing updates itself, not even from upstream: a new version of an
entry arrives only in a new Haskap release, after its adapter is tested again.

### When a model declines a step

Some models decline some work under their own safety rules (a reverse-engineering entry on
Claude, for example). Haskap sees it in the step's own record: the provider's refusal stop
reason or policy code on a model request, or a final answer that only says "I can't help with
that" and made nothing. It says so at once in the run's Chat ("Claude declined this step (its
safety rules). Moving it to GPT-6.1-Sol on your ChatGPT plan.") and runs that one step again,
with exactly the same task, on a connected provider of another model family (the run's second
connection and named reviewers first, then each connected plan). The next steps go back to the
model you chose, and a step visited again asks its own model first. A step is moved once; with
no other family connected, or declined again after its move, it stops and says what you can do.
Each move is in Activity, in the run's `host/refusals.json` and in its audit log
(`host_step_moved`: step, from-model, to-model, reason). Haskap never adds words meant to get a
model past its own safety rules: only the provider changes. When planning, the Task Planner
tells you when a planned entry was declined by the planned model's family before.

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
  own area. Today eight listed entries are non-free: Claude Code (proprietary), Academic
  Research Skills (CC BY-NC 4.0), What-If Oracle (CC BY-NC-SA 4.0), DeepSpot-M (PolyForm
  Noncommercial 1.0.0), and Rowan and CodeQL (each under its vendor's own
  terms). Unity was removed on 2026-11-24: Unity's Terms of Service (16 November 2026, 17.2 (ff))
  allow AI agents to use the editor only through Unity's own CLI or a tool Unity has authorised,
  so Haskap has no Unity entry; what was saved with it says it is not in the catalog. One is in contrib: Android Skills (Apache-2.0), every run of which needs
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
| AIDE | Not yet run live (OpenAI models given a Haskap name) | Not yet run live | Yes, re-hosted | Yes, re-hosted (its OpenAI models under a Haskap name) | Re-hosted; not yet run live | Not yet run live |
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
ChatGPT plan (GPT-6 Luna) with `scripts/live_entry.py`, but Gas Town (its exception), and every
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

* **Claude Code on the Claude plan, on a machine** (and Bernstein and Ralph Orchestrator,
  whose Claude Code agents use the plan the same way): Claude Code's own sign-in
  never leaves this computer. The plan's rules let only that program on this computer hold
  it. Use the Claude plan here, or another connection on a machine. A skill pack on
  the Claude plan on a machine runs on Codex, re-hosted.

Some refusals are not a cell, and each is declared and shown on the entry page too:

* **A second connection:** Ralph's "Build in milestones" takes one (its own code-assist hats
  all use one backend), and on a machine an orchestrator takes one (with two, its
  agents each need a jail of their own, given only on this computer so far).
* **Platforms:** promptfoo runs only on Linux x86-64 (its pinned Node, libsql and esbuild are
  Linux x86-64 builds), as do the release entries built for it alone. axe-core and Lighthouse CI
  pin Linux arm64 builds of their Node and Chrome Headless Shell too. On another computer the matrix says so.

What this computer lacks is never counted as an adapter's gap: no machine set up here,
no Xvfb, a kernel without seccomp user notification. The matrix names it, and
`support.adapter_refusal` leaves it out.

An entry's sandbox needs are checked on this computer too: for example, `harness entries
list` says that a display needs Xvfb and how to install it. `harness entries install`
installs what can be installed: the entry's pinned image and the pinned Xvfb. An entry that
calls no model works on every connection.

There are three ways an entry runs on a plan. Each is checked against that plan's rules in
[providers-policy.md](providers-policy.md#catalog-entries-on-a-plan).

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
  shared hook, told its shell tool is `terminal`). Its browser tool is not offered.
* **goose:** its own release build, headless (`goose run`), with only its developer tools.
  It runs commands with no hook of its own, so every program it starts is checked at the
  kernel (execve-audit). It is started as itself, so a task that names a command is never
  checked as one.
* **pr-agent:** its plain-diff mode on the working copy's change (read with git settings that
  run nothing of the repository's own) or on a diff you give. It runs no command and posts
  nothing: its review or description is written as files, and Haskap publishes when you ask.

## A local model

Settings → Models → **Local model** works one of two ways:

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

Every entry runs on a machine (Settings → Machines, [docs/machines.md](machines.md)) with the
same controls as here, in an Incus instance of its own there that has no network device. Its
pinned installation is shipped into the instance, spooled on disk, and kept by digest: the
instance checks each archive's sha256 and each tree's digest before use, and again on every run.
It runs in the same jail, built by the same code, with its jail's root read-only where it is
here, and its model requests, its own hosts' way out and its safety checks come back here
through Incus proxy devices and an SSH reverse tunnel, so the machine never holds a key or plan
token. The kernel-level exec check runs there and asks the same safety check. What it wrote is
pulled back with Incus's file pull, checked against the fingerprints the instance gave, and its
outputs are checked here.

What only some entries need is given there too:

* **A virtual display:** an Xvfb of its own in the instance, in a jail with no network,
  reachable only through its socket bound into the entry's jail, stopped when it ends. Blender
  MCP, godogen, Godot AI and text-to-cad use it.
* **A memory and process limit** (Gas Town's 8 GB and 512 tasks, a container entry's): the
  instance's own limits.
* **The GPU:** an Incus GPU device, when the machine has one.
* **A browser** (browser-use): it stays on this computer with its relay and its way out, and
  the entry's jail there reaches the relay through the tunnel home, so every page is checked,
  counted and recorded here.

Not given on a machine yet: a container root, a container engine and a service stack (Strix,
ZAP, MLT and Penpot, which run only on this computer), and Claude Code's own
Claude-plan sign-in, which never leaves this computer (see the exceptions above). Tested
against this computer as the machine (`tests/entries/test_remote_entry.py`, which also runs
the whole Incus path through a stand-in Incus client, and `tests/entries/test_remote_entries.py`,
which runs the real gitleaks, opengrep, lychee, D2, Graphviz, Mermaid, Docling, Spec Kit,
zipline-reloaded, axe-core and Lighthouse CI there).

## Research entries and web search


* **GPT Researcher** searches the web through Haskap's search service, its documented
  retriever plugin setting pointed at it. Each search is recorded with its query and result
  links; there is no search limit. Its plugin then has Haskap open
  each result's page, so it reads the full page (once the run's fetches are used up, or for a
  page that cannot be opened, it gets the search's own title and snippet instead). A search
  that fails gives it no results, and it writes the report from what it has. With documents
  given too it researches both (`hybrid`); with no search connection it reads only your
  documents, through the plugin that searches nothing. It ranks passages by keyword instead
  of embeddings. It reads PDF, text and HTML; its other formats need a library published
  only as source. It asks MCP servers you give it too (the `mcp` input, or an ```` ```mcp ````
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
* **PaperQA** uses its local sparse keyword embedding and looks up no paper details online.
  On the ChatGPT plan, use a model that follows its agent's steps: GPT-6.1 Sol answered from
  the given document; GPT-6 Luna answered from the web pages and marked it unsure.
  It reads PDF, text, Markdown and HTML. It runs as its project's own release wheels of the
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
page is refused. Each page counts against the run's fetch limit (`harness host run
--max-fetches N`, 10 by default); a refused one is given back. Its text is saved in the run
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
  the questions). **Install it** starts the same install as the Catalog's, and the plan card's
  step shows its progress ("Installing Godogen… 40%"); Start run waits until it is installed,
  and starting it before then is refused with that reason. **Plan with what's installed** has
  Haskap plan again with entries that are installed. An entry whose install is already under
  way needs no question.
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
sizes, and an image's size is known only once it is pulled). On 20 November 2026, 80 of the
91 entries were measured (about 84 GB in all). Run the script again after installing the
others, or after a pin changes.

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
./setup.sh install entry:<entry>   # the same, after checking there is room
./setup.sh install entries:all     # every entry not installed yet
```

**Docling calls no hosted model.** It reads PDFs through its standard pipeline with its
own small task models, pinned and run offline on the CPU: its layout model
(docling-layout-heron, Apache-2.0) for reading order and regions, TableFormer (accurate;
CDLA-Permissive-2.0) for tables, and the command-line Tesseract 5.5.0 for scanned pages and
pictures of text. The models come from Hugging Face at the revisions Docling names, each
file by its sha256; Tesseract and its language data are the pins OCRmyPDF uses. OCR is in
English unless the task says `language: deu` (or `deu+eng`), one of the 17 installed. PyTorch
is the CPU-only build. Its other formats keep their headings, lists and tables. Its
enrichment models (code, formulas, picture classes and descriptions) and vision-language
models are not installed.

**PDFMathTranslate** translates the PDFs of a documents folder, else those in its
workspace, into the language the task names ("into French", "to: fr"; from English unless
it says "from …"). It writes the translated PDF and a bilingual version (`-mono.pdf`,
`-dual.pdf`) as its results, checked as PDFs. Its layout model and fonts are pinned by
sha256 and used offline.

**D2** draws the `.d2` files it is given, or the d2 code blocks in the task, as SVG and
PNG, with its own layout engines and fonts. It reaches only D2's own icon library
(icons.terrastruct.com), through the run's way out: a diagram that names an image anywhere
else on the web is not drawn. To draw a diagram from a description, use an agent step that
writes the D2 source, followed by D2.

**Mermaid and Graphviz** draw the `.mmd`/`.mermaid` or `.dot`/`.gv` files they are given,
or the mermaid or dot code blocks in the task, as SVG, PNG and PDF, with no network.
Mermaid draws in the pinned Chrome Headless Shell, without Chrome's own sandbox (which
cannot start inside Haskap's); Haskap's sandbox confines it. A diagram that names an image
on the web is not drawn. Graphviz runs the project's own Ubuntu 26.04 build and uses this
computer's cairo and pango; each dot is held to a memory and time limit.

**DuckDB** runs the SQL the task holds against the data folder you give it (CSV, Parquet,
JSON), in memory, and writes the last statement's answer as `result.csv`. Its project's own
command-line build runs offline with its settings fixed before your SQL, and SQL that changes
those settings fails. It reads the data folder only. Its extensions that work on local files
with no account are pinned in its installation, each by sha256 for each platform: avro,
delta, ducklake, encodings, excel, fts, iceberg, inet, lance, spatial, sqlite_scanner, tpcds,
tpch, vortex and vss. A known one loads when a query needs it (reading an `.xlsx` file), or
with `LOAD spatial;` in the SQL; nothing is ever installed or downloaded, and DuckDB checks
each one's signature as it loads it. Those that reach a server or a cloud (httpfs, aws,
azure, motherduck, the Postgres, MySQL and ODBC scanners) are not pinned: there is no network
here.

**OCRmyPDF** makes the PDFs it is given searchable: each page's picture is read by Tesseract
and a text layer added beneath it (`searchable.pdf`), with the text on its own (`text.txt`).
English is the default. Sixteen more languages are installed too (German, French, Spanish,
Italian, Portuguese, Dutch, Polish, Russian, Ukrainian, Turkish, Japanese, Simplified and
Traditional Chinese, Korean, Arabic, Hindi). A task line `language: deu` (or `deu+eng`) picks
them; any other is refused before it starts. A PDF that already has text is
said so. Tesseract is Ubuntu's own build, pinned by its package's sha256, with its language
data from a pinned tessdata_fast commit. Ghostscript is not used. A task line `output: pdfa`
(or `pdfa-1`, `pdfa-2`, `pdfa-3`) asks for PDF/A: OCRmyPDF's own internal backend (pikepdf)
repairs the file, declares PDF/A and validates what it wrote. Ghostscript (AGPL-3.0) is not
installed, so a PDF that only Ghostscript's colour conversion or font embedding could make
PDF/A fails plainly instead of being converted.

**Pandoc** converts the Markdown of the working copy (a `file: docs/guide.md` task line names one file; `title:` sets the title) into `.docx`, a standalone `.html` page with its styles built in, or `.epub`. It runs with its own `--sandbox`, which limits it to reading the files it is given: nothing is fetched, no include or data file is read and no Lua filter runs (the adapter passes none, and a filter or reference document in the working copy is never named). Images the Markdown refers to, local or remote, are therefore left out with a warning, written to `pandoc-log.json`. PDF is not offered: it needs a LaTeX or other PDF engine, which is not installed.

**Syft** lists the working copy's packages from its lockfiles and manifests as `sbom.spdx.json` and `sbom.cdx.json`, offline. Its update check is off (`SYFT_CHECK_FOR_APP_UPDATE=false`) and it is given a configuration file of its own, so a `.syft.yaml` in the working copy is not read. It does not look up vulnerabilities.

**Trivy** runs only its misconfiguration scan (`trivy config`) with the checks built into the pinned release: no vulnerability database, check bundle or version information is fetched, and telemetry is off. The pin (v0.76.2) postdates the March 2026 compromise of Trivy's v0.69.4 release and `trivy-action` tags; its sha256 is upstream's checksums file's and was also computed here. The working copy's `trivy.yaml` and `.trivyignore` are not read; an inline `# trivy:ignore:<id>` comment in a scanned file is part of Trivy's own file format and is still honoured.

**Spec Kit** runs `specify init` on the working copy: `.specify/` (templates, scripts,
constitution) and its nine /speckit commands for the agent the task names
(`integration: claude`, the default, `codex` or `opencode`). Its result is a code change,
checked and approved like any other. It calls no model; every program it starts is
checked first.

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
  limit; pages count against the run's fetch limit (`--max-fetches`, 10 pages by default). With no search connection, it can still read pages. Turn
  both off for a run with `harness host run --no-search`. A skill pack run on a host gets the same tools.
* **Sub-agents.** Claude Code's Agent tool, Codex's multi-agent tools (`spawn_agent`,
  `wait_agent`: their first version, one level deep, at most four at once) and OpenCode's
  `subagent` tool are on. Each sub-agent runs in its parent's process, so it has exactly its
  parent's controls and nothing extra: the same jail, the same command check (a sub-agent's
  risky command is refused like its parent's), the same way out, grant and budget, and the
  run's model (a sub-agent cannot pick another: Claude Code is told the run's model for its
  sub-agents, and Codex's catalogue names only the run's model, the proxy reading any other
  name as it). Codex's own agent roles cannot be added: their folders are empty and
  read-only. Claude Code's requests and its sub-agents' are counted together by Haskap's
  meter outside the jail, and past the run's bound (60 requests) Haskap stops it. Tested in
  the jail for all three (`tests/entries/test_host_subagents.py`). Superpowers' sub-agent
  skills (dispatching parallel agents, requesting a code review, sub-agent-driven
  development) are offered.

**Playwright Test** is a tools pack. The host agent writes Playwright tests, and
Playwright starts the app in the same jail and runs the tests in a pinned headless
Chrome. You get Playwright's report and screenshots. Google publishes no digest for that
browser build; its sha256 is the one seen at both Playwright's and Google's download
hosts.

**Orchestrators.** An entry that starts coding agents itself names them in its manifest
(`agents`). Their pinned installations are read-only in its jail. It runs them by name
from its PATH, through a wrapper that gives each exactly the flags and environment its
own adapter gives it:

* the model through Haskap's proxy on the run's grant, or on the Claude plan, Claude
  Code's own sign-in through the gate;
* the PreToolUse command check;
* none of the person's settings;
* no web search.

A command the orchestrator itself runs for the person (Bernstein's test command) passes
the same check first.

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

An orchestrator can also drive its agents interactively, as Gas Town does in tmux. Each
interactive session then gets the same controls as a headless one:

* **Hooks:** the hooks its workflow needs come from its adapter, merged after Haskap's
  own, and only for events that cannot allow a tool.
* **Worktrees:** each worktree is trusted by a session that sends no prompt.
* **Requests:** each agent's requests are counted from its own transcript and held to the
  run's bound.
* **Every role:** Gas Town's Mayor, Witness and Refinery are such sessions too, each on the
  run's model (pinned, whatever Gas Town asks for). The Mayor is given the task the way Gas
  Town does (`gt nudge`) and files and slings the beads; the Refinery merges the polecats'
  work through Gas Town's merge queue.
* **Limits:** the whole town runs in a scope of its own held to its memory and to 512
  processes and threads.
* **Gas City**, Gas Town's successor, runs the same way with Gas City's own Gastown pack: its
  Mayor is given the task as a bead (`gc sling`) and told how to file it (`gc session nudge`);
  it files the beads and slings them to the rig's polecats, each polecat hands its branch to
  the Refinery, and the Refinery merges it into main. Its supervisor runs in the jail, its
  Deacon, Boot and dogs are suspended, and its Claude hooks come from its pinned source, each
  run by the pinned gc's own path. On the ChatGPT plan its agents are Codex's terminal with
  Haskap's checked shell (below), so that plan is given only on this computer so far.
* **Codex's terminal, only with a checked shell:** Codex's interactive terminal has a
  `!command` shell escape with no hook, which cannot be turned off. It runs that command, and
  every other, through the user's login shell from `/etc/passwd`. So an orchestrator's
  interactive Codex runs only in a jail whose login shell is Haskap's checked shell
  (`LaunchPlan.login_shell`; the broker binds a passwd naming it, only that exact program,
  sealed, and only on this computer so far). Each command line is checked by the run's
  safety check before it runs, and refused with none to ask (no socket). An allowed line
  runs in bash with no profile, rc file or `BASH_ENV`. The terminal gets `codex exec`'s
  controls, less the exec-only ones, made another way: its configuration file read-only,
  its rules folder empty, each folder it works in without a `.codex` of its own, its shell
  snapshot off. The model's tool commands are then checked twice (by the hook, then the
  shell). Anywhere else only `codex exec` is started.

**Media entries run on this computer.**

* **Kokoro TTS** runs its pinned int8 weights on the CPU, with no model connection and no
  network. A text written as `Name: line` gets one voice per character.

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
* **Its task** may start with `steps: N` (its model turns, 25 by default).
* **Run live** on 2026-11-15, one page through the relay each time: on the Claude plan, 5
  requests on claude-haiku-5-5; on the ChatGPT plan, 3 requests on gpt-6-luna.

The relay is not browser-use's own. Any entry that drives Chrome over CDP gets the same by
declaring `sandbox.needs: [browser]` and its pinned `sandbox.browser`. On a machine the
browser and the relay stay on this computer, and the jail there reaches them through the tunnel
home.

**BambooAI** answers a question about one data file (CSV, TSV, JSON, Parquet or Excel; the
first of its `data` folder, else of its working copy) in a report, with the figures the answer
needs.

* **How it runs:** its own library, headless (`pd_agent_converse`), every seat (Analyst,
  Figures, Rewriter, Reviewer and the rest) on the run's model through Haskap's proxy,
  re-hosted on the plans. A first task line `mode: quick|deep|adaptive` sets how far it goes.
* **What still holds:** the cells its model writes run unchecked in its own kernel inside the
  sandbox; every program a cell or BambooAI starts is checked at the kernel first (its kernel's
  Python worker, and the browser its figure export brings, which the run's safety check is
  asked about), and the sandbox has no network.
* **Search:** its analyst's searches go through Haskap's search service and fetch, within the
  run's limits, in place of its Gemini search, which needs a key.
* **What it writes:** `report.md` (its numbers reproduced by its own replay of the cells),
  `figures/figure-<n>.png` and the Plotly figure as JSON, `analysis.py` (the reproduction
  script) and `results.txt`. An Anthropic model on an API key runs on its own Anthropic client
  (anthropic 2.8.0, MIT, pinned and hash-locked with its 80 other wheels), at Haskap's proxy
  with the grant token; every other connection uses its OpenAI-compatible client. Run live on
  the Claude plan on 2026-11-15: 5 model requests, one figure, its replay reproduced the
  result.

**crewAI** runs crewAI's own library headless (`shim/haskap_crewai_run.py`), with two entry
points:

* **report:** the crew of `adapters/crewai_adapter/crew/` (a JSON crew project, crewAI's own
  layout): a Senior Researcher with Haskap's search and page tools (and, given documents, crewAI's
  knowledge over them and its file tool), a Reporting Analyst, and an Editor who may ask a
  coworker (crewAI's own delegation tools). First task lines `process: hierarchical` (crewAI's
  own manager hands out each task), `planning: on` (its planner) and `memory: on` (its memory).
  It writes `report.md`; a report that names none of the sources it had fails.
* **run:** the person's own crewAI project from the working copy (a JSON crew, a Python crew with
  its YAML files, a declarative or a Python flow; `project: folder` on the first line names one in
  a subfolder), found as crewAI's own command line finds it, in a copy in the run's scratch with
  its `.env` files left out. The task is what the crew works on (given to its one missing
  placeholder, or to one named topic, request, task, question...), or its inputs as JSON. It
  writes `result.md`, `result.json` for a structured result, and each file the crew wrote under
  `made/`. A project's own `.venv` (Python 3.12) is added after crewAI's packages for its
  imports; nothing else is installed.
* **Models:** every model a crew names is the run's: crewAI's `llm_overlay` maps every model to
  its OpenAI-compatible client at Haskap's proxy on the run's grant, and a before-call hook (its
  own hooks) gives a model a project built itself the same address; plans are re-hosted. Its
  structured answers (its planner's, its memory's, `output_pydantic`) hold on every connection:
  through its own transport interceptor, each such request also says the schema in words, the
  JSON schema field is left out where the connection has none (plans, Kimi, GLM) or after a
  provider refused it, and JSON wrapped in prose or a code fence is given to crewAI as the JSON.
* **Memory and knowledge:** its embedder (OpenAI's by default) is answered on loopback in its
  jail by a small pinned model (potion-base-8M, MIT, 30 MB), so they need no account; they live
  in the run's scratch and are not kept between runs.
* **Asking you:** a task's `human_input`, a flow's `@human_feedback` and `flow.ask()` ask on the
  run's page; with no answer the run stops (it never answers for you).
* **Off and why:** its telemetry, tracing and version check (its own settings, and its jail
  reaches nothing); its CLI's installer and terminal screen (not installed); `crewai deploy`,
  `crewai login`, AMP integrations (`platform:` tools) and repository agents (need a crewAI
  account); conversational flows (they need a chat); file attachments to tasks (its
  file-processing extra is not installed); its web tools other than SerperDevTool and
  ScrapeWebsiteTool (which go through Haskap), and remote MCP servers, reach nothing; other
  providers' clients (`litellm`, `anthropic`, `google-genai`) are not installed: every model is
  the run's anyway.
* **Licences:** crewAI is MIT. Its PDF reader (crewai-tools' PDF search and knowledge) uses
  PyMuPDF, which is AGPL-3.0 (or Artifex's commercial licence) with the MuPDF it is built from:
  a free, strong copyleft licence, so crewAI stays in main. It is installed unchanged, named in
  `THIRD_PARTY_NOTICES.md`, and its source is mirrored with the pin (Mirror, below). The card
  and View workflow show the entry's own licence; they have no place for a dependency's.
* **What still holds:** its own crew runs no command or code of its model's (crewAI removed its
  code interpreter). A project's Python runs unchecked in its process inside the sandbox; every
  program it starts is checked at the kernel first; its jail has no network but Haskap's proxy.
  Agents that hand work to each other without end stop at the run's request limit (recommended
  100).

**AIDE** runs the Python its model writes inside its own process, so a script is not
checked before it runs.

* **What still holds:** every program a script starts is checked at the kernel, the
  sandbox has no network, and the model is reached only through Haskap's proxy.
* **Its environment:** CPU-only: scikit-learn, LightGBM, XGBoost, statsmodels, and
  PyTorch 2.9.0 with torchvision 0.24.0 as the PyTorch project's own CPU-only builds, each
  hash-locked by its download address. Pretrained weights are not available (no network).
* **What it writes:** `best_solution.py` into the workspace, with its journal and report.
* **Models:** AIDE sends OpenAI and Gemini models straight to their own APIs, so it runs
  only on Claude and other OpenAI-compatible models. On an OpenAI-compatible model it
  writes no report (an upstream bug in v0.2.2).
* **The task:** may start with `steps:`, `drafts:` and `timeout:` lines.

**Trading entries never trade.** Each one's page says: "Research and testing, not financial
advice. Haskap never places trades; you place any trade yourself."

* **TradingAgents** has no broker connection.
  * In live mode it reaches only data hosts (Yahoo Finance, SEC EDGAR, StockTwits, Reddit,
    Polymarket), through Haskap's allow-list.
  * In offline mode it reads a pinned SEC EDGAR snapshot, which is public domain, plus
    your own daily price file if you give one. Nothing else is available to it there.
* **zipline-reloaded** only backtests your own strategy on your own price data, with no
  network, no broker and no account. No market data comes with it or is downloaded: the
  quandl bundle, which needs an account, is not offered, and its Yahoo Finance and
  pandas-datareader downloaders are not installed.

**Pinned data.** An entry's weights, models and fonts are part of its pin (`install.data`:
URL at a pinned revision, size, sha256). They are fetched and checked when it is
installed, and stored once on disk however many entries use them. An entry is not shown
as installed until all of its data is there.

**OSV-Scanner is the exception to "no network".** It asks osv.dev (and deps.dev and Maven
Central, to resolve manifests) through its allow-list. Its findings are therefore
osv.dev's at the time of the run, and your dependency names and versions are sent there.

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
* axe-core and Lighthouse CI: pages named by `url:` lines in the task, and what any page
  loads;
* Mermaid: pictures a diagram names.

Its jail gets a network of its own that needs no proxy setting (`harness.runtime.netjail`,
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
* each connection counts against the run's web limit (`harness host run` with `--max-web N`, 100 by
  default). The one past the limit is refused, and the run stops;
* every connection, allowed or refused, is recorded in the run's `hosts.jsonl` with the name
  its client gave, and the run page lists the sites reached.

It works the same way on a machine (the network is made there), which needs ip and nft.
It is not given to a container entry yet.

**Code-quality tools** run with no model, each in its own jail with no network:

* **Bandit** checks every Python file with all its plugins, its findings as SARIF.
* **markdownlint-cli2** checks every Markdown file with markdownlint's default rules.
* **ruff** checks every Python file with `--isolated` and a rule set of Haskap's own: its
  defaults (E4, E7, E9 and F) plus flake8-bugbear (B, without B008 and B905) and Pylint's
  errors (PLE).
* **ShellCheck** checks every shell script (a `.sh`, `.bash` or `.ksh` file, or a file whose
  first line is a sh, bash, dash, ksh or ash shebang) with `--norc`, every severity.
* **typos** checks the words and file names of the working copy with `--isolated` and its
  own dictionary.
* **Vale** checks every Markdown and text file with its own rules and the pinned Microsoft
  style, every alert reported (suggestions as notes). A task line `styles: Google,
  write-good` picks others it has pinned: Google, write-good, proselint, Readability and
  alex.
* **GuardDog** runs both of its modes:
  * its `verify` of each dependency file it reads (requirements.txt, package.json, go.mod,
    Cargo.lock, Gemfile.lock, GitHub workflows): each dependency is downloaded from its
    registry and checked with its source-code and metadata rules. It reaches only the
    registries its manifest names, through the run's way out. Its WHOIS lookups (the
    domain-age rules) use port 43 to whichever WHOIS server each domain's registry refers
    it to, a set of hosts no manifest can list and a protocol the way out does not carry,
    so those rules record an error (see "Full functionality");
  * its scan of each package the working copy holds (node_modules, an environment's
    site-packages, package archives), under its own kernel-level sandbox, with threat rules
    as errors and capability rules as notes.

  Lockfiles its verify does not read (package-lock.json, poetry.lock, uv.lock and others) are
  listed in its report as not checked.
* **mutmut** runs the project's own tests against small deliberate bugs in its code, in a
  copy of the working copy, with the project's own mutmut settings. Its result is the
  mutation score its badge command computes, and a report with each mutant the tests missed
  as a diff. It stops if the project's tests fail before any mutant is tried.
* **Pynguin** writes pytest files for each module the task names (`module: calc`, and
  `seconds: N` for its search), else the project's own modules (at most 10, 60 seconds
  each). It imports the code it tests from a copy, and its tests are added under
  `tests/pynguin/` as a code change. Its `generate-with-model` entry point uses its own
  model-assisted search (LLDYNAMOSA): the run's model is asked, through Haskap's proxy on the
  run's grant, for tests of the targets still uncovered before the search and each time it
  stalls, at most four times a module. The module's source goes to the model.

The linters and scanners can act as checks. As with the other scanners, the checked
project's own settings and inline "ignore" comments are not honoured: Bandit's `# nosec`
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

* **How it runs:** on a host agent, Claude Code or Codex, which does the work under that
  host's adapter and the same controls, with the host's web tools and sub-agents.
* **Which skills it gets:** the pack's skills are bound read-only and are the only skills
  offered. Claude Code gets them as a plugin folder, Codex in `$CODEX_HOME/skills` and
  OpenCode in its skills setting. That folder is read-only to the host, so it cannot add a
  skill while it runs, and no host's own skills apply. Codex sees none of the working copy's
  skills: its `.agents/skills` and `.codex/skills` are empty and read-only to it (their files
  stay in the working copy, unchanged), and it reads no parent folder's.
* **Commands:** a skill's inline shell is off, so every command passes Haskap's check.
* **Where it works:** wherever one of its hosts does, using the plan's own client first.
* **Credit:** names the pack's repository and commit.
* **Risk:** skills that need the network, accounts or keys are not offered. Each pack's
  risk is Low (instructions only; `R0` in its manifest) or Medium (it may run scripts it
  bundles, each one checked; `R1`).
* **Large repositories:** one can be imported in part with
  `scripts/upstream_import.py --keep PATH`; the record lists the paths kept.

**Packs that bring an engine.** A skill pack may also give its host agent:

* pinned programs, read-only on its PATH;
* MCP servers, of which only the named tools are offered (a tool that runs code is
  checked by Haskap before the code runs);
* a brief placed before the task;
* its programs' own settings (`pack.env`, such as a telemetry switch), which may never set
  one of Haskap's or a control's (PATH, HOME, proxies, keys, Haskap's own);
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
  engine up differently (godogen's targets).

godogen, Blender MCP, Godot AI, text-to-cad, ppt-master, claude-seo and Excalidraw work
this way, on Claude Code or Codex.

**godogen's targets.** Besides Godot with GDScript (`make-game`, exported for the web), each
of godogen's other engines is an entry point with a brief of its own, on a toolchain pinned in
its installation:

* **Godot C#** (`make-game-csharp`): Godot 4.7.2's .NET build as `godot-mono`, the .NET 9 SDK
  (9.0.319) as `dotnet`; it delivers the project and a screenshot of it running.
* **Bevy** (`make-game-bevy`): Rust 1.99.1 (`cargo`, `rustc`, `rustfmt`), with the ALSA and
  libudev files Bevy links against on Linux (Ubuntu 26.04's packages, pinned) named to Cargo
  by the brief's setting; Cargo runs four compiler jobs at a time. It delivers the project and
  a frame from its offscreen capture.
* **three.js and Babylon.js** (`make-game-threejs`, `make-game-babylon`): Node.js 24.21.0 and
  the Chrome Headless Shell for captures (WebGL in software); each delivers a playable web
  build made by Vite with relative paths. Babylon.js's Havok physics is not used: its engine
  is a binary without its source; the brief points to its open-source physics plugins.

The game's own libraries (Bevy's crates, three.js or Babylon.js and Vite, Godot's C#
packages) install at build time from the package registries the pack declares as its hosts
(index.crates.io, static.crates.io, registry.npmjs.org, api.nuget.org: the owner's decision),
through its host's one way out, each connection recorded and every install command checked.

**Marketing Skills** offers all 53 of its skills. Those that research the web (competitor
profiles, SEO and AI-search audits, prospecting, app-store listings) use their host's web
search and page reading, which are Haskap's. reverse-engineer-marketing's own collector
(`teardown.mjs`: sitemaps, the Wayback Machine, public job boards and ad libraries) runs on
the pack's pinned Node.js through the public-web way out, each connection recorded and
counted against the run's web limit. Each skill's optional connectors (ads platforms,
analytics, SEO data providers, Firecrawl) need an account and stay unavailable; the skills
say how they work without them. image makes its pictures with OpenAI's image models through
Haskap's proxy (paid by your OpenAI API key, within the run's spending limit) or in code, and
video makes its videos in code (Remotion or Hyperframes); the AI video and avatar services it
names need your own account with each, which Haskap cannot connect yet.

**Scientific Writer** offers 18 skills: its writing skills, and since its re-import at the
same pin, LaTeX posters and slides on its pinned TinyTeX (TeX Live 2026, with tikzposter,
beamerposter, a0poster, pgfplots, qrcode and the rest from TeX Live 2025's frozen archive, in
a TeX tree of its own; fonts it draws go to its host's home), pdftoppm for slide pictures,
citation lookups (CrossRef, DataCite, doi.org, PubMed, arXiv, its declared hosts), markitdown,
and clinical decision support, reports and treatment plans. Its scripts' Python is a
hash-locked environment first on its host's PATH. research-lookup, generate-image and
scientific-schematics call OpenRouter through Haskap's proxy on the run's OpenRouter connection,
within its spending limit; no key enters the jail. scholar-evaluation has no front matter of its
own, so Haskap derives its name and description from its first heading and paragraph. Not
offered: paper-2-web (the project it installs at run time has no licence) and document-skills
(a proprietary licence).

**Academic Research Skills** (non-free: CC BY-NC 4.0, kept in `nonfree_upstream/`, and
Haskap asks before a plan uses it) offers its five skills, unmodified at v3.24.3: Deep
Research, Academic Paper, Academic Paper Reviewer, Academic Pipeline and SR-Screener, one
entry point each (`research`, `write`, `review`, `pipeline`, `screen`), one brief naming the
skill each starts. It is a Claude Code plugin, and on Claude Code it runs as its plugin is
installed: its four plugin agents (each with its own short list of tools) and its two hooks
(the start-up announce and the write-scope guard, which can only refuse a write) are linked
into the plugin folder Haskap gives Claude Code, read-only, beside Haskap's own hooks
(manifest `pack.plugin`; `harness/entries/packs.py` refuses a plugin agent that sets hooks,
MCP servers, a permission mode or its own model, and a hook that is not a command of the
plugin's own). On Codex it runs as its skills alone: the agents' roles run as Codex's own
sub-agents from the prompts in the skills, and no hook runs. Its checkpoints are kept: the
task is your turn, any checkpoint the task does not answer ends the run with its question in
the report, and in the pipeline each one is a reset boundary in its Material Passport
(`ARS_PASSPORT_RESET=1`, its own switch), so you continue with a new run whose task begins
`resume_from_passport=<hash>`. Its searches and pages go through Haskap, and its Semantic
Scholar lookups (a public API with no key) through Haskap's fetch, on the run's limits; its
scripts that call an index themselves have no way out and say so. Not offered: cross-model
verification (`ARS_CROSS_MODEL` stays unset: a pack's run holds one connection, and its own
transports need keys of their own), DOCX (no Pandoc is pinned) and PDF (Haskap's tectonic is
its writing tools' own, offline, without ARS's `apa7` class and fonts): it writes Markdown.

**Scientific Skills** offers 155 of its 177 skills: every one that needs no account and whose
packages install from wheels. Their scripts run on one hash-locked scientific Python
environment (451 wheels: RDKit, scanpy,
Biopython, Astropy, pymatgen, Qiskit, PennyLane, QuTiP, PyMC, Cantera, OpenMM, pyOpenMS,
PyTorch and PyTorch Geometric on the CPU, and the rest), its LaTeX skills on the
same TinyTeX as Scientific Writer's. Its public databases and services (some 100 hosts:
UniProt, NCBI, Ensembl, ChEMBL, PubChem, KEGG, Reactome, OpenAlex, arXiv, bioRxiv and the
rest) are more than a manifest can name, so they are read through the public-web way out,
each connection recorded and counted. Left out, each named in its manifest with its reason:
30 that need an account or key, 5 that need a hosted or generative model's weights, 3 whose
licence is not open source (what-if-oracle, deepspot-m, MATLAB), 8 that need a tool outside
Python or a GPU (Nextflow for two, QIIME 2, MAGeCK, RELION, CellProfiler, git-annex), and 17 whose
packages cannot be installed from wheels or conflict with the rest (mfapy, PyTDC, scvelo,
scvi-tools, histolab, pathml, ete3, vaex, deeptools, TileDB-VCF, pufferlib, torchdrug,
pyhealth, flowkit, ete4's etetoolkit, opentrons, and Tellurium, whose library needs
libpython on the system's library path).

**Its three skills whose own licences are not free** are entries of their own in the
non-free area, at the same commit, each asked about before a plan uses it. **What-If Oracle**
(CC BY-NC-SA 4.0) installs nothing. **DeepSpot-M** (PolyForm Noncommercial 1.0.0) installs
deepspotm 1.0.0 on PyTorch on the CPU and histolab for slide tiling; its weights are gated by
their authors, so each run downloads them with your own approved Hugging Face token (connected
in its Setup) at the revision its skill pins, from Hugging Face's hosts only. **Rowan** (Rowan's
own terms) installs rowan-python 3.2.0 and drives Rowan's hosted service (api.rowansci.com only)
with your own Rowan API key, connected in its Setup; its workflows spend your Rowan credits,
billed to your account, outside your spending limit. Its skill is never carried or mirrored:
each install fetches it from K-Dense's repository at the pinned commit.

**Blender MCP's Poly Haven library.** Its tools `search_assets` and `import_asset` with
`source: "polyhaven"` find and import Poly Haven's free CC0 HDRIs, PBR textures and models.
The add-on's own Poly Haven setting is turned on at startup, and it reaches only
api.polyhaven.com, dl.polyhaven.org and cdn.polyhaven.com, as the pack's declared hosts.
Sketchfab and Poly Pizza (an account each) and the model generators stay off.

**text-to-cad** gives its host its `cad` skill and its `cad` command, with its warm CAD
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
  `cad run`, each call checked. So nothing of it was left out here.

**ppt-master** gives its host its presentation skill and its own Python (hash-locked
wheels: python-pptx, skia-pathops, uharfbuzz, edge-tts, flask and the rest).

* **Nobody to confirm:** its brief has the host take its Quick route, which has no
  confirmation stops, and report every default it took.
* **Everything is in:** narration (edge-tts), AI pictures (its OpenAI backend at Haskap's
  image route, paid by your OpenAI API key), picture search and page fetching (through the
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
  it as served, and claude-seo's own checks run on the saved file in their offline mode.
* **A site** (`audit-site`): its seo-audit skill crawls the site with claude-seo's own
  scripts, through the public-web way out. Its scripts refuse a proxy at a loopback address,
  and need none there.
* **Specialists:** the audit runs them inline (no sub-agents): technical, content, schema,
  sitemap, AI search, search experience, hreflang and images.
* **Not offered:** its skills that need a third-party service account (Google, DataForSEO,
  Moz, Bing, maps, image generation), and its browser rendering, which needs a browser the
  pack does not have yet.
* **Known sites:** a host the run already read through Haskap's fetch counts as known to the
  run's safety check, for its first-seen-host rule only.

**Excalidraw** gives its host Excalidraw's own CLI. Its host writes the diagram as Mermaid,
the CLI turns it into an editable `.excalidraw` scene (open it in Excalidraw to keep editing)
and renders it as SVG and PNG in the pinned Chrome Headless Shell. Its Excalidraw+ features
(sharing, its API) need an account and a key and are never given one; its update notice is
off. Its renders use Excalidraw's own fonts, Chinese, Japanese and Korean included, from a
pinned copy in its installation, with nothing fetched.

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
Movit's GPU filters are not given (no GPU). Both run only on this computer: the container
engine is not given on a machine yet.

**Penpot** gives its host a real Penpot 2.19.2 of its own for the run, and Penpot's own MCP
server. Penpot is a self-hosted server, so it runs as a service stack (`sandbox.stack`,
`harness/runtime/service_stack.py`):

* **Its programs:** Penpot's official frontend, backend, exporter and MCP server images and its
  compose's PostgreSQL 15 and Valkey 8.1, each pinned by digest, each in a container of its
  own as its image's own user, with its compose's settings. They share a private network of
  loopback alone (a network namespace of its own with no other interface), so nothing in the
  stack reaches anywhere else; Penpot's own air-gapped settings and its telemetry setting turn
  off what it would fetch. The whole stack is held to one memory limit (5120 MB) and torn down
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
* **Not offered:** its Google Fonts catalogue and the dashboard's templates (both fetched from
  the internet), so its designs use Penpot's own Source Sans Pro and the pictures the task
  gives. Its admin console (instance administration) and mail are not started. It runs only
  on this computer.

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
downloads are off (`pack.env`). It has no network: the GSAP script a composition names by its
usual address is served by the renderer, and fonts and pictures must be files in the project.

**VHS** gives its host VHS 0.12.1 with its pinned ttyd, Chrome Headless Shell and FFmpeg. Its
host writes a tape for the demo in the working copy and runs `vhs` on it: VHS plays the tape
in ttyd, a real terminal served on the jail's own loopback, takes each frame from the pinned
Chrome and joins them with FFmpeg into a GIF and an MP4, with stills of chosen moments. It
has no network, and `vhs publish`, which would upload a recording to a Charm service, cannot
reach it. What a tape types runs in VHS's own shell, which its host's hooks never see, so the
pack asks for the exec check over its host's whole sandbox too (`pack.exec_check`): every
program a typed command starts is checked by Haskap's command check before it runs, and a
refused one fails with the reason on the recording, and is recorded.

**UI/UX Pro Max** gives its host seven of its skills. ui-ux-pro-max holds its rules for layout, colour,
typography and accessibility, and its search tool (Python's standard library only) searches
its own data of styles, palettes, font pairings and UX guidelines, run offline. The others are
design (logos, icons, identity, slides, banners, social images), design-system (tokens,
components), brand, banner-design, slides and ui-styling (shadcn/ui components, through
shadcn's own CLI). banner-design and design name skills for AI pictures and screenshots that
are not in the repository, so without them a banner is written as HTML and CSS.

**Godot AI** offers 46 of its editor tools in a Godot 4.7.2 editor on the virtual display:
scenes, nodes, scripts, materials, UI, animation and the project, running the game, its own
test runner for `res://tests` suites (`test_run`, `test_manage`), the editor's tools
(`editor_manage`: selection, monitors, logs, quitting, and GDScript evaluated in the running
game), other add-ons' tools (`custom_manage`), reloading its plugin and screenshots.

* **Checked first:** every script or file it writes, every piece of code it has the running
  game evaluate and every call into another add-on's tool is checked by Haskap as GDScript
  before Godot sees it.
* **Not offered:** AI-client configuration (`client_manage`) and self-update. Telemetry and
  update checks are off. It works wherever Claude Code or Codex does, given a virtual
  display; both plans have been run live.

Install sizes:

* godogen: a 78 MB download plus a 1.28 GB one for Godot's export templates, and 590 MB
  for its other targets' toolchains (Godot .NET, the .NET 9 SDK, Rust, Node.js, the
  Chrome Headless Shell); 2.0 GB on disk.
* Blender MCP: a 385 MB download; 1.2 GB on disk.
* text-to-cad: 931 MB on disk (69 wheels, OCP's the largest).
* ppt-master: 111 MB on disk; claude-seo: 64 MB.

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

Finished steps are not run again.

**Checks.** A check of a code change runs the same checks as a loop run:

* the tests in the sandbox;
* fail-to-pass;
* protected paths;
* secrets and dependencies;
* an independent review by a model of another family (a Claude Code or Codex turn on that
  plan);
* Haskap's final decision.

Give them with the check's `tests`, `fail_to_pass`, `protected` and `reviewers` fields,
or with the run's `--test-command`, `--fail-to-pass`, `--protected` and `--reviewer`. With
no reviewer named, the review falls back as every result's does (below). If no model of
another family is connected, the other checks still decide, the change is marked not
reviewed, and only you can approve it: no approval mode applies it for you.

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
change becomes the branch `haskap/<run id>` in your repository; your checked-out branch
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
  precondition a loop run's merge needs holds (open, at the approved commit, not a draft, no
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

* `harness host import` and `harness host export` read and write Open Agent Spec;
* `harness host convert` turns an earlier custom workflow of agent steps into a host workflow.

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

A conversation started with the earlier planner stays readable. A message you send in it
starts a conversation with Haskap that is given what was said there; later messages there go
to that same conversation. Planner conversations are listed in the sidebar with the runs of
their plans, and are kept across a restart; a turn a restart cut off is kept to retry.

Its Proposed plan shows:

* the goal, and the full task (what done shows, when to stop, its assumptions);
* each step's entry, with its repository, version and licence;
* the workflow that runs it, in words, with Download workflow (the `haskap-host/1` file
  `harness host run` takes): the steps in order, then Haskap's checks, then your decision. When
  the steps in order are not enough (a loop, a host agent's turn, a look of yours part way, a
  measured claim), Haskap makes a workflow of its own for that version of the plan, using
  only the plan's entries, and it is offered first. A new version of the plan replaces it;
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
* the project's facts.

Among its questions before a plan, Haskap can ask whether to use what it remembers about the
project; the answer shows on the plan as **Project memory**. A run started without memory is
given nothing, and nothing is kept from it.

Memory is kept on this computer, in SQLite in Haskap's data folder (`memory/memory.sqlite3`).
No model is asked to write or read it, and no memory engine is used. `scripts/live_memory.py <route/model>` checks it live with the Task
Planner, once.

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
Codex, OpenCode and Hermes Agent as the MCP server `haskap-ask`, and works as a command for an
entry's own program (`--ask "..." [--choice ...]`). The question, with choices or not, is a
question card on the run page (answer with a choice, your own words, or a choice with a note;
or `harness host answer <run> --choice <n>`, `--text <words>`, or both). While it waits:

* the run is held as a pause holds it: its model requests wait unsent at the proxy and its
  whole jail is stopped; its grants are kept alive, and the time does not count against its
  time limit;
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
  entry_points: {review: [...]}                 # rules of its own for an entry point
```

What no rule names goes to the step working now (its first agent step to begin with). The
cursor `after` gives only what is new. mini-swe-agent, gitleaks, Ralph
Orchestrator's review and Claude Code declare theirs. Log lines are sent only on this
computer so far.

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

**Modifiers** (`harness/host/modifiers.py`). A modifier changes how one run goes, for the
whole run or one step, without changing its workflow. Haskap attaches them from your answers
(`harness host run --modifiers JSON|@FILE`). They are kept with the run (`host/run.json`, a
`host_modifiers` event), never in a saved workflow. The registry is closed:

| Modifier | Scope | What it does |
|---|---|---|
| `spread_reviewers` | run | Reviews by models of other families than the builders' (attached when Haskap's own Spread models pill is on: its View agent on Agents and workflows, with a `model` for each step Spread placed on another family; harness/haskap_agents/spread.py) |
| `model` | step | The step's model |
| `spending_cap` | step | At most $N or N model requests (`max_requests`, or `"none"`, wins over the person's choice for the entry, higher or lower: [Model requests per run](billing-and-limits.md#model-requests-per-run)): past it a request is refused unsent and the entry stopped (on Claude Code's own sign-in, by Haskap's meter) |
| `time_limit` | step | The step stops after N seconds |
| `checkpoint` | step | Asks you before the step, or holds it after one of its entry's declared own steps (`after_own`) |
| `approval_mode` | run | This run's approval mode; real-world actions (Very high risk), a change no other family reviewed and a GitHub project's change still always ask |
| `tests_must_pass` | run or step | The test command and the tests that must fail before and pass after |
| `deliverables_to` | run | A branch (its name may be given), a pull request (a branch, ready for you to open it), a folder in your home folder, or only the run |
| `machine` | step | A slot for the machines work; not available yet |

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
  pinned binary. Every command, including one inside a script, is checked through Codex's
  own PreToolUse hook, and the agent does not start without it. Its commands never see the
  grant token. It writes the entry's `summary` output and its trajectory to the step's
  `record/` folder.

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

These are the only features that stay out, because restoring them would break a rule:

* **Local models beyond a tool's own small built-in ones** (the owner allows those, such as
  PDFMathTranslate's and Docling's layout models):
  * goose's local inference;
  * godogen's GPU asset generation.
  * VideoLingo's vocal separation (Demucs), so a dubbed video carries the new voice without
    the original background sound.
* **Software that is not open source:**
  * Game Dev Skills' Unity, Unreal, Roblox and Defold skills, and its steam-publish (SteamCMD
    is Valve's own program, not in the catalog).
* **Real-world actions nobody can confirm one by one:**
  * live trading (an algorithm placing orders). Haskap is for research, backtests and
    recommendations; you place any trade yourself. Live trading would need a broker
    account, and an algorithm's orders cannot be confirmed one by one.
* **Services used against their terms:**
  * VideoLingo's video-site downloads (yt-dlp): it works on the video you give it;
* **Needs a third-party service account: out of Haskap's scope (AI subscriptions plus
  free, open software).**
  * Blender MCP's Sketchfab, Poly Pizza, Hyper3D, Meshy, Tripo and World Labs.
  * ppt-master's ElevenLabs narration and its picture backends other than OpenAI's; Game Dev
    Skills' and godogen's asset generation.
  * Claude Code Game Studios' translation and recording services, and publishing a game.
  * Knowledge Work's connectors (DocuSign, Gmail, Calendar, Slack, Box, data warehouses),
    and so Legal's signature-request and meeting-briefing.
  * Marketing Skills' AI video and avatar services (its image and video skills themselves
    run: pictures through Haskap's image route, video in code), its skills' optional
    connectors (ads platforms, analytics, SEO data providers, Firecrawl), and Scientific
    Skills' 30 skills that need an account or key (each named with its reason in its
    manifest), with its Materials Project, IBM Quantum and Google Scholar clients.
  * claude-seo's Google, DataForSEO, Moz, Bing, maps and image-generation skills.
  * Scientific Writer's Perplexity research, OpenRouter pictures and AI conversion, and its
    Google Scholar search (a scraper of a service against its terms).
  * Excalidraw+, promptfoo sharing (browser-use's own search runs on Haskap's search).
  * VideoLingo's cloud dubbing voices.
* **Fetched from the internet by a server that runs offline here:**
  * Penpot's Google Fonts catalogue and its dashboard's templates: its stack's network
    reaches nowhere, so its designs use Penpot's own Source Sans Pro and the pictures the
    task gives.
* **Outside what the way out can carry cleanly:**
  * GuardDog's WHOIS lookups (its domain-age rules): port 43, to whichever WHOIS server each
    domain's registry refers it to. The way out admits named hosts on 443 and the public
    web on 80 and 443; WHOIS would need a new port and a host list no manifest can name.
* **Not open source:**
  * spaCy's Italian and Greek pipelines (CC BY-NC-SA), so VideoLingo splits sentences in those
    languages by their punctuation, its own way for a language without a pipeline.
  * Babylon.js's Havok physics (`@babylonjs/havok`): its engine is a binary without its
    source, so godogen's Babylon.js brief points to its open-source physics plugins.
* **What cannot be controlled:**
  * Godot AI's `client_manage`, which writes other AI clients' settings outside the sandbox.
  * self-updates (Godot AI, text-to-cad's install script, Typst's `typst update`), which
    would replace a pinned program.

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
adapters/_shared/          what many adapters use
```

To add one:

A browser is declared in the manifest's `sandbox`: `needs: [browser]` and `browser:` the
pinned Chrome Headless Shell's path in its installation. The broker starts it with the relay
for each launch and gives the entry `HASKAP_BROWSER_CDP`, the relay's address in its jail, for
its CDP client (browser-use's `Browser(cdp_url=...)`).

A skill pack whose tools run commands its host's hooks never see (a VHS tape's typed commands,
run in VHS's own shell) sets `pack.exec_check: true`: its host keeps its own hooks, and every
program started in the host's jail is also checked at the kernel (the `execve-audit` check)
before it runs, refused unless Haskap's command check allows it.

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
([Model requests per run](billing-and-limits.md#model-requests-per-run)).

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
the agent SDK (`system_upstream/openhands-sdk`: the OpenHands software-agent SDK's four
packages). Haskap runs the others' pinned builds from `config/toolchains.yaml`; their source
is kept so it is always at hand, unmodified, under its own licence. The SDK is installed
from its copy: `./setup.sh` fetches it from its record when missing and builds and installs its
packages from a copy of it (so nothing is written into the pinned tree), and the release
archive and the Linux desktop package carry it, so they install with no
connection. The same tree hash checks both folders.
One id names one pinned source: a project that is both (Kokoro is a catalog entry, and the
voice does not use it) is kept only where it is used.

1. Import the upstream source at an exact commit:
   `scripts/upstream_import.py <id> <repo> <commit> --licence <SPDX> --tag <tag>`
   (`--system` imports into `system_upstream/` instead).
   The tree hash makes any later edit visible; `harness entries check` and the test suite
   check it.
2. Write a hash-locked lockfile (wheels only; no install scripts run) and the manifest. Every
   control must name how it is delivered; every connection kind must be routed. Name its
   catalog shelf (`shelf:`, and `group:` on a shelf with groups; below), and draw its graph
   (`graph:`; below).
3. Write `runner.py`: `prepare` returns the command, environment, working directory and what
   it reads and writes; `interpret` says how it ended. Set everything through the project's
   documented options and environment; never patch it.
4. List it in `adapters/index.yaml`, install it with `harness entries install <id>`, and
   verify it for real in its jail with `scripts/verify_entry.py <id>`.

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

### Its graph

Each entry's page and its card's **View graph** draw the entry's own steps, at a high level,
inside the ring Haskap puts around every entry. You write only the entry's own steps, in its
manifest's `graph:` section; the ring is made from the entry point, the same for every entry,
and is never written by hand:

* **Uses**: the entry point's inputs (and a copy of your files, or your files read only, from
  `sandbox.workspace`);
* the entry's own steps (yours);
* **Haskap checks**: one pill per check by its outputs' kinds, as a run checks them (every
  result checked; a change to your files gets the change checks; anything else a second
  review by another model family, and a report's quotations checked against their sources);
* **Your decision**: your approval, when the checks pass;
* **Deliverables**: the entry point's outputs, to the run's Deliverables.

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
  rows:                       # stages, in order (drawn left to right, wrapping)
    - id: plan                # lower-case letters, digits and dashes
      label: Plan             # the stage's name, above its steps
      steps:                  # side by side in this stage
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
          when: When the plan asks for figures.  # runs only on this condition (dashed)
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
  drawn as a card; `tool` is a program step of the project's own (a build, a render, an
  export, its publisher); `check` is the project's own check of its work (its build gate,
  its tests). Tools and checks are drawn as pills; keep their labels short and put the rest
  in `note`. An agent's `note` defaults to "<its name>'s own step".
* Steps in one row are side by side (at the same time, or alternatives). A move within one
  row is allowed (a screenshot, then the agent judges it).
* A step no move reaches starts after **Uses**; a step with no move on leads to **Haskap
  checks**, as does a move `to: end` (give it a label when it says when).
* `back: true` is a move back to an earlier step in a round: both steps in one loop's rows,
  never forward, and it must say why (`label`). Every loop has at least one.
* A step whose only moves are back into its round leads nowhere else. That is how an agent's
  own loop is drawn as it is: the agent decides, a tool runs, back to the agent, until it
  answers (its tools move only `back:` to it, and it moves `to: end` with when it stops):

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
  again (lychee's and Lighthouse's retries). It is drawn as a loop box round that step's card
  alone, with its words under the card, so the step can stay in its row beside others; it
  has no rows of its own and no move back. Say how many times (`rounds: N`, "Up to N
  times") or until what (`label:`); its label is drawn under the card, so it is short (36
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
  * Permanent registries (PyPI, npm, crates.io, NuGet) are listed but not copied.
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
  own), never the source. `scripts/upstream_restore.py` (`--system` for Haskap's own), or
  `harness entries install` for a single entry, fetches the source at the pinned commit
  (only the recorded paths, for a partial import). The source is accepted only when its
  tree hash equals the record's, so every copy anywhere is the one that was imported. If
  an upstream repository disappears, the source comes from Haskap's mirror once one is
  published and set (see "Mirror" above), checked by the same tree hash.
* A writing step done by an entry still has its step's model describe the commit afterwards
  (how every writing step reports today); that should come from the entry's own outcome.

