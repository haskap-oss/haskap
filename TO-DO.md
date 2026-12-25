# TO-DO

Everything still to do before every catalog entry works on Haskap exactly as it does without it,
on every connection and every compute. It holds every open item of the first TO-DO (removed
2026-12-02; its record of what was done up to then is in git history) and what the 2026-12-02
audit found. Linux first (sections 1 to 6), then macOS and Windows (sections 7 and 8).
What it all serves, and the rules that follow from it, are in
[Contributing to Haskap](.github/CONTRIBUTING.md).

Status: [ ] open, [~] in progress, [x] done. Size: (S) small, (M) medium, (L) large.
"Needs" says what finishing an item takes when code alone cannot: hardware, an account, or the
owner's decision. The full record behind each catalog item (the former `audit.md`) is in git history.

Written 2026-12-02 on Ubuntu 26.04 x86-64 (32 cores, 61 GB, KVM, no NVIDIA GPU, no arm64).

## 1. Keeping main healthy (new)

- [x] **Desktop build CI** (S): it had not passed on main since late October. Fixed on branch
      `fix/desktop-build-ci` (PR #53); all six jobs pass on GitHub (2026-12-03, run 47069786878):
      Linux x64 and arm64, macOS, Windows x64 and arm64, developer tools. The fixes:
      - a .venv with the logo renderer, and the startup check expects the berry gradient;
      - on Ubuntu 24.04 runners the Linux smoke step lifts
        `kernel.apparmor_restrict_unprivileged_userns`, so Chromium's sandbox starts, and prints
        the app's log when the app does not start;
      - the native-runtime tests give their socket a short folder;
      - Windows: the Mac-only old-bundle finder uses POSIX paths, and the launcher tests say
        they are darwin's;
      - Windows x64: the startup check takes the Start button's hover gradient (the runner's
        pointer can rest on it), a failed check no longer leaves the smoke script waiting on
        the app, and the install step stops after 15 minutes.
      desktop-build runs on PRs into `main` before they merge. Needs: merge PR #53.
- [~] **macOS native tests workflow** (M): 93 failures on macos-latest and macos-15-intel.
      Apple silicon now passes every step (2026-12-03). Fixed on `fix/desktop-build-ci`:
      - the job restores the upstream sources the tests read, with three tries, since a
        runner's git fetch fails now and then;
      - it runs on the Mac app's pinned Python (python-build-standalone, hash-checked), installed
        in /opt/haskap-python, outside the home as the app's is. setup-python's 3.12.10 lacks
        the tarfile CVE fixes, and a worker slot's policy grants nothing under the owner's home;
      - Mac product fixes:
        - the hosts gate's socket fits macOS's 103-byte limit;
        - the Claude sign-in hold works in a Mac jail (HASKAP_SIGNIN_SOCKET in place of /run,
          LOCAL_PEERPID, the process table for ancestry);
        - the checked-shell refusal applies only to runs on this computer;
        - jail marks fall back to $HOME when there is no passwd entry;
      - tests that check bubblewrap arguments, or entries a Mac refuses natively (they need a
        virtual display or a Linux network namespace and run in the Mac's Linux VM), are
        skipped on darwin or check the Seatbelt form instead.
      - on macos-15-intel the real Google Chrome died under the Chrome tool policy: Chrome's
        Crashpad handler forks and calls setsid() (crashpad util/posix/spawn_subprocess.cc, with
        no flag that avoids it), which every tool policy denied. The owner's choice
        (2026-12-03): the Chrome policy alone allows setsid (macos_seatbelt.CHROME_SETSID); the
        policy's mark still finds every process, and setpgid stays denied. This affects
        Mermaid, the CAD viewer and the browser relay on Intel Macs. Needs: a green Intel run.
      Also not yet verified on a real Mac: the sign-in service's LOCAL_PEERPID and ancestry
      code.
- [~] **Run the whole suite before a merge** (S): PRs #41 to #51 were opened and merged by their
      author without review while CI was not running; seven tests broke across five commits
      unnoticed (fixed on `fix/desktop-build-ci`). The owner's rule (2026-12-07, .github/CONTRIBUTING.md): the
      whole suite passes before a merge. Left: make it hold on GitHub (CI running
      `scripts/run_tests.py` on each pull request; branch protection needs GitHub Pro or a public
      repository).
      Two more such breaks found on the full install (2026-12-02), both fixed:
      - Roo Code's `.ts` custom tools silently did not load since 03e2a4cb (the checked shell
        drops NODE_PATH, which Roo Code gives its esbuild to find a tool's imports): now named
        in the bundler's checked line (commit 9f1a3e26).
      - Gas City on a machine failed to bring its work back: OpenCode's skill links in the city
        folder (a jail place of its own) into Gas City's cache were made relative across
        places and refused. Teardown now keeps a link only inside its own place (badd7a56).
      And the whole suite on the full install found three more stale tests, left behind by
      deliberate earlier changes (OCRmyPDF's package hosts, paper-qa's account file: 0687b1ae;
      tests writing optional data into the person's store once its entry is installed:
      1ac5c70e), and one comment of this branch's own naming Claude's OAuth address (3e8dea82).

- [x] **A stale arch-pins test on main** (S): since 8c18698a (Claude Machines, kvm_vm),
      `tests/installation/test_arch_pins.py::test_aarch64_blocks_override_only_declared_keys
      [linux_vm_image]` fails. `linux_vm_image`'s aarch64 block sets only `unavailable` (its own
      reason, which config/toolchains.yaml's header allows), and the test allows only the keys
      the Linux block declares. The test should accept an `unavailable` block, as the darwin
      check already does. Found by the full suite on 2026-12-04.
      Done (2026-12-04): an aarch64 block may be a refusal alone (`unavailable` with its
      reason), as a darwin block may; kvm_vm already refuses such a pin
      (`toolchains.unavailable`).
- [x] **The full suite and /tmp** (S): a run's roots (`<temp>/haskap-tests-*`) go in /tmp, which
      is a 31 GB tmpfs here and is shared with other tools; on 2026-12-04 a run died at
      62 minutes with ENOSPC, and every worker stopped. Moving the roots elsewhere
      (`HASKAP_TEST_TMP=/var/tmp/...`) lengthens every path, so about 160 jail, way-out and
      browser tests fail with "AF_UNIX path too long". Either the runner gives sockets a short
      folder of their own, or it checks the free space again during the run (it checks only at
      start, 6 GB).
      Done (2026-12-05): the runner reads the free space again every 10 seconds (`testroot.space_check`): below 2 GB it says so once; below 0.5 GB it stops the workers with what to do and returns 3, instead of every worker failing with ENOSPC. The roots stay in /tmp, so socket paths stay short.
- [x] **Two Crews tests depend on the checkout's own Haskap data** (S):
      `test_crews_routes.py::test_a_step_offered_to_this_haskap` and
      `test_crews_ui.py::test_a_member_sees_their_step_their_yes_and_their_crew_work` use the
      UI server's Node, whose capabilities are the real ones (`crews.capabilities.mine`: the
      entries installed in this checkout's `haskap-data/`). With Codex CLI installed they pass;
      in a fresh worktree the offer is "needs_install", not "asked", and both fail. Give them
      fixed capabilities.

      Done (2026-12-05): both set the UI server's Node's capabilities to a fixed {"can": ["codex"]}, as the other Crews tests do.
- [x] **rea's isomorphic-git** (S): done 2026-12-04. rea's own direct dependency
      (adapters/rea_adapter package.json and package-lock.json) had a high-severity advisory:
      arbitrary file write via a symlink when cloning a crafted repository, fixed in 1.38.8.
      Upstream's newest release (rea-agents 7.0.0, isomorphic-git 1.44.19) is a major bump of
      the whole project, so the pin stays at 6.9.0 and the adapter's lockfile (which overrides
      the source's at install) takes the smallest fixed version: isomorphic-git 1.38.7 ->
      1.38.8, its dependency list unchanged (only its version, resolved URL and integrity
      differ). Edited by hand rather than regenerated, as the pinned npm 10.9.9 would also
      have dropped the lock's `libc` fields. rea reinstalled and its tests run.
- [ ] **Dependabot alerts in pinned lockfiles** (M): 200 open on 2026-12-07 (7 critical, 102 high,
      70 medium, 21 low; 122 on 2026-12-02, as GitHub keeps finding more in the same pins).
      Where they are, which decides how soon each matters (docs/reference/security.md, "Why every
      program is pinned" and "A pinned version can have known vulnerabilities"):
      - **Haskap's own code, first**: done 2026-12-11, by steps 1 and 2 below. Desktop app's
        lockfile (desktop/electron): cross-spawn 7.0.6 -> 7.1.2 (critical, inside electron-
        builder's ^7), minimatch override 11.0.9 -> 11.0.10, and a new override `tar` 8.0.2
        (every 7.x is affected, so the override is the only fix; node-gyp's and electron-
        builder's ranges both accept it by override). config/kimi-code: ws 8.22.0 -> 8.23.2
        (high, inside ^8.18.0), with config/toolchains.yaml's lockfile_sha256 following.
        config/tool_search/requirements.txt: filelock 4.2.4 -> 4.3.0. Lockfiles edited by hand
        (npm 10.9.9 drops `libc` fields), integrity from the registry; `npm audit` now shows 0
        for kimi-code and 10 moderate for the desktop app (was 23 alerts including 1 critical,
        high and low). Left: the glob 7 chain in electron-builder (@electron/asar, rimraf,
        temp, electron-winstaller, app-builder-lib, dmg-builder), build tooling only; its fix
        is glob 14, which glob 7's callers do not fit, and npm's only offer is a downgrade of
        electron-builder. Revisit with electron-builder's next major.
      - **Catalog entries' lockfiles, the rest (173).** Nearly all transitive npm packages:
        cross-spawn (critical) in pi, promptfoo, promptfoo MCP, rea, Scientific Skills' node
        packages and Strudel; pi 28, Scientific Skills 25, Lighthouse CI 25, AI-Scientist-v3 19,
        promptfoo and promptfoo MCP 14 each, Motion Canvas 13, Slidev 9, rea 8, Marp 7, Strudel
        and Roo 3 each, Anthropic Skills 2, Qwen Code, Mermaid CLI and markdownlint-cli2 1 each.
        Each runs inside its entry's jail, with only its manifest's hosts and a grant rather than
        a key, so an exploit is bounded by the jail; it still matters for what the entry itself
        produces. Move each with a new pin of its entry, faithful to upstream (where the lockfile
        mirrors upstream's own, upstream's bump first, else an override documented in the
        adapter), reinstall it and rerun its tests (and a live run where its tests have one).
        Done 2026-12-11 for 11 entries, pins unchanged, by steps 1 and 2 (overrides in each
        adapter's package.json, the reason in its manifest): the critical cross-spawn is gone
        from pi, promptfoo, promptfoo MCP, rea and Strudel; pi (ws, protobufjs, brace-expansion,
        undici), promptfoo and its MCP entry (engine.io, mongoose, @hono/node-server, ws), rea
        (ws, minimatch), Lighthouse CI (minimatch, basic-ftp 6.2.6, tar 8.1.7, sequelize's uuid),
        markdownlint-cli2 (katex 0.18.2), Marp (basic-ftp), Mermaid CLI (dompurify 3.5.1, its
        manifest data too), Qwen Code (sharp 0.35.5), Slidev (dompurify, image-size 2.0.4).
        Each reinstalled here and its tests run (jailed and live tests skipped: no bubblewrap in
        the cloud container); Strudel's lock only checked (`npm ci --dry-run`), as codeberg.org
        is not reachable there. Left: promptfoo's basic-ftp 5 chain (high; get-uri needs a major;
        ftp proxy scripts only, dismiss or promptfoo 0.127.0), pi's minimatch and
        fast-xml-parser (moderate), rea's 13 moderates in release and dev tooling (dismiss),
        glob 7 under rimraf 3 in Lighthouse CI and Strudel (dismiss), Marp's extract-zip, zod 3
        and katex 0.17 (dismiss or a new marp-cli pin), Motion Canvas's Vite 4.5.14 and esbuild
        0.18.20 (needs a newer Motion Canvas pin). Found: the installer's npm drops
        NODE_EXTRA_CA_CERTS, so behind a TLS-inspecting proxy an entry install fails with
        SELF_SIGNED_CERT_IN_CHAIN.
      - Vite's in Motion Canvas and AI-Scientist-v3's inspector (their live previews) are mostly
        Windows-only (launch-editor, server.fs.deny bypasses): raise them when Windows work
        starts (section 8).
      How each alert is handled, cheapest first (the rules; each step ends with the entry
      reinstalled and its tests, and its live run where it has one, run again):
      1. **Refresh the lockfile at the same version.** Most alerts are in a dependency several
         layers down whose fixed release is inside the range the project already accepts:
         record that release in the lockfile; the project itself stays exactly as pinned.
      2. **Override that one package**, where the project's own range does not allow the fixed
         release: force the patched version of it alone, recorded in the adapter with why.
      3. **A new pin of the project** (a newer upstream release), only when neither works or
         upstream fixed it in a newer release: re-read the adapter against it (options, hosts,
         tools, hooks, self-update and telemetry switches), as docs/guides/entries.md "Moving
         a pin" says.
      4. **Dismiss with a reason** an alert that cannot affect anything as Haskap uses the
         package (build-only tools, Windows-only code before Windows support, a feature the
         entry never runs), written in GitHub's dismissal.
      Haskap's own dependencies go through steps 1 and 2 directly. Never by turning on automatic
      updates: an unchecked version breaks the adapter's controls and the entry's full feature
      set (security.md explains why).
- [x] **GitHub Actions pinned by tag** (S), low priority: done 2026-12-04. Every `uses:` in
      .github/workflows/*.yml is now the full commit SHA of the current release of the major the
      file used, with the tag in a trailing comment (checkout v4.4.0 and v5.1.0, setup-node
      v4.4.0 and v5.0.0, setup-python v5.6.0 and v6.3.0, upload-artifact v4.6.2 and v5.0.0,
      astral-sh/setup-uv v6.8.0), resolved from each repository's tags (the peeled commit for
      annotated ones). CI only; no test reads these files.
- [ ] **Haskap's mirror is not set up** (S), the owner's decision: installs fall back to a mirror
      of the pinned files only when one is set (`config/mirror.yaml` or `HASKAP_MIRROR`), and
      none is. On 2026-12-02 Scientific Skills could not be installed because paperclip's
      vendor replaced its wheel at its one unversioned address (0.8.26 -> 0.8.27; the pin was
      moved, commit d3a62a4b). Any pinned file whose upstream changes or vanishes breaks every
      new install the same way. `scripts/build_mirror.py` builds one; it needs a host (a GitHub
      release's assets, or any static host) and `config/mirror.yaml` pointing at it.

## 2. On this computer

- [x] **The whole suite on a full install** (S): done 2026-12-02 with all 116 entries
      installed (`scripts/run_tests.py -n 4`, 66 min): 19802 passed, 27 failed, 248 skipped. All
      27 settled: 21 fixed (above, section 1), 3 Copilot CLI tests caught mid-change by the
      extensions work (pass), and 3 that failed once under load and passed on three reruns each
      (test_bambooai_adapter's jailed run, review_gate's cancelled comparison, host_boundary's
      flag-like objective: watch them). The commits made after the suite started (Copilot
      CLI's extensions in hosted sessions, the test fixes) rechecked by every test module
      that touches the code they changed (71 modules): 1183 passed, 11 skipped. Left: Kokoro's Hebrew and fp32 fetch test runs only
      with its download hosts (huggingface.co, github.com) in HASKAP_NETWORK_ALLOW, about
      670 MB into the test's own store: not run (S); most of the 248 skips are network checks
      and optional data not fetched, not looked through one by one (S).
- [x] **Real installs of the Ubuntu-package entries** (S): godogen, gamedev-skills and
      scientific-skills installed 2026-12-02 from their Launchpad and snapshot.ubuntu.com
      addresses (Scientific Skills after its paperclip pin moved, d3a62a4b); their tests ran in
      the whole suite above.
- [x] **Real installs of the non-free entries** (S): with the owner's acceptance for testing
      (2026-12-02), `./setup.sh install entries:all` installed every entry, the non-free ones
      included (116 of 116 installed); their tests ran in the whole suite above. Unity's and
      Unreal's activation and a build are a live check (section 6).

## 3. Agents' own configuration

- [x] **Claude Code's project commands without the `/project:` prefix** (M). Done
      2026-12-02 (5dbdb68a): pin moved to 2.1.332 (stable channel, all four platforms checked);
      on that pin, its sha256 checked, the commands and skills are given by Haskap's read-only
      folder as `--project-config-root` with `--setting-sources project --strict-mcp-config`
      and no `--add-dir` of the working copy, so they load as `/<name>`. The bind route was
      rejected (a skill the agent writes mid-run under the working copy would be discovered and
      its hooks run unchecked); the root route finds no such skill (tested jailed, with a
      control run without the root). Any other binary keeps the plugin route. Left:
  - [ ] the root route checked on linux-x64 alone; check it on darwin-arm64/x64 and
        linux-arm64 (the flag's text is in all four builds).
  - [ ] macOS native (the person's own CLI, `native_claude.py` SUPPORTED_VERSION, 2.1.332 since 2026-12-21 as on Linux)
        keeps `/project:` names; check `--project-config-root` there before widening.
  - [x] older 2.1.328 comments in `claude_runtime.py`, `models.yaml`, `plan_names.py`, `audit.md`
        and some tests. Done (2026-12-11): each now says which version it was checked on and
        that it was not re-checked on 2.1.332 (nothing re-run offline); the pin, hashes and
        `native_claude.py` SUPPORTED_VERSION are unchanged. The version lists in
        `config/toolchains.yaml` and the sign-in comments already name 2.1.332 correctly.
  - [x] the old 2.1.328 toolchain is still in haskap-data (the owner's local data): Haskap had
        no code that removed an older Claude Code folder (`install_claude_code` replaces only
        the folder of the pinned version). Done (2026-12-11): `install_component` now removes,
        after Node, Codex, the Kimi Code CLI, Claude Code or the Copilot CLI is installed (or
        found installed), the folders of that family's other versions
        (`toolchain_install.prune_superseded`): only folders with Haskap's marker, named as the
        family names them, while the pinned version is installed and valid, never one a process
        runs from; configuration and sign-in folders are elsewhere and untouched
        (`tests/installation/test_claude_code_upgrade.py`). An older Haskap checkout sharing
        the data folder installs its own pin again at its next setup.
  - [ ] Claude Code's legal terms not re-read for 2.1.332.
  - [x] the short sign-in link (2.1.330+) not tested offline. Done (2026-12-11):
        `tests/subscriptions/test_claude_signin.py` runs a stand-in `claude auth login` that
        prints the short form and the full form, and checks Haskap shows the address as printed,
        waits for the code, passes it on unchanged, keeps it nowhere and completes on the exit
        (and ends on a refused code). Haskap needed no change. The short form's exact query was
        not read from a real run; the live Claude plan check still covers that.
- [ ] **Copilot CLI in an orchestrator: project language servers** (M), still blocked upstream:
      no release up to 1.0.119 (re-checked on its binary 2026-12-02) takes another LSP
      configuration path or can turn the project's `.github/lsp.json` off (docs: add-lsp-servers, lsp-servers). Language
      servers given in a plugin by `--plugin-dir` are read (1.0.115's `copilot help lsp`), but
      the project file wins a name clash. Revisit on each Copilot CLI release.
- [x] **Copilot CLI extensions are off** (M): given in its standalone run 2026-12-02, each file of their code checked by Haskap as it loads: a stub of Haskap's
      read in the place of its package's preloads/extension_bootstrap.mjs (it reads no
      NODE_OPTIONS), which restarts the extension's process in a Landlock domain of its own,
      checks every file it loads (import, require, worker threads; the bytes checked the bytes
      run) and runs Copilot CLI's own bootstrap unchanged; its package unpacked by Haskap in
      the run's cache, read-only. Its gates as upstream's -p run: task lines
      `copilot: --experimental` and, for a project's, `copilot:
      GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true`; launches approved by --allow-all as
      upstream's; an extension's request for the grant's variable denied by
      `--deny-tool=extension-env-access` (upstream's --allow-all otherwise grants it). Listed
      in docs/guides/entries.md; tested jailed (tests/entries/test_copilot_cli_adapter.py).
      Also given 2026-12-02 in an orchestrator's sessions (Bernstein, Ralph, Spec Kit) and in
      Gas City's terminal, the same way: host_agents reads the orchestrator's task for those
      lines (kept out of the orchestrator's task, as the trust lines are) and tells Copilot
      CLI's adapter, which unpacks the package in the hosted scratch's cache and writes the stub
      over its bootstrap there (sealed; an orchestrator's LaunchPlan carries no swapped file);
      the wrapper clears an orchestrator's own GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS (the
      person's line gives it). Gates as upstream's per mode: a headless session's as its -p run
      above; the terminal's as upstream's interactive session (`copilot help extensions`):
      loaded once the folder is trusted (Haskap trusts each folder it offers the terminal in,
      as before, so no trust question) and the launch approved (the --allow-all every session
      has, Gas City's --yolo too, approves every launch without saving one, so no "Launch
      extension?" question). What a session's folder is not given is named (no line; a headless
      one without the prompt-mode line), and a refused file in the orchestrator's outcome.
      Tested jailed: tests/entries/test_hosted_project_config.py (Bernstein's attempts, each
      worktree's extension loaded, its files checked, one refused and named, its process without
      the grant and unable to read the CLI's environment), tests/entries/test_gascity_adapter.py
      (a real city's polecat terminal loading its worktree's extension, checked, no question).
      Done 2026-12-10 (branch fix/copilot-extensions-left; the detail is in its commit):
      code an extension builds from a string is checked as it is built (new Function and its
      async and generator kin, vm's Script, runIn*Context and compileFunction, a module
      compiled from a string, a worker's `eval: true`), as its files are; an extension that
      asks for the grant's variable among its requestedEnvironmentVariables loads without it
      (Haskap's joinSession takes that name out, so it joins as where the variable is unset;
      the deny rule stays as the guard against a request made past it; only a request naming
      the grant's variable was ever refused: checked, others load); the person's own
      extensions (their Copilot folder's) are copied into the run's, checked as they load,
      those they turned off kept off (their settings' disabledExtensions, the one key read),
      nothing else of that folder given; in Gas City's terminal, `/extensions manage` and
      `/extensions mode` were checked with the real terminal: the choice cannot be saved and
      does not hold for the session either (Copilot CLI applies it only once saved; it says it
      failed), tested.
      Not possible: eval stays unchecked. A stand-in for the global eval turns every direct
      `eval(...)` into an indirect one (global scope, strict mode lost), which breaks code that
      reads its own variables through it, such as bundled packages' `eval("require")`; V8's
      only hook on eval's text is Node's own, not reachable from JavaScript, and Node's flag
      there refuses eval rather than checking it. So the string checks are not a boundary
      against an extension set on getting past them. pi and Roo Code still check no
      string-built code (their own items, if wanted). By design: the task line stands for
      upstream's `--experimental` and `/settings experimental on` alike (the settings file is
      read-only), and a run's change to the person's extensions stays in the run (a copy: a
      jailed run must not write code their unjailed Copilot CLI would run later).
- [x] **pi in an orchestrator: filters still named** (S): a package entry's filters are given
      file by file (injail/pi_filter.py, pi's own matching rules), but a filter with brace,
      bracket or extglob patterns, a manifest glob entry, or an ignore file in a folder pi would
      read it from is still named, not given.
      Done (2026-12-05): with the pinned pi in the session's command, pi's own code computes a
      filtered package (`injail/pi_filter.mjs`: its `DefaultPackageManager.collectPackageResources`,
      its own minimatch and ignore, Node's globSync), so every pattern, manifest glob and ignore
      file is given as pi loads it. The computation in Python stays for when that cannot run
      (and names what it cannot compute, as before). Checked against the installed pi 0.85.1
      (`test_a_hosted_pi_is_given_by_pis_own_code_what_this_could_not_compute`).
- [ ] **OpenCode in an orchestrator on a machine, for real** (S): a hosted session's plugins and
      plugin packages are given on a machine (what comes back leaves out the places bound
      read-only over a written one: `remote._map_mounts` "covered"), tested in pieces (the
      mounts, the fetch, the mirror) but never in one real run on a machine.
      Still not run (2026-12-10): Gas City's polecat, the OpenCode orchestrator the real tests
      drive, needs an 8 GB scope that does not fit the 8 GB VM this PC's runs are capped at; see
      section 4, "Real runs still to do on this PC", step 3.
- [ ] **Copilot CLI plugin copies read-only** (S), kept on purpose: upstream still re-reads
      plugins during a session (`/lsp reload`; reload on trust, `/cd`, `/restart`, resume, and
      since 1.0.69 without a restart), with no load-once option. Revisit when one exists.
- [x] **Copilot CLI pin 1.0.112 to 1.0.119** (S): done 2026-12-02 (commit 6ae4ad2e). Checked on
      the pinned binary, offline: a repository's `env` is applied from user settings only and
      Haskap never gives it; workspace MCP files read as JSONC as upstream does; a hooks file's
      hooks get its folder as COPILOT_HOOK_DIR; extensions off by `extensions.enabled` (since
      given, checked: above);
      `--plugin-dir` hooks in an untrusted folder only ever Haskap's own checked copies.
      Left small: inline repository-settings hooks see Haskap's hooks folder as
      COPILOT_HOOK_DIR (upstream leaves it unset for them); a plugin's own `.mcp.json` is still
      read as strict JSON (not probed whether upstream takes JSONC there).
- [x] **OpenCode plugin packages** (S): packages by `http:`, or by ssh / `git://` on hosts other
      than github.com, gitlab.com and bitbucket.org, are named, not given; installed package
      folders stay the run's to write (each load checked again). Its preload still relies on
      Bun's undocumented `BUN_INSPECT_PRELOAD` (no documented preload reaches the compiled
      OpenCode: it turns bunfig autoload off; `BUN_OPTIONS` is Bun's documented route for
      compiled executables). OpenCode's current `dev` installs plugins in-process with
      @npmcli/arborist (`ignoreScripts: true`); check which way the pinned version does before
      widening what is given.
      Done (2026-12-05), with the owner's go-ahead for plain http: the pinned OpenCode 2.2.7 installs
      a plugin package in-process with @npmcli/arborist, scripts off (packages/util/src/npm.ts
      reify), as Haskap's install does. Given now (`injail/project_config.py`): a tarball by
      `https:` (its host on 443) or plain `http:` on port 80 (its host also as
      `LaunchPlan.http_hosts`, relayed by the way out one request per connection; npm sent
      through it by `HTTP_PROXY`), npm aliases, `gist:` and `sourcehut:`, and a repository by
      ssh, `git://` or `git+http://` on any host, installed from the same repository over https
      (`https_of_git`, which pi's git packages share; npm's `git+ssh://git@host:path` read too).
      Hosted sessions carry the http hosts (`Hosted.http_hosts`, each orchestrator's plan). Still
      named: an explicit port, a user other than git, an odd path (and a private repository
      reached by the person's ssh keys, which stay out of the run).

## 4. Machines

- [x] **A machine reached by SSH alone, on a real machine** (S): done 2026-12-02 on a Debian 13
      VM under KVM on this computer: `harness machines add --without-incus` (Ansible,
      `machines check`: ready), then a host workflow's gitleaks `scan` step on it
      (`harness host run --machine`): the step ran in the VM's step user's sandbox and found the
      planted key, the same finding gitleaks gives run by hand here. After the nftables fix
      (74f7954a), DuckDB's UI there as a live preview too: its page served here through the
      preview bridge, the step stopped at its time limit, nothing left on the machine.
- [x] **What a machine without Incus does not give** (M): done 2026-12-04 for what can be done
      faithfully; one part stays not given, by decision.
      - The cloud-init snippet (`harness machines new --without-incus`, Machines page "New VM or
        server, without Incus"): it writes the same `prepare_ssh.sh` the playbook runs (0700,
        root's) and runs it on first boot with `haskap-steps` and your public keys, which the
        script keeps root-owned under `/etc/ssh/haskap`. No join code and no expiry (it holds
        only public keys); the machine is added by its address once it is up
        (`harness machines add haskap-steps@ADDRESS --without-incus --prepared`), its host keys
        pinned from your own login, nothing installed from here.
      - A step's measurement (`harness/compute/ssh_remote.py`): it runs as a launch through the
        same code as a step (`harness.entries.remote`): the step user's bubblewrap jail, no
        network (`--unshare-net`), only its workspace, outputs and logs writable, held to the
        measurement's memory by a systemd user scope (MemoryMax, no swap) and to its CPU and
        wall seconds by the same `ulimit -t` and `timeout -k 5` as in an instance (exit 152 and
        124 mean the same). The scope's cgroup gives the peak memory and an OOM kill, saved as
        `memory` in the result. A machine without a working sandbox or scope is refused with why;
        nothing runs outside it. Differences, said: stdout and stderr are files of the run's
        logs (read up to 4 MiB), the workspace is shipped and dropped after.
      - Not given, by decision: a paused step's snapshot. Incus snapshots an instance's disk and
        there is no instance; a sandbox there keeps nothing between runs but its places, which
        come back to this PC whenever it ends, stopped included, so no state is lost for a
        resume. A snapshot of the processes would be CRIU, which needs CAP_SYS_ADMIN, ptrace and
        /proc writes that the sandbox never gives, and copying the places is not a process
        snapshot. The paused step's outcome says so (`snapshot` in its "exited" event) and the
        machine's detail says it.
      - Not run yet on a real machine: the measurement's scope readings (the tests run the real
        jail and the real agent here with the scope's limit stood in for, and the readings
        through fakes) and a first boot from the snippet. Both run 2026-12-10 (a step's scope,
        the measurement code having been deleted on 2026-12-06): see "Real runs still to do on
        this PC" below.
- [x] **A scanner step that scans an empty folder** (S): done 2026-12-04. A host workflow is
      now refused at load (`harness.host.workflow.parse`) when an entry node runs a scanner's
      entry point (working-copy mode ro, scan-findings output or a declared check, no files
      output) with workspace not `shared` and no inputs, check or Library items; the sentence
      names the node and says to set workspace `shared` or give it inputs or Library items.
      Planner-written workflows always have inputs, so they load as before (test:
      tests/host/test_empty_scan_folder.py; two gitleaks nodes in test_host_modifiers.py now
      say `shared`).
- [x] **A real Incus server** (M): done 2026-12-02 inside a Debian 13 VM under KVM on this
      computer (the owner chose a VM over installing Incus here; Haskap's pinned Incus client
      installed here with their OK). Five bugs found on the way and fixed, each with a test:
      - `prepare_incus.sh` failed on every Debian 13 / Ubuntu 24.04 machine (their Incus 6.0
        LTS has no `image copy --reuse`), and could not be run again after a failure; a failed
        setup said only Ansible's recap line (commit 0d10a0ff).
      - Every step left its Incus instance behind, some still running: "exited" went out
        before the delete, and the run's end cut the delete short (commit 5bc1c239).
      - A host workflow's step ended on 32 of the 51 controls runs note (ZAP's exposed proxy
        port, account keys, withheld passwords, containers, stacks, previews...): the strict
        event took 19 and required a grant (commit 124d9fa6).
      - A jail with its own network (DuckDB's UI) was refused on both machine kinds: neither
        had nftables (commit 74f7954a; the image's pin changes, so machines rebuild it when
        set up again).
      - Setting a machine up again made a second record under the same name, and steps naming
        it were refused (commit 2eee8382).
      Then, for real on the VM: a gitleaks step in an instance (finds the planted key, nothing
      left behind, twice in a row); OWASP ZAP's proxy through the tunnel (example.com and
      ZAP's own API UI browsed through 127.0.0.1:8080 here; stopped at its time limit, its
      instances deleted); DuckDB's UI as a live preview (its page served here through the
      preview bridge from the jail in the instance).
      Not run there yet: Gas City in an instance on the real Incus machine; ZAP's proxy driven
      by a real browser (it was checked with HTTP requests through the tunnel).
      Not settled: twice an `incus create` through Haskap's client hung for 120 s, both times
      right after an instance was deleted mid-run; later creates took 4 s. Not reproduced
      since the fixes above; watch for "Incus did not answer in 120 s (create)".
- [ ] **Rented machines from third-party providers** (M): a rented VM or bare-metal machine
      (Lambda, Hetzner, DigitalOcean, AWS, Google Cloud, Azure, OVH) with root, systemd and
      Debian 13 or Ubuntu 24.04 or later should already work as "a machine you can log in to",
      with Incus (unprivileged containers need no nested virtualization) or without it (the
      cloud-init snippet). Never run on one yet. To do, per provider:
      - add one and run steps on it, both kinds (with Incus, and without);
      - a short guide on docs/guides/machines.md: which image to pick, its SSH user, where its
        user-data (cloud-init) field is and whether its images read it, the firewall or
        security group to open (SSH only), and what it costs while stopped;
      - say plainly which offers cannot work and why (no root or systemd, a container rather
        than a VM: see "Container-style GPU rentals" below).
      Facts to check on each provider, not from memory: its default SSH user per image, whether
      its Debian and Ubuntu images run cloud-init from user-data (Google Cloud's Debian images
      may not), and whether a stopped machine keeps its disk and address.
      Needs: the owner rents one of each kind to test, or picks which ones matter.
- [ ] **Rented machines made from Haskap** (L), wanted by the owner (2026-12-04: it saves the
      person money, as a machine runs only while their steps need it): today a rented machine is
      made by hand in the provider's console, then added by its address. Haskap could instead
      make, start, stop and delete one with the person's provider account (AWS EC2, Google
      Compute Engine, Azure VMs, Hetzner Cloud, DigitalOcean, Lambda Cloud: each has an API for
      it), with the cloud-init snippet as its user-data, its address added and its host key
      pinned from the provider's console output, and stopped when idle so it costs only its
      disk. Each provider's account would be a connection of its own, its key kept as the
      others are. Still for the owner (proposed, to confirm): which providers first (Hetzner
      Cloud and AWS EC2: one simple and cheap, one the most used); spending (a monthly limit the
      person sets, a confirmation before each new machine, and the estimated price per hour
      shown); GPU types (none at first; then the providers' NVIDIA ones, with GPU machines
      above).
- [ ] **Real runs still to do on this PC** (M), each on a local VM, one VM at a time (not
      while the suite runs), in this order:
      1. A step's measurement on a machine without Incus (`harness/compute/ssh_remote.py`), on
         This PC's Linux VM: the scope's memory peak and OOM kill read for real, and the CPU and
         wall limits (exit 152 and 124).
      2. A first boot from the "without Incus" cloud-init snippet (`harness machines new
         --without-incus`) in a local VM, then `harness machines add ... --without-incus
         --prepared` and a step on it.
      3. On the real Incus machine (a Debian 13 VM with Incus, 8 GB): Gas City in an instance;
         ZAP's proxy driven by a real browser through the tunnel; OpenCode in an orchestrator
         on a machine (section 3).
      Then the hosted Copilot CLI session's home and plugins on a machine (below), which is
      code first.
      Done 2026-12-10, 1 and 2, on this PC (one VM at a time, each removed after):
      1. `harness/compute/ssh_remote.py` no longer exists (the measured-command code went with
         the old system on 2026-12-06), so what was run is its successor: catalog entries placed
         as steps on This PC's Linux VM (`HASKAP_REAL_VM=1 tests/machines/test_real_ssh_steps.py`,
         VM 4 GB / 2 cores, through placement.run -> kvm_vm.use -> ssh_machine.run). 5 passed:
         peak read 308 MB for 300 MB held 2 s in a 512 MB scope, 308 MB for one that ended at
         once; 700 MB asked in 256 MB: the kernel's OOM kill read (`exceeded`, peak 256 MB, the
         run failed "used more than its memory limit of 256 MB"); a 15 s time limit stopped it
         ("stopped at its time limit (15 s)"); no scope, failed unit or process left there.
         There is no CPU-seconds limit for a step anywhere now (exit 152 was the deleted
         measurement's `ulimit -t`); the wall limit is the step's time limit. Three bugs found
         and fixed, each with a test:
         - a step with no limit of its own was fitted on a machine reached by SSH alone against
           an instance's default 4 GB, not its manifest's memory: every such step was refused on
           This PC's Linux VM of 4 GB (guest 3.8 GB), the default on a 16 GB PC
           (`Launch.need_mb`, `placement.misfit`; test_machine_fit.py);
         - an OOM kill there was recorded as not exceeded with peak 0 (systemd stops the scope
           at once, before the agent's next sample), and its failed unit stayed on the machine:
           the agent now reads the scope's result and MemoryPeak from systemd, then resets it
           (test_ssh_machine.py, test_remote_entry.py);
         - the peak of a step that ended between two samples read 0: a holder (a shell waiting
           on a pipe from the agent, outside the jail) keeps the scope until it has been read.
      2. `harness machines new --without-incus` (throwaway HOME and SSH agent), its snippet as
         the user-data of a Debian 13 VM's first boot (50 s), its host key checked against the
         console's fingerprints, `harness machines add haskap-steps@127.0.0.1 --port P
         --without-incus --prepared`: ready; `machines check`: ready; a step on it completed
         (peak 108 MB in its 256 MB scope); `machines remove`
         (`HASKAP_REAL_VM=1 tests/machines/test_real_snippet_machine.py`, 1 passed). No bug.
      3. Not run. Gas City's manifest asks a scope of 8 GB, so its instance (8.25 GB with the
         overhead) does not fit the 8 GB VM this PC's runs are capped at (placement.misfit
         refuses it; a VM of about 10 GB is needed, as test_real_vm.py uses). OpenCode in an
         orchestrator on a machine is Gas City's polecat in the real tests (the same limit);
         Bernstein or Ralph (4 GB) would fit, but there is no run of a hosted session's plugins
         and packages on a machine to drive yet. ZAP's proxy through the tunnel with a real
         browser needs the Incus machine set up again and ZAP's image pulled there; left for a
         run of its own.
- [ ] **GPU machines** (M): code done offline: `prepare_incus.sh` installs NVIDIA's container
      toolkit (pinned version and signing-key fingerprint, `config/toolchains.yaml` `incus:
      nvidia_toolkit:`) only on a host with an NVIDIA GPU and driver; an instance that asks for
      a GPU gets `nvidia.runtime=true` and the card. Left: see on a real machine that the
      restricted project accepts `nvidia.runtime` and a CUDA program runs in the container.
      Needs: a rented NVIDIA machine (it also opens section 5's GPU checks).
- [ ] **Container-style GPU rentals** (L): RunPod, Vast.ai, Modal: refused, with reasons. Left:
      a sandbox that works inside such a container, if one can (never by loosening it), and
      the refusal seen on a real pod. Needs: a pod for the last part.
- [ ] **A hosted Copilot CLI session's home and plugins on a machine** (S): its hooks,
      repository settings and plugins are named, not given, on a machine. Needs the session
      service to write a folder the step's container sees read-only, inside the machine.
- [x] **A local VM on a Linux PC** (M): code done offline 2026-12-04
      (`harness/machines/kvm_vm.py`, docs/guides/machines.md "This PC's Linux VM"): on a Linux PC with
      a /dev/kvm the user can open (refused plainly otherwise, never sudo), the distribution's
      QEMU (>= 6.2, seccomp sandbox on, no default devices) boots the pinned Debian 13 amd64
      qcow2 (`linux_vm_image:`, the real-VM tests' image, size, sha256 and sha512 checked before
      each start) on a per-VM overlay; cloud-init seed (0600, deleted after the first boot)
      gives one unprivileged user whose only key is Haskap's own (root's, /etc/ssh/haskap) and
      the host key made here, pinned under an alias before the first boot; SSH on a loopback
      port forwarded by QEMU, the guest's network restricted after its first boot. Once set up
      it is a machine reached by SSH alone (kind "ssh", "vm": "kvm"), started for a step placed
      on it or a check and stopped when idle or on quit; memory and cores scaled to the PC,
      settable; `harness machines vm ...` on Linux and the Machines page's card (same card as
      the Mac's). Unit tests: tests/machines/test_kvm_vm.py (34). Left: a real boot
      (`HASKAP_REAL_VM=1 tests/machines/test_real_kvm_vm.py`) on a PC with KVM: the cloud
      container has no /dev/kvm (no vmx/svm) and its proxy refuses cloud.debian.org, so it was
      not run. Not done: Incus inside the VM (steps use its bubblewrap sandbox), an arm64 pin.
      Real boot done 2026-12-04 on this PC (Ubuntu 26.04, QEMU 10.2.1): it first failed, as
      QEMU ended right after GRUB. With `-nodefaults` the guest had no display adapter, and the
      pinned Debian image resets without one (`-no-reboot` then ends QEMU). It now gets one
      plain `bochs-display` (no legacy VGA, `-display none`), and the real test passes: set up,
      booted, SSH with its pinned host key, checked as a machine, network restricted, stopped
      and started, removed (1 min 41 s).

- [x] **The real-VM tests** (`HASKAP_REAL_VM=1 tests/machines/test_real_vm.py`), run 2026-12-02:
      10 passed, 2 skipped (the pinned Podman/Docker CLI and Gas City/OpenCode were not
      installed yet). Two cases were stale: they expected PostgreSQL's MD5 and MySQL 8.4's
      caching_sha2 full authentication to log in over a self-signed certificate, which Haskap
      has refused since 2026-11-28; brought up to date (commit 6b3d6c60).
- [x] **Passwords over TLS that cannot be checked** (S), the owner's decision: since 2a98308a
      and 55085642 (2026-11-28) Haskap gives a database password as MD5, in clear, or by MySQL
      8's full authentication only over TLS checked for the server's name. Without Haskap,
      `psql` and `mysql` (sslmode/ssl-mode prefer) log in to a server with a self-signed
      certificate; under Haskap they are refused, with the reason. A deliberate trade of the
      "works as without Haskap" promise for not handing a password to whoever answers; decide
      whether to keep it, or offer a per-account "trust this server's certificate" setting
      (pinning its fingerprint) so self-signed servers work again.
      Done (2026-12-11): the refusal stays by default; a database account can trust its
      server's certificate by its SHA-256 fingerprint (Change, Server certificate: Look up its
      certificate shows the whole fingerprint, then Trust this certificate; Forget it). The pin
      is kept with the account for the host:port it names (dropped when that changes), set only
      by the owner's same-site API, never a field a run is given or sets. The key gate takes a
      certificate that fails its name check only when its leaf's SHA-256 equals that account's
      pin (constant-time), for that account's password alone; the refusal now names the
      fingerprint the server showed and where to trust it, or says it is not the one trusted.

## 5. Hardware this computer does not have

Each needs the hardware; the owner chose to leave these open for now (2026-12-02).

- [ ] NVIDIA GPU, each never run for real (their CUDA environments build and import here):
  - godogen's local generators (L): `gen3d` (TRELLIS.2), `gen-moves` (Kimodo), `qwen-image`,
    `qwen-tts`, Kimodo's basic move-set bake and its text encoder setup. Blackwell (sm_120) is
    not built for, as upstream's README says.
  - DiffDock's ESMFold path in Scientific Skills (L): a real fold (OpenFold's CUDA extension
    compiles on the pinned CUDA 11.7 toolchain).
  - Paper2Video in Paper2All (L): untested end to end (its cursor step hard-codes
    `device="cuda"`); its Hallo2 talking head is not wired yet: it needs an environment of its
    own (PyTorch 2.2.2 for CUDA 11.8), its weights and a 48 GB GPU.
  - Kokoro TTS, Docling and AIDE on CUDA (L each): their CUDA layers install only with an
    NVIDIA GPU and fall back to the CPU here.
- [ ] arm64 Linux, each built from pinned parts and checked under emulation only (S each):
      VideoLingo (its sphn built from source), Penpot and Strix installs and runs; MLT's arm64
      image; the Android SDK and Android Skills through the pinned qemu-x86_64.

## 6. Live checks on the owner's accounts

- [~] **Claude Code on a remote machine on the Claude plan** (S): the owner allowed using the
      plan (2026-12-02); run on a local Debian VM as the machine (the test VMs of section 4 were
      shut down and removed after the session ran out of memory: boot one again from the
      real-VM tests' cached image and add it, `harness machines add`). The pinned Claude Code
      2.1.332 is installed; Haskap's Claude connection is not signed in yet. Needs: the owner
      runs the sign-in once in a terminal (an interactive browser sign-in; copying this
      computer's own `~/.claude` sign-in would share one rotating refresh token between two
      clients):
      `CLAUDE_CONFIG_DIR=haskap-data/state/claude-code/config
      haskap-data/toolchains/claude-code-2.1.332-linux-x64/package/claude auth login --claudeai`
      (Settings, Models, Sign in with Claude shows the same command).
- [ ] **Every connection and every workflow, live, solo and in a crew** (L), asked for by the
      owner (2026-12-04): whether Haskap really works on each connection it says it supports,
      and whether each workflow's steps behave as they should on it, checked live rather than
      against stand-ins.
      - Connections (docs/models/providers.md): Claude plan, ChatGPT plan, Kimi Code, GLM Coding Plan,
        GitHub Copilot, Anthropic API, OpenAI API, Kimi Platform API, GLM API, OpenRouter, and a
        local model. For each: connect, the model list, a Haskap conversation, a plan, a run,
        usage and limits read, disconnect.
      - Every workflow: each catalog entry in a run on each connection it can use (as
        `scripts/live_entry.py` does for one), and in a workflow of several steps:
        - chaining: one step's outputs reach the next, parallel steps join, a step waits for
          what it needs;
        - interrupting: Pause, Stop and Resume at each kind of step, a run cut off when Haskap
          quits, a new message while a step runs;
        - out of usage mid-run (the plan-limit pause, then Try again);
        - review and approval in each mode (Ask, Checks pass, Full auto);
        - a changed plan mid-run.
      - Both modes: solo (one Haskap), and in a crew of at least two Haskaps, with steps owned
        by different people. In a crew, on top of the above: a step offered, accepted and
        declined; Crew work in each mode; out of usage moving a step; a missing entry (both
        rules); a step that waits too long (each choice); someone taken out, leaving, the crew
        ended; and "Don't wait".
      Record each result (connection x entry x check, solo or crew) in a table in
      docs/testing/live-testing.md, with the date and version. Extend the live scripts to drive
      workflows and crews, rather than running thousands of combinations by hand. Needs: the
      owner's go-ahead and accounts for each connection (plan usage and API spend: a limit per
      connection), and a second Haskap for the crew runs (a second computer, or two on one).
- [ ] **The refusal cycle on every connection, live** (L), asked for by the owner (2026-12-07):
      that each way a provider can refuse a request is understood and handled end to end, as
      docs/models/providers.md ("Usage limits and Try again", "Refused API keys") and
      docs/models/billing-and-limits.md ("Plan-limit pauses") say, checked against each
      provider's real answers rather than stand-ins.
      - Connections: the Claude plan, ChatGPT plan, Kimi Code, GLM Coding Plan and GitHub Copilot;
        API keys for Anthropic, OpenAI, Gemini, Qwen, the Kimi Platform, the GLM API and
        OpenRouter; and a local model.
      - Refusals, each where the connection has it: a usage limit with the provider's reset time
        and one without; a rate limit (429); a balance used up or the provider's own spend limit;
        a wrong key or a key from the other region; a refused OpenAI organization or project, or
        Anthropic workspace; a model the account isn't given; an ended sign-in or an expired
        plan; a model that does not do its step (declines it, will not use the project, says it cannot:
        harness.host.subcycle, built and tested with stand-ins 2026-12-24);
        a provider outage; a local model's server that is down; and Haskap's own API spending
        limit (Haskap's, never recorded as the provider's).
      - The cycle, for each: the real answer classified right (harness.subscription.classify;
        a refused request never counted as usage); every card, picker, Haskap and run setup
        saying the same sentence; Unavailable until the provider's reset time, with no polling,
        the next real request deciding; Try again letting one request through, the limit
        cleared everywhere when it completes, and after 3 refused tries in a row Try again only
        15 minutes after the last; one refused model making only that model Unavailable; a run
        at a limit pausing, then going on (Try again, or a backup model in its profile's order),
        and in a crew its step moving to a teammate when the rule says so; the record kept
        across a restart; replacing or removing a key starting afresh.
      - Only one connection, refused while a catalog entry's workflow runs: there is no backup
        model and no other model family, so check that the run pauses where it is with a plain
        sentence (what refused, until when, what to do), keeps every finished step and output,
        and goes on from that step when the limit ends or Try again lets a request through;
        that a step a provider refused on its safety rules, with no other family to move to,
        asks the person rather than failing silently or retrying forever; that a change
        nobody else can review is marked not reviewed, so only the person can approve it; and
        the same in a conversation with Haskap and in each of the host agents an entry runs on.
      - Detection, tested for every connection: a test per connection that feeds each refusal's
        real answer (status, headers, body, and the client's own words for the plans: Claude
        Code's, Codex's, Kimi Code's, Copilot CLI's) through the code that reads it, and checks
        the kind it is read as, the reset time taken (only ever the provider's) and the sentence
        said; so a provider changing its wording or a client changing its output fails a test
        rather than a person's run. Run from the fixtures above, offline, in the suite.
      - How: provoke what can be provoked cheaply (a wrong key, the wrong region, a model id the
        account lacks, Haskap's spending limit at a few cents, a stopped local server, no
        network); capture once each provider's real answer to what can't (a reached usage limit,
        a rate limit, a used-up balance) and keep it as a test fixture, so the stand-ins replay
        real shapes from then on. Record each result (connection x refusal) in
        docs/testing/live-testing.md with the date and version. Needs: the owner's go-ahead and
        accounts for each connection (plan usage and a little API spend).
- [ ] **Codex Security Cloud** (M): whether chatgpt.com accepts Haskap's ChatGPT sign-in token
      for its Cloud API and its findings connector, and the real connector's tool list. Needs: a
      ChatGPT sign-in, and the owner's go-ahead.
- [ ] **Stable Audio 3 in godogen** (M). Needs: a Hugging Face token with the model's gate
      accepted.
- [ ] **Unity and Unreal** (S): a real serial activation (to confirm where Unity's licence file
      is written) and a real Unity or Unreal project build. Needs: the owner's Unity serial or
      Epic account.
- [ ] **Every model-calling entry on every connection** (M): run
      `tests/entries/test_routes_every_entry.py` (offline) on a machine with every entry installed.
      On 2026-11-23 a fresh Ubuntu 25.10 container installed 75 of 98 entries and every cell that
      ran passed; the rest download from hosts that container could not reach (the TeX mirror,
      Blender, Unity, .NET, Hugging Face, Launchpad, LibreOffice, DuckDB's extensions, Google
      Chrome). Needs: a machine that reaches them.
- [ ] **A beta test with outside users** (M): the guide is docs/testing/beta-testing.md and the
      issue forms are in `.github/ISSUE_TEMPLATE/`. Needs: testers invited.

## 7. macOS

- [ ] Native macOS for every entry that can run natively, the Mac's Linux VM for the rest,
      tested on a real Mac (L).
- [ ] The Mac's Linux VM with the Claude plan and previews: built and tested with stand-ins; a
      real run on a Mac. Still refused there: other plans' sign-ins in a sandbox, and agents in
      jails of their own.
- [ ] Per entry on macOS (each needs a Mac): rea's `npm ci`/compile and a run; gpt-researcher
      (three source-only packages, needs a build sandbox or wheels); zaproxy natively (Java on
      a pinned JRE); pandoc's TinyTeX on a Mac and its other languages' hyphenation; Vale's Typst
      files (typst2vast has no release build); lychee's mail checks through the VM; Hermes
      Agent's webhooks (a parent that listens and hands the socket over); Codex Security's
      Sonar import on Intel (no upstream build); Codex's Mac app.
- [ ] macOS pins where entries and local model runtimes list only Linux today (S per entry).

## 8. Windows (L), after Linux and macOS

- [ ] Native Windows support (a sandbox for Windows, or WSL 2), Haskap's controls there, every
      entry's Windows parts; goose's data folder.
- [ ] The native backend on a real Windows PC: it is built (entries in an AppContainer and job
      object of their own, harness/platform/windows/windows_jail.py, windows_sandbox.py, windows_launch.py,
      behind readiness checks that refuse every entry until they pass; the desktop app's default
      backend, on the installer's own Python and locked packages, with Docker as the opt-in
      HASKAP_DESKTOP_BACKEND=docker). Run `py -3.12 scripts\windows_check.py` on Windows 10 and
      11 (x64 and Arm) and fix what it finds; run the installed app on Windows 11 on Arm (its
      x64 Python under emulation); check each entry pinned for Windows live.
      Refused on Windows today, each with its reason: entries whose tools read the public web
      themselves or need interception, a display, a browser, containers, the GPU, a live preview,
      a login shell, and the exec-time command check.
- [ ] Open on Windows, to settle on a real PC: whether a grant's ACL change follows junctions out
      of the granted folder; harness/github/drafts.py still locks with fcntl.
- [ ] Windows pins in each entry's install section (S per entry). Pinned: gitleaks, osv-scanner,
      vale, opencode (x64 and Arm), opengrep, goose, auto-editor (x64), ruff, shellcheck, typos,
      pandoc, syft, trivy. The rest have no Windows build at their pinned version, need a Python
      shim or Linux-only extras, or are refused on Windows.
- [x] Linux containers on Windows: this PC's Linux VM (harness/machines/windows_vm.py), a WSL 2
      distribution of Haskap's own, else Debian in a pinned QEMU, where Strix, AI Scientist v3,
      Penpot and the skill packs' container skills (Scientific Skills, Knowledge Work, Trail of
      Bits) run. Both passed tests/machines/test_real_windows_vm.py on Windows 11 (2026-12-19:
      WSL 2 set up in about 2 minutes, QEMU in about 9 under TCG with 1 GB and one core), each
      running mutmut and mini-SWE-agent through Haskap's broker in their jails there, and a
      memory change holding from the next start.
- [x] The Windows desktop CI jobs pass (x64 and arm64, 2026-12-03; see section 1).

## 9. Crews (new)

Working together on one conversation across people's own Haskaps ([docs/guides/crews.md](docs/guides/crews.md),
`harness/crews/`). Built on branch `feature/crews` (2026-12-03).

- [x] **Turning it on** (S): off by default; on with the owner's password and an emailed code.
- [x] **Your people** (M): added with a one-time link (10 minutes, one use) and six emoji both
      people compare; Iroh (QUIC, Ed25519 keys) between Haskaps, n0's relays when no direct path.
- [x] **Crews and their rules** (M): "New crews start with" defaults, each crew's rules set by its
      lead; @mention a person to bring them in; hand over the lead; pause your steps or all.
- [x] **One conversation, many copies** (M): the host's Haskap holds it, members keep a copy kept
      in step (events, then a snapshot when a copy falls behind); members' messages said as theirs.
- [x] **Steps on each person's Haskap** (L): plan steps with an owner, offered to that Haskap with
      the working copy, run there on their own connections, the change sent back as a checked Git
      patch and applied, Haskap's checks after; a stopped run takes the offer back.
- [x] **Crew work** (S): Ask / Checks pass / Full auto per member, capped by the crew's rule;
      entries that ask for confirmation are never started for you.
- [x] **A yes before a new plan starts** (S): from the people the crew's rule names.
- [x] **Out of usage** (M): a step moves to a teammate whose Haskap can run it (crew rule).
- [x] **A teammate without a step's entry** (M): the step is still theirs; their Haskap asks them
      to install it (plan card, Yes and install, Install and run; or installs it when they let the
      crew's plans), a sign-in to do first waits too; the step waits as long as the crew's rule
      says (15 minutes to 1 day), then runs on the host's Haskap, moves, or ends. The host's plan
      card says who needs what (Run it here instead, Give it to), and its strip shows each waiting
      step (Run it here, Give it to).
- [x] **Nobody waits for an install** (M), for hackathons: the crew rule "When someone's Haskap
      doesn't have a step's entry", by default **Use what's installed**: a coding agent their
      Haskap has stands in for the one planned (same group and entry point, same required inputs
      and outputs), else the step runs where its entry is installed (the host's Haskap first,
      else a member's), and the plan card says so, with the install offered for next time; at run
      time, an offer that reaches a Haskap without its entry goes on the same way at once. **Ask
      them to install it** keeps the behaviour above. (Branch `feature/crews-no-wait`.)
- [x] **Teammates' agents** (S): shown as "Person's Agent", with **Save a copy**.
- [x] **Emoji that cannot be searched for** (S), asked for by the owner (2026-12-05): the six
      emoji (36 bits) came from both keys and the link's secret only, so someone who changed the
      link on its way could search, within its ten minutes, for a key that made both sides'
      emoji agree. Done: commit-then-reveal (`crews/invite.py`, `node.py` add.reveal): the
      joiner's Haskap sends only the SHA-256 of 32 random bytes with its opening, the inviter
      answers with 32 random bytes of its own, the joiner then reveals its bytes, which must hold
      to the commitment (else the adding ends), and the emoji come from both keys, the secret and
      both values: one guess in 2^36. Links are version 2; an older Haskap is refused in words
      that say to update. The inviter's page waits for its emoji. `tests/crews/test_crews_core.py`,
      `test_crews_node.py`; docs/reference/security.md (and its translations) and docs/guides/crews.md say so.
- [ ] **Two computers on different networks** (S): every check so far runs Haskaps on one computer
      (and the transport tests through Iroh on loopback). Needs: a second computer, to see a
      relayed connection and a step's offer, run and result across it.
- [x] **Phone pairing** (L): done as opening Haskap from another device (2026-12-10): the HTTPS
      gateway, a device certificate per device, and From anywhere through Tailscale or another
      VPN. Checks on real phones are in section 11.

### Crews: errors and validation (audit, 2026-12-04)

A read-only audit of `harness/crews/` and its routes. Items 1 and 4 were confirmed in the code;
the others are from the audit, to confirm when they are fixed.

Items 1 to 19 are fixed on branch `feature/crews-hardening` (PR #60, with tests in
`tests/crews/test_crews_hardening.py`). The Crews tests' shared helpers moved to `conftest.py` and
`tests/crews/step_world.py` on `feature/crews-test-helpers` (PR #61, on top of #60).

Can break a crew:

- [x] **A big catch-up message stops syncing for every crew** (M): catching up a member
      (`node._deliver_to`: up to 400 events, or a snapshot of 400 messages) can pass the 2 MiB
      frame limit (`wire.MAX_FRAME`); `BadMessage` isn't caught, so the round halts every time.
      The same for `_h_sync`'s answer. Done: events go in batches under 1.5 MB
      (`crew.batches`); a snapshot or event too large for one is cut to fit (`crew.fit`: older
      messages, then the least-needed fields); one member's trouble no longer stops the round.
- [x] **Remove a member, end a crew** (M): neither exists, though messages tell people to "end
      the crew" (`node.py` 869, `crew.py` 120) and `crew.removed` is handled but never sent. A host
      can't remove someone who floods the crew; a crew whose host is gone for good can't be
      cleaned up, and a member who is lead can't leave then.
      Done: the lead's **Take out** (through the host: their Haskap is told, now or once
      reached; their steps go on by the crew's after-wait rule) and the host's **End**
      (everyone's copy says it ended, snapshots too; offered steps come back, run on the host
      when installed there or end). A lead can leave (the lead goes back to the host).
- [x] **A started step can wait forever** (M): `STARTED` steps have no deadline and
      `crew_step._wait` has no limit, so an owner who goes offline after accepting holds the
      host's run with no Run it here or Give it to. Leaving (`_h_leave`) doesn't move or fail the
      leaver's steps; a member who leaves doesn't stop their own runs.
      Done: the host asks the owner's Haskap about a started step every minute (`step.check`);
      one that no longer has it, or can't be reached for the crew's wait, goes on by the after-
      wait rule, as do the steps of someone who leaves or is taken out (at once). A member who
      leaves, is taken out or whose crew ends stops their runs of it.
- [x] **Removing a person doesn't cut them off** (S): `authorize` still answers "crew" for anyone
      who shares a crew with you, contrary to docs/guides/crews.md ("they can no longer reach your
      Haskap").
      Done: kept as the page already said (crews you share keep going) and docs/guides/crews.md and
      docs/reference/security.md corrected to match; Take out cuts someone off from a crew.
- [x] **Leaving can undo itself** (S): with the host unreachable, `leave()` marks the crew left
      only here, and the host's next members event (or an invite) reopens it.
      Done: leaving is kept here at once (`leaving`), the host is told now or on later rounds
      (for up to a week), and events or an invite from the host meanwhile are refused, not
      applied.
- [x] **An offer stuck in "starting"** (S): `accept` catches only `CrewsError`; a disk error or a
      crash while unpacking leaves it neither acceptable nor declinable, the host never told, and
      the route answering nothing.
      Done: any error while starting ends it failed, said to the host and the route; one left
      "starting" by a Haskap that stopped is ended failed on the next round.

Abuse and limits:

- [x] **Disk use from a teammate** (M): message bodies are written before the handler decides,
      on unlimited parallel streams of up to 512 MiB; no limit on pending offers; the copies of
      declined, cancelled and failed offers are never cleaned up; only the 12 newest offers show.
      Done: only `step.offer` and `step.result` may carry a file (refused before it is kept); at
      most 2 arriving at once per Haskap, 8 in all, and only with 1 GiB left free; the sender
      reads a refusal while writing and stops; at most 20 of a crew's steps wait for a decision
      on a member's Haskap; a finished offer's copies go after an hour and its record after a
      week; every open offer shows.
- [x] **Rate limits** (M): each teammate message starts a paid Haskap turn on the host; each
      repeated "accepted" status, pause or vote adds a chat line for everyone; each hello rewrites
      `people.json`; the intros list and failed-adding records grow without limit.
      Done: a teammate's messages start at most 20 Haskap turns in 10 minutes (then said
      unanswered, noted once); a repeated "accepted" adds no line (pause and vote already only
      on a change); a hello writes `people.json` only on a change (already so); waiting
      introductions expire and are capped at 50; failed adding records already go after an hour.
- [x] **One unreachable member slows everyone** (S): offers are sent one by one (up to 300 s
      each, 30 s per unreachable member) with no backoff; a large copy over a relay can time out
      and be sent again every round. Done: a Haskap that can't be reached is tried again after
      15 s, doubling to 10 minutes, and at once when it reaches the host; an offer or result's
      timeout grows with its size (`runs.send_seconds`).
- [x] **A teammate's message answered twice** (S): the ids already said are kept in memory only
      (and unlocked), so a message retried after the host restarts gets a second turn, contrary
      to docs/guides/crews.md.
      Done: the ids taken are kept in the crew record, under its lock (`said_mids`), so a retry
      after a restart is said once.
- [x] **Check what a teammate's Haskap says it has** (S): the `can` and `connections` of a hello
      go into the planner's crew note unchecked: match them against the entry-id and connection
      patterns (a prompt-injection path otherwise).
      Done: a hello's `can` and `limits` keep only entry-id shapes, `connections` only
      connection-name shapes, and its name is plain text.
- [x] **Names** (S): not unique, and bidi and zero-width characters pass `clean_name`; with two
      "Sam"s, `member_named` and @mentions pick the first.
      Done: `plain_text` leaves out control, line-break and invisible formatting characters
      (bidi overrides, zero-width), keeping an emoji's joiner; a crew numbers a second "Sam"
      ("Sam 2"), so names and @mentions name one person.

Errors people see:

- [x] **A vote that can never finish** (S): someone who left or is offline stays in the votes
      Start waits for (`update_votes` only reruns on a new version); no override for the host or
      lead.
      Done: the host or the lead can choose **Don't wait** (`go-ahead`), said in the chat;
      someone who leaves or is taken out leaves the votes.
- [x] **A failed write on the host loses the member's work** (S): an `OSError` in `_put_result`
      is sent back as a refusal, and the member then fails the step and deletes its copy. A
      failed `git diff` is sent as "completed, no change".
      Done: the host answers a disk error with `retry` and the member keeps its copy and sends
      it again; a change that can't be read is sent as failed, saying so (`DiffError`), never as
      no change.
- [x] **Route errors** (S): any error but `CrewsError`/`PermissionError` gets no answer; an
      unknown crew answers 400, not 404; a peer's raw refusal is shown as it is, and
      `_refusal` sends local paths to the peer; a missing `yes` counts as a yes vote, a missing
      `on` as pause on.
      Done: any other error answers 500 in words (logged); a crew this Haskap isn't in answers
      404; a refusal carries its words only for refusals (never an error's text or paths), and
      another Haskap's is shown as "Their Haskap refused it: …"; `yes` and `on` must be true or
      false.
- [x] **Mirrored conversation fields unchecked** (S): a `plan` that is not a list makes
      `_to_install` raise, so `GET /api/crews` fails as a whole.
      Done: each mirrored field must have its type (a list of objects keeps only objects), and
      `_to_install` reads only a list of steps; one crew's trouble no longer fails `GET
      /api/crews`.
- [x] **Damaged records fail quietly** (S): a damaged crew record drops the crew from the list (and
      the host could start a new crew on the same conversation); a damaged `wait.json` means no
      deadline.
      Done: a damaged crew record is listed as damaged (Settings, Crews says so) and its
      conversation isn't made a new crew; a damaged `wait.json` starts its wait again.
- [x] **Clocks that differ between computers** (S): a link's expiry is the inviter's time,
      checked on the joiner's clock; a message's `at` has no range check.
      Done: the joiner refuses a link only an hour past its time (the inviter keeps its own time
      exactly); a message's `at` is kept between 0 and a day ahead.
- [x] **A cancel racing an accept** (S): a cancel arriving while the step starts is overwritten by
      "running" and the run isn't stopped.
      Done: a cancel that lands while the step starts wins: its run is stopped at once.
- [x] **Consent to join a crew** (S): anyone you added can put you in any number of crews without
      asking.
      Open: needs the owner's call between (a) an invite waits for **Join** on your Haskap,
      (b) a setting "Ask before joining a crew" (off keeps today's), or (c) as now, since you
      already trust everyone you added (you can leave, and the host can take you out).
      Done (2026-12-05), the owner chose (b): **Ask before joining a crew** (Settings, Crews; off
      keeps today's). The host's Haskap asks first (`crew.ask`); with it on, the invite waits
      under **Asked to join** (and in the bell) for **Join** (`crew.accept`) or **Decline**
      (`crew.decline`). Until then the person is not a member, so no vote or step waits for
      them. An invite sent without asking first (an older host, or one that couldn't reach
      them) waits the same way.

## 10. Languages (new)

Haskap is English-only today: no translation layer, about 2,600 English phrases in the page and
thousands of sentences in `harness/`, and several features decide things by English words. Each
item below is needed for a language to be supported end to end. Needs: the owner's list of
languages to support first.

Settings and the page:

- [x] **A Language setting** (S): in Settings (beside the time zone's header, a request header
      for the language), with the list of supported languages and what each covers (the page,
      voice, the model's answers). Today the only signal is the browser's `navigator.language`,
      for voice alone.
      Done (2026-12-05): Settings, System, Language (`runtime/language.py`, `ui/language_routes.py`, `page/language.js`): Automatic (the browser's language, sent as `X-Haskap-Language` with every request) or one of 34 languages, each shown by its own name, with a line saying what it covers (agents' answers and voice input; the page, Help and docs stay English until the translation layer). Help's Settings topic names it.
- [x] **A translation layer** (L): done (closed 2026-12-10; the page, the server, the desktop app, the
      sign-in emails and Crews, in 15 languages since 2026-12-09). Message catalogues for the page (`index.html`, `page/*.js`,
      about 2,600 phrases; `greetings.js` alone about 350) and for the Python text people see
      (word tables in `host_runs.py`, `entries_routes.py`, `model_picker.py`, notifications, fix
      hints, run help, crew chat lines, voice errors). `<html lang>` follows the setting.
      Done for the page (2026-12-05): `T('English {name}', {name})` (index.html) gives the
      translation from the catalogue of the language in force, `harness/ui/words/<code>.json`
      ({English: translation}), which the server puts into the page as it serves it, with
      `<html lang>` and `dir="rtl"` for a right-to-left language (`harness/ui/words.py`
      `localise`, `server.page_bytes`; Automatic follows the page request's Accept-Language).
      Every text the page writes goes through it: 5,218 texts in index.html and page/*.js,
      written as whole sentences with placeholders, plurals by the language's own rules
      (`plural`), the static markup marked `data-t`/`data-t-attr`. English is the page as written.
      Settings, Language says whether the page is translated and redraws it on a change.
      Catalogues: Chinese, Spanish, Hindi, Portuguese, French, Japanese, Korean and German
      (Claude's translations: worth a native speaker's read). `tests/ui/test_page_words.py`: every
      T() is given a literal, each catalogue keeps every placeholder and tag and covers 95% of the
      texts, and a French page in Chrome.
      Quality pass (2026-12-05; the owner: a sensible few languages supported well, not all 34):
      the activity lines are whole sentences with their target where each language puts it
      (`NP_TL_WORDS`, `STEP_WORD`, `tParts`), not a verb glued to a file name; a word with two
      meanings is two texts with a hint for translators never shown (`T('Medium{#confidence}')`:
      Background, Type, Medium, Sound, Edited); sentences split around a bold part are one
      sentence; in the Mac app `T` shows a text's Mac wording translated (77 texts), and the
      desktop apps' menu phrases from the server are translated (`TS`, `words.server_keys`).
      The Mac wording itself was fixed in English too: "a macOS sandbox sandbox", code spans cut
      so a backtick or arguments were left behind, and commands rewritten inside code blocks
      (`platform_text.mac_text`, tested over every page text).
      The server's own words (2026-12-05): `tr("English {name}", name=…)` and `tr_n` (plurals by
      each language's rule) in harness/ui/words.py give the person-facing sentences the server
      writes in the language in force, from server catalogues read by the server only
      (`harness/ui/words/server/<code>.json`, 1,184 texts each, the eight page languages; the
      Mac app's wording too). 1,149 texts across harness/ui (runs, routes, catalog entries,
      plans, agents, conversations, crews, models), notifications, needs-you cards and voice
      errors. Never translated: text given to a model, logs, records matched later, codes, and
      text sent to another Haskap or to GitHub. `tests/ui/test_server_words.py`.
      Text that reaches both a model and the page (2026-12-06): run-change refusals
      (`run_changes.ChangeRefused`), a run's note (`steering.NoteRefused`, `steer_folder`'s
      "error_en"), a run's start errors (`host_runs._both`: an agent asking for a report reads "error_en"),
      the start form's blockers, the approval mode words; a model is given the English, the page
      the person's language. Notifications keep their sayings (Stored text below), and name the
      conversation they are about ("name"), and the server's dates say the month in the
      language (`clock.text`, `%b`). A sweep of the person-facing sentences outside harness/ui
      (providers, runtime, entries, agents, host, machines, records).
      Crews in each reader's language (2026-12-05): a crew's lines (who joined, a rule that
      changed, where a step went, a yes to a plan) are kept as sayings, their English with the
      names and numbers in them (`words.saying`, nested and listed parts too; `N_` marks a
      table's words, `tr_known` says them), so each member's Haskap shows them in its own
      person's language (`translate.for_reader`); another Haskap's saying is checked before it
      is kept (`crew.read_saying`). The crew rules, their choices and Crew work modes are shown
      translated (they were English everywhere). Teammates' messages, and on a member's copy
      what the host's Haskap and its agents said, are translated for each reader by their own
      model on their own connection (`harness/crews/translate.py`: batched after a burst, kept
      beside the conversation by the text's sha256, "" when already in the language, a small
      request and spending limit, no tools), shown with **Translated · Show original**; plans,
      steps and what is approved are never translated, and the original is what every Haskap
      sends. Settings, Crews, **Translate teammates' messages** (on until turned off).
      `tests/crews/test_crews_translate.py`, `test_crews_ui.py`.
      The crews code's own refusals (2026-12-06): about 150, each kept as its saying
      (`store.CrewsError`, `CrewRefused`, `CrewWrong`), shown here in this person's language
      (`store.shown`) and sent to another Haskap beside its English (the transport's "say"), so
      the asker's Haskap shows it in its person's; a step's reasons and an adding's too.
- [x] **Dates, numbers and plurals** (M): month and day names are hand-written English
      (`index.html` `MONTHS`, `graph.js`, `trash.js`, `notifications.js`, `clock.py`'s `%b`);
      some numbers are forced to `en-US` or `en-GB`; about 140 plurals are `=== 1 ? '' : 's'`.
      Use `Intl` (`DateTimeFormat`, `NumberFormat`, `PluralRules`) and sort with the locale.
      Done (2026-12-05): the page writes dates, numbers, money and sorting in the language in
      force (`index.html` `viewerLocale`: Settings, Language as each answer names it,
      `X-Haskap-Language-In-Force`, with the browser's own region when it is the same language):
      `dayText`, `monthText`, `numText`, `money`, `compareText`, and every `toLocale*String` and
      `localeCompare` call; English is written exactly as before ("5 Dec 2026", "$1.50"). Plurals
      go through `Intl.PluralRules` (`plural`, `pluralS`: 74 of them; the rest choose whole
      sentences). `tests/ui/test_locale_formatting.py` checks English, French, German and
      Brazilian Portuguese. `clock.py`'s `%b` (2026-12-06): the month's name and the date's order
      in the person's language.
- [x] **Right-to-left languages** (M): about 389 physical CSS properties (left/right) to make
      logical, `dir` handling, about 45 arrows to mirror; the bundled fonts are Latin-only.
      Done in part (2026-12-05): text people and agents write runs its own way now: each paragraph
      of a message (`.md`), a text box or an editable field takes the direction of its first
      letter (`unicode-bidi: plaintext`; Arabic, Hebrew, Persian, Urdu right to left and aligned
      right, beside English), code stays left to right (`tests/ui/test_rtl_text_ui.py`, in
      Chrome). The page's box properties are logical (313 margins, paddings, borders, corner
      radii, text-align and float: the same left to right). The fonts: every stack ends in
      system-ui/sans-serif or serif, so other scripts fall back to the system's fonts.
      Left for the translation layer, when the page's own text can be right to left: `<html
      dir>`, the positional left/right (the graph's canvas and coordinates computed in script
      stay physical; each menu and panel needs a look), and the arrows to mirror.
      Not needed (2026-12-06): none of the eight languages Haskap is translated into (the owner:
      a sensible few, supported well) is written right to left; text people and agents write
      already runs its own way. Reopen with a right-to-left page language.
- [x] **Text matched by its English wording** (M): `platform_text.py` and the page's
      `platformText` rewrite exact English for the Mac, and the page matches backend sentences
      (`index.html` 6237, 7140, `voice_call.js`, `ambient_background.js`). Use codes instead.
      Done (2026-12-05), the page's matches: a Task Planner harness turn keeps its kind
      (`spec_session.turn_kind`: "validation", "change", "candidate_changes"; turns saved before
      are read by their opening words), also for `server.saved_ticket`, `project_sources` and
      `spec.py`; leaving an ended call says kind "no_call"; an attachment already gone is
      `NoSuchAttachment` (kind "missing"); a connection's search card says `searches`; "Not
      connected." is read from `state` and `disconnected`; the planner's link words come as
      `why_link`; a crew step offer needing an install keeps no why (the page words it). Guarded
      by `tests/ui/test_codes_not_words.py`. (`ambient_background.js` reads the browser's own
      shader compiler messages, not Haskap's: left.)
      Left: `platformText` (the Mac's wording is a variant of the English, so it goes with the
      translation layer's catalogues), and Python that decides by Haskap's own words:
      `entries_routes` need probes,
      `server._refusal_words` (path guard reasons).
      Done (2026-12-06): what the server decides by Haskap's own words is kept English where it
      is decided, and shown translated where it is shown: crews refusals and reasons travel as
      sayings (`store.CrewsError`, `CrewRefused`, `CrewWrong`), route refusals stay English for
      `chain.with_refusals`, `needs.problem` for `entries_routes._need_blocks`, the path guard's
      reasons for `server._refusal_words`; the page's `platformText` goes with the catalogues
      (`T.mac`).
- [x] **Stored text** (M): transcripts and records keep finished English sentences, so earlier
      items can't be shown in another language; keep a code and its values beside the text.
      Done (2026-12-06): a record keeps a saying beside its English (`words.saying`,
      `words.as_sayings`, plurals too) and each reader is shown it in the language in force then:
      notifications (`runtime/notifications.py` `<field>_say`), a crew's lines and refusals and
      a step's reasons (`harness/crews`), a refused run change (`run_changes.proposals_shown`),
      an adding's reason (`invite.Adding.why`), and a voice call's lines in the chat
      (`voice/call.py`, shown by `translate.for_reader`). Transcripts given to models stay
      English. Records made before this keep the words of their moment.

Voice:

- [x] **Speech-to-text's language** (S): from the setting, not `navigator.language`; and a bug:
      `slice(0, 2)` cuts three-letter codes ("fil", Filipino, becomes "fi", Finnish) in
      `voice.js`, `voice_settings.js`, `voice_call.js`. Whisper covers about 100 languages,
      Parakeet English and 24 European ones; the Parakeet driver ignores the language.
      Done (2026-12-05): the page sends no language; the server uses the setting (or the browser's under Automatic) by its full primary subtag, so "fil" stays Filipino (Whisper's "tl"); unknown codes fall back to auto-detection.
- [x] **Text-to-speech in more languages** (M): Kokoro is pinned with the US English lexicon only
      and 12 American or British voices; upstream Kokoro v1 also has Japanese, Chinese, Spanish,
      French, Hindi, Italian and Brazilian Portuguese voices. Pin their lexicons and voices.
      Done for Mandarin Chinese (2026-12-05): the pinned model is already the multi-language one
      (kokoro-int8-multi-lang-v1_0, 54 voices); sherpa-onnx 2.0.3 reads Chinese with its own
      lexicon and rule FSTs (now pinned), and four Mandarin voices (Mei, Jun, Lan, Kai) say each
      Chinese sentence. Checked by a round trip on this PC: spoken by the engine, heard back by
      Whisper tiny ("我们明天早上九点开会。" came back with one homophone).
      Done for Spanish, French, Italian, Brazilian Portuguese and Hindi (2026-12-05, the owner's
      go-ahead for eSpeak NG as a separate program): eSpeak NG 1.52.0 (GPL-3.0-or-later) is pinned
      as espeakng-loader 0.2.4's wheel for each of the engine's four platforms, with its COPYING
      (`voice.speech.phonemizer`), installed with the voices into `phonemizer/espeak/` and checked
      (a Spanish sentence must give phonemes, else it is taken out and those languages fall back
      to English voices). Only its own program loads it: `voice/espeak_phonemizer.py`
      (GPL-3.0-or-later, confined, lines on stdin/stdout, run by `speech.Phonemizer`); the
      Apache-2.0 speech driver asks the call's `Speaker` for each such sentence's phonemes, maps
      them as misaki's EspeakG2P does (`speakable.kokoro_phonemes`) and gives them to Kokoro as
      `GenerationConfig.tokens`, said by a voice of that language (Sofía, Mateo; Camille; Giulia,
      Marco; Beatriz, Rafael; Rohan, Arjun). Round trip through the confined speaker, heard by
      Whisper small: characters wrong Spanish 2.0%, French 0%, Italian 0.7%, Portuguese 2.3%
      (numbers said in each language); Hindi 17.5% with its best voice (Whisper small's Hindi is
      itself weak; upstream grades the Hindi voices C; hf_alpha, 79%, and hf_beta, 29%, are left
      out). `tests/voice/test_voice_espeak.py`.
      Done for Japanese (2026-12-05): misaki 0.9.4's Japanese reader as Kokoro calls it (`JAG2P()`,
      whose default is cutlet: MeCab through fugashi 1.5.2 with UniDic lite 1.0.8, and jaconv
      0.5.0), pinned for the engine's four platforms (`voice.speech.japanese`), each package
      unpacked into a folder of its own in the speech folder and read by the speech driver (all
      permissive); mojimoji, which has no Linux ARM wheel, is `voice/kana_width.py` (jaconv, the
      same as mojimoji 0.0.13 for every BMP character after NFKC). The install keeps it only when
      its check sentence is said in Japanese. Voices Aoi, Hina and Ren. Not pyopenjtalk: misaki's
      pyopenjtalk reader writes other symbols than the Japanese voices learnt (Whisper small over
      five voices and six sentences: 12.2% of characters wrong with pyopenjtalk-plus, 3.2% with
      cutlet); through the confined speaker the Japanese sentences came back word for word.
      It adds 47 MB to the voices' download and about 253 MB on disk (UniDic lite).
      `tests/voice/test_voice_japanese.py`.
      Done for German and Korean (2026-12-05; the owner's go-ahead for Supertonic 3 under
      Haskap's rule for downloads under terms of their own): Supertone's Supertonic 3, as
      sherpa-onnx exported it with int8 weights (`voice.speech.supertonic`: the archive by
      GitHub's sha256, the OpenRAIL-M terms at the model's Hugging Face revision), run by the
      same engine. Nothing is fetched until the person reads the licence in Settings, Voice
      and accepts it (Read the licence, Accept and download; the record keeps who, when and the
      text's sha256; terms that change are asked again; Turn off removes the yes and the
      download); it installs into a folder of its own, outside the speech folder's digest,
      after the confined driver says a German check sentence (`voice/supertonic.py`). Voices
      Greta and Jonas (German), Soyeon and Minjun (Korean); a German or Korean sentence is said
      by Supertonic whichever voice a member has, a Supertonic voice says its English too, and
      without it German is said as English is. A German sentence's numbers are German words
      first (`speakable.german_numbers`: cardinals, decimals, versions, times, money, percent,
      years, ordinals by the word before; a date's "5." no longer ends a sentence); Korean
      keeps its digits. Whisper small round trip over every speaker: German 3.6% to 7.5% and
      Korean 5.6% to 7.4% of characters (mostly Whisper writing digits); every number sentence
      heard right once said as words. Through the confined speaker on Linux x86-64: install,
      check, samples and mixed German/English and Korean/English replies.
      A call in German or Korean without them says where to get them (Settings, Voice and
      look).
      `tests/voice/test_voice_supertonic.py`, `test_voice_supertonic_ui.py`.
- [x] **Read-aloud text preparation** (M): `voice/speakable.py` is English-only (Latin letters,
      English number words, sentence splitting after a capital), so other scripts come out
      silent.
      Done in part (2026-12-05): a sentence in any script is kept (never dropped for having no
      Latin letters); sentences also end at 。！？ and before any capital or Han character; a
      Chinese sentence keeps its numbers for the engine's Chinese rule FSTs, and is never joined
      to an English one (`speakable.language_of`).
      Done (2026-12-05): each sentence's language (`speakable.language_of`: Han is Chinese,
      Devanagari Hindi, Latin letters the person's language when its small words are not more
      English, or English when the English lexicon knows every word); a sentence in Spanish,
      French, Italian, Portuguese or Hindi keeps its numbers and words for eSpeak NG (no English
      number words or lexicon pieces); sentences end at a danda (।) and before ¿ ¡; what a reply's
      code, links and files are called is said in its language; a link no longer swallows the
      full stop after it. Settings' Listen says each voice's sample in its own language.
- [x] **Voice commands** (S): approve, stop, yes/no and "hey <name>" are English word lists
      (`call_actions.py`, `call.py`).
      Not done in the 2026-12-05 batch: the commands are a grammar (limits in dollars, moving steps), and a
      yes approves or merges, so each language's words need a speaker's check, not a guess; until then
      another language's words read as unclear and nothing happens.
      Done (2026-12-06): `call_actions.answer` reads yes and no in the eight languages from closed
      lists of whole answers (a mixed or unknown answer is asked again; "Yes?" too), `parse` the
      common commands (approve, go on, fix, merge, stop, pause) as whole short phrases; other
      wordings go to Haskap's model and its ask_to_do tool, which speaks its sentences in the
      person's language. Everything the call says or shows is in it (`tests/voice/
      test_voice_call_words.py`). Worth a native speaker's check of the word lists.
- [x] **Turn-taking** (S): Smart Turn v3 covers about 23 languages; say which on the voice card.
      Done (2026-12-05): the Voice card's "Knowing when you've finished (Smart Turn)" row says what it does, that a 4-second pause always ends a turn, its 23 languages (`voice/speech.py` `TURN_LANGUAGES`, from upstream's README), and whether the person's language (Settings, System, Language) is one of them.

The model:

- [x] **Answer in the person's language** (S): nothing tells the model to; add it to the prompts,
      with the setting.
      Done (2026-12-05): `hosting.open_session` (every agent session: Haskap, guests, Researcher, recall) adds one line naming the language unless it is English: answer in it unless the person writes in another, and keep code, commands, file names and quotes as they are.
- [x] **Decisions made by English keywords** (M): check kinds (`decide/criterion_kind.py`,
      `ticket_gate.py`), done detection (`loop/detectors.py`), remember-this
      (`memory/__init__.py`), standing requests and stop words (`haskap_agents/standing.py`,
      `floor.py`), openings, GitHub drafts, and English stemmers in tool and project search.
      Done (2026-12-06): the person's words are read in the eight languages
      (`runtime/text_words.phrases`, whole words in spaced scripts, anywhere in Chinese,
      Japanese and Korean): check kinds (structured evidence first), the ticket gate (Chinese
      and Japanese criteria were all "too short"), done detection (structured claims first),
      remember-this and recall (any script), standing requests, the floor's stop words and
      topics, GitHub drafts (the model is asked for English), and search (accents folded;
      Chinese, Japanese, Korean and Hindi conversations are indexed now). Openings read only
      Haskap's own English; their message is translated. Left: the ticket gate's
      "stays unchanged" promise parser is English (another language finds no promise, never a
      wrong refusal).
- [x] **Search and names beyond ASCII** (S): project and tool search drop non-ASCII text
      (`[a-z0-9]+`), so Chinese, Japanese or Korean search finds nothing; project and branch
      slugs fall back to "project" or "change".
      Done (2026-12-05): `harness/runtime/text_words.py` gives the words of any script (NFKC,
      casefold; Chinese, Japanese and Korean as overlapping pairs of characters). Tool search,
      the project index's fallback search and the floor's topics use it, and stem only English
      words. A new project's folder keeps its words ("构建-数据-仪表板"). Branch names stay
      ASCII, with accents dropped ("Café" gives "cafe"); text with no Latin letters still gives
      "change".

Typing:

- [x] **Input-method composition** (S): eight Enter handlers send without checking
      `isComposing` (`composer.js` 347, `theme_wizard.js`, `crews.js` 261, `myagents.js`,
      `projects.js`, `new_planner.js`, `index.html` 1667 and 3101).
      Done (2026-12-05): `page/00_ime.js` `imeBusy(e)` (isComposing, or keyCode 229), asked by
      every Enter handler on a text field (13 of them); a test finds any new one that doesn't.
- [x] **@mentions beyond ASCII** (S): the page's `/@([\w-]*)$/` has no `u` flag, so "@José"
      doesn't complete (the Python side is Unicode-aware); `floor.py` uses `@[A-Za-z]`.
      Done (2026-12-05): the composer's and the run page's patterns take letters, marks and
      digits of any script (`\p{L}\p{M}\p{N}`, `u` flag), and `floor.py`'s "@name you can go"
      any letter.

Everything else:

- [x] **The sign-in code email** (S): subject and body in the person's language, with
      `Content-Language`.
      Done (2026-12-05): every code email (sign-in, setup, recovery, password, email, Crews) is
      in the language in force for each of the 33 languages Settings offers besides English
      (`access/mail_words.py`), with the English original after it, word for word, so a reader
      who doubts a translation has it beside them; the subject in both, `Content-Language:
      <code>, en`. Plain sentences, "{minutes} min" (the same for any number), the page's names
      (Settings, Access) in English as the page shows them. The translations are Claude's:
      worth a native speaker's read, like the rest of the translation layer's text.
- [x] **The desktop app** (M): Electron menus, dialogs, tray, notifications and window titles;
      installer text (`package.json`, the Windows installer, macOS `CFBundleLocalizations`); the
      spellcheck language (`setSpellCheckerLanguages`); the startup and removal pages, including
      the typed "REMOVE HASKAP DATA".
      Done (2026-12-05), the spellcheck language: each JSON answer names the language in force
      (`X-Haskap-Language-In-Force`, `runtime/language.py` IN_FORCE), and the app's main process
      sets the workspace's spellchecker from it (`policy.spellLanguages`: its own dictionary, else a
      regional one, with American English beside it; none for a language with no dictionary). Not
      on macOS, where Electron's `setSpellCheckerLanguages` does nothing. Menus, dialogs, installer
      text and the startup and removal pages wait for the translation layer.
      Done (2026-12-06): menus, tray, dialogs, the installed notification, the startup and
      removal pages and the older app's dialog are in the language in force, from catalogues
      bundled with the app (`desktop/electron/words.cjs`, `words/<code>.json`), so they are
      translated before the server answers (the language saved from the server's header, else
      the system's); the removal phrase stays REMOVE HASKAP DATA, explained in the language;
      macOS `CFBundleLocalizations`, the Linux entry's comments and Electron's locales packed.
      Not run for real here (no Electron binary in the checkout). Left: the Windows installer
      (electron-builder's own languages; none for Hindi) and English logs.
- [x] **Docs, Help and the catalog** (L): 27 docs (about 91k words), the Help page, catalog and
      model descriptions (`library.yaml`, `models.yaml`, profiles, `toolchains.yaml`). Licences
      stay in English.
      Done for the catalog (2026-12-06): each entry's summary, outcome, ways of working, risk
      reasons and what it doesn't support (`words.catalog_text`, `harness/ui/words/catalog/
      <code>.json`), the shelves, groups, risk tiers, controls, connections and run steps.
      Help is part of the page (translated). The docs stay English, the owner's decision
      (2026-12-06), but for the README and the security model (`docs/i18n/`).
- [x] **Crews across languages** (S): two Haskaps set to different languages each show the
      crew's chat lines in their own.
      Done (2026-12-05/06): `harness/crews/translate.py` and the sayings above; two Haskaps in
      different languages each show the crew's lines, refusals and reasons in their own, and
      teammates' messages translated for each reader.
- [ ] **Tests** (M): about 1,380 assertions check exact English text, and about 102 Playwright
      text selectors; test against message codes or the English catalogue.

Can't be done on this PC (each needs a machine, an account or a person):

- [ ] **A native speaker's read of each language** (M): the 15 languages' catalogues (the
      page's `harness/ui/words/<code>.json`, the server's `server/<code>.json`, the catalog's
      `catalog/<code>.json`, the desktop app's `desktop/electron/words/<code>.json`) and the
      voice call's yes/no and command word lists (`voice/call_actions.py`) are Claude's
      translations, each checked once by an editor pass. Needs: a native speaker of each
      language, German and Korean first (their call voices are new).
- [ ] **Crew messages translated by a real model** (S): `harness/crews/translate.py` is tested
      with a stand-in session only. Needs: a crew on two Haskaps set to different languages, a
      connected plan or key on the reader's side, and a look at real translations (code kept,
      "Show original", a burst as one request, the spending limit).
- [ ] **German and Korean call voices on a Mac and on Linux ARM** (S): Supertonic 3 is installed
      and heard only on Linux x86-64; the same pinned engine and archive should run on
      darwin-arm64/x86_64 and linux-aarch64. Needs: those machines, accepting the licence in
      Settings and listening to Greta and Soyeon there.
- [ ] **The translated desktop app, launched** (S): its menus, tray, dialogs, startup and removal
      pages are tested with stand-ins (`desktop/electron/test/words.test.cjs`); this checkout has
      no Electron binary. Needs: a built .deb (the owner's go-ahead) or the Mac app, started with
      the system in German or Japanese, then the language switched in Settings.
- [ ] **The Windows installer in Hindi** (S): electron-builder's NSIS installer has no Hindi;
      the other seven languages come with it. Needs: a Hindi NSIS language file of our own, and
      a Windows machine to see it (native Windows is experimental).
- [ ] **A crew across two languages, live** (S): with **Two computers on different networks**
      above, two people each in their own language: the crew's lines, refusals and step reasons
      in each one's language on each side.

## 11. Opening Haskap from other devices (new)

The HTTPS gateway, device certificates and From anywhere ([docs/install/remote.md](docs/install/remote.md)),
merged 2026-12-10. Tested on this computer only: the files with OpenSSL and Python's
`cryptography`, the gateway with curl against Caddy 2, and other devices played by stand-ins.

- [ ] **Device certificates on real devices** (M): make each device's file in **Add a device**,
      follow the pop-up's steps exactly as written, and sign in through the gateway. Fix any
      step that is wrong or missing. For each device, check that:
      - the file opens with its password;
      - the browser offers the certificate and the page loads with no certificate warning;
      - a revoked certificate is refused.
      The devices:
      - iPhone or iPad: the `.mobileconfig`, then **Certificate Trust Settings**, in Safari;
      - Android: the "VPN & app user certificate", in Chrome;
      - Windows: the Certificate Import Wizard with **Automatically select the certificate
        store**. Confirm that "Haskap gateway" lands in Trusted Root Certification Authorities
        (sources agree it does, but Microsoft does not say so). If it does not, give Windows the
        `haskap-gateway.crt` file and a step of its own. Check in Edge, Chrome and Firefox;
      - Mac: Keychain Access, then **Always Trust**, on macOS 14 (the older encryption) and
        macOS 15 or later, in Safari, Chrome and Firefox;
      - Linux: Chrome's and Firefox's certificate managers, the `.p12` file plus
        `haskap-gateway.crt`.
      Needs: each device.
- [ ] **From anywhere through a real Tailscale** (S):
      - Tailscale on this computer and on a phone, signed in to one account;
      - the **From anywhere** row finds `tailscale0`, and **Turn on** serves the 100.x address;
      - the phone on mobile data opens it with its device certificate and signs in;
      - **Use it** works after the 100.x address changes;
      - **Download Tailscale** opens the right page.
      Then the same with Headscale as the coordination server.
      Needs: a Tailscale account and a phone.
