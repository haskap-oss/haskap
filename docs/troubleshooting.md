# Troubleshooting

Each entry gives the symptom (often the exact message), its cause and what to do. Where another document owns the subject, the entry links to it.

Two commands give a first overview, on the execution computer, in the checkout:

* `./setup.sh status`: what is installed, whether the owner's sign-in is set up, and whether Haskap is running and on which port. It shows no secret.
* `make preflight`: checks the command line's configuration, target repository and keys without a model request. Each line is marked `[ok]`, `[!!]` or `[--]`.

## Installation

### ./setup.sh refuses

`./setup.sh` checks its options, the platform and the kernel before it changes anything. It then installs missing system packages and checks that bubblewrap can make a sandbox before it installs Haskap itself. Each message ends with what to do.

| Message | Cause and action |
|---|---|
| "Unknown option: ... ./setup.sh --help lists the options. Nothing was changed." | `./setup.sh` refuses an option it does not know before it installs anything. `-y` and `--yes` do not exist. Run `./setup.sh --help`. |
| "--port needs a port number" | Give a number, for example `./setup.sh --port 8800`. |
| "Haskap runs on Linux only" or "Haskap runs on x86_64 Linux only" | Haskap supports Linux on x86_64 and ARM64 (aarch64) only; ARM64 is not verified ([capabilities.md](capabilities.md#unsupported)). |
| "Run ./setup.sh as your own user, not as root" | Run it without `sudo`. It asks for sudo itself, only to install system packages. |
| "Haskap's sandbox needs Landlock ABI 6" | The kernel is older than Linux 6.12. Use a newer kernel. Setup names one way each for Ubuntu 24.04 (the hardware-enablement kernel, `linux-generic-hwe-24.04`) and Debian 12 (a bookworm-backports kernel, or Debian 13); neither was verified. |
| "Install these with your system's package manager" | Setup installs system packages itself only on Debian and Ubuntu. Install the packages it names, then run `./setup.sh` again. |
| "... needs sudo, which this computer does not have" | Run the `apt-get` command it prints as root, then `./setup.sh` again. |
| "sudo did not accept a password here" | sudo had no terminal to ask in, or the password was wrong. Nothing was installed. Run `./setup.sh` again in a terminal, or run the printed `apt-get` command as root. |
| "apt could not update its package lists" or "apt could not install" | apt's last lines above say why: often no connection, or another program holds apt's lock. The message names the file that holds all of apt's output. Run `./setup.sh` again when apt works. |
| "bubblewrap cannot make a sandbox here" | Unprivileged user namespaces are disabled or restricted. On Ubuntu 24.04, AppArmor restricts them (`kernel.apparmor_restrict_unprivileged_userns = 1`): setup prints the two ways Ubuntu describes to allow them (an AppArmor profile for `bwrap`, or turning the restriction off for the whole computer) and changes neither. This is a security setting for the computer's owner to choose. Ubuntu 25.04 and later ship the profile. |
| "Downloading uv failed" | Check the connection and run `./setup.sh` again. |
| "The uv download does not match its pinned sha256" | The file was not used. Run `./setup.sh` again. If it keeps happening, something on the way alters the download. |
| "config/toolchains.yaml has no complete uv pin" | The checkout is damaged. `git status` shows what changed. |
| "Installing the Python packages failed" or "Installing Haskap into .venv failed" | The error above says why. Every package is checked against its hash in `requirements.lock`. Run `./setup.sh` again: what was downloaded is kept. |
| "Haskap cannot run on this computer yet", then a list | A required part is missing: Linux on x86-64 or ARM64, git, a working bubblewrap sandbox or Landlock ABI 6. Each line marked `!!` or `--` says what to do. |
| "git: Too old (2.43.0); Haskap builds its own git" or "refused: building git ... failed" | The computer's git is older than 2.45.1, so setup builds git for Haskap from its checked source. The build needs `gcc`, `libc6-dev`, `make`, `libcurl4-gnutls-dev` and `zlib1g-dev`, which setup installs with apt. Run `./setup.sh` again; the error above says what failed. |
| "Haskap is not installed in ... yet" | `./setup.sh status`, `stop`, `link`, `recover-owner` and `install` need a finished installation. Run `./setup.sh` first. |
| "Port N is in use by another program" | You gave `--port N` and another program holds it. Stop that program, or choose another port. Without `--port`, setup chooses a free port between 8765 and 8799 itself. |
| "No free port between 8765 and 8799" | Free a port in that range, or pass `--port N`. |
| "Haskap stopped while starting" or "Haskap did not answer on port N within 60 seconds" | The message shows the last lines of the log, or names it. Read `haskap-data/state/ui-<port>.log`. |
| "Interrupted. Run ./setup.sh again" | Setup was stopped. Run it again: it continues where it stopped. |

A runtime, Google Chrome or the CAD tools that fail to install (a dropped connection, a digest or signature that does not match, a build that fails) are marked `!!` and do not stop setup. Everything that does not need them works. Run `./setup.sh` again to retry, or `./setup.sh install NAME` for one part. Nothing is marked installed unless it matched its pinned digest or signature.

| CAD tools message | Cause and action |
|---|---|
| "The CAD tools are missing from this installation: run ./setup.sh to repair it." | The Design a CAD part workflow and the CAD agents need the CAD tools, and they are not installed or are damaged. Run `./setup.sh`: it installs the hash-pinned build123d/OCP wheels and viewer again. `./setup.sh status` says which and why. |
| "refused: the CAD tools would hold parts outside the licence policy" | The scan found an item outside `config/cad/licences.yaml`: plain GPL/AGPL, an unknown licence or an unknown native library. Unmodified upstream permissive, weak-copyleft, OFL and declared runtime-exception components are allowed as the policy describes. Nothing is marked installed. The message names the item; check `git status` for changed pins or policy, then restore the reviewed declaration or add a deliberate, reviewed pin and licence entry. |
| "The PDF reader is not installed here" or "The spreadsheet reader is not installed here" (Read documents) | The document readers are not installed or are damaged. Run `./setup.sh` (or `./setup.sh install documents`). Word, OpenDocument and CSV files, Query data and Make charts work without them. |

### Running Haskap

* **Where the log is.** Haskap started by `./setup.sh` writes to `haskap-data/state/ui-<port>.log`. `make ui` runs Haskap in the terminal instead, with the log on the screen.
* **After `git pull`.** Run `./setup.sh --restart`. It installs what changed and restarts Haskap when the running Haskap has no work of its own under way (a run, a resume or a conversation turn that it started). Otherwise it does not restart, and says so: run it again later. A run that an earlier Haskap started is not counted, and it keeps going across the restart. Without `--restart`, setup says when the running Haskap is from an earlier commit than the checkout.
* **After a reboot.** Haskap is not a system service. Run `./setup.sh` to start it again. A run that the shutdown interrupted can be resumed ([workflows.md](workflows.md#recovery)).
* **Stopping Haskap.** Run `./setup.sh stop`. Runs it started keep going.
* **An API key exported in the shell is not used by the app.** The Haskap that `./setup.sh` starts does not receive credentials from the shell environment, and work started from the page never receives an exported key. Save keys in **Settings → Models & usage → Model providers** ([providers.md](providers.md)). An exported key applies only to commands started from that shell (`make run`, `.venv/bin/harness ...`).
* **`make preflight` or `make run` reports missing API keys, or `make run` does not start.** The command line runs your saved agent profiles. An agent with no saved profile uses its model in `config/agents.yaml`, which needs `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`, saved in **Settings → Models & usage → Model providers** or exported in the shell that runs the command. A team with a paid API route also needs an API spending limit for the run: `make run TICKET=... API_LIMIT=10` (`harness run --api-spending-limit 10`), at most `budget.run_usd`. Without it the run is not started ("Set the API spending limit before starting"). The app does not need these.

## Data in haskap-data

Haskap keeps everything it owns in the data folder: `haskap-data/` in the checkout, or the folder `HASKAP_HOME` names (relative to the checkout). It holds `config/` and `state/` (both 0700), `cache/`, and the projects, working copies, runs, run archive, tasks, worktrees, managed clones and toolchains. `haskap-data/` is ignored by git: back it up with the checkout. Inside it, `HASKAP_DATA_HOME` and `HASKAP_TOOLCHAINS` can name other places, and an absolute root in `config/pipeline.yaml` (`copy_root`, `runs_root` and the others) is used where it is.

* **"HASKAP_HOME names ..., which is empty, and this checkout's data is in ...".** `HASKAP_HOME` names a new folder while the checkout's own folder holds the data. Unset `HASKAP_HOME`.
* **The checkout was moved.** At the next start, Haskap records the earlier path, repairs the git worktrees of the working copies, projects and clones at the new place, and renames the Claude Code session folders that are named after the earlier path. Records keep the earlier path and are read through it. Run `./setup.sh` once after the move, so that the Python environment is installed for the new path.
* **"... is in another Haskap installation's data (...), not this one's".** A run's records were copied from another installation and name its places. Haskap does not read them: the task or working copy shows as unavailable, and a resume that needs it is refused.
* **"This run's working copy is in use: Run 2 of "..." is working in it".** Each repository has one working copy that runs reuse. A run that starts while another run works there gets a copy of its own beside it. A paused run whose copy another run uses now continues in a new folder, made from its verified snapshot. When no snapshot was kept, continue the run when the other run has finished.

## The setup link

* **"This setup link is not valid any more".** The link expired (it works for two hours), a newer link replaced it, or the owner is already enrolled. On the execution computer, run `./setup.sh` again, or `./setup.sh link` while Haskap runs. When an owner exists, sign in instead.
* **"Setup works only in a browser on the computer that runs Haskap, or through an SSH tunnel to it".** The link was opened through the HTTPS gateway or another address. Open it on the execution computer, or through an SSH tunnel ([remote.md](remote.md#ssh-tunnel)).
* **"Open the setup link that ./setup.sh printed".** The page was opened without a link. Use the link from the terminal.
* **No browser opened.** Setup opens a browser only where there is a display, and not with `--no-browser`. It prints the address instead; with a setup or recovery link, it also prints an SSH tunnel command.
* **"Setup is complete: the owner signs in ...".** An owner exists, so no setup link is made. Sign in, or run `./setup.sh recover-owner` ([access.md](access.md#recovery)).

## Signing in

* **"That email address and password do not match".** Check both. The message is the same whatever was wrong. Forgot the password: run `./setup.sh recover-owner` on the execution computer ([access.md](access.md#recovery)).
* **"Too many unsuccessful sign-ins from here".** Wait the time it names.
* **The code has not arrived.** Look in the spam folder, then click **Resend code** (available 30 seconds after the last code). A resent code replaces the one before it.
* **"Too many codes were sent to this address in the last hour".** Wait the time it names.
* **"Gmail did not accept this app password", "The code could not be emailed" or "Haskap could not reach Gmail".** Nothing is granted when a code cannot be sent. The message names the field to fix ([access.md](access.md#first-run)). At sign-in, a revoked app password is replaced on the sign-in page ([access.md](access.md#when-the-app-password-stops-working)).
* **"The mail settings are repaired on the computer that runs Haskap".** The installation sends codes through another service than Gmail. Run `./setup.sh recover-owner` and choose **Repair mail settings (advanced)**.
* **"This code has expired" or "This code request has ended".** A code works for 10 minutes and once. A restart of Haskap ends every sign-in in progress. Start again.
* **"Too many incorrect codes".** Five wrong codes end the sign-in. Start again.
* **"This code was asked for in another browser or tab".** Enter the code in the tab that gave the password, or start again here.
* **"Sign in to use Haskap" or "This browser is not signed in".** The session ended: it was signed out or revoked, it was unused for 14 days, or it is 90 days old. Sign in again.
* **`./setup.sh status` shows a problem under "Owner sign-in".** "No owner is set up yet": run `./setup.sh`. "No mail service is set up to send sign-in codes" or "The owner has no password": run `./setup.sh recover-owner`. "The saved sign-in settings (access.json) could not be read": saving new settings keeps the damaged file beside them, renamed. "This setting was saved by an unsupported development version; set it again": Haskap does not use that file; run `./setup.sh recover-owner` to set up mail again. The old file is kept beside the new one, renamed.

## Models, connections and limits

| Symptom | Where to look |
|---|---|
| A model or connection shows Unavailable; the reason is beside it | [providers.md](providers.md#availability) |
| "Not included in your plan.", or the plan tier is not known | Click **Refresh** on the connection's card ([providers.md](providers.md#usage-and-plan-tier)) |
| A usage card says "not reported" or shows a stale reading | [providers.md](providers.md#usage-and-plan-tier) |
| The provider refused a key or ended a sign-in; "Paused: a connection needs its credentials" | Update the credentials on the connection's card, then click **Resume** ([providers.md](providers.md#availability)) |
| A runtime is missing or needs an update | Run the command the card shows, for example `./setup.sh install claude-code` |
| A model is refused for a role (for example "... needs image input"), or a connection is refused by its provider's terms | [providers.md](providers.md#provider-restrictions) |
| "... is at its usage limit; no reset time was given; retry when you are ready." | Click **Try again** when you are ready ([billing-and-limits.md](billing-and-limits.md#plan-limit-pauses)) |
| A run paused at a subscription's usage limit | [billing-and-limits.md](billing-and-limits.md#plan-limit-pauses) |
| A run cannot use a paid API connection, or paused at its API spending limit | [billing-and-limits.md](billing-and-limits.md#api-spending-limit) |
| "Paused: this run used its request limit", "this run's request limit ... had no room for another turn" or "Paused: an agent used all its requests" | [billing-and-limits.md](billing-and-limits.md#request-limits) |
| "Paused: a request is too large for its model", or the task's token limit was reached | [billing-and-limits.md](billing-and-limits.md#token-limits) |
| Start says an agent has no model | Choose a primary for that agent and click **Save** ([agents.md](agents.md#agent-profiles)) |
| A run paused or stopped because no backup is left | [agents.md](agents.md#backups) |
| A task that needs web search does not start, or an agent did not search | [research.md](research.md#who-may-search) |
| Searches stopped partway through a run | [research.md](research.md#search-limits) |
| Settings says "Saved values in ... could not be used" | A settings file has a value Haskap cannot use. Haskap uses the strictest value (off, or the lowest limit) until you save that setting again |
| Settings says "HASKAP_... is set in this process's environment" | The variable sets those values. A save goes to the settings file and applies after you remove the variable and restart Haskap |

## The sandbox

Agent tools and checks run in the sandbox ([security.md](security.md#sandbox)). `make sandbox-check` shows what an agent inside it can reach, and this computer against the one Haskap was verified on.

* **"cannot run agents without the sandbox: ...".** bubblewrap is missing or cannot make a namespace. Install the `bubblewrap` package (`./setup.sh` does this on Debian and Ubuntu), and see "bubblewrap cannot make a sandbox here" [above](#setupsh-refuses).
* **"AGENT CONFINEMENT NOT AVAILABLE" or "Haskap will not start ... unconfined".** Haskap refuses to start agent tools where it cannot confine them. The message names the part: Landlock below ABI 6, no seccomp user notification, bubblewrap, or a basic tool (`sh`, `bash`, `git`, `env`) outside `/usr` (Nix, Guix). Nothing ran. The kernel cases need a newer kernel. For a tool outside `/usr`, start Haskap with `HASKAP_SANDBOX_WHOLE_ROOT=<reason>` to show the whole root read-only (each run records it).
* **"... is a snap".** A snap cannot run inside the sandbox, even with the whole root shown. Install a non-snap build.
* **A tool inside a run cannot find a file or program.** The sandbox shows only the system places runs need ([security.md](security.md#sandbox)). Install the tool under `/usr`, or use `HASKAP_SANDBOX_WHOLE_ROOT=<reason>`. A pip index from `/etc/pip.conf` or your own settings does not apply inside runs: set `HASKAP_PYTHON_INDEX`.
* **A command in an agent's terminal or a check cannot reach a host ("Permission denied", a 403, "resolves to ... a private address").** Network access depends on the agent's web search permission and on the process ([security.md](security.md#network-permissions)). A package index on a private address needs `HASKAP_PRIVATE_INDEXES`.
* **`make sandbox-check` lists something as REACHABLE.** Something agents must not see is visible inside the sandbox. Do not run tasks until it is fixed. The line names the path.

## Choosing a repository

* **The start page asks for a repository after Haskap starts again.** Haskap keeps the repository you chose last (its folder and test command, never a token) and chooses it again when it starts, with the same checks. When it cannot, the start page says why: for example, the folder is gone, or the repository came from GitHub and GitHub is not connected. Choose a repository again.
* **"the test runner could not be checked in the sandbox" or "`<command>` could not be executed".** Haskap runs the test command's program inside the sandbox, against the repository read-only. Type the command the repository really uses, then choose the repository again. A `src/` layout that is not installed needs the source directory on the path, for example `PYTHONPATH=src python -m pytest -q tests`.
* **The GitHub dialog shows an error.** The message says whether the token, the repository or the network failed. A fine-grained token needs Contents and Pull requests (read and write) on the repository. Where the token cannot read the branch protection, the checks or the commit statuses, the **Approve** tab shows them as unknown, and a merge or a direct commit is not offered without them, or needs an extra confirmation.

## Runs, approval and publishing

* **A run stopped, crashed, or the computer slept.** Open the run and click **Resume** ([workflows.md](workflows.md#recovery)).
* **"The repository has moved on" on a paused run.** [workflows.md](workflows.md#recovery).
* **A run refuses to start with `settings.sha256`.** A setting that the saved workflow records (a model, a limit, a gate rule, the test command) changed after setup. Open the task again and start a new run.
* **"Blocked", "Changes needed", "Final checks did not pass. Approval unavailable.", "Not approvable under current rules" or "Validity can't be established".** The page names each reason ([workflows.md](workflows.md#review-and-approval), [artifacts.md](artifacts.md#evidence)).
* **"accepted locally" after `harness run`.** The work is in the named working copy and is not published. Approve it on the run's **Approve** tab ([workflows.md](workflows.md#publishing)).
* **The Approve tab refuses a Git operation.** The message says why and what to do; nothing was pushed or merged at that step ([Publishing](workflows.md#publishing)):
  * The branch name exists on GitHub: choose another name. The page offers a free one. Haskap never overwrites a branch.
  * The branch moved, or has commits that the approved commit does not have: publish to a new branch, or run the task again on that branch.
  * The default branch is protected, or its protection is unknown: a direct commit is refused, or needs the extra confirmation. Publish to a branch and open a pull request instead.
  * The base branch moved after the checks ran: approve against its new head (**Publish anyway**), or run the task again.
  * The repository is empty: approve the first base commit together with the operation. A repository whose default branch already holds Haskap's empty base commit (an earlier publication created it) needs none.
  * No GitHub account is connected, or another account is connected than the one the commit was approved as: connect GitHub, then approve again.
  * What you approved is not what would be done now (the candidate, the commit, the texts or the sentence changed): reload the run, read it again and approve again.
  * An acceptance criterion failed: a failed criterion cannot be accepted as incomplete. Change the task or the code and run it again.
* **A Git operation failed partway (network, rate limit, pull request not opened, Haskap restarted).** Click **Try again** on the Approve tab. Haskap continues the same authorization and reuses the commit, the pushed branch and an open pull request, so nothing is made twice ([Failures, retries and restarts](workflows.md#failures-retries-and-restarts)).
* **`harness publish` says "carries out only an approval recorded on the run's Approve tab".** No authorization was named, or a removed one-step option (`--tip`, `--destination`) was given. Nothing was sent. Approve the operation on the **Approve** tab ([From a terminal](workflows.md#from-a-terminal)).
* **"authorization ... can no longer be carried out", or "This approval expired (not started within 24 hours)".** You declined it, requested changes, rejected the candidate, a later approval replaced it, or it did not start within 24 hours. Nothing was sent. Approve the operation again on the **Approve** tab, which shows each approval's ID for `harness publish RUN_ID --authorization ID`.
* **GitHub refused the push (a branch rule such as GH006, a hook, a branch that moved).** The Approve tab quotes GitHub's reason and offers no Try again: the same push would be refused again. Choose another branch name or another action and approve again; for a branch that moved, click **Read the branches again** first ([Failures, retries and restarts](workflows.md#failures-retries-and-restarts)).
* **Submit changes stays disabled.** Describe what you want changed first; an empty request is not sent.
* **"the run's state changed since this page read it" or "the candidate is ... not the ... this request names".** Another tab or window decided first, or the page shows an older candidate. Nothing was recorded and your text is kept. Click **Read the candidate again**, then decide again.
* **"changes are already requested for this candidate".** A revision of it is already under way. Follow it on the Approve tab, and request further changes on the revised candidate.
* **The revision did not start.** The Approve tab says why: too few model requests are left (approve a larger budget there, [billing-and-limits.md](billing-and-limits.md#revision-requests)), the task has had its most revisions (Settings → Models & usage → Usage limits, **Revisions per task (Request changes)**), no Task Planner is set up (choose its model in **Agent profiles**), or the run is a loop workflow or was started without a task file, which cannot be revised. You can still approve the candidate as it is.
* **The revision did not finish.** The Approve tab says why. **Try again** continues a stopped planning turn or a planned revision that did not start; a stopped revision run continues when you resume it. You can also approve the earlier candidate, or request changes again ([Revisions](workflows.md#review-and-approval)).
* **Merge pull request stays disabled.** The **Merge** section lists each precondition that is not met: a draft (use **Mark ready for review**), checks pending or failed, reviews required, conflicts, or a head that is not the approved commit. Resolve it on GitHub, then reload.

## Remote access and SSH

* **Another device shows a connection error.** The execution computer is off or off the network.
* **"Haskap is not responding on the execution computer".** The gateway runs, but Haskap does not. Start Haskap there; the page reconnects.
* **A certificate warning on another device.** The device does not trust the gateway's root, or another server answers. Do not continue. Compare the fingerprint ([remote.md](remote.md#https-gateway)).
* **"cross-site request from port ..." through an SSH tunnel.** Use the same port on both sides of the tunnel ([remote.md](remote.md#ssh-tunnel)).
* **An SSH host shows Host key changed, Not trusted yet, Key refused, Unreachable or Key file unusable.** The card's last check says why and what to do ([remote.md](remote.md#ssh-hosts)). **Key file unusable** also covers a key file that changed after the host was added. Running work on an SSH host is not implemented.

## Troubleshooting a run or a conversation

The menu of a run, and of a conversation, has a **Troubleshooting** entry. It opens a readable account built only from that run's own records, never from today's settings, and **Download troubleshooting report** saves the same account with every record behind it as a JSON file you can give to someone.

For a run, the account shows:

* a headline and what to do next; a record with damaged lines and a historical record are read-only (a record made by an unsupported development version has no account: it is not shown), and the last ending they record is under **Last recorded ending**;
* **What failed**: the agent, its model and connection, and the message;
* **Agents, models and connections**: what each agent was set to use at Start, and what actually ran;
* **Fallbacks and limits**: each move to a backup and why, each backup ruled out, each limit or refusal with the reset time the provider gave;
* **Spending**: the API spending limit and what was spent, calculated from token counts at the run's pinned prices (not an invoice);
* **Pictures**: which model read each picture, on which connection;
* **Helpers**: the tree of helpers, with each one's model, connection and outcome;
* **Saved work and what to do next**: candidates kept, the checkpoint of a pause, and what the run offers now;
* **Integrity of the record**: whether the post-run validation passed, failed or is incomplete, not recorded, unknown or pending, with its reason;
* **What this report cannot show**: missing, damaged or unreadable files and records that name another run.

Identifiers (agent ids, connection ids, failure codes, raw provider messages) are under **Technical details**, and the events are under **Recorded events**. A conversation's entry shows the Task Planner as it was fixed when the conversation opened, how its last turn ended, what it spent, how pictures were read, and the runs it led to.

The report is bound to the run it was asked for: the page refuses a report whose `run_id` is not the one it asked for, and records in the run's folder that name another run are listed as such.

### What is removed from the report

The report, and the raw records the page shows on request, go through one redaction step (`harness/record/redaction.py`). It removes:

* values of known shapes: provider keys, GitHub and package tokens, JWTs, Haskap's own grant tokens, private key blocks and URLs with a user and password;
* `Authorization`, session, cookie and key headers, `NAME=value` environment lines, secrets in URL queries, setup links, session ids and emailed sign-in codes;
* the value of every field whose name says it is a secret (`api_key`, `refresh_token`, `verification_code` and others), at any depth;
* every secret this computer holds, wherever its exact value appears: the provider keys, the GitHub token, the mail credential, the owner's password hash and the owner session that asks for the report.

The report does not read the sign-in store, so no session list, code or setup token is in its input. It states how many values it removed and by which rule, never the values.

Redaction cannot find a secret without a known shape, such as a password written in prose or a secret inside your project's own files. The report also names the execution computer's host name and the project folder. Read it before you share it.

## Where the records are

Each run writes its records to `haskap-data/runs/<run_id>/` and is archived to `haskap-data/runs-archive/<run_id>/` (under `HASKAP_DATA_HOME` when that is set). What each file is: [artifacts.md](artifacts.md#run-records).

* `.venv/bin/harness audit <run_id> --summary` prints the redacted summary that the Troubleshooting entry shows.
* `make audit RUN=<run_id>` prints the run's decision trail exactly as written. It is not redacted (the command says so); do not share it as it is.

## Commands from a terminal

Run these on the execution computer, in the checkout.

| `./setup.sh` command | What it does |
|---|---|
| `./setup.sh` | Install what is missing, start Haskap, and open its setup (or its sign-in page once an owner exists) |
| `./setup.sh status [--json]` | What is installed and set up, and whether Haskap is running. Never a secret |
| `./setup.sh stop` | Stop the Haskap that `./setup.sh` started. Runs keep going |
| `./setup.sh link` | A new setup link for the running Haskap (first run only) |
| `./setup.sh recover-owner` | A recovery link: a new password for the owner after a code emailed to the owner (it can also repair the mail settings) |
| `./setup.sh install NAME...` | Install one part again: `node`, `codex`, `kimi-code`, `claude-code`, `pnpm`, `chrome`, `cad`, `documents`, `git` (`./setup.sh install claude-code --wait 600` first waits up to 600 seconds for its running sessions) |
| `./setup.sh --help` | Every command and option |

Options of `./setup.sh` with no command: `--port N`, `--no-browser`, `--no-start` (install only), `--required-only` (install only what Haskap cannot start without: no runtimes, Google Chrome or CAD tools), `--restart` (restart a running Haskap for this checkout when it is idle). Once `.venv` exists, these commands run `.venv/bin/harness setup`.

`.venv/bin/harness` commands (each has `--help`):

| Command | What it does |
|---|---|
| `harness --version` | The version (`Haskap 0.5.0-alpha.1`) |
| `harness access status` | The owner, the mail settings and the number of sessions, without secrets |
| `harness access sessions list` | List the signed-in browsers ([access.md](access.md#signed-in-browsers)) |
| `harness access sessions revoke <device>` | Sign out one browser; `--all` signs out every browser |
| `harness access configure-sessions --idle-days 14 --max-age-days 90` | How long sessions last (the values shown are the defaults) |
| `harness setup run` | What `./setup.sh` runs; `harness setup` also has the commands `status`, `link`, `recover-owner`, `stop` and `install` of the table above |
| `harness models status` | Each model on each connection: Available or Unavailable |
| `harness profiles apply-defaults` | Back up the agent profiles, then apply the recommended setup |
| `harness profiles restore [<backup>]` | List profile backups, or restore one |
| `harness usage refresh` | Read each subscription's plan tier and quota now (metadata only, no model request) |
| `harness usage show` | Show the last reading; nothing is sent |
| `harness usage endpoints` | List what `harness usage refresh` calls; nothing is sent |
| `harness preflight` | Check the configuration and keys without a model request (`make preflight`) |
| `harness sandbox-check` | What an agent inside the sandbox can reach (`make sandbox-check`) |
| `harness ui --port 8770 --open` | Run Haskap in this terminal (`make ui`); while no owner exists, prints a setup link when its output is a terminal, and with `--open` opens the setup page. Stop a background Haskap on the same port first (`./setup.sh stop`) |
| `harness spec "OBJECTIVE"` | Talk to the Task Planner in the terminal; it writes a task (`make spec`) |
| `harness run --ticket FILE` | Run a task from the command line (`make run`). `--request-limit N` sets the request limit; a limit above the approval threshold (`approve_above`) also needs `--approve-larger-budget`. A team with a paid API route also needs `--api-spending-limit USD`, the run's API spending limit (at most `budget.run_usd`) |
| `harness resume RUN_ID` | Continue an interrupted or paused run ([workflows.md](workflows.md#recovery)). `--request-limit N`, `--approve-larger`, `--approved-plan SHA256` and `--search-connection NAME` change how |
| `harness resume-preview RUN_ID` | What a resume would do (its work plan and request limit), without starting anything |
| `harness diff RUN_ID` | A finished run's candidate diff |
| `harness publish RUN_ID --authorization ID` | Carry out one Git operation that you approved on the run's **Approve** tab (the page starts it for you). Without `--authorization` it changes nothing and lists the approvals that can be carried out ([workflows.md](workflows.md#from-a-terminal)) |
| `harness audit RUN_ID [--summary]` | A run's decision trail, raw; with `--summary`, the redacted troubleshooting summary |
| `harness metrics RUN_ID` | Aggregates for one run (`make metrics`) |
| `harness prune` | Propose archived runs, working copies (`--copies`) or worktrees (`--worktrees`) for deletion; deletes only with `--delete` (`make prune`) |
| `harness weekly` | Sample runs and aggregate (`make weekly`) |
