# harness/entries/accounts.py
# Purpose: The third-party accounts catalog entries use themselves (a messaging bot's token, an
#   image or speech service's key, a site's sign-in), connected once by the person on the entry's
#   page (its Setup, shown once it is installed; a plan or run that needs one offers Connect in
#   place) and handed to an entry's run only at run time. Haskap stores
#   them as it stores provider keys: one JSON file in the settings folder, written atomically
#   with mode 0600 in a 0700 directory under a file lock, and hidden from every sandbox
#   (harness.runtime.sandbox.secret_paths). Nothing here logs or prints a value, and the page is
#   never sent one back: status carries only whether each field is set and a masked tail.
# Used by: harness.entries.manifest, harness.entries.broker, harness.entries.setup,
#   harness.entries.services,
#   harness.runtime.sandbox, harness.ui.entry_accounts_routes, harness.ui.entries_routes,
#   harness.ui.plan_runs, tests/entries/test_entry_accounts.py, tests/entries/test_entry_setup.py.
#
# The API (all an adapter or another part of Haskap needs):
#   ACCOUNTS: {id: Account} every account kind Haskap knows; add one here to offer it.
#     Account(id, name, what, fields=(Field(env, label, secret, required, allows),...), url,
#     steps, billed); a field that ``allows`` names who may use it (a bot's allowed users);
#     ``billed``: its use is billed to the person's own account, outside Haskap's spending
#     limit (BILLED_WORDS, said wherever it is shown).
#   EntryManifest.accounts (manifest `accounts: [id, ...]`): the kinds an entry can use; each must
#     be in ACCOUNTS (harness.entries.manifest checks it). EntryManifest.account_use says which
#     it needs for its main work (required, and for what) and what each optional one adds.
#   status(ids=None) -> [{"id", "name", "what", "url", "steps", "billed", "connected", "needs_who" (set
#     up but nobody allowed yet), "who" (who may use it, as saved),
#     "fields": [{"env", "label", "secret", "required", "allows", "set", "masked"}],
#     "entries": [names]}] for an entry's Setup and Connect pop-up (never a secret value);
#     ``ids``: only those.
#   uses(manifest) -> [status + {"required", "why"}]: how that entry uses each it declares.
#   connected(account_id) -> bool: every required field saved.
#   fingerprint(ids) -> str: a digest of what is saved for the connected ones (never a value),
#     so a running service can be started again when its accounts change.
#   save(account_id, values: {env: value}) -> None: saves the fields given (an empty value
#     removes that field). Errors: ValueError for an unknown account or field.
#   disconnect(account_id) -> bool: removes every saved field of it.
#   env_for(manifest) -> {env: value}: the saved fields of the accounts the manifest declares and
#     the person connected, for the entry's adapter to put in its run's sealed .env or its
#     environment at prepare time. The only function that returns values; an adapter must not
#     log what it gets, and should remove a file it wrote them to when the run ends.
# The HTTP API (harness.ui.entry_accounts_routes): GET /api/entry-accounts[?entry=<id>],
#   POST /api/entry-accounts/<id> {values}, POST /api/entry-accounts/<id>/disconnect; the page's
#   Connect pop-up is entryAccountPop(account) in harness/ui/page/entry_accounts.js.
# Used by: harness.ui.entry_accounts_routes, harness.ui.entries_routes (an entry's card), harness.entries.manifest (the declared ids), adapters/<id>_adapter/runner.py (env_for),
#   tests/entries/test_entry_accounts.py.

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from harness.paths import config_dir, guard_write


@dataclass(frozen=True)
class Field:
    # The variable the entry reads it from (its own documented name).
    env: str
    label: str
    # A secret is masked in status; a plain setting (a user id, a channel) is shown as saved.
    secret: bool = True
    required: bool = True
    # Who may use it (a bot's allowed users): a plain setting naming the people it answers. A
    # bot whose other fields are saved but not this one is set up with nobody allowed, so it is
    # not connected and nothing it serves runs (harness.entries.services says so).
    allows: bool = False


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    # One sentence: what connecting it lets an entry do.
    what: str
    fields: tuple[Field, ...]
    # Where the person gets the token or key.
    url: str = ""
    steps: tuple[str, ...] = ()
    # Whether its service bills the person's own account for what an entry uses (a picture, a
    # voice, cloud compute, an order), outside Haskap's spending limit (Haskap's grant never
    # pays for it): said on its row, in the entry's risk and beside a run's limit when the run
    # uses it (BILLED_WORDS).
    billed: bool = False


# What a billed account's row, an entry's risk and a run's limit say of it.
BILLED_WORDS = "billed to your account, outside your spending limit"


ACCOUNTS: dict[str, Account] = {a.id: a for a in (
    Account("telegram", "Telegram bot",
            "An agent answers you through your own Telegram bot.",
            (Field("TELEGRAM_BOT_TOKEN", "Bot token"),
             Field("TELEGRAM_ALLOWED_USERS", "Your Telegram user ID (who may talk to it)",
                   secret=False, allows=True)),
            "https://core.telegram.org/bots#how-do-i-create-a-bot",
            ("Message @BotFather in Telegram and send /newbot.",
             "Paste the token it gives you.",
             ("For who may talk to it: message @userinfobot in Telegram; it replies with your "
              "numeric user ID. Several IDs go one after another with commas between."))),
    Account("discord", "Discord bot",
            "An agent answers you through your own Discord bot.",
            (Field("DISCORD_BOT_TOKEN", "Bot token"),
             Field("DISCORD_ALLOWED_USERS", "Your Discord user ID (who may talk to it)",
                   secret=False, allows=True)),
            "https://discord.com/developers/applications",
            ("Create an application and a bot in the Discord developer portal.",
             "Turn on the Message Content intent, invite the bot, and paste its token.",
             ("For who may talk to it: in Discord, open User Settings, Advanced and turn on "
              "Developer Mode; then right-click your name and choose Copy User ID. Several IDs "
              "go one after another with commas between."))),
    Account("slack", "Slack app",
            "An agent answers you in Slack through your own Slack app.",
            (Field("SLACK_BOT_TOKEN", "Bot token (xoxb-...)"),
             Field("SLACK_APP_TOKEN", "App-level token (xapp-..., Socket Mode)"),
             Field("SLACK_ALLOWED_USERS", "Your Slack member ID (who may talk to it)",
                   secret=False, allows=True)),
            "https://api.slack.com/apps",
            ("Create a Slack app with Socket Mode on, install it to your workspace.",
             "Paste its bot token and its app-level token.",
             ("For who may talk to it: in Slack, open your profile, choose the three dots and "
              "Copy member ID (it starts with U). Several IDs go one after another with commas "
              "between."))),
    Account("nous-portal", "Nous Portal",
            "Hermes Agent uses your Nous Portal subscription's tool gateway (web, images, "
            "speech, cloud browser).",
            (Field("NOUS_API_KEY", "Nous Portal API key"),),
            "https://portal.nousresearch.com", billed=True),
    Account("fal", "fal.ai",
            "An agent generates images with your fal.ai account.",
            (Field("FAL_KEY", "fal.ai API key"),),
            "https://fal.ai/dashboard/keys", billed=True),
    Account("pexels", "Pexels",
            "A video maker finds free stock footage for your video on Pexels.",
            (Field("PEXELS_API_KEY", "Pexels API key"),),
            "https://www.pexels.com/api/"),
    Account("pixabay", "Pixabay",
            "A video maker finds free stock footage for your video on Pixabay.",
            (Field("PIXABAY_API_KEY", "Pixabay API key"),),
            "https://pixabay.com/api/docs/"),
    Account("upload-post", "Upload-Post",
            "A video maker posts your finished video to TikTok, Instagram or YouTube through "
            "your Upload-Post account (each post asks you first).",
            (Field("UPLOAD_POST_API_KEY", "Upload-Post API key"),
             Field("UPLOAD_POST_USERNAME", "Your Upload-Post profile name", secret=False)),
            "https://upload-post.com/",
            (("Create an account at upload-post.com and connect your TikTok, Instagram or "
              "YouTube there."), "Paste its API key and your profile name.")),
    Account("elevenlabs", "ElevenLabs",
            "An entry reads its script aloud with your ElevenLabs voices.",
            (Field("ELEVENLABS_API_KEY", "ElevenLabs API key"),),
            "https://elevenlabs.io/app/settings/api-keys"),
    # Picture and voice services a slide maker's own backends use with the person's own key
    # (ppt-master's image_backends and tts_backends: each billed to that account by its service).
    Account("bfl", "Black Forest Labs",
            "An entry makes pictures with FLUX on your Black Forest Labs account.",
            (Field("BFL_API_KEY", "Black Forest Labs API key"),),
            "https://dashboard.bfl.ai/"),
    Account("ideogram", "Ideogram",
            "An entry makes pictures on your Ideogram account.",
            (Field("IDEOGRAM_API_KEY", "Ideogram API key"),),
            "https://ideogram.ai/manage-api"),
    Account("stability", "Stability AI",
            "An entry makes pictures with Stable Diffusion on your Stability AI account.",
            (Field("STABILITY_API_KEY", "Stability AI API key"),),
            "https://platform.stability.ai/account/keys"),
    Account("replicate", "Replicate",
            "An entry makes pictures with models on your Replicate account.",
            (Field("REPLICATE_API_TOKEN", "Replicate API token"),),
            "https://replicate.com/account/api-tokens"),
    Account("siliconflow", "SiliconFlow",
            "An entry makes pictures on your SiliconFlow account.",
            (Field("SILICONFLOW_API_KEY", "SiliconFlow API key"),),
            "https://cloud.siliconflow.cn/account/ak"),
    Account("minimax", "MiniMax",
            "An entry makes pictures and reads its script aloud on your MiniMax account.",
            (Field("MINIMAX_API_KEY", "MiniMax API key"),),
            "https://platform.minimax.io/"),
    Account("tencent", "Tencent Cloud TokenHub",
            "An entry makes pictures with Hunyuan or Seedream on your Tencent Cloud TokenHub "
            "account.",
            (Field("TENCENT_API_KEY", "TokenHub API key"),), "",
            ("Create an API key in Tencent Cloud's TokenHub console.",
             "Paste it here.")),
    Account("volcengine", "Volcengine",
            "An entry makes pictures with Seedream on your Volcengine account.",
            (Field("VOLCENGINE_API_KEY", "Volcengine API key"),), "",
            ("Create an API key in your Volcengine console for its image generation service.",
             "Paste it here.")),
    Account("modelscope", "ModelScope",
            "An entry makes pictures with models on your ModelScope account.",
            (Field("MODELSCOPE_API_KEY", "ModelScope access token"),),
            "https://modelscope.cn/my/myaccesstoken"),
    Account("itch-io", "itch.io",
            "A game pack pushes your builds to your itch.io page with butler, itch.io's own "
            "uploader.",
            (Field("BUTLER_API_KEY", "itch.io API key"),),
            "https://itch.io/user/settings/api-keys",
            ("Sign in to itch.io and open Settings, then API keys.",
             "Generate a new API key and paste it here.")),
    Account("github", "GitHub",
            "A security pack's skills read, label and comment on your repositories' issues and "
            "pull requests with GitHub's own gh.",
            (Field("GH_TOKEN", "GitHub token"),),
            "https://github.com/settings/personal-access-tokens/new",
            ("Create a fine-grained token for the repositories you want it to work on.",
             ("Give it only the access the work needs (for example Issues and Pull "
              "requests), then paste it here."))),
    # The services Scientific Skills' skills work with, each on the person's own account,
    # under the variable its skill reads.
    *(Account(i, name, what, fields, url,
              (f"Create an API key in your {name} account and paste it here.",))
      for i, name, what, fields, url in (
          ("benchling", "Benchling",
           "A science pack reads and writes your Benchling registry, notebook and inventory.",
           (Field("BENCHLING_TENANT_URL", "Your Benchling address (https://<name>.benchling.com)",
                  secret=False), Field("BENCHLING_API_KEY", "Benchling API key")),
           "https://docs.benchling.com/docs/getting-started-1"),
          ("dnanexus", "DNAnexus",
           "A science pack runs and manages your DNAnexus projects, apps and workflows.",
           (Field("DX_SECURITY_CONTEXT",
                  'Security context: {"auth_token_type": "Bearer", "auth_token": "<token>"}'),),
           "https://documentation.dnanexus.com/user/login-and-logout"),
          ("genomic-intelligence", "Genomic Intelligence",
           "A science pack asks the Genomic Intelligence API about variants and genes.",
           (Field("GI_API_KEY", "Genomic Intelligence API key"),), ""),
          ("labarchives", "LabArchives",
           "A science pack reads and writes your LabArchives notebooks and inventory.",
           (Field("LABARCHIVES_ELN_API_URL", "Your LabArchives API address", secret=False),
            Field("LABARCHIVES_ACCESS_KEY_ID", "Access key ID", secret=False),
            Field("LABARCHIVES_ACCESS_PASSWORD", "Access password"),
            Field("LABARCHIVES_USER_ID", "Your user ID", secret=False, required=False),
            Field("LABARCHIVES_INVENTORY_LAB_ID", "Inventory lab ID", secret=False,
                  required=False)),
           "https://www.labarchives.com/labarchives-knowledge-base/"),
          ("lamin", "LaminDB",
           "A science pack keeps and queries your datasets in your LaminDB instance.",
           (Field("LAMIN_API_KEY", "Lamin API key"),), "https://lamin.ai/settings"),
          ("modal", "Modal",
           "A science pack runs your code on Modal's cloud, billed to your Modal account.",
           (Field("MODAL_TOKEN_ID", "Token ID", secret=False),
            Field("MODAL_TOKEN_SECRET", "Token secret")), "https://modal.com/settings/tokens"),
          ("paperclip", "Paperclip",
           "A science pack searches and reads papers through your Paperclip account.",
           (Field("PAPERCLIP_API_KEY", "Paperclip API key"),), ""),
          ("parallel", "Parallel",
           "A science pack searches the web and runs research tasks with your Parallel account.",
           (Field("PARALLEL_API_KEY", "Parallel API key"),), "https://platform.parallel.ai"),
          ("tamarind", "Tamarind Bio",
           "A science pack runs protein and molecule tools on Tamarind Bio with your account.",
           (Field("TAMARIND_API_KEY", "Tamarind Bio API key"),), "https://app.tamarind.bio"),
          ("zotero", "Zotero",
           "A science pack reads and organises your Zotero library.",
           (Field("ZOTERO_API_KEY", "Zotero API key"),
            Field("ZOTERO_LIBRARY_ID", "Your library ID", secret=False),
            Field("ZOTERO_LIBRARY_TYPE", "Library type (user or group)", secret=False,
                  required=False)), "https://www.zotero.org/settings/keys"),
          ("protocols-io", "protocols.io",
           "A science pack reads and writes your protocols on protocols.io.",
           (Field("PROTOCOLS_IO_ACCESS_TOKEN", "protocols.io access token"),),
           "https://www.protocols.io/developers"),
          ("alphagenome", "AlphaGenome",
           "A science pack predicts genomic tracks with Google DeepMind's AlphaGenome API.",
           (Field("ALPHAGENOME_API_KEY", "AlphaGenome API key"),),
           "https://deepmind.google.com/science/alphagenome"),
          ("modelslab", "ModelsLab",
           "GPT Researcher makes its report's pictures with ModelsLab's image models.",
           (Field("MODELSLAB_API_KEY", "ModelsLab API key"),),
           "https://modelslab.com/account/api-key"),
          ("exa", "Exa",
           "A science pack searches the web with your Exa account.",
           (Field("EXA_API_KEY", "Exa API key"),), "https://dashboard.exa.ai/api-keys"),
          ("adaptyv", "Adaptyv Bio",
           ("A science pack orders protein experiments from the Adaptyv Bio Foundry with your "
            "account (each order is paid)."),
           (Field("ADAPTYV_API_KEY", "Adaptyv Bio API key"),), "https://foundry.adaptyvbio.com"),
          ("huggingface", "Hugging Face",
           ("A science pack downloads models and datasets from Hugging Face, including gated "
            "ones your account may use."),
           (Field("HF_TOKEN", "Hugging Face access token"),),
           "https://huggingface.co/settings/tokens"),
          ("esm-forge", "EvolutionaryScale Forge",
           ("A science pack runs ESM protein models on EvolutionaryScale's Forge with your "
            "account."),
           (Field("ESM_API_KEY", "Forge API token"),), "https://forge.evolutionaryscale.ai"),
          # Rowan's own entry (adapters/rowan_adapter): its skill's rowan-python reads it.
          ("rowan", "Rowan",
           ("Rowan runs molecular modelling workflows on Rowan's hosted service with your "
            "account, spending its credits."),
           (Field("ROWAN_API_KEY", "Rowan API key"),),
           "https://labs.rowansci.com/account/settings"),
      )),
)}

# The accounts whose services bill the person's own account for what an entry uses with them
# (pictures, voices, cloud compute, paid searches, lab orders), outside Haskap's spending limit.
_BILLED = frozenset({
    "elevenlabs", "modelslab", "fal", "bfl", "ideogram", "stability", "replicate",
    "siliconflow", "minimax", "tencent", "volcengine", "modelscope", "nous-portal", "modal",
    "dnanexus", "tamarind", "adaptyv", "parallel", "exa", "esm-forge", "rowan"})
ACCOUNTS = {i: replace(a, billed=True) if i in _BILLED else a for i, a in ACCOUNTS.items()}


# Returns: The file the accounts are kept in (hidden from every sandbox).
def store_path() -> Path:
    return config_dir() / "entry-accounts.json"


def _read() -> dict:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    accounts = data.get("accounts") if isinstance(data, dict) else None
    return {k: {f: v for f, v in d.items() if isinstance(v, str)}
            for k, d in (accounts or {}).items() if isinstance(d, dict)}


def _write(accounts: dict) -> None:
    path = store_path()
    guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"accounts": accounts}, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def _locked():
    lock = store_path().with_suffix(".lock")
    guard_write(lock)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        os.chmod(lock, 0o600)
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _account(account_id: str) -> Account:
    a = ACCOUNTS.get(account_id)
    if a is None:
        raise ValueError(f"no such account: {account_id!r}")
    return a


# Returns: Whether every required field of ``account_id`` is saved.
def connected(account_id: str) -> bool:
    saved = _read().get(account_id, {})
    return all(saved.get(f.env) for f in _account(account_id).fields if f.required)


# Saves ``values`` ({env: value}) for ``account_id``: each given field set, an empty one removed.
# Errors: ValueError for an unknown account or a field it does not have.
def save(account_id: str, values: dict[str, str]) -> None:
    a = _account(account_id)
    known = {f.env for f in a.fields}
    bad = [k for k in values if k not in known]
    if bad:
        raise ValueError(f"{a.name} has no field {bad[0]!r}")
    with _locked():
        data = _read()
        mine = dict(data.get(account_id, {}))
        for k, v in values.items():
            v = str(v or "").strip()
            if v:
                mine[k] = v
            else:
                mine.pop(k, None)
        if mine:
            data[account_id] = mine
        else:
            data.pop(account_id, None)
        _write(data)


# Removes every saved field of ``account_id``. Returns: whether anything was saved.
def disconnect(account_id: str) -> bool:
    _account(account_id)
    with _locked():
        data = _read()
        had = data.pop(account_id, None) is not None
        if had:
            _write(data)
    return had


def _masked(value: str) -> str:
    return "…" + value[-4:] if len(value) >= 12 else "…"


# Returns: Each account's status (never a value): its kind, connected, its fields (set or not,
#   a masked tail for a secret, the value of a plain setting) and the catalog entries that can
#   use it; only ``ids`` when given (an entry's declared accounts).
def status(ids=None) -> list[dict]:
    saved = _read()
    users = _users()
    out = []
    for a in ACCOUNTS.values():
        if ids is not None and a.id not in ids:
            continue
        mine = saved.get(a.id, {})
        allows = [f for f in a.fields if f.allows]
        out.append({
            "id": a.id, "name": a.name, "what": a.what, "url": a.url, "steps": list(a.steps),
            "billed": a.billed,
            "connected": all(mine.get(f.env) for f in a.fields if f.required),
            # Set up but with nobody allowed yet: its other required fields saved, not who may
            # use it.
            "needs_who": bool(allows) and all(mine.get(f.env) for f in a.fields
                                              if f.required and not f.allows)
            and not all(mine.get(f.env) for f in allows),
            # Who may use it, as saved (a plain setting, never a secret).
            "who": [w.strip() for f in allows for w in str(mine.get(f.env) or "").split(",")
                    if w.strip()],
            "fields": [{"env": f.env, "label": f.label, "secret": f.secret,
                        "required": f.required, "allows": f.allows, "set": bool(mine.get(f.env)),
                        "masked": (_masked(mine[f.env]) if f.secret else mine[f.env])
                        if mine.get(f.env) else ""} for f in a.fields],
            "entries": users.get(a.id, [])})
    return out


# Returns: {account id: [names of the listed entries that declare it]}.
def _users() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    try:
        from harness.entries import registry

        for e in registry.entries().values():
            for i in e.manifest.accounts:
                out.setdefault(i, []).append(e.manifest.name)
    except ValueError:
        pass
    return out


# Returns: A digest of what is saved for those of ``ids`` that are connected (never a value: a
#   sha256 over them), which changes when one is connected, changed or disconnected; a running
#   service started with another digest is started again with the new set
#   (harness.entries.services).
def fingerprint(ids) -> str:
    import hashlib

    saved = _read()
    doc = {}
    for i in sorted(ids or ()):
        a = ACCOUNTS.get(i)
        mine = saved.get(i, {})
        if a is not None and all(mine.get(f.env) for f in a.fields if f.required):
            doc[i] = {f.env: mine[f.env] for f in a.fields if mine.get(f.env)}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


# Returns: {env: value} of the connected accounts ``manifest`` declares, for its run only.
def env_for(manifest) -> dict[str, str]:
    saved = _read()
    out: dict[str, str] = {}
    for i in getattr(manifest, "accounts", ()) or ():
        a = ACCOUNTS.get(i)
        mine = saved.get(i, {})
        if a is None or not all(mine.get(f.env) for f in a.fields if f.required):
            continue
        out.update({f.env: mine[f.env] for f in a.fields if mine.get(f.env)})
    return out


# Returns: How manifest ``m`` uses each account it declares, with its status (never a value):
#   [{**status(...)[i], "required" (it cannot do its main work without it), "why" (the
#   feature a required one is needed for, or what an optional one adds)}], the required ones
#   first, then the optional ones in the order the manifest declares them.
def uses(m) -> list[dict]:
    declared = tuple(getattr(m, "accounts", ()) or ())
    if not declared:
        return []
    got = {a["id"]: a for a in status(declared)}
    out = []
    for i in declared:
        use = (getattr(m, "account_use", None) or {}).get(i)
        a = got.get(i)
        if a is None:
            continue
        out.append({**a, "required": bool(use is not None and use.required),
                    "why": (use.why if use is not None and use.why else a["what"])})
    return sorted(out, key=lambda a: not a["required"])
