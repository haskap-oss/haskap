# harness/extract/declarations.py
# Purpose: Readers for the agent declarations projects ship, the first extraction method:
#   mini-swe-agent's YAML config (its templates, limits, environment and model settings,
#   merged the way its command line merges several -c specs), Claude Code agent files
#   (.claude/agents/*.md: YAML frontmatter and a system prompt), OpenCode agent files
#   (.opencode/agent(s)/*.md: frontmatter with mode, model, tools and permissions, and a
#   prompt) and Codex agent role files (.codex/agents/*.toml: name, description and
#   developer_instructions plus any config keys), and the pinned Codex's model catalogue
#   (models-manager/models.json: every model's prompt, context window and tool mode) with
#   the plan-guidance filter it applies to its own prompts. Each reader is a pure parser;
#   none runs anything.
# Used by: adapters/<id>_adapter/extraction/build_spec.py, harness.extract.agentspec (an
#   agent from a declaration), tests/extract/test_declarations.py.

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import yaml


class DeclarationError(ValueError):
    pass


@dataclass(frozen=True)
class AgentDeclaration:
    name: str
    format: str  # mini-swe-agent-yaml, claude-code-md, opencode-md, codex-toml
    source: str  # the file it was read from
    description: str = ""
    system_prompt: str = ""
    # Named prompt templates beyond the system prompt (e.g. instance_template).
    templates: dict = field(default_factory=dict)
    model: str = ""  # as declared; "" when the project leaves it to whoever runs it
    model_settings: dict = field(default_factory=dict)
    tools: tuple[str, ...] = ()  # tools it is allowed (by name); () means not restricted
    tools_denied: tuple[str, ...] = ()
    role: str = ""  # primary / subagent / all, where the format says
    settings: dict = field(default_factory=dict)  # everything else it declares, verbatim


# --- mini-swe-agent --------------------------------------------------------------------

# Returns: The dictionaries merged as mini-swe-agent merges config specs (later wins,
#   nested dictionaries merged key by key).
def recursive_merge(*dicts: dict | None) -> dict:
    out: dict = {}
    for d in dicts:
        for key, value in (d or {}).items():
            if isinstance(out.get(key), dict) and isinstance(value, dict):
                out[key] = recursive_merge(out[key], value)
            elif isinstance(value, dict):
                out[key] = recursive_merge(value)
            else:
                out[key] = value
    return out


# Returns: The nested dictionary a "a.b.c=value" spec stands for (the value read as JSON
#   when it is JSON, else kept as text), as mini-swe-agent reads -c key=value.
def key_value_spec(text: str) -> dict:
    key, value = text.split("=", 1)
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = value
    keys = key.split(".")
    if any(not k for k in keys):
        raise DeclarationError(f"{text!r}: empty config key")
    out: dict = {}
    cur = out
    for k in keys[:-1]:
        cur[k] = {}
        cur = cur[k]
    cur[keys[-1]] = parsed
    return out


# Returns: The effective config of a mini-swe-agent run given its -c specs in order: a
#   spec with "=" is a key-value override, any other is a YAML file found in ``config_dir``
#   (with ".yaml" added when missing) or as given.
def mini_swe_agent_config(specs: list[str], config_dir: Path) -> dict:
    parts = []
    for item in specs:
        if "=" in item:
            parts.append(key_value_spec(item))
            continue
        name = item if item.endswith(".yaml") else item + ".yaml"
        path = next((p for p in (Path(name), Path(config_dir) / name) if p.is_file()), None)
        if path is None:
            raise DeclarationError(f"no mini-swe-agent config {item!r}")
        parts.append(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return recursive_merge(*parts)


# Returns: The AgentDeclaration of a mini-swe-agent config (a file, or an already merged
#   ``config`` dictionary with ``source`` naming where it came from).
def read_mini_swe_agent(path: Path | None = None, *, config: dict | None = None,
                        source: str = "") -> AgentDeclaration:
    doc = config
    if doc is None:
        if path is None:
            raise DeclarationError("a path or a config is needed")
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        source = str(path)
    agent = dict(doc.get("agent") or {})
    model = dict(doc.get("model") or {})
    if "system_template" not in agent or "instance_template" not in agent:
        raise DeclarationError(f"{source}: agent.system_template and instance_template needed")
    templates = {"instance_template": agent.pop("instance_template")}
    for key in ("observation_template", "format_error_template"):
        if key in model:
            templates[key] = model.pop(key)
    system = agent.pop("system_template")
    return AgentDeclaration(
        name="mini-swe-agent", format="mini-swe-agent-yaml", source=source,
        system_prompt=system, templates=templates, model=str(model.pop("model_name", "") or ""),
        model_settings=dict(model.pop("model_kwargs", {}) or {}),
        settings={"agent": agent, "environment": dict(doc.get("environment") or {}),
                  "model": model, "run": dict(doc.get("run") or {})})


# --- Markdown with YAML frontmatter ------------------------------------------------------

# Returns: (the frontmatter as a dictionary, the body) of a Markdown document.
# Errors: DeclarationError when it has no frontmatter or the frontmatter is not a mapping.
def split_frontmatter(text: str, source: str = "") -> tuple[dict, str]:
    text = text.replace("\r\n", "\n").lstrip("﻿")
    if not text.startswith("---\n"):
        raise DeclarationError(f"{source}: no YAML frontmatter")
    end = text.find("\n---", 3)
    if end < 0:
        raise DeclarationError(f"{source}: the frontmatter is not closed")
    after = text.find("\n", end + 4)
    body = "" if after < 0 else text[after + 1:]
    try:
        meta = yaml.safe_load(text[4:end]) or {}
    except yaml.YAMLError as exc:
        raise DeclarationError(f"{source}: frontmatter is not YAML ({exc})") from exc
    if not isinstance(meta, dict):
        raise DeclarationError(f"{source}: frontmatter is not a mapping")
    return meta, body.strip("\n")


def _names(value) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        return tuple(t.strip() for t in value.split(",") if t.strip())
    if isinstance(value, list):
        return tuple(str(t).strip() for t in value if str(t).strip())
    raise DeclarationError(f"a tool list must be a string or a list, not {type(value).__name__}")


# Returns: The AgentDeclaration of a Claude Code agent file (name and description required;
#   tools and disallowedTools as a comma-separated string or a list; model an alias such as
#   sonnet, "inherit", or a model id; the body is its system prompt).
def read_claude_code_agent(path: Path, text: str | None = None) -> AgentDeclaration:
    source = str(path)
    meta, body = split_frontmatter(text if text is not None else
                                   Path(path).read_text(encoding="utf-8"), source)
    name = str(meta.get("name") or "").strip()
    description = str(meta.get("description") or "").strip()
    if not name or not description:
        raise DeclarationError(f"{source}: a Claude Code agent needs a name and a description")
    if not body.strip():
        raise DeclarationError(f"{source}: no system prompt")
    known = {"name", "description", "tools", "disallowedTools", "model"}
    return AgentDeclaration(
        name=name, format="claude-code-md", source=source, description=description,
        system_prompt=body, model=str(meta.get("model") or ""),
        tools=_names(meta.get("tools")), tools_denied=_names(meta.get("disallowedTools")),
        role="subagent", settings={k: v for k, v in meta.items() if k not in known})


# Returns: The AgentDeclaration of an OpenCode agent file (name from the file name;
#   description required; mode primary, subagent or all (the default); tools a mapping of
#   tool name to on/off; temperature and top_p as model settings; the body is its prompt).
def read_opencode_agent(path: Path, text: str | None = None) -> AgentDeclaration:
    source = str(path)
    meta, body = split_frontmatter(text if text is not None else
                                   Path(path).read_text(encoding="utf-8"), source)
    description = str(meta.get("description") or "").strip()
    if not description:
        raise DeclarationError(f"{source}: an OpenCode agent needs a description")
    mode = str(meta.get("mode") or "all")
    if mode not in ("primary", "subagent", "all"):
        raise DeclarationError(f"{source}: mode must be primary, subagent or all, not {mode!r}")
    tools = meta.get("tools") or {}
    if not isinstance(tools, dict):
        raise DeclarationError(f"{source}: tools must map tool names to true or false")
    prompt = body if body.strip() else str(meta.get("prompt") or "")
    model_settings = {k: meta[k] for k in ("temperature", "top_p") if k in meta}
    known = {"description", "mode", "model", "tools", "temperature", "top_p", "prompt"}
    return AgentDeclaration(
        name=Path(path).stem, format="opencode-md", source=source, description=description,
        system_prompt=prompt, model=str(meta.get("model") or ""), model_settings=model_settings,
        tools=tuple(sorted(k for k, on in tools.items() if on)),
        tools_denied=tuple(sorted(k for k, on in tools.items() if not on)), role=mode,
        settings={k: v for k, v in meta.items() if k not in known})


# --- Codex ---------------------------------------------------------------------------------

# Returns: The AgentDeclaration of a Codex agent role file (.codex/agents/<name>.toml): its
#   name (or the file name), its description (required, not blank) and
#   developer_instructions (required, not blank, its prompt), and every other config key it
#   sets (model, model_reasoning_effort, sandbox_mode, mcp_servers, ...) as settings.
def read_codex_agent(path: Path, text: str | None = None) -> AgentDeclaration:
    source = str(path)
    try:
        data = tomllib.loads(text if text is not None else Path(path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise DeclarationError(f"{source}: not TOML ({exc})") from exc
    name = str(data.pop("name", "") or "").strip() or Path(path).stem
    description = data.pop("description", None)
    if description is None or not str(description).strip():
        raise DeclarationError(f"{source}: a Codex agent role needs a description")
    instructions = data.pop("developer_instructions", None)
    if instructions is None or not str(instructions).strip():
        raise DeclarationError(f"{source}: a Codex agent role must define developer_instructions")
    nicknames = data.pop("nickname_candidates", None)
    model = str(data.pop("model", "") or "")
    model_settings = {k: data.pop(k) for k in ("model_reasoning_effort", "model_verbosity",
                                                "model_reasoning_summary") if k in data}
    if nicknames is not None:
        data["nickname_candidates"] = nicknames
    return AgentDeclaration(
        name=name, format="codex-toml", source=source, description=str(description).strip(),
        system_prompt=str(instructions), model=model, model_settings=model_settings,
        role="subagent", settings=data)


@dataclass(frozen=True)
class CodexModel:
    """One model of the pinned Codex's bundled catalogue (models-manager/models.json)."""

    slug: str
    instructions: str  # model_messages.instructions_template (or base_instructions)
    context_window: int
    truncation_tokens: int
    tool_mode: str  # "code_mode_only", or "" for direct tools
    settings: dict = field(default_factory=dict)  # everything else it declares, verbatim


# Returns: The models of a Codex catalogue file by slug, in its order.
# Errors: DeclarationError for a file that is not a catalogue or a model without
#   instructions.
def read_codex_models(path: Path) -> dict[str, CodexModel]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DeclarationError(f"{path}: not a model catalogue ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise DeclarationError(f"{path}: no models list")
    out: dict[str, CodexModel] = {}
    for m in data["models"]:
        slug = str(m.get("slug") or "")
        text = ((m.get("model_messages") or {}).get("instructions_template")
                or m.get("base_instructions") or "")
        if not slug or not text:
            raise DeclarationError(f"{path}: model {slug or '?'} has no instructions")
        known = {"slug", "base_instructions", "context_window", "truncation_policy",
                 "tool_mode"}
        out[slug] = CodexModel(
            slug=slug, instructions=text, context_window=int(m.get("context_window") or 0),
            truncation_tokens=int((m.get("truncation_policy") or {}).get("limit") or 10000),
            tool_mode=str(m.get("tool_mode") or ""),
            settings={k: v for k, v in m.items() if k not in known})
    return out


_PLAN_SECTIONS = ("## Planning", "## `update_plan`", "## Plan tool",
                  "## Plan Mode vs update_plan tool")


# Returns: Codex-owned prompt text without its plan-tool guidance, as the pinned Codex sends
#   it when update_plan is not offered (codex-rs/prompts/src/update_plan_instructions.rs,
#   without_update_plan_instructions, line for line).
def codex_without_update_plan(instructions: str) -> str:
    lines = instructions.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if line in _PLAN_SECTIONS:
            end = next((j for j in range(i + 1, len(lines))
                        if lines[j].startswith(("# ", "## "))), len(lines))
            checklist = line != "## Planning" or any(
                x.startswith(("You have access to an `update_plan` tool",
                              "When `update_plan` is available, follow this section"))
                for x in lines[i:end])
            if checklist:
                i = end
                continue
        if (line == "Progress visibility:" and i + 1 < len(lines)
                and lines[i + 1].startswith("If update_plan is available")):
            i += 2
            if i < len(lines) and not lines[i].strip():
                i += 1
            continue
        if line.startswith(("- Use the plan tool ", "- If you create a checklist or task list,")):
            i += 1
            while i < len(lines) and lines[i].startswith((" ", "\t")):
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return "".join(out)


# Returns: The declaration in ``path``, by where it lives and its suffix.
# Errors: DeclarationError for a file no reader knows.
def read(path: Path) -> AgentDeclaration:
    p = Path(path)
    parts = set(p.parts)
    if p.suffix == ".toml" and "agents" in parts:
        return read_codex_agent(p)
    if p.suffix == ".md" and ".claude" in parts:
        return read_claude_code_agent(p)
    if p.suffix == ".md" and ".opencode" in parts:
        return read_opencode_agent(p)
    if p.suffix in (".yaml", ".yml"):
        return read_mini_swe_agent(p)
    raise DeclarationError(f"{p}: no reader for this kind of declaration")
