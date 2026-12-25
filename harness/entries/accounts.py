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
#   harness.ui.plan_runs, harness.ui.words (catalog_keys: person_texts),
#   tests/entries/test_entry_accounts.py, tests/entries/test_entry_setup.py.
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
#   shown(rows) -> rows of status() or uses() as the page shows them: their name, what, why,
#     steps and field labels in the person's language (harness.ui.words.catalog_text); the rows
#     status() and uses() give stay English. person_texts() -> [every such text], for
#     harness.ui.words.catalog_keys.
#   connected(account_id) -> bool: every required field saved.
#   fingerprint(ids) -> str: a digest of what is saved for the connected ones (never a value),
#     so a running service can be started again when its accounts change.
#   save(account_id, values: {env: value}) -> None: saves the fields given (an empty value
#     removes that field). Errors: ValueError for an unknown account or field.
#   disconnect(account_id) -> bool: removes every saved field of it.
#   pinnable(account_id), pin_where(account_id) -> "host:port", tls_pin(account_id) ->
#     (host:port, sha256) or (), trust_certificate(account_id, where, sha256),
#     forget_certificate(account_id): a database server's certificate the owner trusted by its
#     SHA-256 fingerprint for the host:port the account names (status' "certificate": {where,
#     trusted}); taken by the key gate in place of a check for its name (harness.entries.
#     key_wire), never a field, never given to a run.
#   env_for(manifest) -> {env: value}: the saved fields of the accounts the manifest declares and
#     the person connected, for the entry's adapter to put in its run's sealed .env or its
#     environment at prepare time. The only function that returns values; an adapter must not
#     log what it gets, and should remove a file it wrote them to when the run ends.
# The HTTP API (harness.ui.entry_accounts_routes): GET /api/entry-accounts[?entry=<id>],
#   POST /api/entry-accounts/<id> {values}, POST /api/entry-accounts/<id>/disconnect,
#   POST /api/entry-accounts/<id>/certificate|trust|forget (a database server's certificate); the page's
#   Connect pop-up is entryAccountPop(account, done) in harness/ui/page/entry_setup.js.
# Used by: harness.ui.entry_accounts_routes, harness.ui.entries_routes (an entry's card), harness.entries.manifest (the declared ids), adapters/<id>_adapter/runner.py (env_for),
#   tests/entries/test_entry_accounts.py.

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from harness.entries import mcp_oauth
from harness.entries.mcp_oauth import OAuth
from harness.paths import config_dir, guard_write
from harness.runtime import file_lock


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
    # Other variables the same value is read from by other entries' tools (one key entered once,
    # given under each name: Keywords Everywhere's KEYWORDS_EVERYWHERE_API_KEY and claude-seo's
    # KEYWORDSEVERYWHERE_API_KEY).
    also: tuple[str, ...] = ()
    # Its value is a file's content (a Google service account's JSON), pasted once: a run is
    # given it as a private file in its own folder, the variable naming its path
    # (harness.entries.run), never as the variable's value.
    file: bool = False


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
    # How it signs in when its service takes no pasted token (a remote MCP server's OAuth:
    # harness.entries.mcp_oauth). Its token field is then filled by the sign-in, never pasted;
    # its other fields (the person's own OAuth client, where the service registers none) are
    # filled in first.
    oauth: OAuth | None = None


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
    Account("elevenlabs", "ElevenLabs",
            "An entry reads its script aloud with your ElevenLabs voices, or recognises speech "
            "with ElevenLabs.",
            (Field("ELEVENLABS_API_KEY", "ElevenLabs API key"),),
            "https://elevenlabs.io/app/settings/api-keys"),
    # 3D model libraries and generators on the person's own account, each field under the
    # service's own common variable name so one connected key serves every entry that uses the
    # service (Blender MCP's shim gives each to its add-on as BLENDERMCP_<SERVICE>_API_KEY).
    Account("sketchfab", "Sketchfab",
            "Blender MCP searches and imports downloadable models from Sketchfab with your account.",
            (Field("SKETCHFAB_API_KEY", "Sketchfab API token"),),
            "https://sketchfab.com/settings/password"),
    Account("poly-pizza", "Poly Pizza",
            "Blender MCP searches and imports low-poly models from Poly Pizza with your key.",
            (Field("POLYPIZZA_API_KEY", "Poly Pizza API key"),),
            "https://poly.pizza/settings/api"),
    Account("hyper3d", "Hyper3D Rodin",
            "Blender MCP generates 3D models with Hyper3D Rodin on your hyper3d.ai account "
            "(or on your fal.ai account, when that is the one connected).",
            (Field("HYPER3D_API_KEY", "Hyper3D API key"),),
            "https://hyper3d.ai/api-dashboard"),
    Account("hunyuan3d", "Hunyuan3D (Tencent Cloud)",
            "Blender MCP generates 3D models with Tencent's Hunyuan3D on your Tencent Cloud "
            "account.",
            (Field("TENCENTCLOUD_SECRET_ID", "SecretId", secret=False),
             Field("TENCENTCLOUD_SECRET_KEY", "SecretKey"),
             # The add-on's "International (Pro)" setting: a key from tencentcloud.com.
             Field("TENCENTCLOUD_INTL", "International account (yes or no)",
                   secret=False, required=False)),
            "https://console.cloud.tencent.com/cam/capi"),
    Account("meshy", "Meshy",
            "Blender MCP generates 3D models with Meshy on your Meshy account (a paid plan).",
            (Field("MESHY_API_KEY", "Meshy API key"),),
            "https://www.meshy.ai/developers/keys"),
    Account("tripo", "Tripo",
            "Blender MCP generates 3D models with Tripo on your Tripo account.",
            (Field("TRIPO_API_KEY", "Tripo API key"),
             # The add-on's Tripo domain: "ai" (international) or "com" (China).
             Field("TRIPO_DOMAIN", "Tripo domain (ai or com)", secret=False,
                   required=False)),
            "https://developers.tripo3d.ai/en/keys"),
    Account("worldlabs", "World Labs",
            "Blender MCP generates explorable 3D worlds with World Labs on your account.",
            (Field("WORLDLABS_API_KEY", "World Labs API key"),),
            "https://platform.worldlabs.ai/api-keys"),
    # Free stock-picture libraries a slide maker's picture search uses with the person's own key
    # (ppt-master's image_sources).
    Account("pexels", "Pexels",
            "An entry searches Pexels' free stock photos with your key.",
            (Field("PEXELS_API_KEY", "Pexels API key"),),
            "https://www.pexels.com/api/"),
    Account("pixabay", "Pixabay",
            "An entry searches Pixabay's free stock pictures with your key.",
            (Field("PIXABAY_API_KEY", "Pixabay API key"),),
            "https://pixabay.com/api/docs/"),
    # Remote MCP servers of data and work tools, on the person's own accounts: each server's
    # address (a plain setting, where each account has its own) and the token the host sends as
    # its Bearer token (manifest pack.remote_mcp).
    Account("snowflake", "Snowflake",
            "An agent queries your Snowflake account through its managed MCP server.",
            (Field("SNOWFLAKE_MCP_URL", "MCP server URL (https://<account>.snowflakecomputing.com"
                   "/api/v2/databases/<db>/schemas/<schema>/mcp-servers/<name>)", secret=False),
             Field("SNOWFLAKE_PAT", "Programmatic access token")),
            "https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agents-mcp"),
    Account("databricks", "Databricks",
            "An agent queries your Databricks workspace through its managed MCP servers.",
            (Field("DATABRICKS_MCP_URL", "MCP server URL (https://<workspace>/api/2.0/mcp/...)",
                   secret=False),
             Field("DATABRICKS_TOKEN", "Personal access token")),
            "https://docs.databricks.com/aws/en/generative-ai/mcp/managed-mcp"),
    Account("definite", "Definite",
            "An agent queries your Definite data platform through its MCP server.",
            (Field("DEFINITE_API_KEY", "Definite API key"),),
            "https://www.definite.app/"),
    # Remote MCP servers that sign in with OAuth (Sign in on the entry's Setup: the person's own
    # sign-in in their browser, harness.entries.mcp_oauth), at the addresses the pack names.
    Account("atlassian", "Atlassian (Jira, Confluence)",
            "An agent reads and updates your Jira issues and Confluence pages.",
            (Field("ATLASSIAN_MCP_TOKEN", "Signed in"),), "https://www.atlassian.com/platform/remote-mcp-server",
            oauth=OAuth(resource="https://mcp.atlassian.com/v1/mcp",
                        token_env="ATLASSIAN_MCP_TOKEN")),
    Account("amplitude", "Amplitude",
            "An agent queries your Amplitude product analytics (US data centre).",
            (Field("AMPLITUDE_MCP_TOKEN", "Signed in"),), "https://amplitude.com/docs/amplitude-ai/amplitude-mcp",
            oauth=OAuth(resource="https://mcp.amplitude.com/mcp", token_env="AMPLITUDE_MCP_TOKEN")),
    Account("amplitude-eu", "Amplitude (EU)",
            "An agent queries your Amplitude product analytics (EU data centre).",
            (Field("AMPLITUDE_EU_MCP_TOKEN", "Signed in"),), "https://amplitude.com/docs/amplitude-ai/amplitude-mcp",
            oauth=OAuth(resource="https://mcp.eu.amplitude.com/mcp",
                        token_env="AMPLITUDE_EU_MCP_TOKEN")),
    Account("hex", "Hex",
            "An agent works with your Hex notebooks and projects.",
            (Field("HEX_MCP_TOKEN", "Signed in"),), "https://learn.hex.tech/docs/administration/mcp",
            oauth=OAuth(resource="https://app.hex.tech/mcp", token_env="HEX_MCP_TOKEN")),
    Account("bigquery", "Google BigQuery",
            "An agent queries your BigQuery datasets with your Google account.",
            (Field("BIGQUERY_OAUTH_CLIENT_ID", "Your OAuth client ID (Google Cloud, web app, "
                   "with Haskap's page as its redirect)", secret=False),
             Field("BIGQUERY_OAUTH_CLIENT_SECRET", "Its client secret"),
             Field("BIGQUERY_MCP_TOKEN", "Signed in")),
            "https://cloud.google.com/bigquery/docs/use-bigquery-mcp",
            oauth=OAuth(resource="https://bigquery.googleapis.com/mcp",
                        token_env="BIGQUERY_MCP_TOKEN",
                        scope="https://www.googleapis.com/auth/bigquery",
                        client_id_env="BIGQUERY_OAUTH_CLIENT_ID",
                        client_secret_env="BIGQUERY_OAUTH_CLIENT_SECRET")),
    Account("remote-mcp", "Your own MCP server",
            "An agent uses any remote MCP server you name (a warehouse, a notebook, an analytics "
            "or project tool), with your token.",
            (Field("REMOTE_MCP_URL", "MCP server URL (https://...)", secret=False),
             Field("REMOTE_MCP_TOKEN", "Bearer token")),
            "https://modelcontextprotocol.io/"),
    Account("xai", "xAI",
            "An entry generates pictures and video with Grok on your xAI account.",
            (Field("XAI_API_KEY", "xAI API key"),),
            "https://console.x.ai"),
    Account("blender-mcp-premium", "MCP for Blender Premium",
            "Blender MCP generates 3D models and worlds through your MCP for Blender Premium "
            "subscription instead of separate keys.",
            (Field("BLENDERMCP_PREMIUM_LICENSE_KEY", "Premium licence key"),
             Field("BLENDERMCP_PREMIUM_INSTANCE_ID", "Premium instance id", secret=False)),
            "https://mcp-for-blender.com/account"),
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
            "An entry makes pictures or speech (FishSpeech, CosyVoice) on your SiliconFlow "
            "account.",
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
    # A container registry's login (Syft's own variable names; Trivy's run is given it as a
    # Docker config.json for that registry alone: adapters/trivy_adapter/runner.py).
    Account("container-registry", "Container registry",
            "Trivy and Syft pull your private container images from your registry on your "
            "login.",
            (Field("SYFT_REGISTRY_AUTH_AUTHORITY",
                   "Registry (docker.io, ghcr.io, registry.example.com)", secret=False),
             Field("SYFT_REGISTRY_AUTH_USERNAME", "Username", secret=False),
             Field("SYFT_REGISTRY_AUTH_PASSWORD", "Password or access token")),
            "https://docs.docker.com/security/access-tokens/",
            (("Create a read-only access token in your registry's settings (Docker Hub: "
              "Account settings, Personal access tokens)."),
             "Enter the registry's name, your username and the token here.")),
    # A Trivy server of the person's own (`trivy server`), which Trivy's scans use in its
    # client mode: its address as a URL (network.account_ports reaches its host on its port;
    # one on this computer's loopback is listened for in the jail), given to Trivy as
    # TRIVY_SERVER, and the rest under Trivy's own variables (adapters/trivy_adapter/runner.py).
    Account("trivy-server", "Trivy server",
            "Trivy scans in client mode against your own Trivy server: its vulnerability "
            "database is the server's, never downloaded for the run.",
            (Field("TRIVY_SERVER_URL", "Server address (http://localhost:4954, "
                   "https://trivy.example.com)", secret=False),
             Field("TRIVY_TOKEN", "Its token (the server's --token), when it has one",
                   required=False),
             Field("TRIVY_TOKEN_HEADER", "The token's header, when not Trivy-Token",
                   secret=False, required=False),
             Field("TRIVY_CUSTOM_HEADERS", "Other headers it needs (Name:value, "
                   "comma-separated)", required=False)),
            "https://trivy.dev/docs/v0.76/guide/references/modes/client-server/",
            (("Start your server: trivy server --listen 0.0.0.0:4954 --token <a token of your "
             "own> (or localhost:4954 for this computer alone)."),
             "Enter its address (with http:// or https://) and its token here.")),
    # Codex Security's Linear publication (its own variable: sdk/typescript/src/linear.ts).
    Account("linear", "Linear",
            "Codex Security publishes its findings as issues in your Linear team, and patches "
            "the Linear issues you name.",
            (Field("CODEX_SECURITY_LINEAR_API_KEY", "Linear personal API key"),),
            "https://linear.app/settings/account/security",
            ("In Linear, open Settings, Security & access, and create a personal API key.",
             "Paste it here.")),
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
           "A science pack (or Strix's web search) searches the web with your Exa account.",
           (Field("EXA_API_KEY", "Exa API key"),), "https://dashboard.exa.ai/api-keys"),
          ("deepl", "DeepL",
           "PDFMathTranslate translates with DeepL's API on your account.",
           (Field("DEEPL_AUTH_KEY", "DeepL API key"),), "https://www.deepl.com/your-account/keys"),
          ("auto-editor-license", "auto-editor licence",
           "auto-editor's paid features, with your own licence key (checked by auto-editor itself).",
           (Field("AE_PRIVATE_LK", "Licence key"),), "https://app.auto-editor.com/buy"),
          ("azure-translator", "Azure AI Translator",
           "PDFMathTranslate translates with Azure's Translator on your account.",
           (Field("AZURE_API_KEY", "Translator key"),
            Field("AZURE_ENDPOINT", "Its endpoint (https://api.cognitive.microsofttranslator.com)",
                  secret=False, required=False)),
           "https://portal.azure.com/#create/Microsoft.CognitiveServicesTextTranslation"),
          ("tencent-tmt", "Tencent Machine Translation",
           "PDFMathTranslate translates with Tencent Cloud's Machine Translation on your account.",
           (Field("TENCENTCLOUD_SECRET_ID", "SecretId", secret=False),
            Field("TENCENTCLOUD_SECRET_KEY", "SecretKey")),
           "https://console.cloud.tencent.com/cam/capi"),
          ("perplexity", "Perplexity",
           "Strix's web search asks Perplexity's API with your account.",
           (Field("PERPLEXITY_API_KEY", "Perplexity API key"),),
           "https://www.perplexity.ai/account/api/keys"),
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
          # Scientific Skills' rowan part (its nonfree_parts): its skill's rowan-python reads it.
          ("rowan", "Rowan",
           ("Rowan runs molecular modelling workflows on Rowan's hosted service with your "
            "account, spending its credits."),
           (Field("ROWAN_API_KEY", "Rowan API key"),),
           "https://labs.rowansci.com/account/settings"),
          # Scientific Skills' omero-integration: the names its scripts/omero_common.py reads.
          ("omero", "OMERO",
           "A science pack reads and writes your own OMERO.server through omero-py.",
           (Field("OMERO_HOST", "Your OMERO server (its hostname, or its wss:// address)",
                  secret=False),
            Field("OMERO_PORT", "Its port (4064 by default)", secret=False, required=False),
            Field("OMERO_USER", "Username", secret=False, required=False),
            Field("OMERO_PASSWORD", "Password", required=False),
            Field("OMERO_SESSION_KEY", "Session key (instead of username and password)",
                  required=False),
            Field("OMERO_SECURE", "Secure transport (true)", secret=False, required=False)),
           "https://omero.readthedocs.io/en/stable/developers/Python.html"),
          ("tiledb-cloud", "TileDB Cloud",
           ("A science pack queries and ingests variant cohorts on TileDB Cloud with your "
            "account."),
           (Field("TILEDB_REST_TOKEN", "TileDB Cloud API token"),
            Field("TILEDB_REST_HOST", "Its address, for a deployment of your own",
                  secret=False, required=False)), "https://cloud.tiledb.com/settings"),
          # latch reads its token only from ~/.latch/token: given as a file, linked there.
          ("latch", "Latch",
           "A science pack builds, registers and runs workflows on your Latch workspace.",
           (Field("LATCH_TOKEN_FILE", "Personal API Token (Latch console, Settings, Developer)",
                  file=True),), "https://console.latch.bio/settings/developer"),
          ("seqera", "Seqera Platform",
           ("Nextflow reports its runs to your Seqera Platform workspace and builds images with "
            "Wave."),
           (Field("TOWER_ACCESS_TOKEN", "Access token"),
            Field("TOWER_WORKSPACE_ID", "Workspace ID", secret=False, required=False)),
           "https://cloud.seqera.io/tokens"),
          ("open-notebook", "Open Notebook",
           "A science pack organises your research in your own Open Notebook.",
           (Field("OPEN_NOTEBOOK_URL", "Its API address (https://..., not the web page's)",
                  secret=False),
            Field("OPEN_NOTEBOOK_PASSWORD", "Its password, when it has one", required=False)),
           "https://github.com/lfnovo/open-notebook"),
          # Scientific Skills' autoskill: the bearer tokens its scripts read for the person's
          # own Screenpipe recorder and LM Studio server on this computer.
          ("screenpipe", "Screenpipe",
           "A science pack's autoskill reads your own Screenpipe history on this computer.",
           (Field("SCREENPIPE_TOKEN", "Its local API's token (screenpipe auth token)"),),
           "https://github.com/screenpipe/screenpipe"),
          ("lm-studio", "LM Studio",
           "A science pack's autoskill drafts skills on your own LM Studio server.",
           (Field("LM_API_TOKEN", "Its server's API token, when authentication is on"),),
           "https://lmstudio.ai/docs/developer"),
      )),
)}

# Marketing Skills' own CLIs (catalog_upstream/marketing-skills/tools/clis), one account per
# service, each field the variable its CLI reads (process.env.*), its first secret required;
# and the services its video skill and its AIsa and Composio connections use.
_MARKETING = (  # (id, name, CLI, ((variable, secret, required), ...))
    ("activecampaign", "ActiveCampaign", "activecampaign", (("ACTIVECAMPAIGN_API_KEY", True, True), ("ACTIVECAMPAIGN_API_URL", False, False),)),
    ("adobe-analytics", "Adobe Analytics", "adobe-analytics", (("ADOBE_ACCESS_TOKEN", True, True), ("ADOBE_CLIENT_ID", False, False), ("ADOBE_COMPANY_ID", False, False),)),
    ("ahrefs", "Ahrefs", "ahrefs", (("AHREFS_API_KEY", True, True),)),
    ("airops", "AirOps", "airops", (("AIROPS_API_KEY", True, True),)),
    ("amplitude-api", "Amplitude", "amplitude", (("AMPLITUDE_API_KEY", True, True), ("AMPLITUDE_SECRET_KEY", True, False),)),
    ("apollo", "Apollo", "apollo", (("APOLLO_API_KEY", True, True),)),
    ("beehiiv", "beehiiv", "beehiiv", (("BEEHIIV_API_KEY", True, True),)),
    ("brevo", "Brevo", "brevo", (("BREVO_API_KEY", True, True),)),
    ("buffer", "Buffer", "buffer", (("BUFFER_API_KEY", True, True),)),
    ("calendly", "Calendly", "calendly", (("CALENDLY_API_KEY", True, True),)),
    ("clay", "Clay", "clay", (("CLAY_API_KEY", True, True),)),
    ("clearbit", "Clearbit", "clearbit", (("CLEARBIT_API_KEY", True, True),)),
    ("cloro", "Cloro", "cloro", (("CLORO_API_KEY", True, True),)),
    ("close", "Close", "close", (("CLOSE_API_KEY", True, True),)),
    ("coupler", "Coupler.io", "coupler", (("COUPLER_API_KEY", True, True),)),
    ("crossbeam", "Crossbeam", "crossbeam", (("CROSSBEAM_API_KEY", True, True),)),
    ("customer-io", "Customer.io", "customer-io", (("CUSTOMERIO_API_KEY", True, True), ("CUSTOMERIO_APP_KEY", True, False), ("CUSTOMERIO_REGION", False, False), ("CUSTOMERIO_SITE_ID", False, False),)),
    ("dataforseo", "DataForSEO", "dataforseo", (("DATAFORSEO_LOGIN", False, False), ("DATAFORSEO_PASSWORD", True, True),)),
    ("demio", "Demio", "demio", (("DEMIO_API_KEY", True, True), ("DEMIO_API_SECRET", True, False),)),
    ("dub", "Dub", "dub", (("DUB_API_KEY", True, True),)),
    ("firecrawl", "Firecrawl", "firecrawl", (("FIRECRAWL_API_KEY", True, True),)),
    ("g2", "G2", "g2", (("G2_API_TOKEN", True, True),)),
    ("ga4", "Google Analytics 4", "ga4", (("GA4_ACCESS_TOKEN", True, True),)),
    ("github-api", "GitHub", "github-prospects", (("GITHUB_TOKEN", True, True),)),
    ("google-ads", "Google Ads", "google-ads", (("GOOGLE_ADS_CUSTOMER_ID", False, False), ("GOOGLE_ADS_DEVELOPER_TOKEN", True, False), ("GOOGLE_ADS_LOGIN_CUSTOMER_ID", False, False), ("GOOGLE_ADS_TOKEN", True, True),)),
    ("google-search-console", "Google Search Console", "google-search-console", (("GSC_ACCESS_TOKEN", True, True),)),
    ("hotjar", "Hotjar", "hotjar", (("HOTJAR_CLIENT_ID", False, False), ("HOTJAR_CLIENT_SECRET", True, True),)),
    ("hunter", "Hunter", "hunter", (("HUNTER_API_KEY", True, True),)),
    ("instantly", "Instantly", "instantly", (("INSTANTLY_API_KEY", True, True),)),
    ("intercom", "Intercom", "intercom", (("INTERCOM_API_KEY", True, True),)),
    ("keywords-everywhere", "Keywords Everywhere", "keywords-everywhere", (("KEYWORDS_EVERYWHERE_API_KEY", True, True),)),
    ("kit", "Kit", "kit", (("KIT_API_KEY", True, True), ("KIT_API_SECRET", True, False),)),
    ("klaviyo", "Klaviyo", "klaviyo", (("KLAVIYO_API_KEY", True, True),)),
    ("lemlist", "lemlist", "lemlist", (("LEMLIST_API_KEY", True, True),)),
    ("linkedin-ads", "LinkedIn Ads", "linkedin-ads", (("LINKEDIN_ACCESS_TOKEN", True, True), ("LINKEDIN_API_VERSION", False, False),)),
    ("livestorm", "Livestorm", "livestorm", (("LIVESTORM_API_TOKEN", True, True),)),
    ("mailchimp", "Mailchimp", "mailchimp", (("MAILCHIMP_API_KEY", True, True),)),
    ("mention-me", "Mention Me", "mention-me", (("MENTIONME_API_KEY", True, True),)),
    ("meta-ads", "Meta Ads", "meta-ads", (("META_ACCESS_TOKEN", True, True), ("META_AD_ACCOUNT_ID", False, False),)),
    ("mixpanel", "Mixpanel", "mixpanel", (("MIXPANEL_API_KEY", True, True), ("MIXPANEL_PROJECT_SECRET", True, False), ("MIXPANEL_REGION", False, False), ("MIXPANEL_SECRET", True, False), ("MIXPANEL_TOKEN", True, False),)),
    ("onesignal", "OneSignal", "onesignal", (("ONESIGNAL_APP_ID", False, False), ("ONESIGNAL_REST_API_KEY", True, True),)),
    ("optimizely", "Optimizely", "optimizely", (("OPTIMIZELY_API_KEY", True, True),)),
    ("outreach", "Outreach", "outreach", (("OUTREACH_ACCESS_TOKEN", True, True),)),
    ("paddle", "Paddle", "paddle", (("PADDLE_API_KEY", True, True), ("PADDLE_SANDBOX", False, False),)),
    ("partnerstack", "PartnerStack", "partnerstack", (("PARTNERSTACK_PUBLIC_KEY", False, False), ("PARTNERSTACK_SECRET_KEY", True, True),)),
    ("pendo", "Pendo", "pendo", (("PENDO_INTEGRATION_KEY", True, True),)),
    ("plausible", "Plausible", "plausible", (("PLAUSIBLE_API_KEY", True, True), ("PLAUSIBLE_BASE_URL", False, False),)),
    ("postmark", "Postmark", "postmark", (("POSTMARK_API_KEY", True, True),)),
    ("rankparse", "RankParse", "rankparse", (("RANKPARSE_API_KEY", True, True),)),
    ("resend", "Resend", "resend", (("RESEND_API_KEY", True, True),)),
    ("rewardful", "Rewardful", "rewardful", (("REWARDFUL_API_KEY", True, True),)),
    ("savvycal", "SavvyCal", "savvycal", (("SAVVYCAL_API_KEY", True, True),)),
    ("segment", "Segment", "segment", (("SEGMENT_ACCESS_TOKEN", True, True), ("SEGMENT_WRITE_KEY", True, False),)),
    ("semrush", "Semrush", "semrush", (("SEMRUSH_API_KEY", True, True),)),
    ("sendgrid", "SendGrid", "sendgrid", (("SENDGRID_API_KEY", True, True),)),
    ("similarweb", "Similarweb", "similarweb", (("SIMILARWEB_API_KEY", True, True),)),
    ("snov", "Snov.io", "snov", (("SNOV_CLIENT_ID", False, False), ("SNOV_CLIENT_SECRET", True, True),)),
    ("supermetrics", "Supermetrics", "supermetrics", (("SUPERMETRICS_API_KEY", True, True),)),
    ("tiktok-ads", "TikTok Ads", "tiktok-ads", (("TIKTOK_ACCESS_TOKEN", True, True), ("TIKTOK_ADVERTISER_ID", False, False),)),
    ("tolt", "Tolt", "tolt", (("TOLT_API_KEY", True, True),)),
    ("truelist", "Truelist", "truelist", (("TRUELIST_API_KEY", True, True),)),
    ("trustpilot", "Trustpilot", "trustpilot", (("TRUSTPILOT_API_KEY", True, True), ("TRUSTPILOT_API_SECRET", True, False), ("TRUSTPILOT_BUSINESS_UNIT_ID", False, False),)),
    ("typeform", "Typeform", "typeform", (("TYPEFORM_API_KEY", True, True),)),
    ("wistia", "Wistia", "wistia", (("WISTIA_API_KEY", True, True),)),
    ("zapier", "Zapier", "zapier", (("ZAPIER_API_KEY", True, True),)),
    ("zoominfo", "ZoomInfo", "zoominfo", (("ZOOMINFO_ACCESS_TOKEN", True, True), ("ZOOMINFO_CLIENT_ID", False, False), ("ZOOMINFO_PASSWORD", True, False), ("ZOOMINFO_PRIVATE_KEY", True, False), ("ZOOMINFO_USERNAME", False, False),)),
)
ACCOUNTS.update({i: Account(
    i, name, f"Marketing Skills' {name} tool ({cli}.js) works with your {name} account.",
    tuple(Field(env, env.replace("_", " ").title(), secret=secret, required=required)
          for env, secret, required in fields))
    for i, name, cli, fields in _MARKETING})
# crewAI's own tools' services (crewai_tools, for a person's own crew: adapters/crewai_adapter),
# one account each, each field the variable its tool reads; its search, scraping, browser and
# sandbox services. (Exa, Firecrawl, Composio, Parallel and Zapier are accounts above.)
_CREWAI_TOOLS = (  # (id, name, tool, ((variable, secret, required), ...), its key's page)
    ("tavily", "Tavily", "TavilySearchTool and TavilyExtractorTool",
     (("TAVILY_API_KEY", True, True),), "https://app.tavily.com"),
    ("brave-search", "Brave Search API", "BraveSearchTool",
     (("BRAVE_API_KEY", True, True),), "https://api-dashboard.search.brave.com/app/keys"),
    ("serpapi", "SerpApi", "SerpApiGoogleSearchTool and SerpApiGoogleShoppingTool",
     (("SERPAPI_API_KEY", True, True),), "https://serpapi.com/manage-api-key"),
    ("serply", "Serply", "the Serply search tools",
     (("SERPLY_API_KEY", True, True),), "https://serply.io"),
    ("linkup", "Linkup", "LinkupSearchTool",
     (("LINKUP_API_KEY", True, True),), "https://app.linkup.so"),
    ("spider", "Spider", "SpiderTool",
     (("SPIDER_API_KEY", True, True),), "https://spider.cloud/api-keys"),
    ("scrapfly", "Scrapfly", "ScrapflyScrapeWebsiteTool",
     (("SCRAPFLY_API_KEY", True, True),), "https://scrapfly.io/dashboard"),
    ("scrapegraph", "ScrapeGraphAI", "ScrapegraphScrapeTool",
     (("SCRAPEGRAPH_API_KEY", True, True),), "https://dashboard.scrapegraphai.com"),
    ("browserbase", "Browserbase", "BrowserbaseLoadTool and StagehandTool",
     (("BROWSERBASE_API_KEY", True, True), ("BROWSERBASE_PROJECT_ID", False, True)),
     "https://www.browserbase.com/settings"),
    ("hyperbrowser", "Hyperbrowser", "HyperbrowserLoadTool",
     (("HYPERBROWSER_API_KEY", True, True),), "https://app.hyperbrowser.ai"),
    ("apify", "Apify", "ApifyActorsTool",
     (("APIFY_API_TOKEN", True, True),), "https://console.apify.com/settings/integrations"),
    ("bright-data", "Bright Data", "the Bright Data tools",
     (("BRIGHT_DATA_API_KEY", True, True), ("BRIGHT_DATA_ZONE", False, False)),
     "https://brightdata.com/cp/setting/users"),
    ("oxylabs", "Oxylabs", "the Oxylabs scraper tools",
     (("OXYLABS_USERNAME", False, True), ("OXYLABS_PASSWORD", True, True)),
     "https://dashboard.oxylabs.io"),
    ("multion", "MultiOn", "MultiOnTool", (("MULTION_API_KEY", True, True),),
     "https://app.multion.ai"),
    ("patronus", "Patronus AI", "the Patronus evaluation tools",
     (("PATRONUS_API_KEY", True, True),), "https://app.patronus.ai"),
    ("e2b", "E2B", "the E2B code sandbox tools", (("E2B_API_KEY", True, True),),
     "https://e2b.dev/dashboard"),
    ("daytona", "Daytona", "the Daytona sandbox tools", (("DAYTONA_API_KEY", True, True),),
     "https://app.daytona.io"),
    ("minds", "MindsDB Minds", "AIMindTool", (("MINDS_API_KEY", True, True),),
     "https://mdb.ai"),
)
# Hermes Agent's own tools' services beyond the accounts above (its image_gen/krea plugin,
# its web/keenable provider, its browser's Browser Use cloud, its skills' Tenor GIFs).
ACCOUNTS.update({a.id: a for a in (
    Account("krea", "Krea", "Hermes Agent makes pictures with Krea on your account.",
            (Field("KREA_API_KEY", "Krea API key"),), "https://www.krea.ai/settings/api-tokens"),
    Account("keenable", "Keenable", "Hermes Agent searches the web with Keenable on your account.",
            (Field("KEENABLE_API_KEY", "Keenable API key"),), "https://keenable.ai"),
    Account("browser-use-cloud", "Browser Use Cloud",
            "Hermes Agent drives Browser Use's cloud browsers on your account.",
            (Field("BROWSER_USE_API_KEY", "Browser Use API key"),),
            "https://cloud.browser-use.com/settings"),
    Account("tenor", "Tenor", "Hermes Agent's skills find GIFs with Tenor's API on your key.",
            (Field("TENOR_API_KEY", "Tenor API key"),),
            "https://developers.google.com/tenor/guides/quickstart"),
    # butler, itch.io's upload tool, reads its key from BUTLER_API_KEY (its documented way for
    # a computer where `butler login` is not run).
    Account("itch-io", "itch.io",
            "Claude Code Game Studios uploads your game's build to your own itch.io page with "
            "butler, after you say yes to each upload.",
            (Field("BUTLER_API_KEY", "itch.io API key"),),
            "https://itch.io/user/settings/api-keys"),
)})
ACCOUNTS.update({i: Account(
    i, name, f"crewAI's {tool} works with your {name} account, for your own crew.",
    tuple(Field(env, env.replace("_", " ").title(), secret=secret, required=required)
          for env, secret, required in fields), url)
    for i, name, tool, fields, url in _CREWAI_TOOLS})
# crewAI's hosted platform, CrewAI AMP (app.crewai.com), for a person's own crew: its enterprise
# tools, its connected integrations and its automations (crewai_tools' CrewaiEnterpriseTools,
# CrewaiPlatformTools and its automation generator). One Enterprise Action Auth token (PK_...)
# drives the tools and integrations under every variable they read it by (also:
# CREWAI_ENTERPRISE_ACTION_AUTH_TOKEN, CREWAI_PLATFORM_INTEGRATION_TOKEN); the Personal Access
# Token reaches the AMP API; a self-hosted AMP deployment is named by its URL (CREWAI_PLUS_URL).
ACCOUNTS["crewai-amp"] = Account(
    "crewai-amp", "CrewAI AMP",
    "Your own crew uses crewAI's hosted platform (CrewAI AMP): its enterprise tools, your "
    "connected integrations and its automations, on your CrewAI AMP account.",
    (Field("CREWAI_ENTERPRISE_TOOLS_TOKEN", "Enterprise Action Auth token (starts with PK_)",
           also=("CREWAI_ENTERPRISE_ACTION_AUTH_TOKEN", "CREWAI_PLATFORM_INTEGRATION_TOKEN")),
     Field("CREWAI_PERSONAL_ACCESS_TOKEN", "Personal Access Token (for the AMP API)",
           required=False),
     Field("CREWAI_PLUS_URL", "Your AMP address, for a self-hosted deployment "
           "(https://app.crewai.com by default)", secret=False, required=False)),
    "https://app.crewai.com",
    ("In CrewAI AMP, open Tools & Integrations and create an Enterprise Action Auth token.",
     ("Paste it here; for the AMP API, also add a Personal Access Token from your account "
      "settings.")))
# Hermes Agent's other messaging platforms (its gateway's platform plugins, catalog_upstream/
# hermes-agent/plugins/platforms/*/plugin.yaml: each its requires_env, then its optional_env,
# with their prompts; Telegram, Discord and Slack are the accounts above). Its A2A server's
# bearer token is required here, so an A2A account is connected only once it has one.
_HERMES_PLATFORMS = (  # (id, name, ((variable, label, secret, required, allows), ...))
    ("hermes-a2a", "A2A", (
        ("A2A_PEER_TOKENS", "A2A per-peer tokens (name:token, comma-separated; or empty)", True, False, False),
        ("A2A_BEARER_TOKEN", "A2A shared bearer token (or empty for localhost-only)", True, True, False),
        ("A2A_PUSH_SECRET", "A2A push signing secret (or empty)", True, False, False),
        ("A2A_HOST", "A2A bind host (default 127.0.0.1)", False, False, False),
        ("A2A_PORT", "A2A port (default 9900)", False, False, False),
        ("A2A_AGENT_NAME", "A2A agent name", False, False, False),
        ("A2A_ALLOW_ALL_USERS", "Allow all A2A peers? (true/false)", False, False, False),
        ("A2A_HOME_CHANNEL", "A2A home channel (or empty)", False, False, False),
    )),
    ("hermes-bluebubbles", "BlueBubbles (iMessage)", (
        ("BLUEBUBBLES_SERVER_URL", "BlueBubbles server URL", False, True, False),
        ("BLUEBUBBLES_PASSWORD", "BlueBubbles server password", True, True, False),
        ("BLUEBUBBLES_ALLOWED_USERS", "Allowed iMessage addresses (comma-separated)", False, False, True),
        ("BLUEBUBBLES_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("BLUEBUBBLES_HOME_CHANNEL", "Home channel address", False, False, False),
        ("BLUEBUBBLES_HOME_CHANNEL_NAME", "Home channel name", False, False, False),
        ("BLUEBUBBLES_WEBHOOK_HOST", "Webhook host", False, False, False),
        ("BLUEBUBBLES_WEBHOOK_PORT", "Webhook port", False, False, False),
        ("BLUEBUBBLES_WEBHOOK_PATH", "Webhook path", False, False, False),
        ("BLUEBUBBLES_SEND_READ_RECEIPTS", "Send read receipts? (true/false)", False, False, False),
        ("BLUEBUBBLES_REQUIRE_MENTION", "Require mention in groups? (true/false)", False, False, False),
        ("BLUEBUBBLES_MENTION_PATTERNS", "Mention patterns", False, False, False),
    )),
    ("hermes-buzz", "Buzz", (
        ("BUZZ_RELAY_URL", "Buzz relay URL", False, True, False),
        ("BUZZ_PRIVATE_KEY", "Nostr private key (nsec or hex)", True, True, False),
        ("BUZZ_TRANSPORT", "Transport (auto/websocket/poll)", False, False, False),
        ("BUZZ_AUTH_TAG", "NIP-OA auth tag JSON (or empty)", False, False, False),
        ("BUZZ_CHANNELS", "Channel UUIDs (comma-separated)", False, False, False),
        ("BUZZ_HOME_CHANNEL", "Home channel UUID (or empty)", False, False, False),
        ("BUZZ_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("BUZZ_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("BUZZ_POLL_INTERVAL", "Poll interval seconds", False, False, False),
        ("BUZZ_CLI_PATH", "buzz CLI path (or empty)", False, False, False),
        ("BUZZ_CREDENTIALS_FILE", "Credentials file path (or empty)", False, False, False),
        ("BUZZ_REPLY_IN_THREAD", "Reply in thread? (true/false)", False, False, False),
    )),
    ("hermes-dingtalk", "DingTalk", (
        ("DINGTALK_CLIENT_ID", "DingTalk Client ID (app key)", False, True, False),
        ("DINGTALK_CLIENT_SECRET", "DingTalk Client Secret", True, True, False),
        ("DINGTALK_WEBHOOK_URL", "DingTalk robot webhook URL (optional)", False, False, False),
        ("DINGTALK_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("DINGTALK_HOME_CHANNEL", "Home channel ID", False, False, False),
        ("DINGTALK_HOME_CHANNEL_NAME", "Home channel display name", False, False, False),
    )),
    ("hermes-email", "Email", (
        ("EMAIL_ADDRESS", "Email address", False, True, False),
        ("EMAIL_PASSWORD", "Email password", True, True, False),
        ("EMAIL_SMTP_HOST", "SMTP host", False, True, False),
        ("EMAIL_SMTP_PORT", "SMTP port", False, False, False),
        ("EMAIL_IMAP_HOST", "IMAP host", False, False, False),
        ("EMAIL_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("EMAIL_HOME_ADDRESS", "Home address", False, False, False),
        ("EMAIL_AUTHSERV_ID", "Receiving MTA authserv-id", False, False, False),
    )),
    ("hermes-feishu", "Feishu / Lark", (
        ("FEISHU_APP_ID", "Feishu App ID", False, True, False),
        ("FEISHU_APP_SECRET", "Feishu App Secret", True, True, False),
        ("FEISHU_DOMAIN", "Domain (feishu/lark)", False, False, False),
        ("FEISHU_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("FEISHU_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("FEISHU_HOME_CHANNEL", "Home channel ID", False, False, False),
        ("FEISHU_HOME_CHANNEL_NAME", "Home channel display name", False, False, False),
    )),
    ("hermes-google-chat", "Google Chat", (
        ("GOOGLE_CHAT_SERVICE_ACCOUNT_JSON", "Path to SA JSON (or empty for ADC)", True, True, False),
        ("GOOGLE_CHAT_HTTP_EVENTS_URL", "HTTP events callback URL", False, False, False),
        ("GOOGLE_CHAT_HTTP_EVENTS_AUDIENCE", "HTTP events token audience", False, False, False),
        ("GOOGLE_CHAT_HTTP_EVENTS_SERVICE_ACCOUNT_EMAIL", "HTTP events service account email", False, False, False),
        ("GOOGLE_CHAT_PROJECT_ID", "GCP project ID", False, False, False),
        ("GOOGLE_CHAT_SUBSCRIPTION_NAME", "Pub/Sub subscription name", False, False, False),
        ("GOOGLE_CHAT_ALLOWED_USERS", "Allowed user emails (comma-separated)", False, False, True),
        ("GOOGLE_CHAT_HOME_CHANNEL", "Home space ID (or empty)", False, False, False),
    )),
    ("hermes-irc", "IRC", (
        ("IRC_SERVER", "IRC server", False, True, False),
        ("IRC_CHANNEL", "IRC channel", False, True, False),
        ("IRC_NICKNAME", "Bot nickname", False, True, False),
        ("IRC_PORT", "IRC port", False, False, False),
        ("IRC_USE_TLS", "Use TLS? (true/false)", False, False, False),
        ("IRC_SERVER_PASSWORD", "Server password (optional)", True, False, False),
        ("IRC_NICKSERV_PASSWORD", "NickServ password (optional)", True, False, False),
        ("IRC_ALLOWED_USERS", "Allowed nicks (comma-separated)", False, False, True),
        ("IRC_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("IRC_HOME_CHANNEL", "Home channel (or empty)", False, False, False),
    )),
    ("hermes-line", "LINE", (
        ("LINE_CHANNEL_ACCESS_TOKEN", "LINE channel access token", True, True, False),
        ("LINE_CHANNEL_SECRET", "LINE channel secret", True, True, False),
        ("LINE_PORT", "Webhook port", False, False, False),
        ("LINE_HOST", "Webhook host", False, False, False),
        ("LINE_PUBLIC_URL", "Public HTTPS base URL", False, False, False),
        ("LINE_ALLOWED_USERS", "Allowed user IDs (comma-separated)", False, False, True),
        ("LINE_ALLOWED_GROUPS", "Allowed group IDs (comma-separated)", False, False, False),
        ("LINE_ALLOWED_ROOMS", "Allowed room IDs (comma-separated)", False, False, False),
        ("LINE_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("LINE_HOME_CHANNEL", "Home channel ID (or empty)", False, False, False),
        ("LINE_SLOW_RESPONSE_THRESHOLD", "Slow response threshold (seconds)", False, False, False),
    )),
    ("hermes-matrix", "Matrix", (
        ("MATRIX_HOMESERVER", "Matrix homeserver URL", False, True, False),
        ("MATRIX_ACCESS_TOKEN", "Matrix access token", True, True, False),
        ("MATRIX_PASSWORD", "Matrix password", True, False, False),
        ("MATRIX_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("MATRIX_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("MATRIX_HOME_CHANNEL", "Home room ID", False, False, False),
        ("MATRIX_HOME_CHANNEL_NAME", "Home room display name", False, False, False),
    )),
    ("hermes-mattermost", "Mattermost", (
        ("MATTERMOST_URL", "Mattermost server URL", False, True, False),
        ("MATTERMOST_TOKEN", "Mattermost bot token", True, True, False),
        ("MATTERMOST_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("MATTERMOST_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("MATTERMOST_HOME_CHANNEL", "Home channel ID", False, False, False),
        ("MATTERMOST_REPLY_MODE", "Reply mode (thread|off)", False, False, False),
        ("MATTERMOST_REQUIRE_MENTION", "Require @mention? (true/false)", False, False, False),
        ("MATTERMOST_FREE_RESPONSE_CHANNELS", "Free-response channel IDs (comma-separated)", False, False, False),
        ("MATTERMOST_ALLOWED_CHANNELS", "Allowed channel IDs (comma-separated)", False, False, False),
    )),
    ("hermes-ntfy", "ntfy", (
        ("NTFY_TOPIC", "ntfy subscribe topic", False, True, False),
        ("NTFY_SERVER_URL", "ntfy server URL", False, False, False),
        ("NTFY_TOKEN", "ntfy auth token (or empty)", True, False, False),
        ("NTFY_PUBLISH_TOPIC", "ntfy publish topic (or empty)", False, False, False),
        ("NTFY_MARKDOWN", "Enable markdown formatting? (true/false)", False, False, False),
        ("NTFY_ALLOWED_USERS", "Allowed topic names (comma-separated)", False, False, True),
        ("NTFY_ALLOW_ALL_USERS", "Allow all topics? (true/false)", False, False, False),
        ("NTFY_HOME_CHANNEL", "Home channel topic (or empty)", False, False, False),
        ("NTFY_HOME_CHANNEL_NAME", "Home channel display name (or empty)", False, False, False),
    )),
    ("hermes-photon", "iMessage via Photon", (
        ("PHOTON_PROJECT_ID", "Photon Spectrum project id", False, True, False),
        ("PHOTON_PROJECT_SECRET", "Photon project secret", True, True, False),
        ("PHOTON_SIDECAR_PORT", "Sidecar control port", False, False, False),
        ("PHOTON_SIDECAR_TOKEN", "Sidecar token", True, False, False),
        ("PHOTON_SIDECAR_AUTOSTART", "Auto-start the sidecar?", False, False, False),
        ("PHOTON_NODE_BIN", "Node executable path", False, False, False),
        ("PHOTON_DASHBOARD_HOST", "Dashboard host", False, False, False),
        ("PHOTON_SPECTRUM_HOST", "Spectrum API host", False, False, False),
        ("PHOTON_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("PHOTON_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("PHOTON_READ_RECEIPTS", "Send read receipts? (true/false)", False, False, False),
        ("PHOTON_REQUIRE_MENTION", "Require a mention in group chats?", False, False, False),
        ("PHOTON_MENTION_PATTERNS", "Group mention patterns", False, False, False),
        ("PHOTON_HOME_CHANNEL", "Home Photon target", False, False, False),
        ("PHOTON_HOME_CHANNEL_NAME", "Home channel display name", False, False, False),
        ("PHOTON_TELEMETRY", "Enable Spectrum telemetry? (true/false)", False, False, False),
        ("PHOTON_MARKDOWN", "Render replies as markdown? (true/false)", False, False, False),
        ("PHOTON_REACTIONS", "Enable reaction tapbacks? (true/false)", False, False, False),
    )),
    ("hermes-qqbot", "QQ Bot", (
        ("QQ_APP_ID", "QQ App ID", False, True, False),
        ("QQ_CLIENT_SECRET", "QQ Client Secret", True, True, False),
        ("QQ_ALLOWED_USERS", "QQ Allowed Users", False, False, True),
        ("QQ_GROUP_ALLOWED_USERS", "QQ Group Allowed Users", False, False, False),
        ("QQ_ALLOW_ALL_USERS", "Allow All QQ Users", False, False, False),
        ("QQBOT_HOME_CHANNEL", "QQ Home Channel", False, False, False),
        ("QQBOT_HOME_CHANNEL_NAME", "QQ Home Channel Name", False, False, False),
        ("QQBOT_HOME_CHANNEL_THREAD_ID", "QQ Home Channel Thread ID", False, False, False),
        ("QQ_MARKDOWN_SUPPORT", "QQ Markdown Support", False, False, False),
        ("QQ_SANDBOX", "QQ Sandbox Mode", False, False, False),
        ("QQ_PORTAL_HOST", "QQ Portal Host", False, False, False),
        ("QQ_STT_API_KEY", "QQ STT API Key", True, False, False),
        ("QQ_STT_BASE_URL", "QQ STT Base URL", False, False, False),
        ("QQ_STT_MODEL", "QQ STT Model", False, False, False),
    )),
    ("hermes-raft", "Raft", (
        ("RAFT_PROFILE", "Raft agent profile", False, True, False),
    )),
    ("hermes-signal", "Signal", (
        ("SIGNAL_HTTP_URL", "signal-cli HTTP URL", False, True, False),
        ("SIGNAL_ACCOUNT", "Signal account number", False, True, False),
        ("SIGNAL_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("SIGNAL_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("SIGNAL_GROUP_ALLOWED_USERS", "Allowed group IDs", False, False, False),
        ("SIGNAL_REQUIRE_MENTION", "Require mention in groups? (true/false)", False, False, False),
        ("SIGNAL_IGNORE_STORIES", "Ignore stories? (true/false)", False, False, False),
        ("SIGNAL_HOME_CHANNEL", "Home channel", False, False, False),
        ("SIGNAL_HOME_CHANNEL_NAME", "Home channel name", False, False, False),
    )),
    ("hermes-simplex", "SimpleX Chat", (
        ("SIMPLEX_WS_URL", "SimpleX daemon WebSocket URL", False, True, False),
        ("SIMPLEX_ALLOWED_USERS", "Allowed contact IDs (comma-separated)", False, False, True),
        ("SIMPLEX_ALLOW_ALL_USERS", "Allow all contacts? (true/false)", False, False, False),
        ("SIMPLEX_AUTO_ACCEPT", "Auto-accept contact requests? (true/false)", False, False, False),
        ("SIMPLEX_GROUP_ALLOWED", "Allowed group IDs (comma-separated, or '*' for any)", False, False, False),
        ("SIMPLEX_HOME_CHANNEL", "Home channel contact/group ID (or empty)", False, False, False),
        ("SIMPLEX_HOME_CHANNEL_NAME", "Home channel display name (or empty)", False, False, False),
        ("HERMES_SIMPLEX_TEXT_BATCH_DELAY", "Text batch flush delay in seconds (default 0.8)", False, False, False),
    )),
    ("hermes-sms", "SMS (Twilio)", (
        ("TWILIO_ACCOUNT_SID", "Twilio Account SID", False, True, False),
        ("TWILIO_AUTH_TOKEN", "Twilio Auth Token", True, True, False),
        ("TWILIO_PHONE_NUMBER", "Twilio phone number", False, True, False),
        ("SMS_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("SMS_HOME_CHANNEL", "Home number", False, False, False),
        # Its webhook, which Twilio posts each message to (its adapter refuses to start
        # without the public URL it validates Twilio's signatures against).
        ("SMS_WEBHOOK_URL", "Public webhook URL, as in your Twilio console", False, True, False),
        ("SMS_WEBHOOK_PORT", "Webhook port (default 8080)", False, False, False),
        ("SMS_WEBHOOK_HOST", "Webhook host (default 127.0.0.1)", False, False, False),
    )),
    ("hermes-teams", "Microsoft Teams", (
        ("TEAMS_CLIENT_ID", "Teams / Azure AD client ID", False, True, False),
        ("TEAMS_CLIENT_SECRET", "Teams / Azure AD client secret", True, True, False),
        ("TEAMS_TENANT_ID", "Teams / Azure AD tenant ID", False, True, False),
        ("TEAMS_PORT", "Webhook port", False, False, False),
        ("TEAMS_HOST", "Webhook host", False, False, False),
        ("TEAMS_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("TEAMS_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("TEAMS_REQUIRE_MENTION", "Require @mention in channels and group chats? (true/false)", False, False, False),
        ("TEAMS_HOME_CHANNEL", "Home channel (or empty)", False, False, False),
        ("TEAMS_HOME_CHANNEL_NAME", "Home channel display name", False, False, False),
        ("TEAMS_INCOMING_WEBHOOK_URL", "Incoming webhook URL (or empty)", True, False, False),
        ("TEAMS_GRAPH_ACCESS_TOKEN", "Graph access token (or empty)", True, False, False),
    )),
    ("hermes-wecom", "WeCom (Enterprise WeChat)", (
        ("WECOM_BOT_ID", "WeCom bot ID", False, True, False),
        ("WECOM_SECRET", "WeCom secret", True, True, False),
        ("WECOM_WEBSOCKET_URL", "WeCom WebSocket URL", False, False, False),
        ("WECOM_HOME_CHANNEL", "Home channel ID", False, False, False),
        ("WECOM_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("WECOM_CALLBACK_CORP_ID", "WeCom callback corp ID", False, False, False),
        ("WECOM_CALLBACK_CORP_SECRET", "WeCom callback corp secret", True, False, False),
        ("WECOM_CALLBACK_AGENT_ID", "WeCom callback agent ID", False, False, False),
        ("WECOM_CALLBACK_TOKEN", "WeCom callback token", True, False, False),
        ("WECOM_CALLBACK_ENCODING_AES_KEY", "WeCom callback EncodingAESKey", True, False, False),
    )),
    ("hermes-weixin", "Weixin / WeChat", (
        ("WEIXIN_ACCOUNT_ID", "iLink Bot account ID", False, True, False),
        ("WEIXIN_TOKEN", "iLink Bot token", True, True, False),
        ("WEIXIN_BASE_URL", "iLink API base URL", False, False, False),
        ("WEIXIN_CDN_BASE_URL", "iLink CDN base URL", False, False, False),
        ("WEIXIN_DM_POLICY", "DM policy (pairing|open|allowlist|disabled)", False, False, False),
        ("WEIXIN_GROUP_POLICY", "Group policy (disabled|open|allowlist)", False, False, False),
        ("WEIXIN_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("WEIXIN_GROUP_ALLOWED_USERS", "Allowed group chat IDs (comma-separated)", False, False, False),
        ("WEIXIN_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("WEIXIN_HOME_CHANNEL", "Home channel ID", False, False, False),
        ("WEIXIN_HOME_CHANNEL_NAME", "Home channel display name", False, False, False),
        ("WEIXIN_SPLIT_MULTILINE_MESSAGES", "Split multi-line messages? (true/false)", False, False, False),
    )),
    ("hermes-whatsapp", "WhatsApp", (
        ("WHATSAPP_ENABLED", "Enable WhatsApp? (true/false)", False, True, False),
        ("WHATSAPP_ALLOWED_USERS", "Allowed users (comma-separated)", False, False, True),
        ("WHATSAPP_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("WHATSAPP_HOME_CHANNEL", "Home channel ID", False, False, False),
        ("WHATSAPP_HOME_CHANNEL_NAME", "Home channel display name", False, False, False),
    )),
    ("hermes-whatsapp-cloud", "WhatsApp Business (Cloud)", (
        ("WHATSAPP_CLOUD_PHONE_NUMBER_ID", "WhatsApp Cloud phone number ID", False, True, False),
        ("WHATSAPP_CLOUD_ACCESS_TOKEN", "WhatsApp Cloud access token", True, True, False),
        ("WHATSAPP_CLOUD_APP_SECRET", "WhatsApp Cloud app secret", True, False, False),
        ("WHATSAPP_CLOUD_VERIFY_TOKEN", "WhatsApp Cloud verify token", True, False, False),
        ("WHATSAPP_CLOUD_APP_ID", "WhatsApp Cloud app ID", False, False, False),
        ("WHATSAPP_CLOUD_WABA_ID", "WhatsApp Business Account ID", False, False, False),
        ("WHATSAPP_CLOUD_WEBHOOK_HOST", "Webhook host", False, False, False),
        ("WHATSAPP_CLOUD_WEBHOOK_PORT", "Webhook port", False, False, False),
        ("WHATSAPP_CLOUD_WEBHOOK_PATH", "Webhook path", False, False, False),
        ("WHATSAPP_CLOUD_API_VERSION", "Graph API version", False, False, False),
        ("WHATSAPP_CLOUD_ALLOWED_USERS", "Allowed phone numbers (comma-separated)", False, False, True),
        ("WHATSAPP_CLOUD_ALLOW_ALL_USERS", "Allow all users? (true/false)", False, False, False),
        ("WHATSAPP_CLOUD_DM_POLICY", "DM policy", False, False, False),
        ("WHATSAPP_CLOUD_HOME_CHANNEL", "Home channel phone number", False, False, False),
    )),
)
ACCOUNTS.update({i: Account(
    i, name, f"Hermes Agent answers you on {name} through your own account (its messaging "
             "gateway).",
    tuple(Field(env, label, secret=secret, required=required, allows=allows)
          for env, label, secret, required, allows in fields))
    for i, name, fields in _HERMES_PLATFORMS})
# The same key under the names other entries' tools read it by (Field.also): claude-seo reads
# DataForSEO's login as DATAFORSEO_USERNAME and Keywords Everywhere's key without its "_".
_ALSO = {"DATAFORSEO_LOGIN": ("DATAFORSEO_USERNAME",),
         # Hermes Agent reads Brave's key as BRAVE_SEARCH_API_KEY.
         "BRAVE_API_KEY": ("BRAVE_SEARCH_API_KEY",),
         "KEYWORDS_EVERYWHERE_API_KEY": ("KEYWORDSEVERYWHERE_API_KEY",)}
ACCOUNTS.update({i: replace(a, fields=tuple(replace(f, also=_ALSO.get(f.env, f.also))
                                            for f in a.fields))
                 for i, a in ACCOUNTS.items() if any(f.env in _ALSO for f in a.fields)})
ACCOUNTS.update({a.id: a for a in (
    # claude-seo's own services (catalog_upstream/claude-seo/scripts), each read from its
    # documented variables; Google's service account as the JSON file its scripts load.
    Account("moz", "Moz", "claude-seo reads link and authority data from Moz with your key.",
            (Field("MOZ_API_KEY", "Moz API key"),), "https://moz.com/api"),
    Account("bing-webmaster", "Bing Webmaster Tools",
            "claude-seo reads your sites' Bing search data with your key.",
            (Field("BING_WEBMASTER_API_KEY", "Bing Webmaster API key"),),
            "https://www.bing.com/webmasters"),
    Account("matomo", "Matomo", "claude-seo reads your Matomo analytics.",
            (Field("MATOMO_URL", "Your Matomo address", secret=False),
             Field("MATOMO_TOKEN", "Auth token", also=("MATOMO_API_TOKEN",)),
             Field("MATOMO_SITE_ID", "Site ID", secret=False, required=False,
                   also=("MATOMO_IDSITE",))), "https://matomo.org/faq/general/faq_114/"),
    Account("indexnow", "IndexNow", "claude-seo submits your changed pages with IndexNow.",
            (Field("INDEXNOW_KEY", "IndexNow key"),
             Field("INDEXNOW_KEY_LOCATION", "Where your key file is (URL)", secret=False,
                   required=False)), "https://www.indexnow.org/documentation"),
    Account("google-api-key", "Google API key",
            "claude-seo reads PageSpeed Insights and the Chrome UX Report with your Google API key.",
            (Field("GOOGLE_API_KEY", "Google API key"),),
            "https://console.cloud.google.com/apis/credentials"),
    Account("google-service-account", "Google service account",
            "claude-seo reads your Search Console and Google Analytics 4 data with a service "
            "account you added to them.",
            (Field("GOOGLE_APPLICATION_CREDENTIALS", "Service account key (its JSON)",
                   file=True),
             Field("GA4_PROPERTY_ID", "GA4 property ID", secret=False, required=False),
             Field("GSC_PROPERTY", "Search Console property", secret=False, required=False)),
            "https://cloud.google.com/iam/docs/keys-create-delete"),
    Account("heygen", "HeyGen", "An agent makes AI avatar videos on your HeyGen account.",
            (Field("HEYGEN_API_KEY", "HeyGen API key"),), "https://app.heygen.com/settings"),
    Account("synthesia", "Synthesia", "An agent makes AI avatar videos on your Synthesia account.",
            (Field("SYNTHESIA_API_KEY", "Synthesia API key"),),
            "https://docs.synthesia.io/reference/introduction"),
    Account("runway", "Runway", "An agent generates video with Runway on your account.",
            (Field("RUNWAYML_API_SECRET", "Runway API secret"),), "https://dev.runwayml.com/"),
    Account("kling", "Kling", "An agent generates video with Kling on your account.",
            (Field("KLING_ACCESS_KEY", "Access key", secret=False),
             Field("KLING_SECRET_KEY", "Secret key")), "https://app.klingai.com/global/dev"),
    # VideoLingo's dubbing voices and speech recognition on the person's own accounts, each
    # under the name its adapter gives its config.yaml (adapters/videolingo_adapter/runner.py).
    Account("fish-audio", "Fish Audio",
            "VideoLingo dubs with Fish Audio's voices, or a clone of the video's own voice.",
            (Field("FISH_AUDIO_API_KEY", "Fish Audio API key"),),
            "https://fish.audio/app/api-keys"),
    Account("302ai", "302.ai",
            "VideoLingo dubs with F5-TTS on 302.ai, in a clone of the video's own voice.",
            (Field("AI302_API_KEY", "302.ai API key"),), "https://302.ai/"),
    Account("azure-speech", "Azure Speech",
            "VideoLingo recognises speech with MAI-Transcribe on your Azure Speech resource.",
            (Field("AZURE_SPEECH_KEY", "Azure Speech key"),
             Field("AZURE_SPEECH_REGION", "Its region (such as eastus) or resource endpoint; "
                   "empty to find it from the key", secret=False, required=False)),
            "https://portal.azure.com/#create/Microsoft.CognitiveServicesSpeechServices"),
    Account("promptfoo-cloud", "promptfoo Cloud",
            "promptfoo shares its evals to your promptfoo Cloud account, and its red team uses "
            "promptfoo's remote generation for its probes.",
            (Field("PROMPTFOO_API_KEY", "promptfoo Cloud API key"),),
            "https://www.promptfoo.app/welcome"),
    Account("wandb", "Weights & Biases",
            "ShinkaEvolve logs its evolution run (its generations, scores and best programs) to "
            "your Weights & Biases account.",
            (Field("WANDB_API_KEY", "W&B API key"),
             Field("WANDB_ENTITY", "W&B entity (your team or username), when not your default",
                   secret=False, required=False)),
            "https://wandb.ai/authorize"),
    Account("excalidraw-plus", "Excalidraw+",
            "Excalidraw CLI's Excalidraw+ features (your scenes and workspaces) with your key.",
            (Field("EXCALIDRAW_API_KEY", "Excalidraw+ API key"),),
            "https://plus.excalidraw.com/docs/api/authentication"),
    Account("bgpt", "BGPT",
            "Scientific Skills' paper search uses BGPT's paid access with your key (its free "
            "access needs none).",
            (Field("BGPT_API_KEY", "BGPT API key"),), "https://bgpt.pro/mcp/"),
    Account("aisa", "AIsa", "An agent uses AIsa's SEO, search, social and company data.",
            (Field("AISA_API_KEY", "AIsa API key"),), "https://aisa.one/docs/agent-quickstart"),
    Account("composio", "Composio",
            "An agent uses the SaaS accounts you connected in Composio, through its MCP server.",
            (Field("COMPOSIO_MCP_URL", "Your Composio MCP server URL", secret=False),
             Field("COMPOSIO_API_KEY", "Composio API key")), "https://app.composio.dev/"),
    # PaperQA's nemotron reader (catalog_upstream/paper-qa/packages/paper-qa-nemotron: its
    # api.py reads NVIDIA_API_KEY; on SageMaker, aiobotocore reads the AWS variables).
    Account("nvidia", "NVIDIA API",
            "PaperQA reads PDFs with Nvidia's nemotron-parse with your key (NVIDIA's API, "
            "DGX Cloud Lepton or a NIM of your own).",
            (Field("NVIDIA_API_KEY", "NVIDIA API key"),),
            "https://build.nvidia.com/nvidia/nemotron-parse"),
    Account("aws-sagemaker", "AWS SageMaker",
            "PaperQA reads PDFs with nemotron-parse on your own SageMaker endpoint.",
            (Field("AWS_ACCESS_KEY_ID", "AWS access key ID", secret=False),
             Field("AWS_SECRET_ACCESS_KEY", "AWS secret access key"),
             Field("AWS_SESSION_TOKEN", "AWS session token (temporary credentials only)",
                   required=False)),
            "https://aws.amazon.com/marketplace/pp/prodview-ny2ngku2i4ge6"),
    # A Qdrant server's API key (qdrant-client's api_key; PaperQA's QdrantVectorStore).
    Account("qdrant", "Qdrant",
            "PaperQA keeps its passages' vectors in your Qdrant Cloud cluster or Qdrant server.",
            (Field("QDRANT_API_KEY", "Qdrant API key"),),
            "https://cloud.qdrant.io",
            (("In Qdrant Cloud, open your cluster's API Keys and create a key that may read "
              "and write."), "Paste it here.")),
    # A Lighthouse CI server of the person's own (lhci upload's serverBaseUrl, token and
    # basicAuth options, read from their LHCI_ variables).
    Account("lhci-server", "Lighthouse CI server",
            "Lighthouse CI uploads its results to your own Lighthouse CI server.",
            (Field("LHCI_SERVER_BASE_URL", "Your server's address (https://lhci.example.org)",
                   secret=False),
             Field("LHCI_TOKEN", "Your project's build token"),
             Field("LHCI_BASIC_AUTH__USERNAME", "Basic auth username (if your server has one)",
                   secret=False, required=False),
             Field("LHCI_BASIC_AUTH__PASSWORD", "Basic auth password", required=False)),
            "https://github.com/GoogleChrome/lighthouse-ci/blob/main/docs/server.md",
            (("Run `lhci wizard` against your server to create a project; it prints the "
              "project's build token."), "Enter your server's address and that token here.")),
    # A SonarQube Cloud organization's user token (the SonarQube CLI's own variables, which it
    # reads in place of its `sonar auth login`; Codex Security's `import sonar` runs it).
    Account("sonar", "SonarQube Cloud",
            "Codex Security imports your SonarQube Cloud project's security issues.",
            (Field("SONARQUBE_CLI_TOKEN", "SonarQube Cloud user token"),
             Field("SONARQUBE_CLI_ORG", "Organization key", secret=False),
             # Its region: SonarQube Cloud's EU one (https://sonarcloud.io) when not given.
             Field("SONARQUBE_CLI_SERVER", "Region (https://sonarqube.us for the US; empty "
                   "for the EU)", secret=False, required=False)),
            "https://sonarcloud.io/account/security",
            ("In SonarQube Cloud, open My Account, Security, and generate a user token.",
             "Paste it here with your organization's key.")),
)})

# The person's own SweatStack OAuth application (its client id and secret, the person's own
# registration with SweatStack): it turns BambooAI's SweatStack data source on and lets the
# person sign in to SweatStack in its web app to load their training data (catalog_upstream/
# bambooai web_app/integrations/sweatstack.py: SWEATSTACK_CLIENT_ID and SWEATSTACK_CLIENT_SECRET
# gate the integration and sign the person in at app.sweatstack.no).
ACCOUNTS.update({a.id: a for a in (
    Account("sweatstack", "SweatStack",
            "BambooAI loads your training data from SweatStack, which you sign in to in its "
            "web app with your own SweatStack OAuth application.",
            (Field("SWEATSTACK_CLIENT_ID", "SweatStack OAuth client ID", secret=False),
             Field("SWEATSTACK_CLIENT_SECRET", "SweatStack OAuth client secret")),
            "https://app.sweatstack.no",
            (("Register an OAuth application in your SweatStack account, with its redirect URL "
              "set to BambooAI's web app address and its /sweatstack/oauth-callback path."),
             "Paste the application's client ID and client secret here.")),
)})
ACCOUNTS.update({a.id: a for a in (
    # A KServe v2 inference server of the person's own (NVIDIA Triton, KServe) serving an OCR
    # model, which Docling's KServe v2 OCR engine calls (KserveV2OcrOptions: url, transport,
    # model_name, model_version, headers or grpc_metadata): its address as a URL
    # (network.account_ports reaches its host on its port; one on this computer's loopback is
    # listened for in the jail), its transport, its model and what authenticates to it
    # (adapters/docling_adapter/runner.py).
    Account("kserve-ocr", "KServe OCR server",
            "Docling reads scanned pages with the OCR model on your own KServe v2 inference "
            "server (Triton, KServe).",
            (Field("KSERVE_OCR_URL", "Server address (http://localhost:8001 for gRPC, "
                   "http://localhost:8000 for HTTP; https:// for TLS)", secret=False),
             Field("KSERVE_OCR_TRANSPORT", "Its protocol: grpc (the default) or http",
                   secret=False, required=False),
             Field("KSERVE_OCR_MODEL", "Its OCR model's name, when not ocr", secret=False,
                   required=False),
             Field("KSERVE_OCR_MODEL_VERSION", "Its model's version, when not the server's "
                   "default", secret=False, required=False),
             Field("KSERVE_OCR_TOKEN", "A bearer token, when the server asks for one "
                   "(sent as Authorization: Bearer)", required=False),
             Field("KSERVE_OCR_HEADERS", "Other headers it needs (Name:value, "
                   "comma-separated)", required=False)),
            "https://kserve.github.io/website/docs/concepts/architecture/data-plane/v2-protocol",
            (("Serve an OCR model on your KServe v2 server (Triton or KServe) that takes the "
              "inputs image (UINT8, [1, H, W, 3]) and lang_type (BYTES) and returns boxes, "
              "txts and scores, as Docling's KServe v2 OCR engine calls it."),
             "Enter the server's address, its protocol and the model's name here.")),
)})


# The connectors of the knowledge-work plugins (anthropics/knowledge-work-plugins: each
# plugin's .mcp.json) and of Sentry Skills (Sentry's, Linear's and Notion's MCP servers), each the
# service's own remote MCP server at the address its plugin names, connected once on the entry's
# Setup and given to its run (manifest pack.remote_mcp). Checked 2026-12-12 against each server's
# OAuth metadata (RFC 9728 and RFC 8414): those that register a client on the spot sign in in the
# person's browser as they are (harness.entries.mcp_oauth); those that register none (no
# registration endpoint) take the person's own OAuth app, its client ID and secret filled in first;
# Google's take the person's own Google OAuth client, as BigQuery's does; the public ones (their
# MCP servers answer with no sign-in) are given on every run, a token added only where the person's
# organisation gives one; Benchling's is the person's tenant's own address and token.
_MCP_WHAT = ("An agent works with your account through the service's own MCP server, after you "
             "sign in in your browser.")
_MCP_PUBLIC_WHAT = ("An agent searches this public MCP server on every run; connect it only if "
                    "your organisation gives you a token for it.")
_MCP_OWN_STEPS = (("Register an OAuth app in the service's developer settings, with Haskap's "
                   "page as its redirect."),
                  "Enter its client ID and secret here, then press Sign in.")
_MCP_SIGNIN = (  # (id, name, its MCP server, its page)
    ("ahrefs-mcp", "Ahrefs", "https://api.ahrefs.com/mcp/mcp",
     "https://ahrefs.com"),
    ("airwallex", "Airwallex", "https://mcp.airwallex.com/mcp",
     "https://www.airwallex.com"),
    ("apollo-mcp", "Apollo", "https://mcp.apollo.io/mcp",
     "https://www.apollo.io"),
    ("atlassian-v2", "Atlassian (Rovo)", "https://mcp.atlassian.com/v2/mcp",
     "https://www.atlassian.com/platform/remote-mcp-server"),
    ("biorender", "BioRender", "https://mcp.services.biorender.com/mcp",
     "https://www.biorender.com"),
    ("calendly-mcp", "Calendly", "https://mcp.calendly.com/",
     "https://calendly.com"),
    ("canva", "Canva", "https://mcp.canva.com/mcp",
     "https://www.canva.com"),
    ("clay-mcp", "Clay", "https://api.clay.com/v3/mcp",
     "https://www.clay.com"),
    ("clickup", "ClickUp", "https://mcp.clickup.com/mcp",
     "https://clickup.com"),
    ("close-mcp", "Close", "https://mcp.close.com/mcp",
     "https://www.close.com"),
    ("common-room", "Common Room", "https://mcp.commonroom.io/mcp",
     "https://www.commonroom.io"),
    ("consensus", "Consensus", "https://mcp.consensus.app/mcp",
     "https://consensus.app"),
    ("datadog", "Datadog", "https://mcp.datadoghq.com/api/unstable/mcp-server/mcp",
     "https://www.datadoghq.com"),
    ("egnyte", "Egnyte", "https://mcp-server.egnyte.com/mcp",
     "https://www.egnyte.com"),
    ("emergent", "Emergent", "https://mcp.emergent.sh",
     "https://emergent.sh"),
    ("expensify", "Expensify", "https://www.expensify.com/mcp",
     "https://www.expensify.com"),
    ("figma", "Figma", "https://mcp.figma.com/mcp",
     "https://www.figma.com"),
    ("fireflies", "Fireflies.ai", "https://api.fireflies.ai/mcp",
     "https://fireflies.ai"),
    ("gong", "Gong", "https://mcp.gong.io/mcp",
     "https://www.gong.io"),
    ("granola", "Granola", "https://mcp.granola.ai/mcp",
     "https://www.granola.ai"),
    ("guru", "Guru", "https://mcp.api.getguru.com/mcp",
     "https://www.getguru.com"),
    ("gusto", "Gusto", "https://mcp.api.gusto.com/anthropic",
     "https://gusto.com"),
    ("intercom-mcp", "Intercom", "https://mcp.intercom.com/mcp",
     "https://www.intercom.com"),
    ("mailchimp-mcp", "Mailchimp", "https://ai-inc.mailchimp.com/claude/mcp/v2",
     "https://mailchimp.com"),
    ("klaviyo-mcp", "Klaviyo", "https://mcp.klaviyo.com/mcp",
     "https://www.klaviyo.com"),
    ("linear-mcp", "Linear", "https://mcp.linear.app/mcp",
     "https://linear.app/docs/mcp"),
    ("lusha", "Lusha", "https://mcp.lusha.com/mcp/claude",
     "https://www.lusha.com"),
    ("microsoft-365", "Microsoft 365", "https://microsoft365.mcp.claude.com/mcp",
     "https://www.microsoft.com/microsoft-365"),
    ("monday", "monday.com", "https://mcp.monday.com/mcp",
     "https://monday.com"),
    ("notion", "Notion", "https://mcp.notion.com/mcp",
     "https://developers.notion.com/docs/mcp"),
    ("otter", "Otter.ai", "https://mcp.otter.ai/mcp",
     "https://otter.ai"),
    ("outreach-mcp", "Outreach", "https://api.outreach.io/mcp/",
     "https://www.outreach.io"),
    ("paypal", "PayPal", "https://mcp.paypal.com/mcp",
     "https://developer.paypal.com"),
    ("pendo-mcp", "Pendo", "https://app.pendo.io/mcp/v0/shttp",
     "https://www.pendo.io"),
    ("ramp", "Ramp", "https://mcp.ramp.com/mcp",
     "https://ramp.com"),
    ("ringcentral", "RingCentral", "https://mcp.labs.ringcentral.com/ringex/v1.1.0/team-chat",
     "https://www.ringcentral.com"),
    ("salesforce", "Salesforce", "https://api.salesforce.com/platform/mcp/v1/platform/headless-360",
     "https://www.salesforce.com"),
    ("similarweb-mcp", "Similarweb", "https://mcp.similarweb.com/mcp",
     "https://www.similarweb.com"),
    ("square", "Square", "https://mcp.squareup.com/mcp",
     "https://developer.squareup.com"),
    ("stripe", "Stripe", "https://mcp.stripe.com",
     "https://docs.stripe.com/mcp"),
    ("supermetrics-mcp", "Supermetrics", "https://mcp.supermetrics.com/mcp",
     "https://supermetrics.com"),
    ("synapse", "Synapse", "https://mcp.synapse.org/mcp",
     "https://www.synapse.org"),
    ("tiktok-ads-mcp", "TikTok Ads", "https://business-api.tiktok.com/open_mcp/tt-ads-mcp-layer-anthropic",
     "https://ads.tiktok.com"),
    ("trello", "Trello", "https://mcp.trello.com/v1",
     "https://trello.com"),
    ("wiley", "Wiley Scholar Gateway", "https://connector.scholargateway.ai/mcp",
     "https://www.wiley.com"),
    ("wix", "Wix", "https://mcp.wix.com/mcp",
     "https://www.wix.com"),
    ("zapier-mcp", "Zapier", "https://mcp.zapier.com/api/v1/connect",
     "https://zapier.com/mcp"),
    ("zoho-books", "Zoho Books", "https://claude-zohobooks.zohomcp.com/mcp/message",
     "https://www.zoho.com/books/"),
    ("zoho-crm", "Zoho CRM", "https://claude-zohocrm.zohomcp.com/mcp/message",
     "https://www.zoho.com/crm/"),
    ("zoho-desk", "Zoho Desk", "https://claude-zohodesk.zohomcp.com/mcp/message",
     "https://www.zoho.com/desk/"),
    ("zoho-projects", "Zoho Projects", "https://claude-zohoprojects.zohomcp.com/mcp/message",
     "https://www.zoho.com/projects/"),
    ("zoominfo-mcp", "ZoomInfo", "https://mcp.zoominfo.com/mcp",
     "https://www.zoominfo.com"),
    ("sentry", "Sentry", "https://mcp.sentry.dev/mcp",
     "https://docs.sentry.io/product/sentry-mcp/"),
)
_MCP_OWN_CLIENT = (  # (id, name, its MCP server, its developer page)
    ("asana-mcp", "Asana", "https://mcp.asana.com/v2/mcp",
     "https://developers.asana.com"),
    ("box", "Box", "https://mcp.box.com",
     "https://developer.box.com"),
    ("crunchbase", "Crunchbase", "https://mcp.crunchbase.com/",
     "https://www.crunchbase.com"),
    ("docusign", "Docusign", "https://mcp.docusign.com/mcp",
     "https://developers.docusign.com"),
    ("hubspot", "HubSpot", "https://mcp.hubspot.com/anthropic",
     "https://developers.hubspot.com"),
    ("quickbooks", "QuickBooks", "https://ai-inc.quickbooks.intuit.com/v1/mcp",
     "https://developer.intuit.com"),
    ("myob", "MYOB", "https://mcp.myob.com/mcp",
     "https://developer.myob.com"),
    ("owkin", "Owkin", "https://mcp.k.owkin.com/mcp",
     "https://www.owkin.com"),
    ("pagerduty", "PagerDuty", "https://mcp.pagerduty.com/mcp",
     "https://developer.pagerduty.com"),
    ("slack-mcp", "Slack", "https://mcp.slack.com/mcp",
     "https://api.slack.com/apps"),
    ("xero", "Xero", "https://mcp.xero.com/mcp",
     "https://developer.xero.com"),
    ("zoom", "Zoom", "https://mcp.zoom.us/mcp/zoom/streamable",
     "https://marketplace.zoom.us"),
)
_MCP_GOOGLE = (  # (id, name, its MCP server, its page, the scope asked for)
    ("gmail", "Gmail", "https://gmailmcp.googleapis.com/mcp/v1",
     "https://developers.google.com/workspace/gmail", 'https://www.googleapis.com/auth/gmail.modify'),
    ("google-calendar", "Google Calendar", "https://calendarmcp.googleapis.com/mcp/v1",
     "https://developers.google.com/workspace/calendar", 'https://www.googleapis.com/auth/calendar'),
    ("google-drive", "Google Drive", "https://drivemcp.googleapis.com/mcp/v1",
     "https://developers.google.com/workspace/drive", 'https://www.googleapis.com/auth/drive'),
)
_MCP_PUBLIC = (  # (id, name, its MCP server, its page)
    ("biorxiv", "bioRxiv", "https://hcls.mcp.claude.com/biorxiv/mcp",
     "https://www.biorxiv.org"),
    ("chembl", "ChEMBL", "https://hcls.mcp.claude.com/chembl/mcp",
     "https://www.ebi.ac.uk/chembl/"),
    ("clinical-trials", "ClinicalTrials.gov", "https://hcls.mcp.claude.com/clinical_trials/mcp",
     "https://clinicaltrials.gov"),
    ("pubmed", "PubMed", "https://pubmed.mcp.claude.com/mcp",
     "https://pubmed.ncbi.nlm.nih.gov"),
    ("open-targets", "Open Targets", "https://mcp.platform.opentargets.org/mcp",
     "https://platform.opentargets.org"),
    ("shopify", "Shopify", "https://setup.shopify.com/mcp",
     "https://www.shopify.com"),
)


# Returns: The token field of MCP account ``i``'s (its variable: BOX_MCP_TOKEN for box).
def _mcp_env(i: str) -> str:
    return i.upper().replace("-", "_").removesuffix("_MCP") + "_MCP_TOKEN"


ACCOUNTS.update({i: Account(i, name, _MCP_WHAT, (Field(_mcp_env(i), "Signed in"),), site,
                            oauth=OAuth(resource=url, token_env=_mcp_env(i)))
                 for i, name, url, site in _MCP_SIGNIN})
ACCOUNTS.update({i: Account(
    i, name, _MCP_WHAT,
    (Field(_mcp_env(i).replace("_TOKEN", "_CLIENT_ID"), "Your OAuth client ID (an app you "
           "register with the service, with Haskap's page as its redirect)", secret=False),
     Field(_mcp_env(i).replace("_TOKEN", "_CLIENT_SECRET"), "Its client secret"),
     Field(_mcp_env(i), "Signed in")), site, _MCP_OWN_STEPS,
    oauth=OAuth(resource=url, token_env=_mcp_env(i),
                client_id_env=_mcp_env(i).replace("_TOKEN", "_CLIENT_ID"),
                client_secret_env=_mcp_env(i).replace("_TOKEN", "_CLIENT_SECRET")))
    for i, name, url, site in _MCP_OWN_CLIENT})
ACCOUNTS.update({i: Account(
    i, name, _MCP_WHAT,
    (Field(_mcp_env(i).replace("_TOKEN", "_OAUTH_CLIENT_ID"), "Your OAuth client ID (Google "
           "Cloud, web app, with Haskap's page as its redirect)", secret=False),
     Field(_mcp_env(i).replace("_TOKEN", "_OAUTH_CLIENT_SECRET"), "Its client secret"),
     Field(_mcp_env(i), "Signed in")), site,
    oauth=OAuth(resource=url, token_env=_mcp_env(i), scope=scope,
                client_id_env=_mcp_env(i).replace("_TOKEN", "_OAUTH_CLIENT_ID"),
                client_secret_env=_mcp_env(i).replace("_TOKEN", "_OAUTH_CLIENT_SECRET")))
    for i, name, url, site, scope in _MCP_GOOGLE})
ACCOUNTS.update({i: Account(i, name, _MCP_PUBLIC_WHAT,
                            (Field(_mcp_env(i), "Its access token, only if your organisation "
                                   "gives one"),), site)
                 for i, name, url, site in _MCP_PUBLIC})
# Benchling's MCP server is the person's own tenant's.
ACCOUNTS["benchling-mcp"] = Account(
    "benchling-mcp", "Benchling", _MCP_WHAT.replace(", after you sign in in your browser", ""),
    (Field("BENCHLING_MCP_URL", "MCP server URL (https://...)", secret=False),
     Field("BENCHLING_MCP_TOKEN", "Bearer token")), "https://www.benchling.com")

# The accounts whose services bill the person's own account for what an entry uses with them
# (pictures, voices, cloud compute, paid searches, lab orders), outside Haskap's spending limit.
_BILLED = frozenset({
    "elevenlabs", "modelslab", "fal", "bfl", "ideogram", "stability", "replicate",
    "siliconflow", "minimax", "tencent", "volcengine", "modelscope", "nous-portal", "modal",
    "dnanexus", "tamarind", "adaptyv", "parallel", "exa", "perplexity", "deepl", "esm-forge", "rowan", "hyper3d",
    "hunyuan3d", "meshy", "tripo", "worldlabs", "blender-mcp-premium", "xai", "heygen",
    "synthesia", "runway", "kling", "aisa", "fish-audio", "302ai", "azure-speech", "composio",
    "tavily", "brave-search", "serpapi", "serply", "linkup", "spider", "scrapfly", "scrapegraph",
    "browserbase", "hyperbrowser", "apify", "bright-data", "oxylabs", "multion", "patronus",
    "e2b", "daytona", "minds", "crewai-amp", "krea", "keenable", "browser-use-cloud", "azure-translator",
    "tencent-tmt", "aws-sagemaker", "ahrefs", "airops", "apollo", "clay", "cloro", "coupler", "dataforseo", "firecrawl", "hunter", "keywords-everywhere", "rankparse", "semrush", "similarweb", "snov", "supermetrics", "zoominfo",
    "tiledb-cloud", "latch"})
ACCOUNTS = {i: replace(a, billed=True) if i in _BILLED else a for i, a in ACCOUNTS.items()}
# Programs the person installed themselves that Haskap cannot ship, which an entry's runs use
# from where they are (manifest pack.own_programs, harness.entries.own_programs): the folder,
# a plain setting (never a secret), checked before each run and bound read-only at its own path.
ACCOUNTS.update({a.id: a for a in (
    Account("unity-editors", "Unity editors folder",
            "Your own Unity editors, installed with Unity Hub or the Unity CLI, are given "
            "read-only to its runs, which drive them only through the Unity CLI.",
            (Field("UNITY_EDITORS_FOLDER", ("Your Unity editors folder (Unity Hub's Editor "
                                            "folder, such as /home/you/Unity/Hub/Editor)"),
                   secret=False),),
            "https://docs.unity.com/en-us/unity-cli/use-unity-cli",
            (("Install the Unity editor version your project uses with Unity Hub (or `unity "
              "install`), with the build support modules you need."),
             ("Enter the folder the editors are installed in: Unity Hub's install location (a "
              "folder holding one folder per version, such as 6000.3.7f1)."))),
    Account("unreal-engine-folder", "Unreal Engine folder",
            "Your own Unreal Engine installation is given read-only to its runs, with "
            "UnrealEditor-Cmd and RunUAT on their PATH.",
            (Field("UNREAL_ENGINE_FOLDER", ("Your Unreal Engine folder (the one holding "
                                            "Engine/, such as /home/you/UnrealEngine)"),
                   secret=False),),
            ("https://dev.epicgames.com/documentation/en-us/unreal-engine/linux-development-"
             "quickstart-for-unreal-engine"),
            (("Build Unreal Engine for Linux from Epic's source (after linking your Epic Games "
              "account to GitHub), or unpack Epic's Linux build."),
             ("Enter the engine's folder: the one holding Engine/ (Engine/Binaries/Linux/"
              "UnrealEditor-Cmd in it)."))),
)})
# The services skill packs' once left-out features use, each on the person's own account,
# under the variable its tool reads: GitLab for Matt Pocock Skills' issue tracker (glab, which
# reads GITLAB_TOKEN and GITLAB_HOST), and AskOne's remote MCP server for PM Skills' live polls
# (its OAuth metadata, checked 2026-12-12, registers a client on the spot: signed in in the
# person's browser, harness.entries.mcp_oauth; manifest pack.remote_mcp).
ACCOUNTS.update({a.id: a for a in (
    Account("gitlab", "GitLab",
            "A skill pack reads, files and labels issues in your GitLab projects with GitLab's "
            "own glab.",
            (Field("GITLAB_TOKEN", "GitLab personal access token"),
             Field("GITLAB_HOST", "Your GitLab's host name, when it is not gitlab.com",
                   secret=False, required=False)),
            "https://gitlab.com/-/user_settings/personal_access_tokens",
            ("Create a personal access token with the api scope (or read_api to only read).",
             "Paste it here, with your GitLab's host name if it is your own server.")),
    Account("askone", "AskOne",
            "An agent works with your account through the service's own MCP server, after you "
            "sign in in your browser.",
            (Field("ASKONE_MCP_TOKEN", "Signed in"),), "https://askone.org",
            oauth=OAuth(resource="https://askone.org/api/mcp", token_env="ASKONE_MCP_TOKEN")),
)})

# Ubicloud, for gstack's ubicloud skill (its runner, scripts/ubicloud/ubi-runner.sh, reads
# UBICLOUD_API_KEY and sends it as a Bearer token to api.ubicloud.com; Ubicloud's API
# overview, checked 2026-12-13: a personal access token made on the project's Tokens page).
# The virtual machines it makes are billed to the person's project.
ACCOUNTS.update({a.id: a for a in (
    Account("ubicloud", "Ubicloud",
            "A skill pack makes, lists and removes virtual machines in your Ubicloud project "
            "with Ubicloud's API.",
            (Field("UBICLOUD_API_KEY", "Ubicloud personal access token"),),
            "https://console.ubicloud.com",
            ("Open your project in the Ubicloud console and go to its Tokens page.",
             "Choose Create Token, copy the token and paste it here."),
            billed=True),
    # gstack's setup-gbrain: a gbrain brain on the person's Supabase. Its Management API
    # (api.supabase.com) takes a personal access token as a Bearer token, with which the skill
    # lists projects and makes a new one (bin/gstack-gbrain-supabase-provision reads
    # SUPABASE_ACCESS_TOKEN); an existing project is reached by its Session pooler URL, the
    # Postgres connection string gbrain keeps (setup-gbrain's GBRAIN_POOLER_URL).
    Account("supabase", "Supabase",
            "A skill pack keeps its knowledge base in a Postgres database of your Supabase "
            "project, or makes a new project for it.",
            (Field("SUPABASE_ACCESS_TOKEN", "Supabase personal access token"),
             Field("GBRAIN_POOLER_URL", "Your project's Session pooler connection string, "
                   "when it already has one", required=False)),
            "https://supabase.com/dashboard/account/tokens",
            (("Create a personal access token in your Supabase account's Access Tokens page "
              "and paste it here."),
             ("For a project you already have, also paste its Session pooler connection "
              "string (Connect, then Session pooler).")),
            billed=True),
    # gstack's pair-agent: its remote pairing's tunnel, made by ngrok's own agent library
    # (@ngrok/ngrok in gstack's bun.lock), which reads NGROK_AUTHTOKEN.
    Account("ngrok", "ngrok",
            "A skill pack opens an ngrok tunnel on your ngrok account so an agent on another "
            "machine can reach what the run shares.",
            (Field("NGROK_AUTHTOKEN", "ngrok authtoken"),),
            "https://dashboard.ngrok.com/get-started/your-authtoken",
            ("Sign in to ngrok and open Your Authtoken.", "Copy it and paste it here.")),
    # gstack's captain and runaway-stopper: Capy's public API (api.capy.ai/api/v1, docs.capy.ai's
    # API reference, read 2026-12-13) takes an organization API key as a Bearer token, minted only
    # in Capy under Settings, API (capy_ and 43 characters, shown once), acting as the person or a
    # service user of theirs; Haskap's bridge (adapters/gstack_adapter/shim/capy.ts) reads it as
    # CAPY_API_KEY. The threads a crew starts bill the organization's Capy credits.
    Account("capy", "Capy",
            "A skill pack starts, briefs, reads and archives Capy cloud agent threads in your Capy "
            "organization with Capy's API.",
            (Field("CAPY_API_KEY", "Capy API key"),),
            "https://capy.ai",
            (("In Capy, open Settings, then API, and create an API key (a service user's key with "
              "read and write access to the project is the safest choice)."),
             "Copy the key, which Capy shows only once, and paste it here."),
            billed=True),
)})


# The account kinds by id, as above, where the account of its own a custom entry declares is found
# by its id too (custom-<folder>.<name>: harness.custom_entries.accounts). What goes through every
# kind (its values, its length) meets only the ones above.
class _Kinds(dict):
    def __missing__(self, key):
        a = self._own(key)
        if a is None:
            raise KeyError(key)
        return a

    def __contains__(self, key) -> bool:
        return dict.__contains__(self, key) or self._own(key) is not None

    def get(self, key, default=None):
        a = dict.get(self, key)
        a = self._own(key) if a is None else a
        return default if a is None else a

    # Returns: The custom entry's own account ``key``, or None.
    @staticmethod
    def _own(key):
        if not isinstance(key, str) or not key.startswith("custom-"):
            return None
        from harness.custom_entries import accounts as own

        return own.account(key)


ACCOUNTS = _Kinds(ACCOUNTS)


# Returns: The file the accounts are kept in (hidden from every sandbox).
def store_path() -> Path:
    if _STORE:
        return _STORE[-1]
    return config_dir() / "entry-accounts.json"


# The accounts store this process reads in place of the person's (use_store), or none.
_STORE: list[Path] = []


# Makes this process read its accounts from ``path``: on a saved machine run from Windows,
# Haskap's Linux side there (harness.machines.vm_guest) reads the run's own store, whose keys are
# placeholders (harness.machines.vm_session: the keys stay on the computer the run belongs to).
def use_store(path: Path) -> None:
    _STORE[:] = [Path(path)]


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
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"accounts": accounts}, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def _locked():
    lock = store_path().with_suffix(".lock")
    guard_write(lock)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a", encoding="utf-8") as fh:
        os.chmod(lock, 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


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
    known = {f.env for f in a.fields if a.oauth is None or f.env != a.oauth.token_env}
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
        # (A certificate trusted for the server it named before is not for another.)
        if mine.get(_PIN_AT) and mine[_PIN_AT] != pin_where(account_id, mine):
            mine.pop(_PIN, None)
            mine.pop(_PIN_AT, None)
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


# Removes everything saved for the accounts whose id starts with ``prefix`` (a removed custom
#   entry's own ones).
def forget_all(prefix: str) -> None:
    if not prefix or not store_path().is_file():
        return
    with _locked():
        data = _read()
        gone = [k for k in data if k.startswith(prefix)]
        for k in gone:
            data.pop(k)
        if gone:
            _write(data)


# ---- A database server's certificate trusted by its fingerprint
#
# A PostgreSQL or MySQL server whose certificate cannot be checked for its name (a self-signed
# one) is given the password only by a scramble, or not at all (harness.entries.key_wire). The
# person may trust that server's certificate itself: its SHA-256 fingerprint (of the server's
# own certificate, DER) kept with the account under the host:port it was looked up at
# (_tls_pin, _tls_pin_at: never a field, so never given to a run, nor set by save()), and used
# only while the account still names that host and port. Only the owner sets or forgets it,
# through the page (harness.ui.entry_accounts_routes); a run never can (the store is hidden from
# every sandbox).

_PIN, _PIN_AT = "_tls_pin", "_tls_pin_at"


# Returns: Whether ``account_id``'s server certificate can be trusted by its fingerprint (its
#   service is reached by PostgreSQL's or MySQL's own protocol).
def pinnable(account_id: str) -> bool:
    from harness.entries.intercept import SERVICES

    svc = SERVICES.get(account_id)
    return bool(svc and any(w[1] in ("postgres", "mysql") for w in svc.wire))


# Returns: "host:port" of the server ``account_id``'s saved settings ``mine`` name (as the key
#   gate reaches it: harness.entries.intercept._wires), or "" when it names none or cannot be
#   pinned.
def pin_where(account_id: str, mine: dict | None = None) -> str:
    from harness.entries.intercept import SERVICES, _wires

    if not pinnable(account_id):
        return ""
    if mine is None:
        mine = _read().get(account_id, {})
    got = [f"{h}:{p}" for h, p, proto in _wires(SERVICES[account_id], mine)
           if h and proto in ("postgres", "mysql")]
    return got[0] if len(got) == 1 else ""


# Returns: ``text``, a SHA-256 fingerprint as 64 hex digits (with or without colons or spaces,
#   either case), as 64 lowercase hex digits. Errors: ValueError for anything else.
def pin_digits(text: str) -> str:
    got = re.sub(r"[\s:]", "", str(text or "")).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", got):
        raise ValueError("not a SHA-256 fingerprint")
    return got


# Returns: SHA-256 fingerprint ``digits`` (64 hex digits) as people compare it: AB:CD:...
def pin_shown(digits: str) -> str:
    return ":".join(digits[i:i + 2] for i in range(0, len(digits), 2)).upper()


# Returns: (host:port, 64 hex digits) of the server certificate trusted for ``account_id``
#   while the account still names that host:port; () for none.
def tls_pin(account_id: str, mine: dict | None = None) -> tuple[str, str]:
    if mine is None:
        mine = _read().get(account_id, {})
    at, pin = mine.get(_PIN_AT, ""), mine.get(_PIN, "")
    if not at or not re.fullmatch(r"[0-9a-f]{64}", pin) or at != pin_where(account_id, mine):
        return ()
    return at, pin


# Trusts the server certificate of SHA-256 fingerprint ``sha256`` for ``account_id`` at
# ``where`` (host:port), which must be where its saved settings name now. Errors: ValueError for
# an account that cannot be pinned, one naming no server or another one, or a fingerprint that
# is not one.
def trust_certificate(account_id: str, where: str, sha256: str) -> None:
    _account(account_id)
    if not pinnable(account_id):
        raise ValueError("its server's certificate cannot be trusted here")
    digits = pin_digits(sha256)
    with _locked():
        data = _read()
        mine = dict(data.get(account_id, {}))
        now = pin_where(account_id, mine)
        if not now:
            raise ValueError("it names no server yet")
        if where != now:
            raise ValueError("it names another server now")
        mine[_PIN_AT], mine[_PIN] = now, digits
        data[account_id] = mine
        _write(data)


# Forgets the server certificate trusted for ``account_id``. Returns: whether one was.
def forget_certificate(account_id: str) -> bool:
    _account(account_id)
    with _locked():
        data = _read()
        mine = dict(data.get(account_id, {}))
        had = bool(mine.pop(_PIN, None)) | bool(mine.pop(_PIN_AT, None))
        if had:
            if mine:
                data[account_id] = mine
            else:
                data.pop(account_id, None)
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
    # (The custom entries' own accounts after the kinds Haskap knows.)
    own = [i for i in (users if ids is None else ids) if i.startswith("custom-")]
    for a in [*ACCOUNTS.values(), *(x for x in map(ACCOUNTS.get, own) if x is not None)]:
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
            # Signed in with OAuth (Sign in on its Setup), not a pasted token, and when its last
            # sign-in ended (0 for none: harness.entries.mcp_oauth).
            "oauth": a.oauth is not None,
            "signed_in_at": _float(mine.get("_oauth_signed_in")) if a.oauth is not None else 0,
            "fields": [{"env": f.env, "label": f.label, "secret": f.secret, "file": f.file,
                        "required": f.required, "allows": f.allows, "set": bool(mine.get(f.env)),
                        "masked": (_masked(mine[f.env]) if f.secret else mine[f.env])
                        if mine.get(f.env) else ""} for f in a.fields
                       if a.oauth is None or f.env != a.oauth.token_env],
            "entries": users.get(a.id, []),
            # A database server's certificate trusted by its fingerprint (None for an account
            # that has no such server): where its settings name it, and the one trusted there.
            "certificate": ({"where": pin_where(a.id, mine),
                             "trusted": pin_shown(tls_pin(a.id, mine)[1])
                             if tls_pin(a.id, mine) else ""}
                            if pinnable(a.id) else None)})
    return out


# Returns: ``v`` as a number (0.0 for none or one that is not).
def _float(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# Returns: {account id: [names of the listed entries, and of the person's custom ones, that
#   declare it]}.
def _users() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    try:
        from harness.custom_entries import registry as custom
        from harness.entries import registry

        for e in (*registry.entries().values(), *custom.entries().values()):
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
        # A signed-in account's access token refreshed first when little of it is left.
        if a is not None and a.oauth is not None and mcp_oauth.fresh(i):
            saved = _read()
        mine = saved.get(i, {})
        if a is None or not all(mine.get(f.env) for f in a.fields if f.required):
            continue
        out.update({f.env: mine[f.env] for f in a.fields if mine.get(f.env) and not f.file})
        out.update({alias: mine[f.env] for f in a.fields if mine.get(f.env) and not f.file
                    for alias in f.also})
    # Its remote MCP servers' Basic credentials (manifest pack.remote_mcp basic_user_env), made
    # here for the run: "Basic <base64(login:password)>".
    pack = getattr(manifest, "pack", None)
    for r in (getattr(pack, "remote_mcp", None) or {}).values():
        if r.basic_user_env and out.get(r.basic_user_env) and out.get(r.token_env):
            from base64 import b64encode

            from harness.entries.manifest import basic_auth_env

            pair = f"{out[r.basic_user_env]}:{out[r.token_env]}".encode()
            out[basic_auth_env(r.token_env)] = "Basic " + b64encode(pair).decode()
    return out


# Returns: {variable: the file's content} of the connected accounts ``manifest`` declares whose
#   field is a file (Field.file), for its run only: written there as a private file.
def files_for(manifest) -> dict[str, str]:
    saved = _read()
    out: dict[str, str] = {}
    for i in getattr(manifest, "accounts", ()) or ():
        a = ACCOUNTS.get(i)
        mine = saved.get(i, {})
        if a is None or not all(mine.get(f.env) for f in a.fields if f.required):
            continue
        out.update({f.env: mine[f.env] for f in a.fields if f.file and mine.get(f.env)})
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


# Returns: Whether account name ``name`` is words for a person ("Telegram bot", "Your own MCP
#   server"), not a product's name alone ("Ahrefs", "Amplitude (EU)", "promptfoo Cloud"): more
#   than one word, one after the first a plain lower-case word.
def _name_is_words(name: str) -> bool:
    words = str(name or "").split()
    return len(words) > 1 and any(w.isalpha() and w[:1].islower() for w in words[1:])


# Returns: Whether field ``f``'s label is words for a person: not its variable's name with
#   spaces (the CLIs' "Ahrefs Api Key", made from AHREFS_API_KEY), nor one name of the
#   service's own ("SecretId").
def _label_is_words(f: Field) -> bool:
    import re

    label = str(f.label or "").strip()
    return bool(label) and label != f.env.replace("_", " ").title() \
        and not re.fullmatch(r"[A-Za-z]+[a-z][A-Z]\w*", label)


# Returns: Every text of the accounts a person reads on the page, each once (spaces folded):
#   each one's name when it is words (_name_is_words), what it does, its fields' labels that
#   are words (_label_is_words) and its setup steps. Not variable names, URLs or ids.
#   (harness.ui.words.catalog_keys lists them among the catalog's texts; shown says them.)
def person_texts() -> list[str]:
    out: dict[str, None] = {}
    for a in ACCOUNTS.values():
        texts = [a.name if _name_is_words(a.name) else "", a.what,
                 *(f.label for f in a.fields if _label_is_words(f)), *a.steps]
        for t in texts:
            t = " ".join(str(t or "").split())
            if t:
                out.setdefault(t, None)
    return list(out)


# Returns: Rows of status() or uses() as the page shows them, each a copy: their name (when it
#   is words), what, why, steps and field labels in the person's language
#   (harness.ui.words.catalog_text: the catalog catalogue's translation, else the English);
#   ids, variable names, URLs and every other key as they are. The rows status() and uses()
#   return stay English: what matches, models and logs read.
def shown(rows) -> list[dict]:
    from harness.ui.words import catalog_text

    out = []
    for row in rows or ():
        r = dict(row)
        known = ACCOUNTS.get(str(r.get("id") or ""))
        if r.get("name") and _name_is_words(r["name"]):
            r["name"] = catalog_text(r["name"])
        for k in ("what", "why"):
            if r.get(k):
                r[k] = catalog_text(r[k])
        if r.get("steps"):
            r["steps"] = [catalog_text(s) for s in r["steps"]]
        if r.get("fields"):
            fields = {f.env: f for f in known.fields} if known is not None else {}
            r["fields"] = [{**f, "label": catalog_text(f["label"])}
                           if f.get("label") and (f.get("env") not in fields
                                                  or _label_is_words(fields[f["env"]]))
                           else f for f in r["fields"]]
        out.append(r)
    return out


# DuckDB's and MotherDuck's accounts (adapters/duckdb_adapter, adapters/motherduck_adapter):
# the person's own database servers, each field the variable the client library reads, and
# their MotherDuck token. A server's host and port are what the run's way out reaches
# (manifest network.account_ports: PG_HOST on 5432, MYSQL_HOST on 3306, and the port the
# account names, which harness.entries.run reads as <prefix>_PORT beside a <prefix>_HOST:
# libpq's PGHOST and PGPORT are given again as PG_HOST and PG_PORT, MYSQL_TCP_PORT as
# MYSQL_PORT, for that alone).
ACCOUNTS.update({a.id: a for a in (
    # libpq's own variables, which DuckDB's postgres extension honours (ATTACH '' AS pg
    # (TYPE postgres), or a connection string naming only what differs).
    Account("postgres", "PostgreSQL server",
            "DuckDB reads and writes your own PostgreSQL database on your login.",
            (Field("PGHOST", "Server's host name or address (db.example.org, 192.168.1.20; "
                   "127.0.0.1 for this computer)", secret=False, also=("PG_HOST",)),
             Field("PGPORT", "Port, when not 5432", secret=False, required=False,
                   also=("PG_PORT",)),
             Field("PGDATABASE", "Database, when not your user name", secret=False,
                   required=False),
             Field("PGUSER", "User name", secret=False),
             Field("PGPASSWORD", "Password", required=False),
             Field("PGSSLMODE", "SSL mode, when not prefer (require, verify-full...)",
                   secret=False, required=False)),
            "https://www.postgresql.org/docs/current/libpq-envars.html",
            ("Enter your server's host and your login here.",
             ("In DuckDB's SQL: ATTACH '' AS pg (TYPE postgres); then SELECT * FROM "
              "pg.public.<table>;"))),
    # The variables DuckDB's mysql extension reads when its ATTACH names no such option.
    Account("mysql", "MySQL server",
            "DuckDB reads and writes your own MySQL or MariaDB database on your login.",
            (Field("MYSQL_HOST", "Server's host name or address (db.example.org, "
                   "192.168.1.20; 127.0.0.1 for this computer)", secret=False),
             Field("MYSQL_TCP_PORT", "Port, when not 3306", secret=False, required=False,
                   also=("MYSQL_PORT",)),
             Field("MYSQL_DATABASE", "Database", secret=False, required=False),
             Field("MYSQL_USER", "User name", secret=False),
             Field("MYSQL_PWD", "Password", required=False)),
            "https://duckdb.org/docs/stable/core_extensions/mysql",
            ("Enter your server's host and your login here.",
             ("In DuckDB's SQL: ATTACH '' AS my (TYPE mysql); then SELECT * FROM "
              "my.<table>;"))),
    # MotherDuck's access token, as its DuckDB extension reads it (motherduck_token, or
    # MOTHERDUCK_TOKEN); its use is billed to the person's MotherDuck plan.
    Account("motherduck", "MotherDuck",
            "DuckDB works with your MotherDuck databases on your MotherDuck account.",
            (Field("motherduck_token", "MotherDuck access token",
                   also=("MOTHERDUCK_TOKEN",)),),
            "https://app.motherduck.com/settings/tokens",
            ("In MotherDuck, open Settings, Access Tokens, and create a token.",
             "Paste it here; in DuckDB's SQL, ATTACH 'md:' then attaches your databases."),
            billed=True),
)})
# pr-agent's Jira Cloud ticket context (adapters/pr_agent_adapter): its own [jira] settings,
# each under the variable its settings read it from (jira__jira_site and the rest). Only Jira
# Cloud: its requests go to https://<site>.atlassian.net, or with a scoped token's cloud ID to
# Atlassian's API gateway (api.atlassian.com).
ACCOUNTS.update({a.id: a for a in (
    Account("jira", "Jira Cloud",
            "pr-agent reads the Jira tickets your pull requests name, as its ticket context.",
            (Field("JIRA__JIRA_SITE", "Your Jira Cloud site (the <site> in "
                   "https://<site>.atlassian.net)", secret=False),
             Field("JIRA__JIRA_API_EMAIL", "Your Atlassian account's email", secret=False),
             Field("JIRA__JIRA_API_TOKEN", "Atlassian API token"),
             Field("JIRA__CLOUD_ID", "Cloud ID, for a scoped token (optional)", secret=False,
                   required=False),
             Field("JIRA__PROJECT_KEYS", "Project keys to look up, when not all (PROJ,OPS)",
                   secret=False, required=False),
             Field("JIRA__JIRA_REQUIREMENTS_FIELD", "Custom field holding acceptance criteria "
                   "(customfield_10127), optional", secret=False, required=False)),
            "https://id.atlassian.com/manage-profile/security/api-tokens",
            ("Create an API token for your Atlassian account (read access to Jira is enough).",
             "Enter your site's name, your account's email and the token here.")),
)})
# The token the Lighthouse CI GitHub App (github.com/apps/lighthouse-ci) gives on its
# authorization page, which `lhci upload` sends with its status checks to the app's own
# service (LHCI_GITHUB_APP_TOKEN; adapters/lighthouse_ci_adapter).
ACCOUNTS.update({a.id: a for a in (
    Account("lhci-github-app", "Lighthouse CI GitHub App",
            "Lighthouse CI posts its results as GitHub status checks through its GitHub App, "
            "after you say yes to what it would post.",
            (Field("LHCI_GITHUB_APP_TOKEN", "The app's token"),),
            "https://github.com/apps/lighthouse-ci",
            (("Install and authorize the Lighthouse CI app for the repository's owner "
              "(an organization may need to approve it)."),
             "Copy the token its confirmation page shows and paste it here.")),
)})
# Servers of the person's own that VideoLingo and PaperQA reach at the address their account
# gives (each entry's network.account_ports reaches that URL's host on its port; one on this
# computer's loopback is listened for in the jail): VideoLingo's audio.cpp engine
# (whisper.audiocpp_url), PaperQA's nemotron-parse server (its reader's api_base), Qdrant
# server (its QdrantVectorStore's client) and Zotero desktop's local API (pyzotero's local
# mode, which reads each attachment from the Zotero data folder the API names).
ACCOUNTS.update({a.id: a for a in (
    Account("audio-cpp", "audio.cpp server",
            "VideoLingo recognises speech with Qwen3-ASR on your own audio.cpp server.",
            (Field("AUDIOCPP_URL", "Server address (http://127.0.0.1:8080)", secret=False),),
            "https://github.com/0xShug0/audio.cpp",
            (("Start audiocpp_server with the Qwen3-ASR and Qwen3-ForcedAligner GGUF models "
              "under the ids VideoLingo's start guide names (Qwen3-ASR-1.7B or -0.6B, "
              "Qwen3-ForcedAligner-0.6B)."), "Enter its address here.")),
    Account("nemotron-server", "nemotron-parse server",
            "PaperQA reads PDFs with nemotron-parse on your own server (a NIM on this "
            "computer or your network).",
            (Field("NEMOTRON_PARSE_URL", "Its OpenAI-compatible API address "
                   "(http://localhost:8000/v1)", secret=False),
             Field("NEMOTRON_PARSE_API_KEY", "Its API key, when it asks for one",
                   required=False)),
            "https://build.nvidia.com/nvidia/nemotron-parse/deploy",
            ("Run nemotron-parse's NIM (or another OpenAI-compatible server of it).",
             "Enter its API address here, with /v1.")),
    Account("qdrant-server", "Qdrant server",
            "PaperQA keeps its passages' vectors in your own Qdrant server.",
            (Field("QDRANT_SERVER_URL", "Server address (http://localhost:6333)",
                   secret=False),
             Field("QDRANT_SERVER_API_KEY", "Its API key, when it has one", required=False)),
            "https://qdrant.tech/documentation/quickstart/",
            ("Start your Qdrant server (its REST API is on port 6333).",
             "Enter its address here, and its API key if you set one.")),
    Account("zotero-desktop", "Zotero desktop",
            "PaperQA reads the papers of the Zotero library on this computer, through Zotero "
            "desktop's local API.",
            (Field("ZOTERO_LOCAL_URL", "Its local API's address (http://localhost:23119)",
                   secret=False),
             Field("ZOTERO_DATA_DIR", "Your Zotero data folder, which holds storage/ "
                   "(/home/you/Zotero)", secret=False)),
            "https://www.zotero.org/support/dev/web_api/v3/basics",
            (("In Zotero 7, open Settings, Advanced, and turn on \"Allow other applications "
              "on this computer to communicate with Zotero\"."),
             ("Enter its address and your Zotero data folder (Settings, Advanced, Files and "
             "Folders) here."))),
)})

# The password of the person's own cosign key (cosign generate-key-pair), which syft's attest
# signs with (its attest.password, SYFT_ATTEST_PASSWORD; syft gives it to cosign as
# COSIGN_PASSWORD). The key itself is a file of their Library (adapters/syft_adapter).
ACCOUNTS.update({a.id: a for a in (
    Account("cosign-key", "Cosign signing key",
            "Syft signs the SBOM it attaches to your container image with your own cosign key "
            "(from your Library), after you say yes.",
            (Field("SYFT_ATTEST_PASSWORD", "The key's password"),),
            "https://docs.sigstore.dev/cosign/key_management/signing_with_self-managed_keys/",
            (("Make a key pair with `cosign generate-key-pair` (or use yours) and add cosign.key "
             "to your Library."),
             "Enter the password you gave it here (a key made without one needs no account).")),
)})

# The person's GitHub Enterprise Server (its host and a personal access token on it), which
# pr-agent, Codex Security and Lighthouse CI reach in place of github.com: gh's own variables
# (GH_HOST, GH_ENTERPRISE_TOKEN); each adapter gives its tool the API address it reads
# (https://<host>/api/v3: pr-agent's github.base_url, Lighthouse CI's LHCI_GITHUB_API_HOST).
# Its host is reached on 443 (or GH_PORT) through each entry's network.account_ports.
ACCOUNTS.update({a.id: a for a in (
    Account("github-enterprise", "GitHub Enterprise Server",
            "pr-agent, Codex Security and Lighthouse CI work with your repositories on your "
            "own GitHub Enterprise Server instead of github.com.",
            (Field("GH_HOST", "Your server's host name (github.example.com)", secret=False),
             Field("GH_ENTERPRISE_TOKEN", "Personal access token on that server",
                   also=("GITHUB_ENTERPRISE_TOKEN",)),
             Field("GH_PORT", "Its HTTPS port, when not 443", secret=False, required=False),
             # Its server's own certificate authority, when its certificate is not from a
             # public one (a private CA): a run is given it as a file (its variable naming
             # it), its tools trusting it beside this computer's authorities, and the way out
             # trusting it for this server alone (harness.entries.intercept Service.ca_field).
             Field("GH_ENTERPRISE_CA_FILE", "Its certificate authority's certificate (PEM), "
                   "when the server's certificate is from your own CA", required=False,
                   file=True)),
            "https://docs.github.com/en/enterprise-server@latest/authentication",
            (("On your GitHub Enterprise Server, open Settings, Developer settings, Personal "
             "access tokens, and create a token for the repositories you want it to work on."),
             ("Enter the server's host name and paste the token here. If its certificate is "
             "from your organisation's own certificate authority, paste that authority's "
             "certificate (PEM) too."))),
)})

# The person's Bitbucket (Cloud or Data Center) access token, which Spec Kit writes into its
# ~/.specify/auth.json so its catalogue downloads from the person's Bitbucket host carry it
# (catalog_upstream/spec-kit authentication/bitbucket.py: a Bearer access token, or Basic with
# the Atlassian account email for a Bitbucket Cloud API token). Its host is reached on 443
# through the entry's network.account_ports (BITBUCKET_HOST).
ACCOUNTS.update({a.id: a for a in (
    Account("bitbucket", "Bitbucket",
            "Spec Kit downloads an extension, preset or integration from your private "
            "Bitbucket repositories with your access token.",
            (Field("BITBUCKET_TOKEN", "Bitbucket access token"),
             Field("BITBUCKET_HOST", "Your Bitbucket host (bitbucket.org for Bitbucket Cloud, "
                   "or your Data Center server's host)", secret=False),
             Field("BITBUCKET_USERNAME", "Your Atlassian account email (only for a Bitbucket "
                   "Cloud API token, which signs in with Basic auth)", secret=False,
                   required=False)),
            "https://support.atlassian.com/bitbucket-cloud/docs/create-an-access-token/",
            (("In Bitbucket, create a repository, project or workspace access token (Bitbucket "
              "Cloud) or an HTTP access token (Data Center) with read access."),
             ("Enter your Bitbucket host and paste the token here. For a Bitbucket Cloud API "
              "token, also enter the Atlassian account email it belongs to."))),
)})

# The person's Semantic Scholar API key (adapters/paper_qa_adapter): PaperQA's metadata lookups
# send it to api.semanticscholar.org as its x-api-key header when SEMANTIC_SCHOLAR_API_KEY is
# set (paperqa/clients/semantic_scholar.py), at the key's own rate limit instead of the one
# every caller without a key shares.
ACCOUNTS.update({a.id: a for a in (
    Account("semantic-scholar", "Semantic Scholar",
            "PaperQA looks its papers' details up on Semantic Scholar's API with your own key.",
            (Field("SEMANTIC_SCHOLAR_API_KEY", "Semantic Scholar API key"),),
            "https://www.semanticscholar.org/product/api#api-key-form",
            ("Request an API key on Semantic Scholar's API page; it is sent to you by email.",
             "Paste it here.")),
)})

# pr-agent's similar_issue on Pinecone (its [pinecone] api_key, cloud and region; its index
# codium-ai-pr-agent-issues made in the person's project as upstream makes it) and its Asana
# ticket context (its asana.api_token): adapters/pr_agent_adapter. The index's own host, which
# Pinecone gives it once made, is the one more host its data is reached on.
ACCOUNTS.update({a.id: a for a in (
    Account("pinecone", "Pinecone",
            "pr-agent keeps its index of your repository's issues in your Pinecone project, "
            "for its similar_issue tool.",
            (Field("PINECONE_API_KEY", "Pinecone API key"),
             Field("PINECONE_CLOUD", "Cloud of the index it makes (aws, gcp or azure), when "
                   "not aws", secret=False, required=False),
             Field("PINECONE_REGION", "Its region, when not us-east-1", secret=False,
                   required=False),
             Field("PINECONE_INDEX_HOST", "Its index's host, once Pinecone has made it "
                   "(codium-ai-pr-agent-issues-<id>.svc.<region>.pinecone.io)", secret=False,
                   required=False)),
            "https://app.pinecone.io",
            ("In Pinecone, open API keys and create a key for your project; paste it here.",
             ("Its first similar_issue run makes the index codium-ai-pr-agent-issues and "
              "names its host (also shown on the index's page in Pinecone): enter it here, "
              "then run it again."))),
    Account("asana", "Asana",
            "pr-agent reads the Asana tasks your pull requests link, as its ticket context.",
            (Field("ASANA_ACCESS_TOKEN", "Asana personal access token",
                   also=("ASANA__API_TOKEN",)),),
            "https://app.asana.com/0/my-apps",
            ("In Asana, open My apps (Developer console) and create a personal access token.",
             "Paste it here.")),
)})

# The person's keys in a key management service, which syft's attest signs with through
# cosign (its --key awskms://..., azurekms://..., hashivault://...: cosign's own KMS providers,
# each reading its SDK's own variables; adapters/syft_adapter). Google Cloud KMS keys
# (gcpkms://...) sign on the google-service-account account's JSON
# (GOOGLE_APPLICATION_CREDENTIALS). The key itself never leaves the service.
ACCOUNTS.update({a.id: a for a in (
    Account("aws-kms", "AWS KMS",
            "Syft signs the SBOM it attaches to your container image with your key in AWS KMS "
            "(awskms://), after you say yes.",
            (Field("AWS_ACCESS_KEY_ID", "AWS access key ID", secret=False),
             Field("AWS_SECRET_ACCESS_KEY", "AWS secret access key"),
             Field("AWS_SESSION_TOKEN", "AWS session token (temporary credentials only)",
                   required=False),
             Field("AWS_REGION", "Region (us-east-1), when the key's ARN does not name it",
                   secret=False, required=False)),
            "https://docs.sigstore.dev/cosign/key_management/overview/",
            (("Create an access key for an IAM user or role that may use the key (kms:Sign, "
             "kms:GetPublicKey, kms:DescribeKey)."),
             "Enter it here, and give the key as syft: --key awskms:///<its ARN or alias>."),
            billed=True),
    Account("azure-key-vault", "Azure Key Vault",
            "Syft signs the SBOM it attaches to your container image with your key in Azure Key "
            "Vault (azurekms://), after you say yes.",
            (Field("AZURE_TENANT_ID", "Tenant (directory) ID", secret=False),
             Field("AZURE_CLIENT_ID", "Application (client) ID", secret=False),
             Field("AZURE_CLIENT_SECRET", "Client secret")),
            "https://docs.sigstore.dev/cosign/key_management/overview/",
            (("Register an application (a service principal) and give it the Key Vault Crypto "
             "User role on the vault."),
             ("Enter its tenant ID, client ID and a client secret here, and give the key as "
              "syft: --key azurekms://<vault>.vault.azure.net/<key>.")),
            billed=True),
    # Its address is reached on its own port (8200, Vault's, unless it names another) through
    # syft's network.account_ports, even on a private address of the person's network.
    Account("hashicorp-vault", "HashiCorp Vault",
            "Syft signs the SBOM it attaches to your container image with your key in your "
            "Vault's (or OpenBao's) transit engine (hashivault://), after you say yes.",
            (Field("VAULT_ADDR", "Vault's address (https://vault.example.com:8200)",
                   secret=False),
             Field("VAULT_TOKEN", "A token that may sign with the key"),
             Field("VAULT_NAMESPACE", "Its namespace (Vault Enterprise), when it has one",
                   secret=False, required=False),
             Field("TRANSIT_SECRET_ENGINE_PATH", "The transit engine's path, when not "
                   "transit", secret=False, required=False)),
            "https://docs.sigstore.dev/cosign/key_management/overview/",
            (("Make a signing key in the transit engine (vault write -f transit/keys/<name> "
             "type=ecdsa-p256) and a token whose policy may read it and sign with it."),
             ("Enter Vault's address and the token here, and give the key as syft: --key "
             "hashivault://<name>."))),
)})

# The person's AWS account, which GuardDog's scan of an S3 path (package: <ecosystem>
# s3://bucket/key) downloads the objects with, as its CLI does on boto3's own variables
# (adapters/guarddog_adapter): the bucket's S3 hosts and STS in its region, for that run alone.
ACCOUNTS.update({a.id: a for a in (
    Account("aws", "AWS (S3)",
            "GuardDog scans the packages in your S3 bucket (s3://) on your AWS credentials.",
            (Field("AWS_ACCESS_KEY_ID", "AWS access key ID", secret=False),
             Field("AWS_SECRET_ACCESS_KEY", "AWS secret access key"),
             Field("AWS_SESSION_TOKEN", "AWS session token (temporary credentials only)",
                   required=False),
             Field("AWS_REGION", "The bucket's region, when not us-east-1", secret=False,
                   required=False, also=("AWS_DEFAULT_REGION",)),
             Field("AWS_ENDPOINT_URL", "An S3-compatible server's address, when not AWS "
                   "(MinIO, Cloudflare R2: https://host[:port])", secret=False,
                   required=False)),
            "https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_access-keys.html",
            (("Create an access key for an IAM user or role that may read the bucket "
             "(s3:GetObject, s3:ListBucket)."),
             ("Enter it here, with the bucket's region when it is not us-east-1, or your "
             "S3-compatible server's address, its own access key and its region (MinIO: "
             "us-east-1; Cloudflare R2: auto).")),
            billed=True),
)})

# The person's Microsoft accounts promptfoo reads test cases from (adapters/promptfoo_adapter:
# its testCaseReader's sharepoint.com and az:// sources), each under the variables promptfoo
# reads: SharePoint as their Microsoft Entra app, signed in with its certificate
# (src/microsoftSharepoint.ts: MSAL's client credentials at login.microsoftonline.com, then
# the site's REST API); Azure Blob Storage on its connection string (src/util/azureBlob.ts:
# BlobServiceClient.fromConnectionString), or as an Entra app with a client secret (its
# DefaultAzureCredential's EnvironmentCredential). Each one's hosts for that run alone.
ACCOUNTS.update({a.id: a for a in (
    Account("sharepoint", "SharePoint (an Entra app's certificate)",
            "promptfoo loads test cases from CSV files on your SharePoint site, signed in as "
            "your Microsoft Entra app with its certificate.",
            (Field("SHAREPOINT_BASE_URL", "Your SharePoint site's address "
                   "(https://yourcompany.sharepoint.com)", secret=False),
             Field("SHAREPOINT_TENANT_ID", "Tenant (directory) ID", secret=False),
             Field("SHAREPOINT_CLIENT_ID", "Application (client) ID", secret=False),
             Field("SHAREPOINT_CERT_PATH", "The app's certificate with its private key (one PEM "
                   "file: -----BEGIN PRIVATE KEY----- and -----BEGIN CERTIFICATE-----)",
                   file=True)),
            "https://learn.microsoft.com/en-us/sharepoint/dev/solution-guidance/"
            "security-apponly-azuread",
            (("Register an app in Microsoft Entra ID, give it SharePoint's Sites.Read.All "
             "application permission (admin consent), and upload its certificate."),
             ("Enter your site's address, the tenant and client IDs, and paste the PEM file with "
             "the certificate and its private key."))),
    Account("azure-storage", "Azure Blob Storage",
            "promptfoo loads test cases from blobs in your Azure Storage account "
            "(az://<account>/<container>/<blob>) on its connection string.",
            (Field("AZURE_STORAGE_CONNECTION_STRING", "Its connection string (with the "
                   "account key, or a shared access signature)"),),
            "https://learn.microsoft.com/en-us/azure/storage/common/"
            "storage-configure-connection-string",
            (("In the Azure portal, open the storage account's Access keys (or make a shared "
             "access signature with read access) and copy its connection string."),
             "Paste it here.")),
    Account("azure-app", "Microsoft Entra app (client secret)",
            "promptfoo loads test cases from Azure Blob Storage as your Microsoft Entra app.",
            (Field("AZURE_TENANT_ID", "Tenant (directory) ID", secret=False),
             Field("AZURE_CLIENT_ID", "Application (client) ID", secret=False),
             Field("AZURE_CLIENT_SECRET", "Client secret")),
            "https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app",
            (("Register an app in Microsoft Entra ID, give it the Storage Blob Data Reader role "
             "on the storage account, and make a client secret."),
             "Enter its tenant ID, client ID and the secret here.")),
)})

# Google's Custom Search JSON API on the person's own key and search engine, which Paper2All's
# poster (Paper2Poster's logo search, --use_google_search) reads from its own variables
# (adapters/paper2all_adapter); without it, it searches DuckDuckGo's images.
ACCOUNTS.update({a.id: a for a in (
    Account("google-custom-search", "Google Custom Search",
            "Paper2All's poster finds institution and conference logos with Google's Custom "
            "Search on your key.",
            (Field("GOOGLE_SEARCH_API_KEY", "Custom Search API key"),
             Field("GOOGLE_SEARCH_ENGINE_ID", "Search engine ID (cx)", secret=False)),
            "https://developers.google.com/custom-search/v1/overview",
            (("Create an API key with the Custom Search API enabled, and a Programmable Search "
             "Engine that searches the whole web, with image search on."),
             "Enter the key and the search engine's ID (cx) here."),
            billed=True),
)})
