"""Validated declarations. A manifest never grants authority."""
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal
import re
import time
import yaml
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator

Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=80)]
Text = Annotated[str, Field(min_length=1, max_length=4096)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, frozen=True)


class Limits(Strict):
    concurrency: PositiveInt = 2
    project_runs: PositiveInt = 16
    task_runs: PositiveInt = 2
    retries: int = Field(default=1, ge=0)
    iterations: PositiveInt = 3
    timeout_seconds: PositiveInt = 600
    role_context_chars: dict[Slug, PositiveInt] = {}
    context_chars: PositiveInt = 12000
    free_ram_mib: int = Field(default=3072, ge=0)
    provider_runs: dict[Slug, PositiveInt] = {}
    heavy_projects: PositiveInt = 1


def relative(value: str) -> str:
    p = PureWindowsPath(value)
    if value == ".":
        return value
    if p.anchor or any(x in ("", ".", "..") or x.endswith((" ", "."))
                       or PureWindowsPath(x).is_reserved()
                       or re.search(r'[<>:"|?*\x00-\x1f]', x)
                       for x in value.replace("\\", "/").split("/")):
        raise ValueError("Unsafe Windows path")
    return value


def patiently(action, seconds=2):
    """Windows refuses to replace a file while another thread reads it, and the other way round. That passes in moments."""
    end = time.monotonic() + seconds
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(.02)


def checked_path(root: Path, value: str) -> Path:
    """Check existing ancestors immediately before use. No race-proof sandbox."""
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Missing root")
    dest = root / relative(value)
    for part in [*reversed(dest.parents), dest]:
        if part.is_symlink() or part.is_junction():
            raise ValueError("Link rejected")
    if not dest.resolve().is_relative_to(root.resolve()):
        raise ValueError("Outside root")
    return dest


class Permissions(Strict):
    readable_paths: list[str] = ["."]
    writable_paths: list[str] = []
    terminal: list[Slug] = []
    external_services: list[Annotated[str,Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,252}$")]] = []
    browser: bool = False
    desktop: bool = False
    credentials: Literal[False] = False
    publish: Literal[False] = False
    install: Literal[False] = False

    @field_validator("readable_paths", "writable_paths")
    @classmethod
    def paths(cls, values):
        return [relative(v) for v in values]


class Identity(Strict):
    id: Slug
    name: Text
    root: Literal["."] = "."
    domain: Slug

    @field_validator("id")
    @classmethod
    def safe_id(cls, value):
        return relative(value)


class Objectives(Strict):
    problem_definition: Text
    desired_outcome: Text
    acceptance_criteria: list[Text] = Field(min_length=1)


class Execution(Limits):
    resource_intensive: bool = False
    autonomy: Literal["MANUAL", "GUIDED", "AUTONOMOUS", "HIGH_AUTONOMY"] = "GUIDED"


class Models(Strict):
    authentication: Literal["subscription_only"] = "subscription_only"
    routing: Literal["adaptive"] = "adaptive"


class Memory(Strict):
    project_scope: bool = False
    domain_scope: bool = False
    global_scope: bool = False
    retrieval_budget: PositiveInt = 8


class Verification(Strict):
    tests: list[Slug] = []
    independent_review: Literal[True] = True
    evidence_required: Literal[True] = True
    final_human_approval: Literal[True] = True


class Resources(Strict):
    models: list[Text] = []
    datasets: list[Slug] = []
    references: list[Slug] = []


class Capabilities(Strict):
    agents: list[Slug] = []
    skills: list[Slug] = []
    mcp_servers: list[Slug] = []
    tools: list[Slug] = []


class Classification(Strict):
    sensitivity: Literal["unclassified","public","internal","restricted"] = "unclassified"
    agent_access: Literal["restricted","reviewed"] = "restricted"


class Manifest(Strict):
    implementation_command: list[Text] = Field(default_factory=list,exclude_if=lambda value:not value)
    implementation_files: list[Text] = Field(default_factory=list,exclude_if=lambda value:not value)
    execution_profile: Literal["research","implementation","supervised"] = Field(
        default="research",exclude_if=lambda value:value=="research")
    resources: Resources = Resources()
    capabilities: Capabilities = Capabilities()
    classification: Classification = Classification()
    role_instructions: dict[Slug,list[Text]] = {}
    constraints: list[Text] = []
    entrypoints: dict[Slug, Text] = {"overview":"README.md","objectives":"OBJECTIVES.md",
                                   "instructions":"AGENTS.md"}
    @field_validator("entrypoints")
    @classmethod
    def relative_entries(cls, value):
        return {k: relative(v) for k,v in value.items()}

    @model_validator(mode="after")
    def complete(self):
        if re.search(r"\{\{[A-Z0-9_]+\}\}", self.model_dump_json()):
            raise ValueError("Unresolved template field")
        if len(set(self.objectives.acceptance_criteria)) != len(self.objectives.acceptance_criteria):
            raise ValueError("Duplicate criteria")
        return self

    schema_version: Literal[2] = 2
    project: Identity
    objectives: Objectives
    execution: Execution = Execution()
    models: Models = Models()
    memory: Memory = Memory()
    permissions: Permissions = Permissions()
    verification: Verification = Verification()

    @classmethod
    def load(cls, path: Path):
        if path.stat().st_size > 65536:
            raise ValueError("Manifest too large")
        return cls.model_validate(yaml.safe_load(patiently(lambda: path.read_text(encoding="utf-8"))))
