"""Reads a CircleCI config into the shared pipeline model.

Example input:

    version: 2.1
    jobs:
      test:
        docker:
          - image: cimg/node:20.11
        steps:
          - checkout
          - run: npm test
    workflows:
      ci:
        jobs:
          - test
"""

from __future__ import annotations

import re
from typing import Any

from converters.ci.constants import (
    ALWAYS,
    BUILTIN,
    CACHE,
    CHECKOUT,
    CIRCLECI,
    FAILURE,
    LABELS,
    LINUX,
    MACOS,
    MATRIX,
    RUN,
    UPLOAD,
)
from converters.ci.errors import CiError
from converters.ci.models import Job, Matrix, Pipeline, Service, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import BuiltinReader, token
from converters.ci.values import (
    as_list,
    mapping,
    slug,
    string_map,
    strings,
    text,
    unique,
)
from converters.ci.yaml_io import load_config

PARAMETER = re.compile(r"<<\s*(parameters|matrix|pipeline)\.([A-Za-z0-9_.-]+)\s*>>")
PIPELINE_VALUES = {"git.revision": "sha", "git.branch": "branch", "number": "run_number"}
CHECKSUM = re.compile(r"\{\{\s*checksum\s+\"([^\"]+)\"\s*\}\}")
TEMPLATE = re.compile(r"\{\{[^}]*\}\}")
WHEN = {"always": ALWAYS, "on_fail": FAILURE}
HANDLED_JOB_KEYS = ("docker", "machine", "macos", "executor", "environment", "steps", "parameters")
HANDLED_RUN_KEYS = ("command", "name", "environment", "working_directory", "shell", "when")


class CircleciParser:
    """Reads a CircleCI config into the shared model."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert to `notes`."""
        self.notes = notes
        self.builtins = BuiltinReader(CIRCLECI)
        self.executors: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.matrix_names: set[str] = set()

    def parse(self, source: str) -> Pipeline:
        """The pipeline of one .circleci/config.yml."""
        data = load_config(source, LABELS[CIRCLECI])
        jobs = mapping(data.get("jobs"))
        if not jobs:
            raise CiError("A CircleCI config needs a jobs mapping with at least one job.")
        for orb, reference in mapping(data.get("orbs")).items():
            self.notes.add(f"The orb {orb} ({text(reference)}) was left out.")
        if "parameters" in data:
            self.notes.add("The pipeline parameters were left out.")
        self.executors = mapping(data.get("executors"))
        self.commands = mapping(data.get("commands"))
        pipeline = Pipeline()
        entries, triggers = self.workflow(mapping(data.get("workflows")), list(jobs))
        pipeline.triggers = triggers
        ids: dict[str, str] = {}
        taken: set[str] = set()
        for name in entries:
            ids[name] = unique(slug(name), taken)
        for name, entry in entries.items():
            if name not in jobs:
                raise CiError(f"The workflow runs the job '{name}', which is not defined.")
            job = self.job(ids[name], name, mapping(jobs[name]), entry)
            job.needs = [ids[need] for need in strings(entry.get("requires")) if need in ids]
            pipeline.jobs.append(job)
        return pipeline

    def workflow(
        self, workflows: dict[str, Any], job_names: list[str]
    ) -> tuple[dict[str, dict[str, Any]], Triggers]:
        """The job entries of the first workflow, by job name, and its triggers."""
        named = {key: value for key, value in workflows.items() if key != "version"}
        if not named:
            if "build" not in job_names:
                raise CiError("A CircleCI config needs a workflow, or a job called build.")
            return {"build": {}}, Triggers()
        first = next(iter(named))
        for other in list(named)[1:]:
            self.notes.add(f"Only the workflow '{first}' converted. '{other}' was left out.")
        body = mapping(named[first])
        triggers = Triggers()
        for trigger in as_list(body.get("triggers")):
            cron = text(mapping(mapping(trigger).get("schedule")).get("cron"))
            if cron:
                triggers.schedules.append(cron)
                triggers.push = False
        entries: dict[str, dict[str, Any]] = {}
        approvals: dict[str, list[str]] = {}
        for item in as_list(body.get("jobs")):
            name, entry = (item, {}) if not isinstance(item, dict) else next(iter(item.items()))
            name, entry = str(name), mapping(entry)
            if text(entry.get("type")) == "approval":
                self.notes.add(
                    f"The approval '{name}' did not convert. Jobs after it now start on their own."
                )
                approvals[name] = strings(entry.get("requires"))
                continue
            if "name" in entry:
                self.notes.add(f"The workflow name '{entry['name']}' of job '{name}' was left out.")
            entries[name] = entry
        for entry in entries.values():
            requires: list[str] = []
            for need in strings(entry.get("requires")):
                requires.extend(approvals.get(need, [need]))
            entry["requires"] = requires
        for name in job_names:
            if name not in entries and name not in approvals:
                self.notes.add(
                    f"Job '{name}' is in no workflow, so it never runs. It was left out."
                )
        return entries, triggers

    def job(self, job_id: str, key: str, body: dict[str, Any], entry: dict[str, Any]) -> Job:
        """One job, with the settings of its workflow entry."""
        job = Job(id=job_id, name=key if key != job_id else "")
        job.matrix = self.matrix(entry)
        self.matrix_names = set(job.matrix.axes) if job.matrix else set()
        self.executor(job, body)
        job.env = job.env | self.env(body.get("environment"))
        self.filters(job, mapping(entry.get("filters")))
        for name in entry:
            if name not in ("requires", "filters", "matrix", "name", "type"):
                self.notes.add(f"The workflow setting '{name}' of job '{job.title}' was left out.")
        for name in body:
            if name not in HANDLED_JOB_KEYS:
                self.notes.add(f"Job '{job.title}' sets '{name}', which was left out.")
        for raw in as_list(body.get("steps")):
            self.step(job, raw)
        return job

    def expressions(self, value: str) -> str:
        """`value` with parameters and built-in variables as neutral references."""
        return self.builtins.read(PARAMETER.sub(self.parameter, value))

    def parameter(self, match: re.Match[str]) -> str:
        """The neutral reference of one `<< ... >>`, or the text as written."""
        scope, name = match.group(1), match.group(2)
        if scope in ("parameters", "matrix") and name in self.matrix_names:
            return token(MATRIX, name)
        if scope == "pipeline" and name in PIPELINE_VALUES:
            return token(BUILTIN, PIPELINE_VALUES[name])
        self.notes.add(f"The parameter '{match.group(0)}' was kept as written.")
        return match.group(0)

    def env(self, value: Any) -> dict[str, str]:
        """An environment mapping with its references read."""
        return {key: self.expressions(item) for key, item in string_map(value).items()}

    def matrix(self, entry: dict[str, Any]) -> Matrix | None:
        """The matrix of a workflow entry."""
        raw = mapping(entry.get("matrix"))
        if not raw:
            return None
        axes = {str(key): strings(values) for key, values in mapping(raw.get("parameters")).items()}
        for key in raw:
            if key != "parameters":
                self.notes.add(f"The matrix setting '{key}' was left out.")
        return Matrix(axes=axes)

    def executor(self, job: Job, body: dict[str, Any]) -> None:
        """Where the job runs: docker images, a machine or macOS."""
        reference = body.get("executor")
        if reference is not None:
            name = (
                text(mapping(reference).get("name"))
                if isinstance(reference, dict)
                else text(reference)
            )
            if name not in self.executors:
                self.notes.add(
                    f"Job '{job.title}' uses the executor {name}, which did not convert. "
                    "It runs on Linux in the result."
                )
                job.runner = LINUX
                return
            body = mapping(self.executors[name]) | body
        docker = as_list(body.get("docker"))
        if docker:
            job.runner = LINUX
            primary = mapping(docker[0])
            job.image = self.expressions(text(primary.get("image")))
            job.env = self.env(primary.get("environment"))
            for extra in docker[1:]:
                job.services.append(self.service(mapping(extra)))
            if job.services:
                self.notes.add(
                    f"The extra containers of job '{job.title}' were reachable on localhost in "
                    "CircleCI. In the result, reach each one by its service name."
                )
            if any("auth" in mapping(image) for image in docker):
                self.notes.add(f"The registry login of job '{job.title}' was left out.")
        elif "macos" in body:
            job.runner = MACOS
        else:
            job.runner = LINUX
        if "resource_class" in body:
            self.notes.add(f"The resource class of job '{job.title}' was left out.")

    def service(self, body: dict[str, Any]) -> Service:
        """One extra docker image."""
        image = text(body.get("image"))
        name = text(body.get("name")) or image.rsplit("/", 1)[-1].split(":", 1)[0]
        return Service(name=slug(name), image=image, env=self.env(body.get("environment")))

    def filters(self, job: Job, filters: dict[str, Any]) -> None:
        """The branch filter of a workflow entry."""
        branches = mapping(filters.get("branches"))
        tags = mapping(filters.get("tags"))
        only = strings(branches.get("only"))
        if only and not any(item.startswith("/") for item in only):
            job.branches = only
        elif text(branches.get("ignore")) == "/.*/" and tags.get("only"):
            job.tags_only = True
        elif filters:
            self.notes.add(
                f"The filters of job '{job.title}' did not convert. The job now runs every time."
            )

    def step(self, job: Job, raw: Any) -> None:
        """One step, added to the job, or a note."""
        if raw == "checkout":
            job.steps.append(Step(kind=CHECKOUT))
            return
        name, body = (str(raw), None) if not isinstance(raw, dict) else next(iter(raw.items()))
        if name == "run":
            job.steps.append(self.run(job, body))
        elif name in ("restore_cache", "save_cache"):
            self.cache(job, name, mapping(body))
        elif name == "store_artifacts":
            entry = mapping(body)
            step = Step(kind=UPLOAD, artifact=self.expressions(text(entry.get("destination"))))
            step.paths = [self.expressions(text(entry.get("path")))]
            job.steps.append(step)
        elif name == "checkout":
            job.steps.append(Step(kind=CHECKOUT))
        else:
            source = "a reusable command" if name in self.commands else "an orb or a CircleCI step"
            self.notes.add(
                f"Step '{name}' of job '{job.title}' is {source} without an equivalent. "
                "It was left out: add the same work by hand."
            )

    def run(self, job: Job, body: Any) -> Step:
        """A run step, written as a command or as a mapping."""
        entry = mapping(body)
        if not entry:
            return Step(kind=RUN, command=self.expressions(text(body)))
        step = Step(kind=RUN, name=text(entry.get("name")))
        step.command = self.expressions(text(entry.get("command")))
        step.env = self.env(entry.get("environment"))
        step.working_directory = self.expressions(text(entry.get("working_directory")))
        step.shell = text(entry.get("shell")).split(" ", 1)[0].rsplit("/", 1)[-1]
        step.when = WHEN.get(text(entry.get("when")), "")
        for key in entry:
            if key not in HANDLED_RUN_KEYS:
                self.notes.add(f"A run step of job '{job.title}' sets '{key}', which was left out.")
        return step

    def cache(self, job: Job, kind: str, body: dict[str, Any]) -> None:
        """restore_cache and save_cache as one cache step at the restore position."""
        keys = strings(body.get("keys")) or strings(body.get("key"))
        key = keys[0] if keys else "cache"
        files = CHECKSUM.findall(key)
        rest = TEMPLATE.sub("-", CHECKSUM.sub("-", key))
        if TEMPLATE.search(CHECKSUM.sub("", key)):
            self.notes.add(f"Template parts of the cache key '{key}' were left out.")
        prefix = re.sub(r"-{2,}", "-", rest).strip("-") or "cache"
        existing = [
            step
            for step in job.steps
            if step.kind == CACHE and step.cache_prefix == prefix and step.cache_files == files
        ]
        if existing:
            step = existing[0]
        else:
            step = Step(kind=CACHE, cache_prefix=prefix, cache_files=files)
            job.steps.append(step)
        if kind == "save_cache":
            step.paths = step.paths + [
                self.expressions(path) for path in strings(body.get("paths"))
            ]
        if len(keys) > 1:
            self.notes.add(f"The fallback cache keys of job '{job.title}' were left out.")
