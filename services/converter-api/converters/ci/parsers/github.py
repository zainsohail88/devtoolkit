"""Reads a GitHub Actions workflow into the shared pipeline model.

Example input:

    on:
      push:
        branches: [main]
    jobs:
      test:
        runs-on: ubuntu-latest
        steps:
          - uses: actions/checkout@v4
          - run: make test
"""

from __future__ import annotations

import re
from typing import Any

from converters.ci.conditions import ConditionReader, apply_condition, dropped_condition
from converters.ci.constants import (
    ALWAYS,
    BUILTIN,
    CACHE,
    CHECKOUT,
    CREDENTIAL,
    DOWNLOAD,
    FAILURE,
    GITHUB,
    GITHUB_CACHE,
    GITHUB_CHECKOUT,
    GITHUB_CONTEXTS,
    GITHUB_DOWNLOAD,
    GITHUB_UPLOAD,
    LABELS,
    LINUX,
    MACOS,
    MATRIX,
    RUN,
    SETUP,
    SETUP_TOOLS,
    UPLOAD,
    VAR,
    WINDOWS,
)
from converters.ci.errors import CiError
from converters.ci.models import Job, Matrix, Pipeline, Service, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import BuiltinReader, token
from converters.ci.values import (
    as_bool,
    as_int,
    as_list,
    mapping,
    slug,
    string_map,
    strings,
    text,
    unique,
)
from converters.ci.yaml_io import load_config

EXPRESSION = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
REFERENCE = re.compile(r"^(secrets|env|vars|matrix)\.([A-Za-z_][A-Za-z0-9_-]*)$")
HASH_FILES = re.compile(r"hashFiles\(([^)]*)\)")
QUOTED = re.compile(r"'([^']*)'|\"([^\"]*)\"")
RUNNER_OS = "runner.os"
CONDITIONS = ConditionReader(
    branch=[
        re.compile(r"github\.ref\s*==\s*'refs/heads/([^']+)'"),
        re.compile(r"github\.ref_name\s*==\s*'([^']+)'"),
    ],
    tag=[re.compile(r"startsWith\(\s*github\.ref\s*,\s*'refs/tags/'\s*\)")],
    neutral=[re.compile(r"success\(\)")],
)
STEP_CONDITIONS = {
    "always()": ALWAYS,
    "!cancelled()": ALWAYS,
    "failure()": FAILURE,
    "success()": "",
}
KNOWN_EVENTS = ("push", "pull_request", "pull_request_target", "schedule", "workflow_dispatch")
SKIPPED_WORKFLOW_KEYS = ("permissions", "concurrency", "defaults")
SKIPPED_JOB_KEYS = ("permissions", "concurrency", "defaults", "outputs", "environment")
SKIPPED_STEP_KEYS = ("timeout-minutes", "continue-on-error")


class GithubParser:
    """Reads a GitHub Actions workflow into the shared model."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert to `notes`."""
        self.notes = notes
        self.builtins = BuiltinReader(GITHUB)

    def parse(self, source: str) -> Pipeline:
        """The pipeline of one workflow file."""
        data = load_config(source, LABELS[GITHUB])
        jobs = mapping(data.get("jobs"))
        if not jobs:
            raise CiError("A GitHub Actions workflow needs a jobs mapping with at least one job.")
        pipeline = Pipeline(name=text(data.get("name")))
        pipeline.triggers = self.triggers(data.get("on"))
        pipeline.env = self.env(data.get("env"))
        for key in SKIPPED_WORKFLOW_KEYS:
            if key in data:
                self.notes.add(f"The workflow setting '{key}' has no equivalent and was left out.")
        ids: dict[str, str] = {}
        taken: set[str] = set()
        for key in jobs:
            ids[str(key)] = unique(slug(str(key)), taken)
        for key, body in jobs.items():
            job = self.job(ids[str(key)], str(key), mapping(body))
            if job is not None:
                job.needs = [ids[need] for need in job.needs if need in ids]
                pipeline.jobs.append(job)
        kept = {job.id for job in pipeline.jobs}
        for job in pipeline.jobs:
            job.needs = [need for need in job.needs if need in kept]
        return pipeline

    def triggers(self, value: Any) -> Triggers:
        """The events of the `on` key."""
        events = value if isinstance(value, dict) else {name: None for name in strings(value)}
        triggers = Triggers(push="push" in events)
        push = mapping(events.get("push"))
        triggers.push_branches = strings(push.get("branches"))
        triggers.push_tags = strings(push.get("tags"))
        for name in ("pull_request", "pull_request_target"):
            if name in events:
                triggers.pull_request = True
                triggers.pr_branches = strings(mapping(events.get(name)).get("branches"))
        for entry in as_list(events.get("schedule")):
            cron = text(mapping(entry).get("cron"))
            if cron:
                triggers.schedules.append(cron)
        triggers.manual = "workflow_dispatch" in events
        if mapping(events.get("workflow_dispatch")).get("inputs"):
            self.notes.add("The inputs of workflow_dispatch have no equivalent and were left out.")
        for event in events:
            if event not in KNOWN_EVENTS:
                self.notes.add(f"The trigger '{event}' has no equivalent and was left out.")
        for name in ("push", "pull_request", "pull_request_target"):
            for key in mapping(events.get(name)):
                if key not in ("branches", "tags"):
                    self.notes.add(f"The {name} filter '{key}' did not convert.")
        return triggers

    def env(self, value: Any) -> dict[str, str]:
        """An env mapping with its expressions read."""
        return {key: self.expressions(item) for key, item in string_map(value).items()}

    def expressions(self, value: str) -> str:
        """`value` with `${{ }}` expressions and built-in variables as neutral references."""
        return self.builtins.read(EXPRESSION.sub(self.expression, value))

    def expression(self, match: re.Match[str]) -> str:
        """The neutral reference of one `${{ }}` expression, or the expression as written."""
        inner = match.group(1)
        if inner in GITHUB_CONTEXTS:
            return token(BUILTIN, GITHUB_CONTEXTS[inner])
        found = REFERENCE.match(inner)
        if found is None:
            self.notes.add(f"The expression '{match.group(0)}' was kept as written.")
            return match.group(0)
        kinds = {"secrets": CREDENTIAL, "env": VAR, "vars": VAR, "matrix": MATRIX}
        return token(kinds[found.group(1)], found.group(2))

    def job(self, job_id: str, key: str, body: dict[str, Any]) -> Job | None:
        """One job, or None for a call to a reusable workflow."""
        if "uses" in body:
            self.notes.add(
                f"Job '{key}' calls the reusable workflow {text(body['uses'])}. "
                "It was left out: copy its jobs in by hand."
            )
            return None
        name = text(body.get("name"))
        job = Job(id=job_id, name=name if name and name != job_id else "")
        if key != job_id and not job.name:
            job.name = key
        job.needs = strings(body.get("needs"))
        self.runner(job, body.get("runs-on"))
        self.container(job, body.get("container"))
        for service_name, service in mapping(body.get("services")).items():
            job.services.append(self.service(str(service_name), service))
        job.env = job.env | self.env(body.get("env"))
        job.timeout_minutes = as_int(body.get("timeout-minutes"))
        job.allow_failure = as_bool(body.get("continue-on-error"))
        condition = self.condition(text(body.get("if")))
        if condition and not apply_condition(job, CONDITIONS.read(condition)):
            self.notes.add(dropped_condition(job, condition))
        job.matrix = self.matrix(job, mapping(body.get("strategy")))
        for key_name in SKIPPED_JOB_KEYS:
            if key_name in body:
                self.notes.add(f"Job '{job.title}' sets '{key_name}', which was left out.")
        for raw in as_list(body.get("steps")):
            step = self.step(job, mapping(raw))
            if step is not None:
                job.steps.append(step)
        return job

    @staticmethod
    def condition(value: str) -> str:
        """An `if` without its optional `${{ }}` wrapper."""
        found = EXPRESSION.fullmatch(value.strip())
        return found.group(1) if found else value.strip()

    def runner(self, job: Job, value: Any) -> None:
        """The runner of `runs-on`: an operating system or self-hosted labels."""
        labels = strings(value) if not isinstance(value, dict) else strings(value.get("labels"))
        joined = " ".join(labels).lower()
        if "${{" in joined:
            self.notes.add(
                f"Job '{job.title}' picks its runner from an expression. It runs on Linux in "
                "the result."
            )
            job.runner = LINUX
            return
        job.runner = runner_os(joined)
        if "self-hosted" in labels or isinstance(value, dict) or not job.runner:
            job.runner_label = ",".join(label for label in labels if label != "self-hosted")

    def container(self, job: Job, value: Any) -> None:
        """The container image of the job and its environment."""
        if isinstance(value, dict):
            job.image = self.expressions(text(value.get("image")))
            job.env = self.env(value.get("env"))
            for key in value:
                if key not in ("image", "env"):
                    self.notes.add(f"Job '{job.title}' sets container '{key}', which was left out.")
        elif value is not None:
            job.image = self.expressions(text(value))

    def service(self, name: str, value: Any) -> Service:
        """One service container."""
        body = mapping(value)
        image = text(body.get("image")) if body else text(value)
        service = Service(name=name, image=self.expressions(image))
        service.env = self.env(body.get("env"))
        service.ports = strings(body.get("ports"))
        if "options" in body:
            self.notes.add(f"The options of service '{name}' were left out.")
        return service

    def matrix(self, job: Job, strategy: dict[str, Any]) -> Matrix | None:
        """The matrix of a job strategy."""
        for key in ("fail-fast", "max-parallel"):
            if key in strategy:
                self.notes.add(f"Job '{job.title}' sets {key}, which was left out.")
        raw = strategy.get("matrix")
        if raw is None:
            return None
        if not isinstance(raw, dict):
            self.notes.add(f"The matrix of job '{job.title}' is an expression and was left out.")
            return None
        matrix = Matrix()
        for name, values in raw.items():
            if name in ("include", "exclude"):
                continue
            if not isinstance(values, list):
                self.notes.add(f"Matrix axis '{name}' of job '{job.title}' was left out.")
                continue
            matrix.axes[str(name)] = [text(value) for value in values]
        include = [string_map(entry) for entry in as_list(raw.get("include"))]
        if include and not matrix.axes:
            matrix.combos = include
        elif include or "exclude" in raw:
            self.notes.add(
                f"The include and exclude entries of the matrix of job '{job.title}' were left out."
            )
        return matrix if matrix.axes or matrix.combos else None

    def step(self, job: Job, body: dict[str, Any]) -> Step | None:
        """One step, or None for an action without an equivalent."""
        name = text(body.get("name"))
        when = self.step_condition(job, name, text(body.get("if")))
        for key in SKIPPED_STEP_KEYS:
            if key in body:
                self.notes.add(f"A step of job '{job.title}' sets '{key}', which was left out.")
        if "uses" in body:
            step = self.action(job, text(body["uses"]), name, mapping(body.get("with")))
        else:
            step = Step(kind=RUN, name=name, command=self.expressions(text(body.get("run"))))
            step.shell = text(body.get("shell"))
            step.working_directory = self.expressions(text(body.get("working-directory")))
        if step is not None:
            step.when = when
            step.env = self.env(body.get("env"))
        return step

    def step_condition(self, job: Job, name: str, value: str) -> str:
        """always, failure or nothing, from the `if` of a step."""
        condition = self.condition(value)
        if not condition:
            return ""
        if condition in STEP_CONDITIONS:
            return STEP_CONDITIONS[condition]
        label = f"Step '{name}'" if name else "A step"
        self.notes.add(
            f"{label} of job '{job.title}' has the condition '{condition}', which did not "
            "convert. The step now runs every time."
        )
        return ""

    def action(self, job: Job, uses: str, name: str, inputs: dict[str, Any]) -> Step | None:
        """The model step of a known action, or None with a note."""
        action = uses.split("@", 1)[0]
        values = {key: text(value) for key, value in inputs.items()}
        tool = next((key for key, entry in SETUP_TOOLS.items() if entry[0] == action), "")
        if action == GITHUB_CHECKOUT:
            step = Step(kind=CHECKOUT, name=name)
            self.extra_inputs(job, uses, values, ())
        elif tool:
            version_input = SETUP_TOOLS[tool][1]
            step = Step(kind=SETUP, name=name, tool=tool)
            step.version = self.expressions(values.get(version_input, ""))
            self.extra_inputs(job, uses, values, (version_input,))
        elif action == GITHUB_CACHE:
            step = Step(kind=CACHE, name=name, paths=self.paths(values.get("path", "")))
            self.cache_key(step, values.get("key", ""))
            self.extra_inputs(job, uses, values, ("path", "key"))
        elif action in (GITHUB_UPLOAD, GITHUB_DOWNLOAD):
            kind = UPLOAD if action == GITHUB_UPLOAD else DOWNLOAD
            step = Step(kind=kind, name=name, artifact=self.expressions(values.get("name", "")))
            step.paths = self.paths(values.get("path", ""))
            self.extra_inputs(job, uses, values, ("name", "path"))
        else:
            label = f"Step '{name}'" if name else "A step"
            self.notes.add(
                f"{label} of job '{job.title}' uses the action {uses}, which has no equivalent. "
                "It was left out: add the same work by hand."
            )
            return None
        return step

    def extra_inputs(
        self, job: Job, uses: str, values: dict[str, str], known: tuple[str, ...]
    ) -> None:
        """A note for each input of a known action that did not convert."""
        for key in values:
            if key not in known:
                self.notes.add(f"Input '{key}' of {uses} in job '{job.title}' was left out.")

    def paths(self, value: str) -> list[str]:
        """The lines of a path input."""
        return [self.expressions(line.strip()) for line in value.splitlines() if line.strip()]

    def cache_key(self, step: Step, key: str) -> None:
        """The prefix and the hashed files of an actions/cache key."""
        for found in HASH_FILES.finditer(key):
            for quoted in QUOTED.finditer(found.group(1)):
                step.cache_files.append(quoted.group(1) or quoted.group(2))
        rest = EXPRESSION.sub(self.key_expression, key)
        step.cache_prefix = re.sub(r"-{2,}", "-", rest).strip("-") or "cache"

    def key_expression(self, match: re.Match[str]) -> str:
        """Drops the hashFiles and runner.os parts of a cache key, notes any other part."""
        inner = match.group(1)
        if not inner.startswith("hashFiles(") and inner != RUNNER_OS:
            self.notes.add(f"The cache key part '{match.group(0)}' was left out.")
        return "-"


def runner_os(labels: str) -> str:
    """linux, windows, macos or nothing, from runner labels in lowercase."""
    if "windows" in labels:
        return WINDOWS
    if "macos" in labels:
        return MACOS
    if "ubuntu" in labels or "linux" in labels:
        return LINUX
    return ""
