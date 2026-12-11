"""Writes the shared pipeline model as a GitLab CI config."""

from __future__ import annotations

from typing import Any

from converters.ci.adapt import first_line, setup_as_image
from converters.ci.constants import (
    ALWAYS,
    BUILTIN,
    BUILTINS,
    CACHE,
    CHECKOUT,
    CREDENTIAL,
    DOWNLOAD,
    FAILURE,
    GITLAB,
    GITLAB_KEYWORDS,
    GITLAB_RUNNER_TAGS,
    UPLOAD,
    WINDOWS,
)
from converters.ci.graph import assign_stages
from converters.ci.models import Job, Pipeline, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import TokenStyle, readable, references, token, without_own_secrets
from converters.ci.values import glob_to_regex, variable_name
from converters.ci.yaml_io import dump_yaml

STYLE = TokenStyle(
    {"var": "${name}", "secret": "${name}", "matrix": "${name}"},
    {name: field for name, (field, _) in BUILTINS[GITLAB].items()},
)
# The GitLab.com Windows runners run scripts in PowerShell, which reads $env:NAME.
POWERSHELL = TokenStyle(
    {"var": "$env:{name}", "secret": "$env:{name}", "matrix": "$env:{name}"},
    {name: "$env:" + variable for name, (_, variable) in BUILTINS[GITLAB].items()},
)
FAILED_ONLY = 'if [ "$CI_JOB_STATUS" = "failed" ]; then\n{command}\nfi'
FAILED_ONLY_POWERSHELL = 'if ($env:CI_JOB_STATUS -eq "failed") {\n{command}\n}'
MAX_CACHE_FILES = 2


def duration(minutes: int) -> str:
    """Minutes as a GitLab duration: 90 -> '1h 30m'."""
    hours, rest = divmod(minutes, 60)
    parts = ([f"{hours}h"] if hours else []) + ([f"{rest}m"] if rest or not hours else [])
    return " ".join(parts)


class GitlabRenderer:
    """Writes a pipeline as a .gitlab-ci.yml."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert exactly to `notes`."""
        self.notes = notes
        self.keys: dict[str, str] = {}

    def render(self, pipeline: Pipeline) -> str:
        """The config file."""
        document: dict[str, Any] = {}
        rules = self.workflow(pipeline.triggers)
        if rules:
            document["workflow"] = {"rules": rules}
        stages = assign_stages(pipeline)
        document["stages"] = stages
        env = without_own_secrets(pipeline.env)
        if env:
            document["variables"] = {key: STYLE.format(value) for key, value in env.items()}
        self.keys = {job.id: self.key(job) for job in pipeline.jobs}
        previous: dict[str, list[str]] = {}
        for index, stage in enumerate(stages):
            before = stages[index - 1] if index else None
            previous[stage] = [job.id for job in pipeline.jobs if job.stage == before]
        for job in pipeline.jobs:
            document[self.keys[job.id]] = self.job(job, previous[job.stage])
        secrets = references(pipeline, CREDENTIAL)
        if secrets:
            self.notes.add(
                "Add these as masked CI/CD variables in the GitLab project settings: "
                f"{', '.join(secrets)}."
            )
        return dump_yaml(document)

    @staticmethod
    def key(job: Job) -> str:
        """The job key: its display name unless GitLab reserves it."""
        name = job.title
        if name in GITLAB_KEYWORDS or name.startswith("."):
            return f"job-{job.id}"
        return name

    def workflow(self, triggers: Triggers) -> list[dict[str, str]]:
        """The workflow rules for the triggers, or none for "every push"."""
        rules: list[dict[str, str]] = []
        if triggers.push and triggers.push_branches:
            tests = [f'$CI_COMMIT_BRANCH == "{branch}"' for branch in triggers.push_branches]
            rules.append({"if": " || ".join(tests)})
        if triggers.push and triggers.push_tags:
            if "*" in triggers.push_tags:
                rules.append({"if": "$CI_COMMIT_TAG"})
            else:
                tests = [f"$CI_COMMIT_TAG =~ {glob_to_regex(tag)}" for tag in triggers.push_tags]
                rules.append({"if": " || ".join(tests)})
        every_push = triggers.push and not triggers.push_branches and not triggers.push_tags
        for cron in triggers.schedules:
            self.notes.add(
                f"Add a pipeline schedule with the cron '{cron}' in the GitLab project settings."
            )
        if every_push and not triggers.pull_request:
            return []
        if every_push:
            rules.append({"if": "$CI_COMMIT_BRANCH || $CI_COMMIT_TAG"})
        if triggers.pull_request:
            test = '$CI_PIPELINE_SOURCE == "merge_request_event"'
            if triggers.pr_branches:
                targets = " || ".join(
                    f'$CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "{branch}"'
                    for branch in triggers.pr_branches
                )
                test = f"{test} && ({targets})"
            rules.append({"if": test})
        if triggers.manual:
            rules.append({"if": '$CI_PIPELINE_SOURCE == "web"'})
        if triggers.schedules:
            rules.append({"if": '$CI_PIPELINE_SOURCE == "schedule"'})
        return rules

    def job(self, job: Job, implied: list[str]) -> dict[str, Any]:
        """One job."""
        steps = setup_as_image(job, self.notes)
        body: dict[str, Any] = {"stage": job.stage}
        if job.image:
            body["image"] = STYLE.format(job.image)
        elif not job.runner_label and job.runner not in GITLAB_RUNNER_TAGS:
            self.notes.add(
                f"Job '{job.title}' has no image, so GitLab CI uses the default image of the "
                "runner. Set one if the job needs tools the runner image lacks."
            )
        if job.services:
            body["services"] = [
                self.service(entry.name, entry.image, entry.env) for entry in job.services
            ]
        if sorted(job.needs) != sorted(implied):
            body["needs"] = [self.keys[need] for need in job.needs]
        variables = without_own_secrets(job.env)
        if not any(step.kind == CHECKOUT for step in steps):
            variables["GIT_STRATEGY"] = "none"
        for step in steps:
            for key, value in without_own_secrets(step.env).items():
                if variables.get(key, value) != value:
                    self.notes.add(
                        f"Job '{job.title}' sets {key} to different values in different steps. "
                        "GitLab CI sets it once per job: check its value."
                    )
                variables[key] = value
        if variables:
            body["variables"] = {key: STYLE.format(value) for key, value in variables.items()}
        tags = self.tags(job)
        if tags:
            body["tags"] = tags
        rules = self.rules(job)
        if rules:
            body["rules"] = rules
        if job.matrix is not None:
            entries = [job.matrix.axes] if job.matrix.axes else job.matrix.combos
            body["parallel"] = {"matrix": [self.axes(entry) for entry in entries]}
        if job.timeout_minutes is not None:
            body["timeout"] = duration(job.timeout_minutes)
        if job.allow_failure:
            body["allow_failure"] = True
        caches = [self.cache(job, step) for step in steps if step.kind == CACHE]
        if caches:
            body["cache"] = caches if len(caches) > 1 else caches[0]
        script = [
            line
            for step in steps
            if step.kind == "run" and not step.when
            for line in self.lines(job, step)
        ]
        after = [
            line
            for step in steps
            if step.kind == "run" and step.when
            for line in self.lines(job, step)
        ]
        body["script"] = script or ["true"]
        if after:
            body["after_script"] = after
        artifacts = self.artifacts(job, [step for step in steps if step.kind == UPLOAD])
        if artifacts:
            body["artifacts"] = artifacts
        for step in steps:
            if step.kind == DOWNLOAD and step.paths:
                self.notes.add(
                    f"Job '{job.title}' downloads artifacts to {readable(step.paths[0])}. "
                    "GitLab CI restores them to the paths they were saved from."
                )
        return body

    @staticmethod
    def service(name: str, image: str, env: dict[str, str]) -> dict[str, Any]:
        """One service with its alias."""
        body: dict[str, Any] = {"name": STYLE.format(image), "alias": name}
        if env:
            body["variables"] = {key: STYLE.format(value) for key, value in env.items()}
        return body

    def tags(self, job: Job) -> list[str]:
        """Runner tags for self-hosted labels or a Windows or macOS runner."""
        if job.runner_label:
            self.notes.add(
                f"Job '{job.title}' runs on runners with the tags {job.runner_label}. "
                "Check that your runners have them."
            )
            return job.runner_label.split(",")
        if job.runner in GITLAB_RUNNER_TAGS:
            self.notes.add(
                f"Job '{job.title}' uses the GitLab.com runner tag "
                f"{GITLAB_RUNNER_TAGS[job.runner]}. Self-managed GitLab needs its own tag."
            )
            return [GITLAB_RUNNER_TAGS[job.runner]]
        return []

    @staticmethod
    def rules(job: Job) -> list[dict[str, str]]:
        """Rules for a branch or tag filter."""
        if job.tags_only:
            return [{"if": "$CI_COMMIT_TAG"}]
        if job.branches:
            tests = [f'$CI_COMMIT_BRANCH == "{branch}"' for branch in job.branches]
            return [{"if": " || ".join(tests)}]
        return []

    @staticmethod
    def axes(entry: Any) -> dict[str, Any]:
        """One matrix entry with references and names made safe."""
        return {variable_name(key): value for key, value in entry.items()}

    def lines(self, job: Job, step: Step) -> list[str]:
        """The script lines of one run step."""
        windows = job.runner == WINDOWS
        style = POWERSHELL if windows else STYLE
        command = style.format(step.command)
        if step.when == FAILURE:
            template = FAILED_ONLY_POWERSHELL if windows else FAILED_ONLY
            command = template.replace("{command}", command)
        if step.shell and step.shell not in ("bash", "sh"):
            self.notes.add(
                f"Job '{job.title}' runs '{first_line(step.command)}' with {step.shell}. "
                "GitLab CI uses the shell of the runner."
            )
        if step.working_directory:
            directory = style.format(step.working_directory)
            home = style.format(token(BUILTIN, "workspace"))
            return [f'cd "{directory}"', command, f'cd "{home}"']
        return [command]

    def cache(self, job: Job, step: Step) -> dict[str, Any]:
        """One cache entry."""
        paths = [STYLE.format(path) for path in step.paths]
        prefix = STYLE.format(step.cache_prefix)
        if not step.cache_files:
            return {"key": prefix, "paths": paths}
        if len(step.cache_files) > MAX_CACHE_FILES:
            self.notes.add(
                f"The cache key of job '{job.title}' hashes more than two files. GitLab CI "
                "takes two: the rest were left out."
            )
        key = {"files": step.cache_files[:MAX_CACHE_FILES], "prefix": prefix}
        return {"key": key, "paths": paths}

    def artifacts(self, job: Job, uploads: list[Step]) -> dict[str, Any]:
        """One artifacts entry for every upload step of the job."""
        if not uploads:
            return {}
        names = [step.artifact for step in uploads if step.artifact]
        artifacts: dict[str, Any] = {}
        if names:
            artifacts["name"] = STYLE.format(names[0])
        if len(set(names)) > 1:
            self.notes.add(
                f"Job '{job.title}' uploads several artifacts. GitLab CI keeps one per job, "
                f"named {readable(names[0])}."
            )
        artifacts["paths"] = [STYLE.format(path) for step in uploads for path in step.paths]
        whens = {step.when for step in uploads}
        if ALWAYS in whens:
            artifacts["when"] = "always"
        elif whens == {FAILURE}:
            artifacts["when"] = "on_failure"
        return artifacts
