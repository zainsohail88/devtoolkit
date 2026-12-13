"""Dataclasses of the CI converter: the shared pipeline model that every parser fills and
every renderer reads, and the syntax tree of a declarative Jenkinsfile."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Triggers:
    """What starts the pipeline: pushes, pull requests, schedules or a manual run.

    Empty branch and tag lists mean every branch, or no tags.
    """

    push: bool = True
    push_branches: list[str] = field(default_factory=list)
    push_tags: list[str] = field(default_factory=list)
    pull_request: bool = False
    pr_branches: list[str] = field(default_factory=list)
    schedules: list[str] = field(default_factory=list)
    manual: bool = False


@dataclass
class Service:
    """A container that runs next to a job, such as a database."""

    name: str
    image: str
    env: dict[str, str] = field(default_factory=dict)
    ports: list[str] = field(default_factory=list)


@dataclass
class Step:
    """One step of a job.

    `kind` is run (a shell command), checkout, setup (a language version), cache, upload or
    download (artifacts). `when` is empty for the usual "if everything before succeeded",
    or always or failure.
    """

    kind: str
    name: str = ""
    command: str = ""
    shell: str = ""
    env: dict[str, str] = field(default_factory=dict)
    working_directory: str = ""
    when: str = ""
    tool: str = ""
    version: str = ""
    paths: list[str] = field(default_factory=list)
    artifact: str = ""
    cache_prefix: str = ""
    cache_files: list[str] = field(default_factory=list)


@dataclass
class Matrix:
    """A job that runs once per combination: `axes` for every combination of the values,
    `combos` for a list of explicit combinations."""

    axes: dict[str, list[str]] = field(default_factory=dict)
    combos: list[dict[str, str]] = field(default_factory=list)


@dataclass
class Job:
    """One job: where it runs, what it needs first and its steps.

    `id` is a lowercase name safe in every system; `name` is the display name when it
    differs. `branches` and `tags_only` restrict when the job runs.
    """

    id: str
    name: str = ""
    needs: list[str] = field(default_factory=list)
    stage: str = ""
    runner: str = ""
    runner_label: str = ""
    image: str = ""
    services: list[Service] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    steps: list[Step] = field(default_factory=list)
    matrix: Matrix | None = None
    branches: list[str] = field(default_factory=list)
    tags_only: bool = False
    timeout_minutes: int | None = None
    allow_failure: bool = False

    @property
    def title(self) -> str:
        """The display name, or the id."""
        return self.name or self.id


@dataclass
class Pipeline:
    """A whole pipeline in the shared model."""

    name: str = ""
    triggers: Triggers = field(default_factory=Triggers)
    env: dict[str, str] = field(default_factory=dict)
    stages: list[str] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)


@dataclass
class GroovyToken:
    """One token of a Jenkinsfile: kind is string, word, number, punct or newline."""

    kind: str
    value: str
    line: int
    column: int
    start: int
    end: int
    interpolated: bool = False


@dataclass
class GroovyString:
    """A Groovy string literal. Double-quoted strings are interpolated."""

    text: str
    interpolated: bool = False


@dataclass
class GroovyWord:
    """A bare Groovy word, such as `any`, `true`, `MINUTES` or `scm`, or a number."""

    text: str


@dataclass
class GroovyCall:
    """A Jenkinsfile statement or value: `name(args) { body }`, `name args` or `name { body }`.

    `raw` holds the source of a block kept as text, such as `script { ... }`.
    """

    name: str
    line: int
    args: list[Any] = field(default_factory=list)
    named: dict[str, Any] = field(default_factory=dict)
    body: list[GroovyCall | GroovyAssign] | None = None
    raw: str | None = None


@dataclass
class GroovyAssign:
    """`NAME = value`, as written in an environment block."""

    name: str
    value: Any
    line: int
