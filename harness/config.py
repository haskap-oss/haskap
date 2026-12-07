# harness/config.py
# Purpose: Loads and validates the configuration (config/pipeline.yaml and its modes) into typed
#   models.
# Used by: harness.cli, harness.ui.server, harness.host.checks, harness.runtime.sandbox,
#   harness.catalog.custom, harness.checks.gate, harness.review.blind and others.
#
# config/pipeline.yaml: the repository and the data roots, the gate rules, the conversation
# ceiling. A mode (config/modes/<mode>.yaml) may overlay only MODE_KEYS.
#
# The deterministic gate reads its rules from here, so these types are plain
# data with no behaviour an agent could influence at run time. ModelSpec
# deliberately does not expose top_p, top_k or frequency and presence
# penalties: provider defaults are taken for those (penalties hurt on code,
# which repeats identifiers).
#
# The configuration types are pydantic models: their class docstrings and
# field descriptions are their JSON schema text and stay as they are.

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_serializer,
    field_validator,
    model_validator,
)

from harness import paths
from harness.paths import harness_root


# Returns: The provider's stated output ceiling for a model: the capability
#   registry's for a model it records (possibly None), else litellm's pinned
#   table (no network lookup), never both; None when unknown (a ceiling is
#   never guessed).
def _documented_output_limit(model: str) -> int | None:
    from harness.catalog import capabilities

    if model in capabilities.models():
        return capabilities.max_output(model)
    try:
        import litellm
    except ImportError:  # pragma: no cover - litellm is a hard dependency
        return None
    bare = model.split("/", 1)[-1]
    for key in (model, bare):
        entry = litellm.model_cost.get(key)
        if entry and entry.get("max_output_tokens"):
            return int(entry["max_output_tokens"])
    return None




# Providers Haskap no longer supports. A configuration or saved workflow
# that names one is refused with this reason; no other model is substituted.
REMOVED_PROVIDERS = {"gemini": "Gemini", "vertex_ai": "Gemini (Vertex AI)"}


# Returns: Why model cannot be used ("" when it can): its provider prefix is in
#   REMOVED_PROVIDERS. A declared connection Haskap no longer supports is not
#   refused here but where it would be used (availability.of()).
def unsupported_model(model: str) -> str:
    prefix = (model or "").split("/", 1)[0].lower()
    if prefix in REMOVED_PROVIDERS:
        return (f"{model}: {REMOVED_PROVIDERS[prefix]} is no longer supported by Haskap. "
                "Choose an Anthropic or OpenAI model; no other model is substituted.")
    return ""


# One model endpoint and the parameters Haskap sets explicitly.
class ModelSpec(BaseModel):
    """One model endpoint plus the parameters we set explicitly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    base_url: str | None = None
    api_key_env: str = "LLM_API_KEY"

    # Errors: Raises ValueError for a model unsupported_model() refuses.
    @field_validator("model")
    @classmethod
    def _supported(cls, v: str) -> str:
        why = unsupported_model(v)
        if why:
            raise ValueError(why)
        return v

    # Errors: Raises ValueError when any fallback is refused by
    #   unsupported_model().
    @field_validator("fallbacks")
    @classmethod
    def _supported_fallbacks(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        why = next((unsupported_model(m) for m in v if unsupported_model(m)), "")
        if why:
            raise ValueError("fallback " + why)
        return v

    temperature: float = 0.0
    # Never inherit the provider default: an uncapped output length is a
    # cost-runaway vector.
    max_output_tokens: int = Field(default=4000, ge=1)
    timeout: int = Field(default=300, ge=1)
    num_retries: int = Field(default=3, ge=0)
    retry_min_wait: int = 8
    retry_max_wait: int = 64
    retry_multiplier: float = 8.0
    seed: int | None = None

    # The backups of this model, in order. Every entry should be the same training family
    # as `model`: separation is keyed on family, so swapping one model for another of
    # the same family cannot put a reviewer in its builder's family.
    fallbacks: tuple[str, ...] = ()

    # Returns: This model, then its fallbacks, in the order they are tried.
    def chain(self) -> tuple[str, ...]:
        return (self.model, *self.fallbacks)

    # Returns: The same endpoint and parameters pointed at another model, with
    #   max_output_tokens lowered to the target's documented limit when it is
    #   higher (a fallback inherits the head's ceiling, and a provider answers 400
    #   to a ceiling above its own; lowering never fails a request a higher one
    #   would serve).
    def at(self, model: str) -> ModelSpec:
        update: dict = {"model": model}
        limit = _documented_output_limit(model)
        if limit and self.max_output_tokens > limit:
            update["max_output_tokens"] = limit
        return self.model_copy(update=update)



# The run's cost ceilings.
class BudgetConfig(BaseModel):
    """Ceilings. See ``harness.record.budget`` for what each one can actually enforce."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage_usd: dict[str, float] = Field(default_factory=dict)


# A named, human-authored exception to the efficacy requirement, kept in the
# gate-denylisted config/pipeline.yaml.
class EfficacyExemption(BaseModel):
    """A named, human-authored exception to the efficacy requirement.

    The case this exists for: the repository already ships a failing test for
    the bug, so a correct minimal fix adds no new test and scores
    "unverified". Rather than weakening the rule for everyone, the
    already-failing test is named here.

    This lives in ``config/pipeline.yaml``, which is on the gate's own
    denylist, so an agent cannot write itself an exemption. Each one is a
    countable line in a committed file: grant them constantly and you have
    evidence for a policy change rather than an intuition.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    test: str
    reason: str


# The deterministic gate's rules: diff size limits, the paths no agent may
# change (denylist_paths) or read (secret_paths), required checks, whether a
# human approves, and efficacy exemptions.
class GateConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_diff_files: int = Field(default=20, ge=1)
    max_diff_lines: int = Field(default=800, ge=1)
    denylist_paths: tuple[str, ...] = ()
    # What no agent may even read: files that hold credentials. Everything
    # else on the denylist (CI workflows, Dockerfiles, deployment
    # definitions) is readable (an agent writing a ticket about a pipeline
    # has to see it) and still unchangeable. Checked by the path guard on
    # every read; the denylist above still governs every write.
    secret_paths: tuple[str, ...] = (
        "**/secrets/**", "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx",
        ".env*", "**/.env*", "**/*.tfvars", "**/*.tfstate", "**/id_rsa*",
        "**/id_ed25519*", "**/.netrc", "**/.npmrc", "**/.pypirc",
        "**/credentials*", "**/.aws/**", "**/.ssh/**",
    )
    required_checks: tuple[str, ...] = ()
    require_human_approval: bool = True
    efficacy_exemptions: tuple[EfficacyExemption, ...] = ()

    # Errors: Raises ValueError when denylist_paths or secret_paths holds an empty
    #   pattern.
    @field_validator("denylist_paths", "secret_paths")
    @classmethod
    def _no_empty_globs(cls, v: tuple[str, ...], info) -> tuple[str, ...]:
        if any(not p.strip() for p in v):
            raise ValueError(f"{info.field_name} must not contain empty patterns")
        return v


# The roots placed on load, and the kind of data each holds (harness.paths).
_PLACED = {"runs_root": "runs", "worktree_root": "worktrees"}




# Limits on conversation attachments.
class AttachmentsConfig(BaseModel):
    """Limits on files attached to a conversation (harness.documents.attachments)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    max_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    max_files_per_message: int = Field(default=5, ge=1)
    max_pages: int = Field(default=200, ge=1)
    max_chars_per_message: int = Field(default=150_000, ge=1)
    worker_seconds: int = Field(default=180, ge=5)
    worker_memory_mb: int = Field(default=768, ge=64)
    ocr: bool = True

    # Returns: These limits as harness.documents.attachments.Limits.
    def limits(self):
        from harness.documents.attachments import Limits
        return Limits(**self.model_dump())


# Returns: True when path is in Haskap's own data folder (paths.haskap_home()),
#   that folder is inside repo, and git cannot offer it from repo: repo is not
#   a git work tree (an unpacked release archive) or it ignores the folder
#   (git check-ignore).
def _ignored_data_home(path: Path, repo: Path) -> bool:
    from harness.runtime import host_git

    home = paths.haskap_home().resolve()
    if not (path == home or home in path.parents) or repo not in home.parents:
        return False
    if host_git.run(repo, "rev-parse", "--is-inside-work-tree", timeout=30).returncode != 0:
        return True
    rel = home.relative_to(repo).as_posix() + "/"
    return host_git.run(repo, "check-ignore", "-q", "--", rel, timeout=30).returncode == 0


# The whole pipeline configuration: the repository, the data roots, the test
# command, round and time limits, role and reviewer models, gate, budget and
# attachment rules. Frozen; runs_root and worktree_root are absolute after
# load (_place_roots()). variant_instructions, delegation_required,
# stage_purposes and project_context_withheld come only from a compiled
# workflow definition and are left out of every dump.
class PipelineConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    # Which mode this configuration was loaded under: `balanced` (as
    # committed) or a budget overlay from `config/modes/` (``MODE_KEYS``).
    # Recorded on run_start and shown on the run row.
    mode: str = "balanced"

    repo_path: Path
    # Every root below is placed by one resolver, harness.paths.resolve: left
    # at its default it is a folder under Haskap's data root
    # (haskap-data in the checkout, harness.paths); an absolute path is a
    # custom location, used as given and never moved; any other relative
    # value is a custom location too, relative to the home directory (copies,
    # projects, archive) or the checkout (runs, worktrees), and never to the
    # working directory. The defaults keep their legacy values
    # ("haskap-copies", "runs"), so the settings digest a saved workflow
    # definition binds still matches; they mean the data root's folders
    # (harness.paths.DEFAULT_VALUES).
    #
    # Placed on load (``_place_roots``): ``runs_root`` and ``worktree_root``
    # are absolute in every loaded configuration, and dump as written.
    worktree_root: Path = Path("worktrees")
    # Where working copies of target repositories live: <data root>/copies.
    # One per target, reused between runs; see harness.runtime.repo_copy.
    copy_root: Path = Path("haskap-copies")
    # Where `make run` with no REPO= starts a new project: <data root>/projects.
    project_root: Path = Path("haskap-projects")
    # Declared as a *name*, not a location. See `resolved_snapshot_root`: a
    # relative value is placed under the system temp directory, deliberately
    # outside every git tree, because a reviewer's sandbox that sits inside one
    # is not a sandbox.
    snapshot_root: Path = Path("snapshots")
    # Run records: <data root>/runs.
    runs_root: Path = Path("runs")
    # Where run artifacts are copied to survive the session: <data
    # root>/runs-archive. Declared as a *name* for the same reason as
    # snapshot_root: a committed config must not carry one machine's
    # directories. See `resolved_archive_root`.
    archive_root: Path = Path("haskap-runs")
    # The roots as the configuration wrote them, for ``_as_written``.
    _written: dict = PrivateAttr(default_factory=dict)
    # Required, not defaulted: declared in one place only (two files asserting
    # one fact with nothing checking they agree can drift). The config file is
    # the one an operator reads and edits, so it is the one that keeps it, and
    # a config without it is refused rather than silently given pytest.
    test_command: str
    # A custom agent's defaults for one call (harness.catalog.custom reads these fields'
    # defaults): the most iterations it may take, and its wall-clock ceiling.
    max_iterations_per_agent: int = Field(default=40, ge=1)
    role_timeout_seconds: int = Field(default=5400, ge=1)
    # How long a plan runtime's turn may receive nothing from the provider (no
    # streamed text, reasoning, item or tool call) before Haskap ends it as a
    # dropped connection: see harness.subscription.idle_bound for why 600 and
    # why 1800 is the most it may be.
    plan_stream_idle_seconds: int = Field(default=600, ge=60, le=1800)

    gate: GateConfig = GateConfig()
    budget: BudgetConfig = BudgetConfig()
    attachments: AttachmentsConfig = AttachmentsConfig()

    # Makes runs_root and worktree_root absolute through harness.paths.resolve(),
    # so no reader resolves them against the working directory; keeps what the
    # configuration wrote for _as_written().
    # Returns: self.
    @model_validator(mode="after")
    def _place_roots(self) -> PipelineConfig:
        for name, kind in _PLACED.items():
            value = getattr(self, name)
            if Path(value).expanduser().is_absolute():
                continue
            placed = paths.resolve(kind, value)
            self._written[name] = (str(value), placed)
            object.__setattr__(self, name, placed)
        return self

    # Returns: runs_root or worktree_root as the configuration wrote it while it
    #   still resolves to the placed path (so the settings digest a saved workflow
    #   definition binds does not depend on where the data root is); else the
    #   placed path. A string in JSON mode.
    @field_serializer("runs_root", "worktree_root")
    def _as_written(self, value: Path, info):
        written = self._written.get(info.field_name)
        if written is not None and Path(value) == written[1]:
            value = Path(written[0])
        return str(value) if info.mode == "json" else value

    # Errors: Raises ValueError for a configuration with a snapshot root inside the repository or the harness checkout
    #   (git there would read the repository's history), or with an archive root
    #   inside the repository unless it is Haskap's own data folder and git cannot
    #   offer it (_ignored_data_home()).
    # Returns: self.
    @model_validator(mode="after")
    def _validate(self) -> PipelineConfig:
        # A snapshot inside the repository under maintenance is readable as
        # that repository: `git log` from within it lists every candidate
        # branch. Rejected at load time rather than left to a reviewer to
        # discover.
        snapshots = self.resolved_snapshot_root.resolve()
        repo = Path(self.repo_path).resolve()
        if snapshots == repo or repo in snapshots.parents:
            raise ValueError(
                f"snapshot_root resolves to {snapshots}, which is inside "
                f"repo_path {repo}. A reviewer's snapshot placed inside the "
                "repository it is reviewing can read that repository's history "
                "with plain git commands, which defeats blind review."
            )
        # Archived artifacts are not the agents' business, and putting them in
        # the repository under maintenance would offer them as review material.
        # The one exception: Haskap's own data folder (<checkout>/haskap-data,
        # the default) when the repository ignores it. Git then never offers
        # it (a snapshot is `git archive`, a working copy a clone), and every
        # sandbox hides it (harness.runtime.sandbox: Binds.hidden).
        archive = self.resolved_archive_root.resolve()
        if (archive == repo or repo in archive.parents) and not _ignored_data_home(archive, repo):
            raise ValueError(
                f"archive_root resolves to {archive}, which is inside repo_path "
                f"{repo}. Archived runs carry full prompts and responses; they "
                "must not sit in the repository being maintained (Haskap's own "
                "data folder is allowed there only while the repository's "
                ".gitignore excludes it)."
            )

        root = harness_root()
        if snapshots == root or root in snapshots.parents:
            raise ValueError(
                f"snapshot_root resolves to {snapshots}, which is inside the "
                f"harness source tree {root}. A reviewer with a shell "
                "could read the gate and blindness rules it is judged by."
            )
        return self

    # Returns: Where a greenfield project is created (harness.paths.resolve()).
    @property
    def resolved_project_root(self) -> Path:
        return paths.resolve("projects", self.project_root)

    # Returns: Where working copies go (harness.paths.resolve()).
    @property
    def resolved_copy_root(self) -> Path:
        return paths.resolve("copies", self.copy_root)

    # Returns: Where reviewer snapshots go: an absolute snapshot_root as given,
    #   else <system temp>/haskap-snapshots/<snapshot_root>. A snapshot has no .git
    #   of its own, but git walks up from the working directory, so a snapshot
    #   inside any git tree would answer git log from that repository; the temp
    #   directory keeps it outside the repository and the harness source.
    @property
    def resolved_snapshot_root(self) -> Path:
        root = Path(self.snapshot_root)
        if root.is_absolute():
            return root
        return Path(tempfile.gettempdir()) / "haskap-snapshots" / root

    # Returns: Where archived runs go (harness.paths.resolve("archive")): by
    #   default <data root>/runs-archive, $HASKAP_ARCHIVE_ROOT for an isolated
    #   process, an absolute path (~ expanded) as given. Spans carry prompts and
    #   responses in full, so the archive is kept out of the repository.
    @property
    def resolved_archive_root(self) -> Path:
        return paths.resolve("archive", self.archive_root)



MODES_DIR = "modes"


# The configuration as committed, with no overlay.
DEFAULT_MODE = "balanced"
# What a mode may set: it is a budget overlay (its stage ceilings: the spec ceiling is what a
# conversation with Haskap may spend), nothing else; policy and containment are the same in
# every mode.
MODE_KEYS = frozenset({"budget"})


# Returns: Every mode beside this config (config/modes/*.yaml) by name, the
#   default first.
def available_modes(config_path: str | Path) -> list[str]:
    modes_dir = Path(config_path).resolve().parent / MODES_DIR
    names = sorted(p.stem for p in modes_dir.glob("*.yaml")) if modes_dir.is_dir() else []
    return [DEFAULT_MODE, *[n for n in names if n != DEFAULT_MODE]]


# Loads the pipeline configuration, applies the mode overlay (budget merged two levels deep)
# and the overrides, then validates.
# Inputs: repo_path, worktree_root and test_command override the file's values
#   before validation, so the containment validators check them (model_copy
#   would not re-run them).
# Returns: The PipelineConfig.
# Errors: Raises ValueError for a top level that is not a mapping, an unknown
#   mode or a mode setting keys outside MODE_KEYS, and through validation; OSError and
#   yaml errors through reading.
def load_config(
    path: str | Path,
    *,
    repo_path: str | Path | None = None,
    worktree_root: str | Path | None = None,
    test_command: str | None = None,
    mode: str | None = None,
) -> PipelineConfig:
    path = Path(path)
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(  # noqa: TRY004 - config error, not a type error
            f"{path}: expected a YAML mapping at the top level"
        )

    # A mode is a budget overlay (``MODE_KEYS``): `config/modes/<mode>.yaml`
    # may restate budget, which replaces the base's. `budget`
    # merges one level down, so a mode can raise run_usd without restating
    # every stage ceiling.
    if mode and mode != DEFAULT_MODE:
        mode_path = (path.parent / MODES_DIR / f"{mode}.yaml").resolve()
        if not mode_path.exists():
            raise ValueError(
                f"no such mode {mode!r}: expected {mode_path}. Available: "
                + ", ".join(available_modes(path)))
        overlay: Any = yaml.safe_load(mode_path.read_text(encoding="utf-8")) or {}
        if not isinstance(overlay, dict):
            raise ValueError(f"{mode_path}: expected a YAML mapping at the top level")
        illegal = set(overlay) - MODE_KEYS
        if illegal:
            raise ValueError(
                f"{mode_path}: a mode may set only {sorted(MODE_KEYS)}, not {sorted(illegal)}: "
                "a mode is a budget overlay; models come from each agent's saved profile, "
                "and policy and containment are the same in every mode")
        if "budget" in overlay and isinstance(raw.get("budget"), dict):
            # Two levels: a mode that names some stage ceilings keeps the base
            # file's others.
            base, mine = raw["budget"], overlay.pop("budget") or {}
            raw["budget"] = {**base, **mine}
            if isinstance(base.get("stage_usd"), dict) and isinstance(mine.get("stage_usd"), dict):
                raw["budget"]["stage_usd"] = {**base["stage_usd"], **mine["stage_usd"]}
        raw.update(overlay)
        raw["mode"] = mode
    if repo_path is not None:
        raw["repo_path"] = str(Path(repo_path).expanduser().resolve())
    if worktree_root is not None:
        raw["worktree_root"] = str(Path(worktree_root).expanduser().resolve())
    if test_command is not None:
        raw["test_command"] = test_command

    config = PipelineConfig.model_validate(raw)
    return config
