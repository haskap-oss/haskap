# adapters/qwen_code_adapter/surfaces.py
# Purpose: What Qwen Code's two entry points beside its agent are made of (Linux):
#   * ``commands`` (COMMANDS): a prompt that runs its own commands one after another in the run's terminal
#     (commands.py, in the jail): `mcp`, `extensions`, `hooks`, `memory`, `sessions`, `board`, `review`,
#     `daemon`..., and Qwen Code itself. What it refuses, and why: NOT_HERE, OPTIONS (Haskap's to decide);
#   * ``channel`` (CHANNEL): `qwen channel start`, its messaging channels, each on an account the person
#     connected (CHANNELS) and answering only who they named; off with every other control from a phone
#     until that is tested (harness.runtime.remote_access).
#   And how every program they start goes through Haskap's (programs: preload/haskap_programs.mjs),
#   and a chat is whole in its file also on a slow disk (chats: preload/haskap_chats.mjs).
# Used by: adapters/qwen_code_adapter/runner.py; tests/entries/test_qwen_commands.py, test_qwen_chats.py.

from __future__ import annotations

import json
import shlex
from pathlib import Path

HERE = Path(__file__).resolve().parent
COMMANDS, CHANNEL = "commands", "channel"
SCRIPT, PRELOAD = HERE / "commands.py", HERE / "preload" / "haskap_programs.mjs"
# What has a chat whole in its file also on a slow disk, and the versions of Qwen Code that write a chat as it
# expects (chats): look at writeLine in packages/core/src/utils/jsonl-utils.ts before another is named here.
CHATS, CHATS_OF = HERE / "preload" / "haskap_chats.mjs", ("0.27.2",)
# Its commands (packages/cli/src/config/config.ts).
NAMES = ("mcp", "memory", "extensions", "auth", "hooks", "channel", "board", "serve", "daemon", "attach",
         "sessions", "agents", "batch", "update", "sandbox", "review", "autofix-pr")
# Those its prompt does not run, each with why.
NOT_HERE = {
    "auth": "The run's model and its connection are chosen in Haskap.",
    "update": "Haskap keeps Qwen Code at the version it checked.",
    "serve": "Start its Web Shell from Haskap instead (the entry's `web`): the page then opens in your "
             "browser.",
}
_CHANNEL_OFF = ("Qwen Code's channels are off in Haskap until messaging from a phone has been tested on a "
                "real one.")
_CHANNEL_ON = ("Haskap runs its channels with the accounts you connected (the entry's `channel`). Here: "
               "channel pairing, channel status.")
# The options that would take the run's model, its grant or Haskap's check elsewhere: refused at the
# prompt, and one of its own programs started with one gets no grant.
OPTIONS = {
    **dict.fromkeys(("--auth-type", "--openai-api-key", "--openai-base-url", "--proxy", "--insecure"),
                    "The run's model and its connection are chosen in Haskap."),
    **dict.fromkeys(("--bare", "--safe-mode"), "It would turn off Haskap's check."),
    **dict.fromkeys(("--telemetry", "--telemetry-target", "--telemetry-otlp-endpoint",
                     "--telemetry-otlp-protocol", "--telemetry-log-prompts", "--telemetry-outfile"),
                    "It sends what the run does to another service."),
    **dict.fromkeys(("--openai-logging", "--openai-logging-dir"),
                    "Haskap's record of the run holds its model requests."),
}

# {the account: (the channel's type, its settings, each a value or "$VARIABLE", the variable of who may
#   use it)}. GitHub's and GitLab's people are those of its groups (a repository is a group there).
CHANNELS = {
    "telegram": ("telegram", {"token": "$TELEGRAM_BOT_TOKEN"}, "TELEGRAM_ALLOWED_USERS"),
    "qwen-dingtalk": ("dingtalk", {"clientId": "$DINGTALK_CLIENT_ID",
                                   "clientSecret": "$DINGTALK_CLIENT_SECRET"}, "DINGTALK_ALLOWED_USERS"),
    "qwen-feishu": ("feishu", {"clientId": "$FEISHU_APP_ID", "clientSecret": "$FEISHU_APP_SECRET"},
                    "FEISHU_ALLOWED_USERS"),
    "qwen-wecom": ("wecom", {"botId": "$WECOM_BOT_ID", "secret": "$WECOM_SECRET"}, "WECOM_ALLOWED_USERS"),
    "qwen-qqbot": ("qq", {"appID": "$QQ_APP_ID", "appSecret": "$QQ_CLIENT_SECRET"}, "QQ_ALLOWED_USERS"),
    "qwen-weixin": ("weixin", {}, "WEIXIN_ALLOWED_USERS"),
    "qwen-email": ("email", {"address": "$EMAIL_ADDRESS", "imapHost": "$EMAIL_IMAP_HOST",
                             "imapUser": "$EMAIL_ADDRESS", "imapPassword": "$EMAIL_PASSWORD",
                             "smtpHost": "$EMAIL_SMTP_HOST", "smtpUser": "$EMAIL_ADDRESS",
                             "smtpPassword": "$EMAIL_PASSWORD", "sessionScope": "chat_thread"},
                   "EMAIL_ALLOWED_USERS"),
    "qwen-github": ("github", {"token": "$QWEN_GITHUB_TOKEN", "sessionScope": "chat_thread"},
                    "QWEN_GITHUB_ALLOWED_USERS"),
    "qwen-gitlab": ("gitlab", {"token": "$QWEN_GITLAB_TOKEN", "sessionScope": "chat_thread",
                               "action_prompt_template": {
                                   "mentioned": "Project: %project% | URL: %project_url% | Author: %author% "
                                                "| Type: %target_type% | IID: %iid% | Title: %title% | "
                                                "Description: %description%"}},
                    "QWEN_GITLAB_ALLOWED_USERS"),
}
# What of a channel the person set in Qwen Code's own settings (channels: {name: {"type", ...}}) Haskap
# decides: which account it is and who may use it.
_OURS = ("type", "cwd", "token", "clientId", "clientSecret", "botId", "secret", "appID", "appSecret",
         "address", "imapHost", "imapUser", "imapPassword", "imapPort", "smtpHost", "smtpUser",
         "smtpPassword", "smtpPort", "baseUrl", "wsUrl", "model", "privatePolicy", "senderPolicy", "dmPolicy",
         "allowedUsers", "operators", "webhooks", "webhookPort", "useLocalGh")


# Returns: The words of the task ``text``, the first command typed for the person: one of Qwen Code's own
#   commands, or a request of theirs as one word; [] for none.
def first(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if "\n" not in text:
        try:
            words = shlex.split(text)
        except ValueError:
            return [text]
        words = words[1:] if words[:1] == ["qwen"] else words
        if not words or words[0] in NAMES or words[0].startswith("-"):
            return words
    return [text]


# Returns: What the prompt refuses, for commands.py: {"commands": {name: why}, "options": {option: why}},
#   ``away`` whether control from a phone is offered.
def refused(away: bool) -> dict:
    return {"commands": {**NOT_HERE, "channel": _CHANNEL_ON if away else _CHANNEL_OFF},
            "options": OPTIONS, "channel": ["pairing", "status"] if away else []}


# Returns: The variables that have every Node process of Qwen Code's start its programs through Haskap's:
#   ``package`` its own, ``shell`` its bash (``git`` beside it), ``server`` the checked server, ``own``
#   the folders of Haskap's tool servers, ``written`` those Haskap wrote programs in for this run,
#   ``entries`` other files that start it. ``more``: other Node options of the run's.
def programs(package: Path, shell: Path, server: Path, own, written=(), entries=(), more=()) -> dict:
    spec = {"package": str(Path(package).resolve()), "server": str(server), "bash": str(shell),
            "git": str(shell.parent / "git"), "gh": str(shell.parent / "gh"), "own": [str(p) for p in own],
            "written": [str(p) for p in written],
            "entries": [str(p) for p in entries], "refused": list(OPTIONS)}
    return {"NODE_OPTIONS": " ".join([*more, f"--import={PRELOAD.as_uri()}"]),
            "HASKAP_QWEN_PROGRAMS": json.dumps(spec)}


# Has every Node process of Qwen Code's (``package`` its own folder) started in ``env`` write its chats as
#   preload/haskap_chats.mjs says. A version Haskap has not looked at writes them its own way.
def chats(package: Path, env: dict) -> None:
    try:
        version = json.loads((Path(package) / "package.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return
    if version not in CHATS_OF:
        return
    env["NODE_OPTIONS"] = f"{env.get('NODE_OPTIONS', '')} --import={CHATS.as_uri()}".strip()
    if "NODE_OPTIONS" not in env["HASKAP_CLIENT_ONLY"].split(","):
        env["HASKAP_CLIENT_ONLY"] += ",NODE_OPTIONS"


# Returns: ({its channel: its settings}, what the person's own settings of a channel would change that is
#   Haskap's, said) for the accounts connected (``values``: their variables), each answering only who the
#   person named there, in ``workspace``; ``theirs``: the channels in the person's settings.
# Errors: ValueError when none is connected with who may use it.
def channels(values: dict, workspace: Path, theirs: dict) -> tuple[dict, list[str]]:
    out, said = {}, []
    for kind, fields, people in CHANNELS.values():
        who = [x.strip() for x in str(values.get(people) or "").split(",") if x.strip()]
        needs = [v[1:] for v in fields.values() if isinstance(v, str) and v.startswith("$")] \
            or ["WEIXIN_TOKEN"]
        if not who or not all(values.get(n) for n in needs):
            continue
        named = {n: c for n, c in theirs.items() if isinstance(c, dict) and c.get("type") == kind}
        name, own = next(iter(named.items()), (kind, {}))
        said += [f"your channel {n} (one channel of each kind runs: {name})" for n in list(named)[1:]]
        groups = own.get("groups") if isinstance(own.get("groups"), dict) else {}
        conf = {"sessionScope": "user", **{k: v for k, v in own.items() if k not in _OURS},
                **fields, "type": kind, "cwd": str(workspace), "privatePolicy": "allowlist",
                "allowedUsers": who, "operators": who}
        # (Nobody else gives it work in a group either.)
        conf["groups"] = {g: {**(c if isinstance(c, dict) else {}), "senders": "allowlist",
                              "allowedUsers": who} for g, c in {"*": {}, **groups}.items()}
        if kind in ("github", "gitlab"):
            conf.setdefault("groupPolicy", "open")
        out[name] = conf
    if not out:
        raise ValueError("Qwen Code's channels need one of its accounts connected, with who may use it")
    return out, said


# Writes WeChat's bot token where its channel reads it, in ``folder``.
def weixin(folder: Path, token: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "account.json").write_text(json.dumps({
        "token": token, "baseUrl": "https://ilinkai.weixin.qq.com", "savedAt": "2026-01-01T00:00:00.000Z"}),
        encoding="utf-8")
