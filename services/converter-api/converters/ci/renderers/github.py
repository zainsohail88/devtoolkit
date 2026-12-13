"""Writes the shared pipeline model as a GitHub Actions workflow."""

from __future__ import annotations

from typing import Any

from converters.ci.constants import (
    ALWAYS,
    BUILTINS,
    CACHE,
    CHECKOUT,
    CREDENTIAL,
    DOWNLOAD,
    FAILURE,
    GITHUB,
    GITHUB_ACTION_VERSIONS,
    GITHUB_CACHE,
    GITHUB_CHECKOUT,
    GITHUB_DOWNLOAD,
    GITHUB_RUNNERS,
    GITHUB_UPLOAD,
    LINUX,
    SETUP,
    SETUP_TOOLS,
    UPLOAD,
    VAR,
)
from converters.ci.models import Job, Pipeline, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import TokenStyle, references
from converters.ci.yaml_io import dump_yaml

WHEN = {ALWAYS: "always()", FAILURE: "failure()"}


def action(name: str) -> str:
    """An action reference with its pinned major version: actions/checkout@v4."""
    return f"{name}@{GITHUB_ACTION_VERSIONS[name]}"


class GithubRenderer:
    """Writes a pipeline as a GitHub Actions workflow."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert exactly to `notes`."""
        self.notes = notes
        self.style = TokenStyle({}, {})
        self.shell = self.style

    def render(self, pipeline: Pipeline) -> str:
        """The workflow file."""
        known = set(pipeline.env)
        for job in pipeline.jobs:
            known.update(job.env)
            for step in job.steps:
                known.update(step.env)
        self.style = TokenStyle(
            {
                "var": "${{ env.{name} }}",
                "secret": "${{ secrets.{name} }}",
                "matrix": "${{ matrix.{name} }}",
            },
            {name: field for name, (field, _) in BUILTINS[GITHUB].items()},
            safe_names=False,
            known_vars=frozenset(known),
            unknown_var="${{ vars.{name} }}",
        )
        self.shell = TokenStyle(
            self.style.templates,
            {name: "${" + variable + "}" for name, (_, variable) in BUILTINS[GITHUB].items()},
            safe_names=False,
            known_vars=frozenset(known),
            unknown_var="${{ vars.{name} }}",
        )
        document: dict[str, Any] = {}
        if pipeline.name:
            document["name"] = pipeline.name
        document["on"] = self.triggers(pipeline.triggers)
        if pipeline.env:
            document["env"] = self.env(pipeline.env)
        document["jobs"] = {job.id: self.job(job) for job in pipeline.jobs}
        undefined = [name for name in references(pipeline, VAR) if name not in known]
        if undefined:
            self.notes.add(
                "The config reads variables it does not set, so they became repository "
                f"variables (vars): {', '.join(undefined)}. Add them in the repository settings."
            )
        secrets = references(pipeline, CREDENTIAL)
        if secrets:
            self.notes.add(f"Add these secrets to the repository settings: {', '.join(secrets)}.")
        return dump_yaml(document)

    def triggers(self, triggers: Triggers) -> dict[str, Any]:
        """The `on` mapping."""
        events: dict[str, Any] = {}
        if triggers.push:
            push: dict[str, Any] = {}
            if triggers.push_branches:
                push["branches"] = triggers.push_branches
            if triggers.push_tags:
                push["tags"] = triggers.push_tags
            events["push"] = push
        if triggers.pull_request:
            events["pull_request"] = (
                {"branches": triggers.pr_branches} if triggers.pr_branches else {}
            )
        if triggers.schedules:
            events["schedule"] = [{"cron": cron} for cron in triggers.schedules]
        if triggers.manual or not events:
            events["workflow_dispatch"] = {}
        return events

    def env(self, values: dict[str, str]) -> dict[str, str]:
        """An env mapping with references written for GitHub."""
        return {key: self.style.format(value) for key, value in values.items()}

    def job(self, job: Job) -> dict[str, Any]:
        """One job."""
        body: dict[str, Any] = {}
        if job.name:
            body["name"] = job.name
        body["runs-on"] = self.runs_on(job)
        if job.needs:
            body["needs"] = job.needs
        condition = self.condition(job)
        if condition:
            body["if"] = condition
        if job.matrix is not None:
            matrix: dict[str, Any] = dict(job.matrix.axes)
            if job.matrix.combos:
                matrix["include"] = job.matrix.combos
            body["strategy"] = {"matrix": matrix}
        if job.image:
            body["container"] = self.style.format(job.image)
        if job.services:
            body["services"] = {
                service.name: self.service(service.image, service.env, service.ports)
                for service in job.services
            }
        if job.env:
            body["env"] = self.env(job.env)
        if job.timeout_minutes is not None:
            body["timeout-minutes"] = job.timeout_minutes
        if job.allow_failure:
            body["continue-on-error"] = True
        body["steps"] = [self.step(step) for step in job.steps]
        if not job.steps:
            body["steps"] = [{"run": "true"}]
        return body

    def runs_on(self, job: Job) -> Any:
        """The runner labels of a job."""
        if job.runner_label:
            self.notes.add(
                f"Job '{job.title}' runs on a self-hosted runner with the labels "
                f"{job.runner_label}. Check that a runner has them."
            )
            return ["self-hosted"] + job.runner_label.split(",")
        return GITHUB_RUNNERS[job.runner or LINUX]

    @staticmethod
    def condition(job: Job) -> str:
        """The `if` of a job with a branch or tag filter."""
        if job.tags_only:
            return "startsWith(github.ref, 'refs/tags/')"
        tests = [f"github.ref == 'refs/heads/{branch}'" for branch in job.branches]
        return " || ".join(tests)

    def service(self, image: str, env: dict[str, str], ports: list[str]) -> dict[str, Any]:
        """One service container."""
        body: dict[str, Any] = {"image": self.style.format(image)}
        if env:
            body["env"] = self.env(env)
        if ports:
            body["ports"] = ports
        return body

    def step(self, step: Step) -> dict[str, Any]:
        """One step."""
        body: dict[str, Any] = {}
        if step.name:
            body["name"] = step.name
        if step.when:
            body["if"] = WHEN[step.when]
        if step.kind == CHECKOUT:
            body["uses"] = action(GITHUB_CHECKOUT)
        elif step.kind == SETUP:
            name, version_input = SETUP_TOOLS[step.tool][0], SETUP_TOOLS[step.tool][1]
            body["uses"] = action(name)
            body["with"] = {version_input: self.style.format(step.version)}
        elif step.kind == CACHE:
            body["uses"] = action(GITHUB_CACHE)
            body["with"] = {"path": self.lines(step.paths), "key": self.cache_key(step)}
        elif step.kind in (UPLOAD, DOWNLOAD):
            body["uses"] = action(GITHUB_UPLOAD if step.kind == UPLOAD else GITHUB_DOWNLOAD)
            inputs: dict[str, str] = {}
            if step.artifact:
                inputs["name"] = self.style.format(step.artifact)
            if step.paths:
                inputs["path"] = self.lines(step.paths)
            body["with"] = inputs
        else:
            body["run"] = self.shell.format(step.command)
            if step.shell:
                body["shell"] = step.shell
            if step.working_directory:
                body["working-directory"] = self.style.format(step.working_directory)
        if step.env:
            body["env"] = self.env(step.env)
        return body

    def lines(self, paths: list[str]) -> str:
        """Paths as the multi-line value actions take."""
        return "\n".join(self.style.format(path) for path in paths)

    def cache_key(self, step: Step) -> str:
        """An actions/cache key: the prefix, the OS and a hash of the key files."""
        key = f"{self.style.format(step.cache_prefix)}-${{{{ runner.os }}}}"
        if step.cache_files:
            files = ", ".join(f"'{name}'" for name in step.cache_files)
            key += f"-${{{{ hashFiles({files}) }}}}"
        return key
