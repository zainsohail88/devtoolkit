"""Neutral references inside model strings and their syntax in each system.

A parser turns `${{ secrets.TOKEN }}`, `$(TOKEN)` or `credentials('TOKEN')` into one token;
a renderer turns the token into the syntax of the target, so references survive any pair.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from converters.ci.constants import (
    BUILTIN,
    BUILTINS,
    CREDENTIAL,
    MATRIX,
    REF_CLOSE,
    REF_OPEN,
    TOKEN,
    VAR,
)
from converters.ci.models import Job, Pipeline, Step
from converters.ci.values import variable_name


def token(kind: str, name: str) -> str:
    """The neutral reference of kind var, secret, matrix or builtin to `name`."""
    return f"{REF_OPEN}{kind}:{name}{REF_CLOSE}"


class TokenStyle:
    """Writes neutral references in the syntax of one target and context.

    `templates` maps var, secret and matrix to a pattern with `{name}`. `builtins` maps each
    built-in value to its text. With `safe_names`, names become valid variable names.
    `unknown_var` is the pattern for a variable that `known_vars` does not hold.
    """

    def __init__(
        self,
        templates: dict[str, str],
        builtins: dict[str, str],
        safe_names: bool = True,
        known_vars: frozenset[str] | None = None,
        unknown_var: str = "",
    ) -> None:
        """A style from its patterns."""
        self.templates = templates
        self.builtins = builtins
        self.safe_names = safe_names
        self.known_vars = known_vars
        self.unknown_var = unknown_var

    def format(self, value: str) -> str:
        """`value` with every neutral reference written in this style."""
        return TOKEN.sub(self.replace, value)

    def replace(self, match: re.Match[str]) -> str:
        """The text of one matched reference."""
        kind, name = match.group(1), match.group(2)
        if kind == BUILTIN:
            return self.builtins[name]
        if self.safe_names:
            name = variable_name(name)
        template = self.templates[kind]
        if kind == "var" and self.known_vars is not None and name not in self.known_vars:
            template = self.unknown_var
        return template.replace("{name}", name)


class BuiltinReader:
    """Turns a system's environment variables for built-in values into neutral tokens, in
    both `$NAME` and `${NAME}` form."""

    def __init__(self, system: str) -> None:
        """A reader for the built-in variables of `system`."""
        names = {variable: neutral for neutral, (_, variable) in BUILTINS[system].items()}
        self.names = names
        alternatives = "|".join(re.escape(name) for name in names)
        self.pattern = re.compile(r"\$(?:\{(" + alternatives + r")\}|(" + alternatives + r")\b)")

    def read(self, value: str) -> str:
        """`value` with built-in variables as tokens."""
        return self.pattern.sub(self.replace, value)

    def replace(self, match: re.Match[str]) -> str:
        """The token of one matched variable."""
        return token(BUILTIN, self.names[match.group(1) or match.group(2)])


def step_strings(step: Step) -> list[str]:
    """Every string of a step that can hold a reference."""
    values = [step.command, step.version, step.working_directory, step.cache_prefix]
    return values + list(step.env.values()) + step.paths + step.cache_files


def job_strings(job: Job) -> list[str]:
    """Every string of a job that can hold a reference."""
    values = [job.image] + list(job.env.values())
    for service in job.services:
        values = values + [service.image] + list(service.env.values())
    for step in job.steps:
        values = values + step_strings(step)
    return values


def references(pipeline: Pipeline, kind: str) -> list[str]:
    """The names of every reference of `kind` in the pipeline, in order of first use."""
    values = list(pipeline.env.values())
    for job in pipeline.jobs:
        values = values + job_strings(job)
    found: list[str] = []
    for value in values:
        for match in TOKEN.finditer(value):
            if match.group(1) == kind and match.group(2) not in found:
                found.append(match.group(2))
    return found


def token_kinds(value: str) -> set[str]:
    """The kinds of the neutral references in `value`."""
    return {match.group(1) for match in TOKEN.finditer(value)}


READABLE = TokenStyle(
    {"var": "${name}", "secret": "secret {name}", "matrix": "matrix.{name}"},
    {
        "sha": "the commit SHA",
        "branch": "the branch name",
        "run_number": "the run number",
        "workspace": "the workspace path",
    },
    safe_names=False,
)


def readable(value: str) -> str:
    """`value` with references written for a note, the same in every target."""
    return READABLE.format(value)


class MatrixReader:
    """Marks references to matrix values once a parser knows the axis names: variable
    tokens and shell variables with those names become matrix tokens."""

    def __init__(self, names: list[str]) -> None:
        """A reader for the axes called `names`."""
        self.names = set(names)
        alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
        self.shell = re.compile(r"\$(?:\{(" + alternatives + r")\}|(" + alternatives + r")\b)")

    def read(self, value: str) -> str:
        """`value` with matrix references as matrix tokens."""
        value = TOKEN.sub(self.retag, value)
        return self.shell.sub(self.shell_token, value)

    def retag(self, match: re.Match[str]) -> str:
        """A variable token of an axis as a matrix token; other tokens as they are."""
        if match.group(1) == VAR and match.group(2) in self.names:
            return token(MATRIX, match.group(2))
        return match.group(0)

    @staticmethod
    def shell_token(match: re.Match[str]) -> str:
        """The matrix token of one shell variable."""
        return token(MATRIX, match.group(1) or match.group(2))


def rewrite_job(job: Job, rewrite: Callable[[str], str]) -> None:
    """Apply `rewrite` to every string of a job that can hold a reference."""
    job.image = rewrite(job.image)
    job.env = {key: rewrite(value) for key, value in job.env.items()}
    for service in job.services:
        service.image = rewrite(service.image)
        service.env = {key: rewrite(value) for key, value in service.env.items()}
    for step in job.steps:
        step.command = rewrite(step.command)
        step.version = rewrite(step.version)
        step.working_directory = rewrite(step.working_directory)
        step.cache_prefix = rewrite(step.cache_prefix)
        step.artifact = rewrite(step.artifact)
        step.env = {key: rewrite(value) for key, value in step.env.items()}
        step.paths = [rewrite(path) for path in step.paths]


def mark_matrix(job: Job) -> None:
    """Turn references to the matrix axes of `job` into matrix tokens."""
    if job.matrix is None:
        return
    names = list(job.matrix.axes)
    for combo in job.matrix.combos:
        names = names + [name for name in combo if name not in names]
    rewrite_job(job, MatrixReader(names).read)


def own_secrets(values: dict[str, str]) -> list[str]:
    """The names in `values` whose value is the secret of the same name."""
    return [key for key, value in values.items() if value == token(CREDENTIAL, key)]


def without_own_secrets(values: dict[str, str]) -> dict[str, str]:
    """`values` without entries that only pass on the secret of the same name. Systems that
    keep secrets as variables already have it under that name."""
    skipped = own_secrets(values)
    return {key: value for key, value in values.items() if key not in skipped}
