# adapters/codex_adapter/extraction/build_spec.py
# Purpose: Builds the extracted Agent Spec of Codex CLI's "change" entry point as Haskap's
#   adapter runs it (codex exec, its features, hooks and sandbox as runner.py sets them):
#   one agent whose prompt, tools and request settings depend on the model it is given
#   (every model of the pinned catalogue, and the fallback any other model gets), and its
#   exact turn loop (model request with the transport and stream retry policies, routing on
#   what the model sent, tool dispatch through the PreToolUse hook, unified exec, write_stdin,
#   apply_patch and code mode, the context-window check and compaction, the end), every
#   branch point with its arms, typed inputs and outputs, and provenance.
#   Facts come from three methods that must agree: the declarations and prompt files of the
#   pinned source (models-manager/models.json, models-manager/prompt.md, the permissions,
#   collaboration-mode and compaction templates: harness.extract.declarations), the request
#   the pinned binary sends for each model (wire/<model>.json, captured by
#   `scripts/extract_entry.py codex capture` through harness.extract.wire; on Windows
#   wire/windows/<model>.json, its tools described for PowerShell), and the code of
#   the pinned source for the loop's rules and texts (each one checked to still be there).
#   Building fails when the source and the wire disagree. The document is Codex's on Linux
#   and macOS; metadata.haskap.windows holds what is different on Windows (agentspec.
#   for_system), from the same builder over the Windows wire and the source's Windows rules;
#   there the prompt files the binary embeds (include_str!) end each line with "\r\n", as its
#   Windows build sends them (_embedded).
# Used by: scripts/extract_entry.py (loaded from this file; ``build(entry)``), tests/extract.

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from harness.extract import agentspec as spec
from harness.extract import declarations

FLOW_ID = "codex.change"
HERE = Path(__file__).resolve().parent
WIRE = HERE / "wire"
WINDOWS_WIRE = WIRE / "windows"
FALLBACK_SLUG = "gpt-5.4"  # captured as the model the catalogue does not know
CAPTURE_TASK = "HX_CAPTURE_TASK: say done."


class SpecBuildError(ValueError):
    pass


# Returns: a branch arm (with why it cannot be reached, when it cannot).
def _arm(aid: str, reachable: bool = True, why: str = "") -> dict:
    return {"id": aid, "reachable": reachable, **({"why": why} if why else {})}


# Returns: The prompt file ``path`` of the pinned source as the pinned Codex embeds it
#   (include_str!) on the system the document is for: on Windows (``windows``) each line ended
#   by "\r\n" (its Windows build is made from a checkout whose text files end their lines
#   Windows' way, and sends its prompt.md, permissions and compaction templates so); elsewhere
#   as the file says.
def _embedded(path: Path, windows: bool) -> str:
    text = path.read_text(encoding="utf-8")
    return text.replace("\r\n", "\n").replace("\n", "\r\n") if windows else text


# Returns: The permissions developer message the pinned Codex sends for the sandbox text
#   ``sandbox`` and the approvals text ``approval``, as codex-rs/prompts/src/
#   permissions_instructions.rs assembles it (from_resolved, append_section): the sandbox's
#   trimmed at its end, the approvals' as given, each on a line of its own, the whole ended by
#   a newline, between its markers.
def _permissions_message(sandbox: str, approval: str) -> str:
    text = ""
    for section, given in ((sandbox.rstrip(), bool(sandbox.strip())), (approval, True)):
        if not given:
            continue
        if not text.endswith("\n"):
            text += "\n"
        text += section
    if not text.endswith("\n"):
        text += "\n"
    return "<permissions instructions>" + text + "</permissions instructions>"


# Returns: the source path ``rel``, after checking it still says every one of ``texts``.
def _require(root: Path, rel: str, *texts: str) -> str:
    text = (root / rel).read_text(encoding="utf-8")
    for t in texts:
        if t not in text:
            raise SpecBuildError(f"{rel} no longer says {t!r}")
    return f"codex-rs/{rel}"


# --- the context items: the captured first request, templated ----------------------------------

def _templated(text: str, rec: dict, instructions: str) -> object:
    """A captured string as a literal, the instructions reference, or a template."""
    if text == instructions:
        return {"$text": "$instructions"}
    subs: list[tuple[str, str]] = []
    for path, name in rec["paths"].items():
        if name == "<codex_home>":
            subs.append((path, "{{ codex_home }}"))
            # On Windows Codex also writes it with forward slashes (its skills' root).
            if "\\" in path:
                subs.append((path.replace("\\", "/"), "{{ codex_home | replace('\\\\', '/') }}"))
        elif name == "<cwd>":
            subs.append((path, "{{ cwd }}"))
    subs.append((CAPTURE_TASK, "{{ task }}"))
    m = re.search(r"<current_date>([^<]*)</current_date>", text)
    if m:
        subs.append((m.group(0), "<current_date>{{ current_date }}</current_date>"))
    m = re.search(r"<timezone>([^<]*)</timezone>", text)
    if m:
        subs.append((m.group(0), "<timezone>{{ timezone }}</timezone>"))
    hits = [(a, b) for a, b in subs if a in text]
    if not hits:
        return text
    pattern = re.compile("|".join(re.escape(a) for a, _ in sorted(hits, key=lambda x: -len(x[0]))))
    lookup = dict(hits)
    out, pos = [], 0
    for mm in pattern.finditer(text):
        if mm.start() > pos:
            out.append("{% raw %}" + text[pos:mm.start()] + "{% endraw %}")
        out.append(lookup[mm.group(0)])
        pos = mm.end()
    if pos < len(text):
        out.append("{% raw %}" + text[pos:] + "{% endraw %}")
    return {"$render": "".join(out)}


# Returns: a captured first request's input items as context templates.
def _context(rec: dict, instructions: str, tool_ids: dict) -> list:
    items = []
    for item in rec["body"]["input"]:
        item = json.loads(json.dumps(item))
        prefix = str(item.get("id", "")).split("_", 1)[0]
        if "id" in item:
            item["id"] = {"$id": prefix}
        if item.get("type") == "additional_tools":
            for ns in item["tools"]:
                ns["tools"] = {"$tools": [tool_ids[json.dumps(t, sort_keys=True)]
                                          for t in ns["tools"]]}
        for part in item.get("content") or []:
            if isinstance(part, dict) and "text" in part:
                part["text"] = _templated(part["text"], rec, instructions)
        items.append(item)
    return items


# --- tools ---------------------------------------------------------------------------------------

_IMPL = {"exec_command": "unified_exec", "write_stdin": "write_stdin",
         "apply_patch": "apply_patch", "view_image": "view_image",
         "exec": "code_mode_exec", "wait": "code_mode_wait",
         "request_user_input_async": "user_input_async",
         "send_message_to_user_async": "send_message_async"}

# The argument structs the handlers read (serde), by tool: codex-rs/core/src/tools/handlers/
# unified_exec.rs ExecCommandArgs + ExecCommandEnvironmentArgs, unified_exec/write_stdin.rs.
_FIELDS = {
    "exec_command": {
        "cmd": {"type": "string", "required": True},
        "workdir": {"type": "string", "optional": True, "default": None},
        "environment_id": {"type": "string", "optional": True, "default": None},
        "shell": {"type": "string", "optional": True, "default": None},
        "login": {"type": "bool", "optional": True, "default": None},
        "tty": {"type": "bool", "default": False},
        "yield_time_ms": {"type": "u64", "default": 10000},
        "timeout_ms": {"type": "u64", "optional": True, "default": None},
        "max_output_tokens": {"type": "usize", "optional": True, "default": None},
        "justification": {"type": "string", "optional": True, "default": None},
        "prefix_rule": {"type": "strings", "optional": True, "default": None},
        "sandbox_permissions": {"type": "string", "optional": True, "default": None},
        "additional_permissions": {"type": "any", "optional": True, "default": None},
    },
    "write_stdin": {
        "session_id": {"type": "i32", "required": True},
        "chars": {"type": "string", "default": ""},
        "yield_time_ms": {"type": "u64", "default": 250},
        "max_output_tokens": {"type": "usize", "optional": True, "default": None},
    },
    # view_image.rs ViewImageArgs + ToolEnvironmentArgs (a detail is still read where the tool's
    # schema no longer names one).
    "view_image": {
        "path": {"type": "string", "required": True},
        "detail": {"type": "string", "optional": True, "default": None},
        "environment_id": {"type": "string", "optional": True, "default": None},
    },
    # codex-rs/core/src/tools/code_mode/wait_handler.rs ExecWaitArgs.
    "wait": {
        "cell_id": {"type": "string", "required": True},
        "yield_time_ms": {"type": "u64", "default": 10000},
        "max_tokens": {"type": "usize", "optional": True, "default": None},
        "terminate": {"type": "bool", "default": False},
    },
    "request_user_input_async": {"questions": {"type": "any", "required": True}},
    # core/src/tools/handlers/send_message_to_user_async.rs SendMessageToUserAsyncArgs
    # (deny_unknown_fields).
    "send_message_to_user_async": {"message": {"type": "string", "required": True}},
}


# Returns: The nested tools a code-mode `exec` description lists, as Codex sends them to the
#   code-mode host (WireToolDefinition: the JavaScript name, the tool's own name and
#   namespace, its description with its typed declaration, freeform or function, no
#   schemas: codex-rs/core/src/tools/code_mode/execute_handler.rs).
def nested_tools(description: str) -> list[dict]:
    out = []
    namespace, ns_text = None, ""
    parts = re.split(r"^(#{2,3}) (.+)$", description, flags=re.MULTILINE)
    for i in range(1, len(parts) - 1, 3):
        level, title, body = parts[i], parts[i + 1].strip(), parts[i + 2].strip("\n")
        if level == "##":
            namespace, ns_text = title, body.split("\n\n### ")[0].strip()
            continue
        m = re.fullmatch(r"`([A-Za-z0-9_]+)`", title)
        if not m:
            continue
        name = m.group(1)
        if namespace and name.startswith(namespace + "__"):
            tool_name = {"name": name[len(namespace) + 2:], "namespace": namespace}
            text = f"{ns_text}\n\n{body}" if ns_text else body
        else:
            tool_name, text = {"name": name, "namespace": None}, body
        kind = "freeform" if re.search(r"\(input: string\)", body) else "function"
        out.append({"name": name, "tool_name": tool_name, "description": text, "kind": kind,
                    "input_schema": None, "output_schema": None})
    return sorted(out, key=lambda d: d["name"])


# Returns: the ServerTool component of a captured tool schema.
def _tool_component(tid: str, schema: dict, src: Path, windows: bool) -> dict:
    name = schema["name"]
    params = schema.get("parameters") or {}
    inputs = [spec.prop(k, str(v.get("type") or "string"), str(v.get("description") or ""))
              for k, v in (params.get("properties") or {}).items()]
    if schema.get("type") == "custom":
        inputs = [spec.prop("input", "string", "The freeform input (" +
                            str((schema.get("format") or {}).get("syntax") or "text") + ")")]
    h = {"wire_schema": schema, "implementation": _IMPL.get(name, "unknown"),
         "argument_fields": _FIELDS.get(name)}
    if name == "exec_command":
        h["runs"] = (("PowerShell (-NoProfile -Command, UTF-8 output asked for first)" if windows
                      else "a login bash (-lc unless login=false)")
                     + " in its own session, in cwd (or "
                     "workdir under it), with unified exec's environment; pipes with stdin "
                     "closed, stdout and stderr merged as their output arrives (writes made "
                     "at the same moment come in no fixed order), or a PTY when tty is true; "
                     "waited on "
                     "for the yield time; still running, it is kept as a session for "
                     "write_stdin")
        h["source"] = _require(src, "core/src/tools/handlers/unified_exec/exec_command.rs",
                               "intercept_apply_patch", "HookToolName::bash()")
    elif name == "write_stdin":
        h["source"] = _require(src, "core/src/tools/handlers/unified_exec/write_stdin.rs",
                               "write_stdin failed: {err}")
    elif name == "apply_patch":
        h["runs"] = ("the pinned binary's own apply_patch (codex --codex-run-as-apply-patch "
                     "PATCH, in cwd): verified, then applied")
        h["source"] = _require(src, "core/src/tools/handlers/apply_patch.rs",
                               "apply_patch verification failed: {parse_error}")
    elif name == "view_image":
        h["runs"] = ("the file read as it is and checked to be a whole PNG, JPEG, WebP or GIF; "
                     "within the model's budget it is shown byte for byte (a GIF as a PNG), "
                     "else scaled down to it (tools_runtime.view_image)")
        h["source"] = _require(src, "core/src/tools/handlers/view_image.rs",
                               "Return the original so history can resize it")
    elif name in ("exec", "wait"):
        h["runs"] = ("the pinned code-mode runtime (V8, codex-code-mode-host): its nested "
                     "tools are this agent's own tools, each through the same hooks")
        if name == "exec":
            h["nested_tools"] = nested_tools(schema.get("description") or "")
        h["source"] = _require(src, "core/src/tools/code_mode/mod.rs", "Script completed",
                               r"Script error:\n{error_text}")
    elif name == "request_user_input_async":
        h["runs"] = "accepted at once; headless, no answer ever arrives"
        h["answer"] = '{"accepted":true}'
    elif name == "send_message_to_user_async":
        h["runs"] = ("accepted at once, the turn going on (the message is shown as the agent's; "
                     "any reply would come as a new user message, and headless none comes)")
        h["deny_unknown_fields"] = True
        h["empty"] = "message must not be empty"
        h["answer"] = '{"accepted":true}'
        h["source"] = _require(src, "core/src/tools/handlers/send_message_to_user_async.rs",
                               "#[serde(deny_unknown_fields)]", "message must not be empty",
                               'r#"{"accepted":true}"#')
    return spec.component("ServerTool", tid, name, schema.get("description") or "",
                          haskap=h, inputs=inputs, outputs=[spec.prop("output", "string")])


# Returns: What unified exec does only on Windows, under the adapter's settings there (runner.py
#   WINDOWS_SETTINGS: no login shell), each rule checked to be in the source.
def _windows_rules(src: Path) -> dict:
    refused = "login shell is disabled by config; omit `login` or set it to false."
    return {
        "login_refused": refused,
        # CreateProcessW reports ERROR_DIRECTORY for a missing working directory. Its
        # description comes from Windows at run time, in the system's language.
        "workdir_error": 267,
        "windows_sources": [
            _require(src, "core/src/unified_exec/errors.rs",
                     "Failed to create unified exec process: {message}"),
            _require(src, "core/src/tools/handlers/unified_exec.rs", refused,
                     "None => allow_login_shell,"),
            _require(src, "core/src/unified_exec/mod.rs",
                     "WINDOWS_INITIAL_EXEC_YIELD_TIME_FLOOR_MS: u64 = 10_000"),
            _require(src, "core/src/shell.rs", 'args.push("-NoProfile".to_string());'),
            _require(src, "shell-command/src/powershell.rs",
                     "try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}"),
            _require(src, "shell-command/src/shell_detect.rs",
                     r'C:\Program Files\PowerShell\7\pwsh.exe')]}


# --- the document ---------------------------------------------------------------------------

# Returns: The agent's document, with its differences on Windows.
# Errors: SpecBuildError when the source and either wire disagree.
# Returns: How a model of catalogue settings ``info`` ({} for one the catalogue does not know) is
#   given images: the detail they are readied at (the feature unified_image_budget, on by default:
#   "original" for a model that can be asked for it or is sent Responses Lite requests, else
#   "high": core/src/image_preparation.rs), and whether the request says so (a Responses Lite one,
#   ``lite``, does not).
def _images(info: dict, lite: bool) -> dict:
    whole = bool(info.get("supports_image_detail_original") or info.get("use_responses_lite"))
    return {"detail": "original" if whole else "high", "send_detail": not lite}


# Returns: The rules view_image and the images a script shows go by, each checked to be in the
#   source.
def _image_rules(src: Path) -> dict:
    limits = {}
    text = (src / "utils/image/src/lib.rs").read_text(encoding="utf-8")
    for detail in ("high", "original"):
        m = re.search(detail.upper() + r"_DETAIL: Self = Self::ResizeWithLimits\("
                      r"PromptImageResizeLimits \{\s*max_dimension: ([0-9_]+),"
                      r"\s*max_patches: ([0-9_]+),", text)
        if not m:
            raise SpecBuildError(f"utils/image/src/lib.rs no longer gives {detail} its limits")
        limits[detail] = [int(g.replace("_", "")) for g in m.groups()]
    features = (src / "features/src/lib.rs").read_text(encoding="utf-8")
    for key, on in (("unified_image_budget", "true"), ("safe_image_decoder", "false"),
                    ("image_resize_notice", "false")):
        if not re.search(rf'key: "{key}",\s*stage: [^,]+,\s*default_enabled: {on},', features):
            raise SpecBuildError(f"features/src/lib.rs: {key} is no longer {on} by default")
    handler = "core/src/tools/handlers/view_image.rs"
    bad_detail = ("view_image.detail only supports `high` or `original`; omit `detail` for default "
                  "high resized behavior, got `{detail}`")
    invalid = "unable to process image: invalid or unsupported image data"
    omitted = "image content omitted because it could not be processed"
    return {
        # [the longest side in pixels, the most 32-pixel patches], by detail.
        "limits": limits,
        "details": ["high", "original"], "environments": ["local"],
        "bad_detail": bad_detail, "invalid": invalid,
        "not_found": "unable to locate image at `{path}`: {error}",
        "not_a_file": "image path `{path}` is not a file",
        "unreadable": "unable to read image at `{path}`: {error}",
        "unknown_environment": "unknown turn environment id `{environment_id}`",
        "script_image_omitted": omitted,
        "sources": [
            _require(src, handler, bad_detail, invalid,
                     "unable to locate image at `{model_visible_path}`: {error}",
                     "image path `{model_visible_path}` is not a file",
                     "unable to read image at `{model_visible_path}`: {error}"),
            _require(src, "core/src/image_preparation.rs", omitted),
            _require(src, "utils/image/src/lib.rs", "JpegEncoder::new_with_quality(&mut buffer, 85)",
                     "WebPEncoder::new_lossless", "FilterType::Triangle")],
    }


def build(entry) -> dict:
    doc = _document(entry, WIRE, windows=False)
    doc["metadata"]["haskap"]["windows"] = spec.differences(
        doc, _document(entry, WINDOWS_WIRE, windows=True))
    return doc


# Returns: The agent's document on one system, from the requests captured there (``wire``).
def _document(entry, wire: Path, *, windows: bool) -> dict:
    root = Path(entry.source_dir)
    src = root / "codex-rs"
    m = entry.manifest
    catalogue = declarations.read_codex_models(src / "models-manager" / "models.json")
    fallback_prompt = _embedded(src / "models-manager" / "prompt.md", windows)
    records = {p.stem: json.loads(p.read_text(encoding="utf-8"))
               for p in sorted(wire.glob("*.json"))}
    missing = sorted(set(catalogue) - set(records))
    if missing or FALLBACK_SLUG not in records:
        raise SpecBuildError(f"no capture for {missing or [FALLBACK_SLUG]} in {wire}: run "
                             "`scripts/extract_entry.py codex capture`"
                             + (" on Windows" if windows else ""))
    templates: dict[str, str] = {}
    tool_ids: dict[str, str] = {}
    tools: list[dict] = []
    profiles: dict[str, dict] = {}
    contexts: dict[str, list] = {}
    context_ids: dict[str, str] = {}
    problems: list[str] = []

    # Returns: the component id of ``schema`` (one component per distinct schema).
    def tool_id(schema: dict) -> str:
        key = json.dumps(schema, sort_keys=True)
        if key not in tool_ids:
            base = schema["name"]
            n = sum(1 for t in tools if t["name"] == base)
            tid = base if n == 0 else f"{base}.{n + 1}"
            tool_ids[key] = tid
            tools.append(_tool_component(tid, schema, src, windows))
        return tool_ids[key]

    for slug in [*catalogue, FALLBACK_SLUG]:
        rec = records[slug]
        body = rec["body"]
        lite = bool(body["input"]) and body["input"][0].get("type") == "additional_tools"
        declared = catalogue[slug].instructions if slug in catalogue else fallback_prompt
        # Method 1 (source) against method 2 (wire): the system prompt sent is the
        # catalogue's (or prompt.md for the fallback) without the plan-tool guidance, as
        # codex-rs/prompts/src/update_plan_instructions.rs renders it (update_plan is off).
        want = declarations.codex_without_update_plan(declared)
        # Where it is sent: the request's instructions field, or (0.171.0, every model) the
        # first developer message of the input, after the tool list item in code mode.
        in_field = "instructions" in body
        sent = body["instructions"] if in_field else body["input"][1 if lite else 0][
            "content"][0]["text"]
        if sent != want:
            problems.append(f"{slug}: the instructions sent are not the declared ones")
        templates[f"instructions.{slug}"] = sent
        if lite:
            offered = [tool_id(t) for ns in body["input"][0]["tools"] for t in ns["tools"]]
        else:
            offered = [tool_id(t) for t in body.get("tools") or []]
        ctx = _context(rec, sent, tool_ids)
        key = json.dumps(ctx, sort_keys=True)
        if key not in context_ids:
            context_ids[key] = f"context.{len(context_ids) + 1}"
            contexts[context_ids[key]] = ctx
        cid = context_ids[key]
        info = catalogue.get(slug)
        kind = "code_mode" if lite else ("direct" if any(
            t.startswith("apply_patch") for t in offered) else "fallback")
        request = {k: v for k, v in body.items()
                   if k not in ("model", "instructions", "input", "tools", "prompt_cache_key",
                                "client_metadata")}
        # The items every request starts with that are not history (core/src/client.rs: the
        # tool list in code mode and the system prompt, rebuilt for each request).
        prefix = (1 if lite else 0) + (0 if in_field else 1)
        profiles[slug if slug in catalogue else "fallback"] = {
            "kind": kind, "instructions": f"instructions.{slug}",
            "instructions_placement": "instructions" if in_field else "developer_message",
            "prefix_items": prefix,
            "tools": offered, "tools_placement": "additional_tools" if lite else "tools",
            "context": cid, "request": request, "headers": rec["headers"],
            "images": _images(catalogue[slug].settings if slug in catalogue else {}, lite),
            "context_window": info.context_window if info else 272000,
            "auto_compact_token_limit": (info.context_window if info else 272000) * 9 // 10,
            "truncation_tokens": (info.truncation_tokens if info else 10000),
            # Where it is kept beside this builder, whichever folder it was read from (a test
            # may read a changed copy).
            "captured": f"{'wire/windows' if windows else 'wire'}/{slug}.json",
        }
    # Method 1 against method 2: the permissions text in the first developer message.
    perm = _embedded(src / "prompts/templates/permissions/sandbox_mode/danger_full_access.md",
                     windows).replace("{{ network_access }}", "enabled")
    never = _embedded(src / "prompts/templates/permissions/approval_policy/never.md", windows)
    for slug, rec in records.items():
        mm = catalogue[slug].settings.get("model_messages") if slug in catalogue else None
        mm = mm or {}
        # A model may replace either text (codex-auto-review sends both empty); None keeps
        # the template.
        p_text = (mm.get("permissions") or {}).get("danger_full_access")
        a_text = (mm.get("approvals") or {}).get("never")
        p_text = perm if p_text is None else p_text
        a_text = never if a_text is None else a_text
        want = _permissions_message(p_text or "", a_text or "")
        sent = [p.get("text") for i in rec["body"]["input"] for p in i.get("content") or []
                if isinstance(p, dict) and str(p.get("text", "")).startswith(
                    "<permissions instructions>")]
        if sent != [want]:
            problems.append(f"{slug}: the permissions sent are not the templates'")
    compact_prompt = _embedded(src / "prompts/templates/compact/prompt.md", windows)
    summary_prefix = _embedded(src / "prompts/templates/compact/summary_prefix.md", windows)
    # The guidance a response stopped by the content filter adds to the history before it is
    # retried (core/src/responses_retry.rs, core/src/context/content_filter_guidance.rs): the
    # model's own (model_messages.content_filter_guidance) or the built-in text.
    mm_src = (src / "prompts/src/model_messages.rs").read_text(encoding="utf-8")
    m_cf = re.search(r'const CONTENT_FILTER_GUIDANCE: &str = "((?:[^"\\]|\\.)*)";', mm_src)
    if not m_cf:
        raise SpecBuildError("prompts/src/model_messages.rs no longer says CONTENT_FILTER_GUIDANCE")
    for slug in catalogue:
        own = (catalogue[slug].settings.get("model_messages") or {}).get(
            "content_filter_guidance")
        if own and own.strip():
            problems.append(f"{slug}: a guidance of its own for the content filter (not modelled)")
    if problems:
        raise SpecBuildError("source and wire disagree:\n" + "\n".join(problems))
    templates["compaction.prompt"] = compact_prompt
    templates["compaction.summary_prefix"] = summary_prefix
    templates["content_filter.guidance"] = ("<content_filter_guidance>\n"
                                            + json.loads(f'"{m_cf.group(1)}"')
                                            + "\n</content_filter_guidance>")

    # --- code facts the loop relies on (each still in the pinned source) ----------------------
    where = {
        "turn": _require(src, "core/src/session/turn.rs", "pub(crate) async fn run_turn(",
                         "should_roll_over", "needs_follow_up"),
        "retry_policy": _require(src, "model-provider-info/src/lib.rs",
                                 "DEFAULT_STREAM_MAX_RETRIES: u64 = 5",
                                 "DEFAULT_REQUEST_MAX_RETRIES: u64 = 4"),
        "transport": _require(src, "codex-client/src/retry.rs", "retry_5xx"),
        "errors": _require(src, "codex-api/src/api_bridge.rs", "server_is_overloaded",
                           "usage_limit_reached", "insufficient_quota"),
        "failed": _require(src, "codex-api/src/sse/responses_error.rs",
                           "parse_terminal_provider_error", "rate_limit_exceeded"),
        # The codes terminal on a failed response and an HTTP error alike (0.171.0).
        "terminal": _require(src, "codex-api/src/error.rs", '("context_length_exceeded", None'),
        # Which errors are retried, and how (protocol/src/error.rs, retry_policy).
        "retry_kinds": _require(src, "protocol/src/error.rs", "RetryPolicy::ServerDirected",
                                "CodexErrorDetails::ResponseIncomplete(_)",
                                "fn is_runtime_auth_denial("),
        "retry_after": _require(src, "http-client/src/retry_after.rs",
                                "pub fn from_header(value: &str)",
                                "httpdate::parse_http_date(value)"),
        "content_filter": _require(src, "core/src/responses_retry.rs",
                                   "CodexErrorDetails::ContentFilter",
                                   "ContentFilterGuidance {"),
        "compact_retry": _require(src, "core/src/compact.rs", "history.remove_first_item();",
                                  "let Some(delay) = e.retry_delay(retries) else {"),
        "prompt_prefix": _require(src, "core/src/client.rs", "BaseInstructionsFragment(",
                                  "input.splice(0..0, prefix);",
                                  "item.clear_encrypted_content();"),
        "last_message": _require(src, "exec/src/event_processor.rs",
                                 "last_agent_message.unwrap_or_default()"),
        "sse": _require(src, "codex-api/src/sse/responses.rs",
                        "stream closed before response.completed"),
        "registry": _require(src, "core/src/tools/registry.rs", "unsupported call: {",
                             "unsupported custom tool call: {"),
        "hooks": _require(src, "core/src/hook_runtime.rs",
                          "Command blocked by PreToolUse hook: {reason}. Command: {command}"),
        "hook_exit": _require(src, "hooks/src/events/pre_tool_use.rs", "Some(2) if"),
        "exec_out": _require(src, "core/src/tools/context.rs", "Chunk ID: {}",
                             "Process running with session ID {process_id}",
                             "Original token count: {original_token_count}"),
        "exec_env": _require(src, "core/src/unified_exec/process_manager.rs",
                             '("NO_COLOR", "1")', '("CODEX_CI", "1")'),
        "yield": _require(src, "core/src/unified_exec/mod.rs",
                          "MIN_YIELD_TIME_MS: u64 = 250", "MAX_YIELD_TIME_MS: u64 = 30_000",
                          "MIN_EMPTY_YIELD_TIME_MS: u64 = 5_000",
                          "DEFAULT_MAX_OUTPUT_TOKENS: usize = 10_000"),
        "patch_errors": _require(src, "apply-patch/src/parser.rs", '#[error("invalid patch: {0}")]',
                                 '#[error("invalid hunk at line {line_number}, {message}")]'),
        "truncation": _require(src, "utils/output-truncation/src/lib.rs",
                               "Warning: truncated output (original token count:"),
        "compact": _require(src, "core/src/compact.rs", "SUMMARY_PREFIX"),
        "context_window": _require(src, "protocol/src/openai_models.rs",
                                   "auto_compact_token_limit"),
        "args": _require(src, "core/src/tools/handlers/mod.rs",
                         "failed to parse function arguments: {err}"),
        "models": _require(src, "models-manager/src/manager.rs", "find_model_by_longest_prefix"),
        "code_mode": _require(src, "core/src/tools/code_mode/mod.rs",
                              "Script running with cell ID {cell_id}", "Script terminated",
                              "Script failed"),
        "code_mode_desc": _require(src, "code-mode-protocol/src/description.rs",
                                   "exec expects raw JavaScript source text (non-empty)",
                                   "exec pragma must be followed by JavaScript source"),
    }
    exec_env = {"NO_COLOR": "1", "TERM": "dumb", "LANG": "C.UTF-8", "LC_CTYPE": "C.UTF-8",
                "LC_ALL": "C.UTF-8", "COLORTERM": "", "PAGER": "cat", "GIT_PAGER": "cat",
                "GH_PAGER": "cat", "CODEX_CI": "1"}

    # --- the adapter's configuration (runner.py) ---------------------------------------------
    # The hook command as runner.py sets it, its folder named relative to adapters/ (the
    # executor puts in this checkout's: {adapters}).
    shared = "{adapters}/_shared/injail"
    runner_text = (Path(entry.adapter_dir) / "runner.py").read_text(encoding="utf-8")
    # Its sub-agents are off in the original it is compared with (runner.py's
    # without_subagents: agents.enabled=false, as an orchestrator's agent runs it).
    for needed in ('"^Bash$"', "HOOK_TIMEOUT = 120", "danger-full-access",
                   "approval_policy=\"never\"", "def without_subagents",
                   "command_env_exclude(*(held or ())),",
                   'WINDOWS_SETTINGS = ("allow_login_shell=false",)'):
        if needed not in runner_text:
            raise SpecBuildError(f"runner.py no longer sets {needed}")
    # The commands' environment as Codex builds it under the adapter's settings
    # (codex-rs/protocol/src/shell_environment.rs create_env): every variable the process has
    # (inherit "all"), its default *KEY*/*SECRET*/*TOKEN* exclusion not applied (the policy's
    # ignore_default_excludes defaults to true: config/src/shell_environment_policy.rs), and
    # the adapter's exclude (runner.py COMMAND_ENV_EXCLUDE: the grant's variable) left out. (What
    # it adds there on Windows the extracted agent's own program leaves out itself:
    # harness/host/extracted_injail.py.)
    from adapters.codex_adapter import runner as codex_runner
    from harness.subscription import search_gate_check

    env_policy = {"inherit": "all", "ignore_default_excludes": True,
                  "default_excludes": ["*KEY*", "*SECRET*", "*TOKEN*"],
                  "exclude": [codex_runner.KEY_ENV],
                  "sources": [_require(src, "config/src/shell_environment_policy.rs",
                                       "toml.ignore_default_excludes.unwrap_or(true)",
                                       "EnvironmentVariablePattern::new_case_insensitive"),
                              _require(src, "protocol/src/shell_environment.rs",
                                       'new_case_insensitive("*KEY*")',
                                       "Step 3 - Apply custom excludes.")]}
    hook_argv = ["{python}", "-I", f"{shared}/pretooluse_hook.py", shared]
    hook = {"event": "PreToolUse", "matcher": "^Bash$",
            "hooks": [{"type": "command", "timeout": 120,
                       "command": (search_gate_check.powershell_command(hook_argv) if windows
                                   else shlex.join(["/usr/bin/python3", *hook_argv[1:]]))}]}

    settings = {
        "model": {"type": "string", "default": "gpt-5.5", "set_by": "the workflow (-m)",
                  "description": "The model; its profile is the catalogue's longest slug that "
                                 "prefixes it (or its suffix after one provider/ segment), "
                                 "else the fallback."},
        "strip_provider": {"type": "boolean", "default": True,
                           "set_by": "the adapter (the provider/ prefix is dropped)"},
        "cwd": {"type": "string", "default": "", "set_by": "the run (-C, the workspace)"},
        "codex_home": {"type": "string", "default": "", "set_by": "the adapter (CODEX_HOME)"},
        "shell_program": {"type": "string",
                          "default": "powershell" if windows else "/bin/bash",
                          "set_by": "the user's shell (bash in its jail; on Windows PowerShell, "
                                    "found as Codex finds it)"},
        "shell_name": {"type": "string", "default": "powershell" if windows else "bash",
                       "set_by": "the user's shell"},
        "timezone": {"type": "string", "default": "", "set_by": "the host (IANA name)"},
        "current_date": {"type": "string", "default": "", "set_by": "the host's clock"},
        "hooks": {"type": "array", "default": [hook], "set_by": "the adapter (-c hooks...)"},
        "apply_patch_program": {"type": "string", "default": "",
                                "set_by": "the pinned binary (toolchains.codex())"},
        "code_mode_host_program": {"type": "string", "default": "",
                                   "set_by": "the pinned codex-code-mode-host"},
        "image_program": {"type": "array", "default": [],
                          "set_by": "the host: harness/extract/images.py on an interpreter with "
                                    "Pillow, for one whose own has none"},
        "command_env": {"type": "object", "default": {},
                        "set_by": "the jail's environment the commands inherit (the "
                                  "executor applies tools_runtime.unified_exec.env_policy)"},
    }
    state = {
        "history": {"type": "array", "initial": [],
                    "description": "The input items of the next request, in order."},
        "messages": {"type": "array", "initial": []},
        "submission": {"type": "string", "initial": ""},
        "initial_count": {"type": "integer", "initial": 0},
        "n_requests": {"type": "integer", "initial": 0},
        "calls": {"type": "array", "initial": []},
        "n_calls": {"type": "integer", "initial": 0},
        "end_turn_false": {"type": "boolean", "initial": False},
        "stream_error": {"type": "string", "initial": ""},
        "stream_retries": {"type": "integer", "initial": 0},
        "last_total_tokens": {"type": "integer", "initial": 0},
        "after_model": {"type": "integer", "initial": 0},
        "context_tokens": {"type": "integer", "initial": 0},
        "auto_compact_limit": {"type": "integer", "initial": 0},
        "last_agent_message": {"type": "string", "initial": None},
    }
    retry = {
        "transport": {"max_retries": 4, "base_delay_ms": 200, "jitter": "0.9-1.1",
                      "resends": "the same request, on an HTTP status of 500 or more (and on "
                                 "a connection or timeout error); Retry-After is honoured",
                      "source": where["transport"]},
        "stream": {"max_retries": 5, "base_delay_ms": 200, "jitter": "0.9-1.1",
                   "resends": "the request rebuilt from history (items already received are "
                              "kept, calls already received are run first)",
                   "source": where["retry_policy"]},
        "errors": {
            # After the transport's resends (a status of 500 or more), how the stream policy
            # takes an HTTP error (codex-api/src/api_bridge.rs, then protocol/src/error.rs
            # retry_policy): 400 (any body) and 429 never again; 503 overloaded or out of
            # policy capacity, and 429, are server-directed (again only when the server says
            # when: a Retry-After, ``with_retry_after``); a 401 or 403 runtime
            # denial, the 403 codes that end a turn and 404 model_not_found never again;
            # any other status again.
            "http": [
                {"status": 400, "then": "fatal", "kind": "http_400"},
                # A 429 for a usage limit or quota (or flex capacity) is never tried again,
                # whatever the server advises; any other is the transport's retry limit,
                # server-directed.
                {"status": 429, "codes": ["usage_limit_reached", "usage_not_included",
                                          "insufficient_quota", "credit_balance_exhausted",
                                          "organization_spend_limit_exceeded",
                                          "project_spend_limit_exceeded",
                                          "organization_usage_limit_exceeded",
                                          "flex_unavailable"],
                 "then": "fatal", "kind": "http_429"},
                {"status": 429, "then": "fatal", "kind": "http_429",
                 "with_retry_after": "retry"},
                {"status": 503, "codes": ["server_is_overloaded", "policy_capacity_unavailable"],
                 "then": "fatal", "kind": "http_503_overloaded", "with_retry_after": "retry"},
                {"status": 401, "codes": ["runtime_assertion_invalid", "runtime_instance_paused",
                                          "runtime_instance_revoked",
                                          "invalid_agent_instance_assertion"],
                 "then": "fatal", "kind": "http_fatal"},
                {"status": 403, "codes": ["runtime_assertion_invalid", "runtime_instance_paused",
                                          "runtime_instance_revoked",
                                          "invalid_agent_instance_assertion",
                                          "inference_hook_denied", "model_not_found",
                                          "misalignment_policy_violation",
                                          "invalid_workspace_selected",
                                          "codex_workspace_access_denied",
                                          "access_program_not_enabled"],
                 "then": "fatal", "kind": "http_fatal"},
                {"status": 404, "codes": ["model_not_found"], "then": "fatal",
                 "kind": "http_fatal"},
                {"status_at_least": 500, "then": "retry", "kind": "http_5xx"},
            ],
            "http_otherwise": {"then": "retry", "kind": "http_status"},
            # A failed response (codex-api/src/sse/responses_error.rs and error.rs
            # parse_terminal_provider_error, then retry_policy).
            "failed": [
                {"codes": ["context_length_exceeded"], "then": "fatal",
                 "kind": "failed_context_length"},
                {"codes": ["inference_hook_denied", "invalid_access_program",
                           "unsupported_access_program", "content_policy_violation",
                           "access_program_not_enabled", "budget_reached", "audio_too_large",
                           "audio_too_short", "invalid_audio", "invalid_audio_data",
                           "invalid_audio_format", "missing_audio_sample_rate",
                           "flex_unavailable", "model_not_found", "insufficient_quota",
                           "credit_balance_exhausted", "organization_spend_limit_exceeded",
                           "project_spend_limit_exceeded", "usage_not_included", "cyber_policy",
                           "bio_policy", "misalignment_policy_violation", "invalid_prompt"],
                 "then": "fatal", "kind": "failed_fatal"},
                {"codes": ["server_is_overloaded", "policy_capacity_unavailable"],
                 "then": "fatal", "kind": "failed_overloaded", "with_retry_after": "retry"},
                {"codes": ["rate_limit_exceeded", "slow_down"], "then": "retry",
                 "kind": "failed_rate_limit"},
            ],
            "failed_otherwise": {"then": "retry", "kind": "failed_retryable"},
            # An incomplete response (codex-api/src/sse/responses.rs): interrupted asks for a
            # follow-up; stopped by the content filter, retried with the guidance added to the
            # history first (``record``); for any other reason, the turn ends.
            "incomplete": {"interrupted": {"then": "ok", "kind": "incomplete_interrupted"},
                           "content_filter": {
                               "then": "retry", "kind": "incomplete_content_filter",
                               "record": {"type": "message", "id": {"$id": "msg"},
                                          "role": "developer",
                                          "content": [{"type": "input_text",
                                                       "text": {"$text":
                                                                "content_filter.guidance"}}]},
                               "source": where["content_filter"]},
                           "*": {"then": "fatal", "kind": "incomplete_other"}},
            "closed_early": {"then": "retry", "kind": "closed_early"},
            "with_retry_after": ("a server-directed error (a rule's with_retry_after) is tried "
                                 "again only when the server gave a Retry-After (an HTTP "
                                 "error's header, or a failed response's error.headers: "
                                 "seconds or an HTTP date), else it ends the turn; any retry "
                                 "waits as long as a Retry-After says, else its backoff"),
            "retry_after_source": where["retry_after"],
            "sources": [where["errors"], where["failed"], where["terminal"], where["sse"],
                        where["retry_kinds"]],
        },
    }
    dispatch = {
        "unsupported": "unsupported call: {name}",
        "unsupported_custom": "unsupported custom tool call: {name}",
        "bad_arguments": "failed to parse function arguments: {error}",
        "hook_blocked": "Command blocked by PreToolUse hook: {reason}. Command: {command}",
        "order": "the response's items are kept first, then one output per call, in the "
                 "calls' order",
        "sources": [where["registry"], where["hooks"], where["args"]],
    }
    image_rules = _image_rules(src)
    tools_runtime = {
        "view_image": image_rules,
        "unified_exec": {
            "env": exec_env, "env_policy": env_policy,
            "login_by_default": not windows,
            # (An answer to write_stdin waits from the same least time on every system.)
            "min_yield_ms": 250, "min_command_yield_ms": 10000 if windows else 250,
            "max_yield_ms": 30000, "min_empty_yield_ms": 5000, "max_background_ms": 300000,
            "default_max_output_tokens": 10000, "session_ids": "random in 1000..100000",
            "format": {"chunk": "Chunk ID: {chunk_id}", "wall_time": "Wall time: {seconds} seconds",
                       "exited": "Process exited with code {exit_code}",
                       "running": "Process running with session ID {session_id}",
                       "original_tokens": "Original token count: {count}", "output": "Output:"},
            "unknown_session": "write_stdin failed: Unknown process id {session_id}",
            # Asking for more than the sandbox gives: rejected, approval being never
            # (exec_command.rs, prompt_is_rejected_by_policy).
            "escalation_rejected": ("approval policy is Never; reject command \u2014 you "
                                    "cannot ask for escalated permissions if the approval "
                                    "policy is Never"),
            "escalating": ["require_escalated", "with_additional_permissions"],
            "environments": ["local"],
            "unknown_environment": "unknown turn environment id `{environment_id}`",
            "shell_argument": "a shell the model names runs as found on PATH by its name",
            "spawn_failed": ('exec_command failed: CreateProcess { message: "Rejected(\\"Failed '
                             'to create unified exec process: '
                             + ('{os_error}' if windows else 'No such file or directory (os error 2)')
                             + '\\")" }'),
            "sources": [where["exec_out"], where["exec_env"], where["yield"],
                        where["truncation"]],
            **(_windows_rules(src) if windows else {}),
        },
        "code_mode": {
            "host": "codex-code-mode-host --listen stdio, beside the pinned binary",
            "protocol": "a u32 little-endian length, then JSON (codex-rs/code-mode-protocol/"
                        "src/host): connection/hello, session/open, session/execute, "
                        "session/wait, session/terminate; delegate/request tool/invoke and "
                        "notification/send answered by the agent",
            "optional_capabilities": ["session-cell-execution-resource-limits",
                                      "yield-observation"],
            "default_max_output_tokens": 10000,
            "output": "[status, 'Wall time <s, one decimal> seconds', 'Output:'] as the first "
                      "text, then the script's content, then 'Script error:\n<error>' when it "
                      "failed; one text alone is sent as a string",
            "images": "each image(...) is a content item of the output, readied as view_image's is; "
                      "with one among them, texts are cut one by one and images kept",
            "image_omitted": image_rules["script_image_omitted"],
            "notify": "each notify(text) is one more output of the call: {type: "
                      "custom_tool_call_output, call_id, name: exec, output: text}",
            "empty_source": ("exec expects raw JavaScript source text (non-empty). Provide JS "
                             "only, optionally with first-line `// @exec: {\"yield_time_ms\": "
                             "10000, \"max_output_tokens\": 1000}`."),
            "pragma_errors": {
                "no_source": "exec pragma must be followed by JavaScript source on subsequent "
                             "lines",
                "not_object": "exec pragma must be a JSON object with supported fields "
                              "`yield_time_ms` and `max_output_tokens`",
                "unknown_key": "exec pragma only supports `yield_time_ms` and "
                               "`max_output_tokens`; got `{key}`"},
            "nested_results": {"exec_command": "{chunk_id, wall_time_seconds, exit_code?, "
                                               "session_id?, original_token_count, output}",
                               "view_image": "{image_url (the file as it is), detail?}",
                               "apply_patch": "{}", "clock__curr_time": "{current_time}"},
            "sources": [where["code_mode"], where["code_mode_desc"]],
        },
        "apply_patch": {
            "argv1": "--codex-run-as-apply-patch",
            "applied": "Exit code: 0\nWall time: 0 seconds\nOutput:\n{output}",
            "failed": "apply_patch verification failed: {error}",
            # The pinned binary's own apply_patch words a parse error for a terminal; the
            # handler shows the error's Display (codex-rs/apply-patch/src/parser.rs, lib.rs).
            "cli_errors": [[r"^Invalid patch: (.*)$", r"invalid patch: \1"],
                           [r"^Invalid patch hunk on line (\d+): (.*)$",
                            r"invalid hunk at line \1, \2"]],
            "heredoc": r"(?:cd (?P<dir>[^\s&;|]+) && )?apply_patch <<'?EOF'?\n(?P<patch>.*\n)EOF\n?",
        },
    }
    compaction = {
        "prompt_item": {"type": "message", "role": "user",
                        "content": [{"type": "input_text", "text": compact_prompt}]},
        "summary_prefix": "compaction.summary_prefix",
        "request": "the turn's request with no tools (in code mode, no tool list item either), "
                   "parallel_tool_calls false, and the compaction prompt as one more user "
                   "message",
        "tool_list": "left_out",
        "on_error": ("as a model reply: a retried error is tried again (the stream policy's "
                     "retries, counted afresh for the compaction), any other ends the turn; one "
                     "that overflows the context window (a code of ``trim_codes``, on a failed "
                     "response or an HTTP 400) is tried again at once with the oldest history "
                     "item after the request's prefix left out (with its call or output), its "
                     "retries counted afresh, while more than that prompt is left"),
        "trim_codes": ["context_length_exceeded"],
        "retry_source": where["compact_retry"],
        "replacement": "the first context items again, every user message of the turn (the "
                       "task), then one user message: the summary prefix, a new line, and "
                       "the model's last message",
        "source": where["compact"],
    }
    # What of an output item is kept and sent back (protocol/src/models.rs ResponseItem, each
    # optional field when it came; to a provider that is not OpenAI, core/src/client.rs clears
    # every encrypted_content but a reasoning item's, the encrypted function arguments and the
    # internal metadata passthrough).
    history_items = {
        "message": {"fields": ["type", "status", "id", "role", "content", "phase"],
                    "content_fields": ["type", "text", "annotations", "logprobs"]},
        "reasoning": {"fields": ["type", "id", "summary", "content", "encrypted_content"],
                      "defaults": {"content": None}},
        "function_call": {"fields": ["type", "status", "id", "name", "namespace", "arguments",
                                     "call_id"]},
        "custom_tool_call": {"fields": ["type", "id", "status", "call_id", "name", "namespace",
                                        "input"]},
        "source": where["prompt_prefix"],
    }

    inputs = [spec.prop("task", "string", "What to change, as the person wrote it.")]
    outputs = [
        spec.prop("exit_status", "string", "completed (exit 0) or failed (exit 1).",
                  examples=["completed", "failed"]),
        spec.prop("summary", "string", "The last agent message (last_message.md); written "
                                       "only when the turn completed."),
        spec.prop("change", "object", "The changes its tools made to the workspace."),
    ]
    llm_config = spec.component(
        "OpenAiCompatibleConfig", "llm_config", "the run's model",
        "Chosen by the workflow, reached through Haskap's proxy with the OpenAI Responses API "
        "(streamed, store false).", haskap={
            "api": "openai-responses", "model": "chosen by the workflow",
            "request_fields": "per model: metadata.haskap.profiles[*].request",
            "headers": "per model: metadata.haskap.profiles[*].headers"},
        model_id=None, url=None, default_generation_parameters={})
    provenance = {
        "repo": m.upstream.repo, "commit": m.upstream.commit, "tag": m.upstream.tag,
        "licence": m.upstream.licence, "authors": m.upstream.authors,
        "notice": (root / "NOTICE").read_text(encoding="utf-8").strip(),
        "licence_text": "Apache License 2.0: " + root.joinpath("LICENSE").read_text(
            encoding="utf-8").splitlines()[0].strip(),
        "modified": False, "modifications": [],
        "configured_by_adapter": [
            ("codex exec --json --ephemeral --ignore-user-config --ignore-rules "
            "--skip-git-repo-check --dangerously-bypass-hook-trust -m <model> -C <workspace>"),
            "approval_policy=never, sandbox_mode=danger-full-access (Haskap's jail confines it)",
            ("web_search=disabled, agents.enabled=false, project_doc_max_bytes=0, "
            "request_user_input off"),
            ("every feature off but hooks, shell_tool, unified_exec, unified_exec_tty, "
            "shell_snapshot, write_stdin_approval, code_mode, code_mode_only, code_mode_host"),
            "hooks.PreToolUse: ^Bash$ -> Haskap's command check",
            ("shell_environment_policy.exclude=" + json.dumps(env_policy["exclude"])
             + " (the grant token never reaches a command)"),
            "model provider 'haskap': Responses API at Haskap's proxy, no websockets"],
    }
    agent = spec.component(
        "Agent", "codex.agent", "Codex",
        "OpenAI's coding agent: it runs commands and edits files in the workspace until the "
        "task is done, in one turn.",
        haskap={"provenance": provenance, "loop": FLOW_ID,
                "system_prompt_by_model": {s: p["instructions"] for s, p in profiles.items()},
                "tools_by_model": {s: p["tools"] for s, p in profiles.items()}},
        llm_config=spec.ref("llm_config"),
        system_prompt=templates[profiles["gpt-5.5"]["instructions"]],
        tools=[spec.ref(t["id"]) for t in tools], inputs=inputs, outputs=outputs)

    # Returns: branch-arm pairs as lists.
    def rec(*pairs):
        return [list(p) for p in pairs]

    nodes = [
        spec.node("StartNode", "start", inputs=inputs, outputs=inputs,
                  haskap={"op": "begin", "source": where["models"],
                          "chooses": "the model's profile (metadata.haskap.models)"}),
        spec.node("ToolNode", "context", name="first input items",
                  haskap={"op": "init_context",
                          "items": "metadata.haskap.contexts[profile.context]: the tool list "
                                   "(code mode) and the system prompt (the request's prefix, "
                                   "profile.prefix_items: rebuilt for every request), the "
                                   "skills and "
                                   "permissions (and collaboration mode) developer message, the "
                                   "environment context and the task",
                          "source": where["turn"]}),
        spec.node("LlmNode", "sample", name="model request", llm_config=spec.ref("llm_config"),
                  prompt_template="", outputs=[spec.prop("response", "object")],
                  haskap={"op": "sample", "on_error": "failed",
                          "retry": "metadata.haskap.retry", "source": where["turn"],
                          "errors": {"records": []},
                          "keeps": "every output item (metadata.haskap.history_items)"}),
        spec.node("BranchingNode", "route", name="what did the model send?",
                  mapping={"tools": "tools", "tools_retry": "tools_retry", "retry": "retry"},
                  haskap={"op": "route", "source": where["turn"],
                          "rules": [
                              {"branch": "tools_retry",
                               "when": "stream_error != '' and n_calls > 0"},
                              {"branch": "retry", "when": "stream_error != ''"},
                              {"branch": "tools", "when": "n_calls > 0 or end_turn_false"}],
                          "records": {"tools": rec(("turn.next", "tool_calls")),
                                      "default": rec(("turn.next", "final"))}}),
        spec.node("ToolNode", "tools", name="run the tool calls",
                  haskap={"op": "run_tool_calls", "dispatch": "metadata.haskap.dispatch",
                          "runtime": "metadata.haskap.tools_runtime",
                          "source": where["registry"]}),
        spec.node("BranchingNode", "token_status", name="context window full?",
                  mapping={"retry": "retry", "compact": "compact"},
                  haskap={"op": "token_status", "source": where["context_window"],
                          "tokens": "the last response's total_tokens plus the items after "
                                    "the last model item (UTF-8 bytes / 4)",
                          "rules": [{"branch": "retry", "when": "stream_error != ''"},
                                    {"branch": "compact",
                                     "when": "context_tokens >= auto_compact_limit"}],
                          "records": {"compact": rec(("context.check", "compact")),
                                      "default": rec(("context.check", "below_limit"))}}),
        spec.node("LlmNode", "compact", name="compact the history",
                  llm_config=spec.ref("llm_config"), prompt_template="",
                  haskap={"op": "compact", "on_error": "failed",
                          "compaction": "metadata.haskap.compaction",
                          "errors": {"records": []}}),
        spec.node("EndNode", "completed", branch_name="completed", outputs=outputs,
                  haskap={"op": "finish", "exit_status": "completed", "process_exit": "0",
                          "writes": "last_message.md: the last agent message ('' if none)",
                          "last_message": "last_agent_message"}),
        # codex exec opens its -o file before the turn starts and writes the last agent
        # message, '' when there is none (exec/src/lib.rs, event_processor.rs).
        spec.node("EndNode", "failed", branch_name="failed", outputs=outputs,
                  haskap={"op": "finish", "exit_status": "failed", "process_exit": "1",
                          "writes": "last_message.md, empty", "last_message": "",
                          "source": where["last_message"], "haskap_outcome": "failed"}),
    ]
    edges = [
        spec.edge("start", "context"),
        spec.edge("context", "sample"),
        spec.edge("sample", "route"),
        spec.edge("route", "tools", "tools"),
        spec.edge("route", "tools", "tools_retry"),
        spec.edge("route", "sample", "retry", loop=True),
        spec.edge("route", "completed", "default"),
        spec.edge("tools", "token_status"),
        spec.edge("token_status", "sample", "retry", loop=True),
        spec.edge("token_status", "compact", "compact"),
        spec.edge("token_status", "sample", "default", loop=True),
        spec.edge("compact", "sample", loop=True),
    ]
    headless = "codex exec runs one turn headless; nobody types into it"
    reply_arms = [
        _arm("completed"), _arm("retry:http_5xx"), _arm("stop:http_5xx"),
        _arm("retry:http_status"), _arm("stop:http_status"), _arm("stop:http_400"),
        _arm("stop:http_429"), _arm("retry:http_503_overloaded"),
        _arm("stop:http_503_overloaded"), _arm("retry:failed_retryable"),
        _arm("retry:failed_rate_limit"), _arm("stop:failed_context_length"),
        _arm("stop:failed_fatal"), _arm("retry:closed_early"),
        _arm("stop:incomplete_other"), _arm("retry:incomplete_content_filter"),
        _arm("stop:incomplete_content_filter"), _arm("stop:http_fatal"),
        _arm("retry:http_429"), _arm("retry:failed_overloaded"), _arm("stop:failed_overloaded"),
        _arm("follow_up:incomplete_interrupted")]
    offered_impls = {t["metadata"]["haskap"]["implementation"] for t in tools}
    no_model = "no model of the pinned catalogue is offered {}"
    bps = [
        {"id": "model.profile", "nodes": ["start"], "source": where["models"],
         "observe": {"wire": "the first request's shape"},
         "arms": [_arm("code_mode"), _arm("direct"), _arm("fallback")]},
        {"id": "model.reply", "nodes": ["sample"], "source": where["turn"],
         "observe": {"wire": "the reply and whether the same request is sent again"},
         "arms": reply_arms},
        {"id": "output.item", "nodes": ["sample"], "source": where["registry"],
         "observe": {"wire": "an output item that is not a message, reasoning or a call"},
         "arms": [_arm("not_offered")]},
        {"id": "turn.next", "nodes": ["route"], "source": where["turn"],
         "observe": {"wire": "whether a follow-up request is sent"},
         "arms": [_arm("tool_calls"), _arm("final")]},
        {"id": "tool.dispatch", "nodes": ["tools"], "source": where["registry"],
         "observe": {"wire": "the call's output"},
         "arms": [_arm("unified_exec"), _arm("write_stdin"), _arm("apply_patch"),
                  _arm("view_image"), _arm("code_mode_exec"), _arm("code_mode_wait"),
                  _arm("user_input_async", "user_input_async" in offered_impls,
                       no_model.format("request_user_input_async")),
                  _arm("send_message_async", "send_message_async" in offered_impls,
                       no_model.format("send_message_to_user_async")),
                  _arm("unsupported"), _arm("unsupported_custom")]},
        {"id": "code_mode.script", "nodes": ["tools"], "source": where["code_mode"],
         "observe": {"wire": "the status line of an exec or wait output"},
         "arms": [_arm("completed"), _arm("failed"), _arm("running"), _arm("terminated"),
                  _arm("source_invalid")]},
        {"id": "code_mode.wait", "nodes": ["tools"], "source": where["code_mode"],
         "observe": {"wire": "exec cell <id> not found"},
         "arms": [_arm("live"), _arm("missing")]},
        {"id": "code_mode.notify", "nodes": ["tools"], "source": where["code_mode"],
         "observe": {"wire": "an extra exec output"}, "arms": [_arm("sent")]},
        {"id": "tool.arguments", "nodes": ["tools"], "source": where["args"],
         "observe": {"wire": "failed to parse function arguments"},
         "arms": [_arm("valid"), _arm("invalid")]},
        {"id": "hook.pre_tool_use", "nodes": ["tools"], "source": where["hook_exit"],
         "observe": {"wire": "Command blocked by PreToolUse hook"},
         "arms": [_arm("allowed"), _arm("blocked"),
                  _arm("json_decision", False, "Haskap's hook (the only one configured) "
                                               "never writes to its standard output"),
                  _arm("updated_input", False, "Haskap's hook never rewrites a command")]},
        {"id": "exec.start", "nodes": ["tools"], "source": where["exec_out"],
         "observe": {"wire": "exec_command failed:, approval policy is Never, unknown turn "
                             "environment id"},
         "arms": [_arm("failed"), _arm("escalation_rejected"), _arm("unknown_environment")]},
        {"id": "exec.intercept", "nodes": ["tools"], "source": where["exec_out"],
         "observe": {"wire": "an apply_patch heredoc run by exec_command"},
         "arms": [_arm("apply_patch")]},
        {"id": "exec.result", "nodes": ["tools"], "source": where["exec_out"],
         "observe": {"wire": "the output's header"},
         "arms": [_arm("exited_zero"), _arm("exited_nonzero"), _arm("running")]},
        {"id": "exec.output", "nodes": ["tools"], "source": where["truncation"],
         "observe": {"wire": "Warning: truncated output"},
         "arms": [_arm("whole"), _arm("truncated")]},
        {"id": "write_stdin.session", "nodes": ["tools"], "source": where["exec_out"],
         "observe": {"wire": "Unknown process id"}, "arms": [_arm("known"), _arm("unknown")]},
        {"id": "apply_patch.result", "nodes": ["tools"], "source": tools[0]["metadata"][
            "haskap"].get("source", ""),
         "observe": {"wire": "apply_patch verification failed"},
         "arms": [_arm("applied"), _arm("verification_failed")]},
        {"id": "view_image.result", "nodes": ["tools"],
         "source": image_rules["sources"][0],
         "observe": {"wire": "the output: an image, or one of the texts for none"},
         "arms": [_arm("shown"), _arm("invalid"), _arm("not_found"), _arm("not_a_file"),
                  _arm("bad_detail"), _arm("unknown_environment"),
                  _arm("unreadable", False, "a file its user cannot read is not in the jail")]},
        {"id": "context.check", "nodes": ["token_status"], "source": where["context_window"],
         "observe": {"wire": "the next request is the compaction request"},
         "arms": [_arm("below_limit"), _arm("compact")]},
        {"id": "context.compaction", "nodes": ["compact"], "source": where["compact"],
         "observe": {"wire": "the compaction request's reply, and the request after it"},
         "arms": [_arm("summarised"), _arm("retry"), _arm("trimmed"), _arm("failed")]},
        {"id": "turn.end", "nodes": ["completed", "failed"], "source": where["turn"],
         "observe": {"wire": "the process's exit status"},
         "arms": [_arm("completed"), _arm("failed")]},
        # Decisions in the code that the adapter's configuration or exec's one headless turn
        # never reach (none has a node: nothing of the flow takes them).
        {"id": "turn.unreached", "nodes": [], "source": where["turn"],
         "arms": [
             _arm("stop_hook_continue", False, "no Stop hook is configured"),
             _arm("pending_input", False, headless + " (no steering, no mailbox)"),
             _arm("guardian_review", False, "approval_policy is never; no auto review"),
             _arm("mcp_tools", False, "no MCP server is configured (user config ignored)"),
             _arm("web_search", False, "web_search is disabled"),
             _arm("sub_agents", False, "agents.enabled is false"),
             _arm("post_turn_compaction", False,
                  "model_post_turn_compact_threshold_percent is 0 by default"),
             _arm("pre_turn_compaction", False, "an ephemeral session starts empty"),
             _arm("remote_compaction", False, "the 'haskap' provider is neither OpenAI nor "
                                              "Azure (remote compaction unsupported)"),
             _arm("unbounded_connection_retry", False,
                  "the jail's relay always accepts the connection; an unreachable upstream "
                  "reaches Codex as an HTTP status")]},
    ]
    root_meta = {
        "schema": spec.SCHEMA, "entry": m.id, "entry_point": "change",
        "protocol": "openai-responses", "provenance": provenance, "settings": settings,
        "state": state, "templates": templates,
        "models": {"catalogue": {s: s for s in catalogue}, "fallback": "fallback",
                   "rule": "longest catalogue slug that prefixes the model; else the same for "
                           "the part after one 'namespace/' segment; else the fallback",
                   "fallback_captured_as": FALLBACK_SLUG},
        "profiles": profiles, "contexts": contexts, "retry": retry, "dispatch": dispatch,
        "tools_runtime": tools_runtime, "compaction": compaction,
        "code_mode_nested_fields": {k: _FIELDS[k] for k in ("exec_command", "write_stdin", "view_image")},
        "history_items": history_items, "branch_points": bps, "sub_agents": [],
        "template_variables": {
            "context items ($render)": ["task", "cwd", "codex_home", "shell", "current_date",
                                        "timezone"],
            "$text": "a template by name, literally", "$tools": "tool schemas by id",
            "$id": "a new client item id with that prefix (msg_, at_: UUIDs)"},
        "completeness": {
            "methods": [
                ("declarations: models-manager/models.json (every model's prompt and limits), "
                "models-manager/prompt.md (the fallback's), prompts/templates (permissions, "
                "compaction), each checked equal to what the binary sends"),
                ("wire: the first request of every model class (wire/*.json) and, in the "
                "fidelity suite, every request of every case, compared with the extracted "
                "agent's"),
                ("code: the loop, retry, error, tool-output and hook rules of the pinned source "
                "(each text this spec quotes is checked to be there)"),
                ("no instrumented clone: the Rust release build needs a musl cross toolchain, "
                "OpenSSL and D-Bus headers that are not on this machine (see the report)")],
            "fidelity_suite": "fidelity.yaml"},
    }
    flow = spec.component(
        "Flow", FLOW_ID, "Codex CLI: change",
        "Codex's turn, exactly: request the model with the turn's history, run the tools it "
        "calls, compact the history when the context window fills, until it answers without "
        "calling a tool or fails.", haskap=root_meta,
        inputs=inputs, outputs=outputs, start_node=spec.ref("start"),
        nodes=[spec.ref(n["id"]) for n in nodes], control_flow_connections=edges,
        data_flow_connections=[])
    return spec.document(flow, [llm_config, *tools, agent, *nodes])
