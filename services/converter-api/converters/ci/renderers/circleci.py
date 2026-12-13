"""Writes the shared pipeline model as a CircleCI config."""

from __future__ import annotations

from typing import Any

from converters.ci.adapt import first_line, setup_as_image
from converters.ci.constants import (
    ALWAYS,
    BUILTINS,
    CACHE,
    CHECKOUT,
    CIRCLECI,
    CIRCLECI_MACHINE,
    CIRCLECI_VERSION,
    CREDENTIAL,
    DOWNLOAD,
    FAILURE,
    MACOS,
    MATRIX,
    RUN,
    UPLOAD,
    WINDOWS,
)
from converters.ci.matrix import axes_of
from converters.ci.models import Job, Pipeline, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import TokenStyle, readable, references, token, token_kinds
from converters.ci.values import glob_to_regex, slug, variable_name
from converters.ci.yaml_io import dump_yaml

STYLE = TokenStyle(
    {"var": "${name}", "secret": "${name}", "matrix": "<< parameters.{name} >>"},
    {name: "${" + variable + "}" for name, (_, variable) in BUILTINS[CIRCLECI].items()},
)
WHEN = {ALWAYS: "always", FAILURE: "on_fail"}
BASE_IMAGE = "cimg/base:current"
MACOS_XCODE = "16.0.0"


class CircleciRenderer:
    """Writes a pipeline as a .circleci/config.yml."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert exactly to `notes`."""
        self.notes = notes

    def render(self, pipeline: Pipeline) -> str:
        """The config file."""
        filters = self.trigger_filters(pipeline.triggers)
        jobs: dict[str, Any] = {}
        entries: list[Any] = []
        for job in pipeline.jobs:
            jobs[job.id] = self.job(job, pipeline.env)
            entries.append(self.entry(job, filters))
        workflow = slug(pipeline.name) if pipeline.name else "ci"
        document: dict[str, Any] = {
            "version": float(CIRCLECI_VERSION),
            "jobs": jobs,
            "workflows": {workflow: {"jobs": entries}},
        }
        secrets = references(pipeline, CREDENTIAL)
        if secrets:
            self.notes.add(
                "Add these environment variables to a CircleCI context or the project settings: "
                f"{', '.join(secrets)}."
            )
        return dump_yaml(document)

    def trigger_filters(self, triggers: Triggers) -> dict[str, Any]:
        """The filters every job gets from the push triggers."""
        filters: dict[str, Any] = {}
        if triggers.push_branches:
            filters["branches"] = {"only": triggers.push_branches}
        if triggers.push_tags:
            filters["tags"] = {"only": [glob_to_regex(tag) for tag in triggers.push_tags]}
            if not triggers.push_branches:
                filters["branches"] = {"ignore": "/.*/"}
        if triggers.pull_request:
            self.notes.add(
                "CircleCI builds pull requests through the project settings. Check them there."
            )
        for cron in triggers.schedules:
            self.notes.add(
                f"Add a scheduled pipeline with the cron '{cron}' in the CircleCI project settings."
            )
        if not triggers.push:
            self.notes.add(
                "The source pipeline does not run on pushes. CircleCI builds every push unless "
                "the project settings say otherwise."
            )
        return filters

    def entry(self, job: Job, trigger_filters: dict[str, Any]) -> Any:
        """The workflow entry of a job."""
        settings: dict[str, Any] = {}
        if job.needs:
            settings["requires"] = job.needs
        filters = dict(trigger_filters)
        if job.branches:
            filters["branches"] = {"only": job.branches}
        if job.tags_only:
            filters = {"tags": {"only": "/.*/"}, "branches": {"ignore": "/.*/"}}
        if filters:
            settings["filters"] = filters
        if job.matrix is not None:
            axes, excluded = axes_of(job.matrix)
            matrix: dict[str, Any] = {
                "parameters": {variable_name(name): values for name, values in axes.items()}
            }
            if excluded:
                matrix["exclude"] = [
                    {variable_name(name): value for name, value in combo.items()}
                    for combo in excluded
                ]
            settings["matrix"] = matrix
        return {job.id: settings} if settings else job.id

    def job(self, job: Job, pipeline_env: dict[str, str]) -> dict[str, Any]:
        """One job."""
        steps = setup_as_image(job, self.notes)
        body = self.executor(job)
        if job.matrix is not None:
            names = axes_of(job.matrix)[0]
            body["parameters"] = {variable_name(name): {"type": "string"} for name in names}
        environment = self.environment(job, pipeline_env | job.env)
        if environment:
            body["environment"] = environment
        if job.timeout_minutes is not None:
            self.notes.add(
                f"CircleCI has no job timeout: the timeout of job '{job.title}' was left out."
            )
        if job.allow_failure:
            self.notes.add(
                f"Job '{job.title}' may fail in the source. CircleCI has no such "
                "setting, so a failure now fails the workflow."
            )
        rendered: list[Any] = []
        saves: list[Any] = []
        for step in steps:
            rendered.extend(self.step(job, step, saves))
        body["steps"] = rendered + saves or ["checkout"]
        return body

    def executor(self, job: Job) -> dict[str, Any]:
        """Where the job runs."""
        if job.runner_label:
            self.notes.add(
                f"Job '{job.title}' runs on the self-hosted resource class {job.runner_label}. "
                "Check that it exists."
            )
            return {"machine": True, "resource_class": job.runner_label}
        if job.runner == MACOS:
            self.notes.add(
                f"Job '{job.title}' runs on macOS with Xcode {MACOS_XCODE}. Pick the "
                "Xcode version you need."
            )
            return {"macos": {"xcode": MACOS_XCODE}}
        if job.runner == WINDOWS:
            self.notes.add(
                f"Job '{job.title}' ran on Windows. CircleCI needs the windows orb for that, so "
                "it runs on Linux in the result."
            )
        if job.image or job.services:
            image = STYLE.format(job.image) if job.image else BASE_IMAGE
            if not job.image:
                self.notes.add(f"Job '{job.title}' runs in {BASE_IMAGE} so it can have services.")
            docker: list[dict[str, Any]] = [{"image": image}]
            for service in job.services:
                entry: dict[str, Any] = {"image": STYLE.format(service.image)}
                if service.env:
                    entry["environment"] = self.environment(job, service.env)
                docker.append(entry)
            if job.services:
                names = ", ".join(service.name for service in job.services)
                self.notes.add(
                    f"CircleCI runs the services of job '{job.title}' ({names}) on localhost, "
                    "not under their service names. Update host names in the commands."
                )
            return {"docker": docker}
        return {"machine": {"image": CIRCLECI_MACHINE}}

    def environment(self, job: Job, values: dict[str, str]) -> dict[str, str]:
        """Environment values. CircleCI does not expand references in them, so a secret of
        the same name comes from a context and other references are left out."""
        result: dict[str, str] = {}
        for key, value in values.items():
            if value == token(CREDENTIAL, key):
                continue
            if token_kinds(value) - {MATRIX}:
                self.notes.add(
                    f"CircleCI does not expand references in environment values: {key} of job "
                    f"'{job.title}' ({readable(value)}) was left out. Set it in a context."
                )
                continue
            result[key] = STYLE.format(value)
        return result

    def step(self, job: Job, step: Step, saves: list[Any]) -> list[Any]:
        """The CircleCI steps of one model step; save_cache steps go to `saves`."""
        if step.kind == CHECKOUT:
            return ["checkout"]
        if step.kind == CACHE:
            key = STYLE.format(step.cache_prefix)
            for name in step.cache_files:
                key += '-{{ checksum "' + name + '" }}'
            paths = [STYLE.format(path) for path in step.paths]
            saves.append({"save_cache": {"key": key, "paths": paths}})
            return [{"restore_cache": {"keys": [key]}}]
        if step.kind == UPLOAD:
            if step.when:
                self.notes.add(
                    f"CircleCI stores artifacts of job '{job.title}' only when the "
                    "steps before succeed."
                )
            entries = []
            for path in step.paths:
                entry = {"path": STYLE.format(path)}
                if step.artifact and len(step.paths) == 1:
                    entry["destination"] = STYLE.format(step.artifact)
                entries.append({"store_artifacts": entry})
            return entries
        if step.kind == DOWNLOAD:
            self.notes.add(
                f"Job '{job.title}' downloads the artifact {readable(step.artifact)}. CircleCI "
                "passes files between jobs with persist_to_workspace and attach_workspace: "
                "add them by hand."
            )
            return []
        return [self.run(job, step)]

    def run(self, job: Job, step: Step) -> dict[str, Any]:
        """One run step."""
        command = STYLE.format(step.command)
        body: dict[str, Any] = {}
        if step.name:
            body["name"] = step.name
        body["command"] = command
        if step.env:
            environment = self.environment(job, step.env)
            if environment:
                body["environment"] = environment
        if step.working_directory:
            body["working_directory"] = STYLE.format(step.working_directory)
        if step.shell:
            body["shell"] = step.shell
            if step.shell in ("pwsh", "powershell", "cmd"):
                self.notes.add(
                    f"Job '{job.title}' runs '{first_line(step.command)}' with "
                    f"{step.shell}. Check that the executor has it."
                )
        if step.when:
            body["when"] = WHEN[step.when]
        if list(body) == ["command"]:
            return {RUN: command}
        return {RUN: body}
