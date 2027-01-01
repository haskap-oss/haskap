# adapters/_shared/person_places.py
# Purpose: Where each tool of the catalog that keeps something in a person's home folder keeps it, when the person uses that
#   tool themselves: its sign-in, its settings with keys, its past conversations.
# Used by: harness.runtime.person_places (these are closed to the tests and installs of a project).
#
# One line for each adapter whose entry has a home (manifest sandbox.home), also when there is nothing to name, and for each
# other that names such a place: tests/security/test_person_places.py fails for one without. A place is a path under the home
# (a "*" at the end: every name that starts so). ``moved`` are the variables that put it elsewhere, each with what is under
# the folder it names ("" for all of it).

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple


class Kept(NamedTuple):
    places: tuple[str, ...] = ()
    moved: Mapping[str, str] = MappingProxyType({})


KEPT: dict[str, Kept] = {
    "aider": Kept((".aider", ".aider.conf.yml")),
    "bambooai": Kept(),
    "bernstein": Kept((".bernstein", ".config/bernstein", ".local/share/bernstein", ".cache/bernstein")),
    "browser_use": Kept((".config/browseruse", ".config/browser-harness", ".browseruse", ".browser-use", ".bh"),
                        {"BROWSER_USE_CONFIG_DIR": ""}),
    "claude_bughunter": Kept((".cache/claude-bughunter",)),
    # (Not ~/.local/share/claude: its program.)
    "claude_code": Kept((".claude", ".claude.json*", ".config/claude", ".cache/claude", ".cache/claude-cli-nodejs",
                         ".anthropic", ".config/anthropic"), {"CLAUDE_CONFIG_DIR": ""}),
    "claude_seo": Kept((".config/claude-seo", ".cache/claude-seo")),
    "codex": Kept((".codex", ".cache/codex", ".config/openai"), {"CODEX_HOME": ""}),
    "codex_security": Kept((".codex-security*",), {"CODEX_SECURITY_STATE_DIR": ""}),
    "copilot_cli": Kept((".copilot", ".config/github-copilot"), {"COPILOT_HOME": ""}),
    "crewai": Kept((".crewai", ".config/crewai", ".local/share/crewai"), {"CREWAI_STORAGE_DIR": ""}),
    "duckdb": Kept((".duckdb", ".duckdbrc", ".duckdb_history"), {"DUCKDB_HISTORY": ""}),
    "gascity": Kept((".gc", ".beads", ".config/bd", ".dolt"), {"GC_HOME": ""}),
    "gemini_cli": Kept((".gemini",), {"GEMINI_CLI_HOME": ".gemini"}),
    "goose": Kept((".config/goose", ".local/share/goose", ".local/state/goose"), {"GOOSE_PATH_ROOT": ""}),
    "gstack": Kept((".gstack", ".local/share/gstack", ".gbrain", ".capy"), {"GSTACK_HOME": ""}),
    "guarddog": Kept(),
    "hermes_agent": Kept((".hermes",), {"HERMES_HOME": ""}),
    "impeccable": Kept((".impeccable",), {"IMPECCABLE_HOME": ""}),
    "jcode": Kept((".jcode",), {"JCODE_HOME": ""}),
    "kimi_cli": Kept((".kimi", ".kimi-code", ".config/kimi", ".local/share/kimi"),
                     {"KIMI_SHARE_DIR": "", "KIMI_CODE_HOME": ""}),
    "lighthouse_ci": Kept(),
    "mini_swe_agent": Kept((".config/mini-swe-agent",), {"MSWEA_GLOBAL_CONFIG_DIR": ""}),
    "motherduck": Kept((".duckdb", ".duckdbrc", ".duckdb_history", ".motherduck")),
    "mutmut": Kept(),
    "opencode": Kept((".opencode", ".config/opencode", ".local/share/opencode", ".local/state/opencode"),
                     {"OPENCODE_CONFIG_DIR": ""}),
    "openhands": Kept((".openhands",)),
    "osv_scanner": Kept(),
    "paper_qa": Kept((".pqa", ".paperqa"), {"PQA_HOME": ".pqa"}),
    "pi": Kept((".pi",), {"PI_CODING_AGENT_DIR": ""}),
    "pm_claude_skills": Kept((".config/pm-skills",)),
    "ppt_master": Kept((".ppt-master",)),
    "pr_agent": Kept(),
    "promptfoo": Kept((".promptfoo", ".config/promptfoo"), {"PROMPTFOO_CONFIG_DIR": ""}),
    "pynguin": Kept(),
    "qwen_code": Kept((".qwen",)),
    "ralph_orchestrator": Kept((".ralph", ".config/ralph")),
    "roo_cli": Kept((".roo", ".vscode-mock", ".cline")),
    "scientific_skills": Kept((".paperzilla", ".latch"), {"PZ_TOKENS_PATH": ""}),
    "shinka_evolve": Kept(),
    "spec_kit": Kept((".specify",)),
    "steamcmd": Kept((".steam", "Steam")),
    "strix": Kept((".strix",)),
    "trivy": Kept(),
    "zaproxy": Kept((".ZAP", ".ZAP_D")),
}
