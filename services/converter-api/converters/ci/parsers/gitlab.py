"""Reads a GitLab CI config into the shared pipeline model.

Example input:

    stages: [build, test]
    build:
      stage: build
      image: node:20
      script:
        - npm ci
        - npm run build
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from converters.ci.conditions import ConditionReader, apply_condition, dropped_condition
from converters.ci.constants import (
    ALWAYS,
    CACHE,
    CHECKOUT,
    FAILURE,
    GITLAB,
    GITLAB_DEFAULT_STAGES,
    GITLAB_KEYWORDS,
    GITLAB_RUNNER_TAGS,
    GITLAB_TIMEOUT_PART,
    LABELS,
    RUN,
    UPLOAD,
    VAR,
)
from converters.ci.errors import CiError
from converters.ci.matrix import cartesian
from converters.ci.models import Job, Matrix, Pipeline, Service, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import BuiltinReader, mark_matrix, token
from converters.ci.values import as_bool, as_list, mapping, slug, strings, text, unique
from converters.ci.yaml_io import load_config
from converters.yaml_safety import PlainScalarLoader

REFERENCE_MARKER = "!reference "
# The way the GitLab renderer writes a step that runs only after a failure.
FAILED_ONLY = re.compile(r'if \[ "\$CI_JOB_STATUS" = "failed" \]; then\n(.*)\nfi', re.DOTALL)
FIELD_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
BRANCH_TESTS = [
    re.compile(r"\$CI_COMMIT_BRANCH\s*==\s*[\"']([^\"']+)[\"']"),
    re.compile(r"\$CI_COMMIT_REF_NAME\s*==\s*[\"']([^\"']+)[\"']"),
]
TAG_TEST = re.compile(r"\$CI_COMMIT_TAG(?:\s*!=\s*null)?(?!\s*[=!]~?)")
CONDITIONS = ConditionReader(branch=BRANCH_TESTS, tag=[TAG_TEST], neutral=[])
MERGE_REQUESTS = re.compile(r"\$CI_PIPELINE_SOURCE\s*==\s*[\"']merge_request_event[\"']")
MR_TARGET = re.compile(r"\$CI_MERGE_REQUEST_TARGET_BRANCH_NAME\s*==\s*[\"']([^\"']+)[\"']")
SOURCE_TEST = re.compile(r"\$CI_PIPELINE_SOURCE\s*==\s*[\"'](push|web|schedule)[\"']")
ALL_BRANCHES = re.compile(r"^\$CI_COMMIT_BRANCH$")
DEFAULT_KEYS = ("image", "services", "before_script", "after_script", "timeout", "tags")
SKIPPED_JOB_KEYS = (
    "environment",
    "extends",
    "retry",
    "interruptible",
    "coverage",
    "resource_group",
    "release",
    "dependencies",
    "except",
    "inherit",
    "id_tokens",
    "secrets",
    "hooks",
    "pages",
)
HANDLED_JOB_KEYS = (
    "stage",
    "needs",
    "image",
    "services",
    "variables",
    "before_script",
    "script",
    "after_script",
    "cache",
    "artifacts",
    "rules",
    "only",
    "when",
    "timeout",
    "allow_failure",
    "parallel",
    "tags",
)


class GitlabLoader(PlainScalarLoader):
    """The plain-scalar loader that also reads GitLab `!reference` tags, as a marker the
    parser reports."""


def construct_reference(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    """`!reference [.setup, script]` as the marker text `!reference .setup.script`."""
    parts = loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else []
    return REFERENCE_MARKER + ".".join(str(part) for part in parts)


GitlabLoader.add_constructor("!reference", construct_reference)


class GitlabParser:
    """Reads a GitLab CI config into the shared model."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert to `notes`."""
        self.notes = notes
        self.builtins = BuiltinReader(GITLAB)

    def parse(self, source: str) -> Pipeline:
        """The pipeline of one .gitlab-ci.yml."""
        data = load_config(source, LABELS[GITLAB], GitlabLoader)
        if "include" in data:
            self.notes.add("The include entries were left out: paste the included jobs in.")
        if "spec" in data:
            self.notes.add("The spec inputs header was left out.")
        pipeline = Pipeline()
        pipeline.stages = strings(data.get("stages")) or list(GITLAB_DEFAULT_STAGES)
        pipeline.env = self.variables(data.get("variables"))
        pipeline.triggers = self.workflow(mapping(data.get("workflow")))
        defaults = {key: data[key] for key in DEFAULT_KEYS if key in data}
        defaults.update(
            {
                key: value
                for key, value in mapping(data.get("default")).items()
                if key in DEFAULT_KEYS
            }
        )
        for key in mapping(data.get("default")):
            if key not in DEFAULT_KEYS:
                self.notes.add(f"The default setting '{key}' was left out.")
        keys: dict[str, str] = {}
        taken: set[str] = set()
        bodies: dict[str, dict[str, Any]] = {}
        for key, body in data.items():
            name = str(key)
            if name in GITLAB_KEYWORDS or not isinstance(body, dict):
                continue
            if name.startswith("."):
                continue
            if "trigger" in body:
                self.notes.add(f"Job '{name}' triggers another pipeline. It was left out.")
                continue
            keys[name] = unique(slug(name), taken)
            bodies[name] = defaults | body
        if not bodies:
            raise CiError("A GitLab CI config needs at least one job with a script.")
        for name, body in bodies.items():
            pipeline.jobs.append(self.job(keys[name], name, body, pipeline.stages, keys))
        implied_needs(pipeline)
        return pipeline

    def variables(self, value: Any) -> dict[str, str]:
        """A variables mapping; `{value: x, description: y}` entries keep the value."""
        result: dict[str, str] = {}
        for key, item in mapping(value).items():
            raw = mapping(item).get("value") if isinstance(item, dict) else item
            result[str(key)] = self.field(text(raw))
        return result

    def field(self, value: str) -> str:
        """A value outside scripts, where `$NAME` is a variable reference."""
        return FIELD_VARIABLE.sub(self.field_variable, self.builtins.read(value))

    @staticmethod
    def field_variable(match: re.Match[str]) -> str:
        """The neutral reference of one `$NAME`."""
        return token(VAR, match.group(1) or match.group(2))

    def workflow(self, workflow: dict[str, Any]) -> Triggers:
        """The triggers of `workflow: rules`, or every push when there are none."""
        rules = as_list(workflow.get("rules"))
        if not rules:
            return Triggers()
        triggers = Triggers(push=False)
        for rule in rules:
            self.workflow_rule(triggers, mapping(rule))
        return triggers

    def workflow_rule(self, triggers: Triggers, rule: dict[str, Any]) -> None:
        """Adds what one workflow rule allows to `triggers`."""
        condition = text(rule.get("if")).strip()
        if text(rule.get("when")) == "never" or set(rule) - {"if", "when"} or not condition:
            self.notes.add(f"The workflow rule {rule_text(rule)} did not convert.")
            return
        if MERGE_REQUESTS.search(condition):
            triggers.pull_request = True
            triggers.pr_branches.extend(match.group(1) for match in MR_TARGET.finditer(condition))
            return
        source = SOURCE_TEST.search(condition)
        if source is not None and source.group(1) == "web":
            triggers.manual = True
            return
        if source is not None and source.group(1) == "schedule":
            self.notes.add(
                "The pipeline runs on a schedule set in the GitLab project settings. Add the "
                "same schedule to the result by hand."
            )
            return
        condition = SOURCE_TEST.sub("", condition).strip(" &")
        if ALL_BRANCHES.match(condition):
            triggers.push = True
            return
        found = CONDITIONS.read(condition)
        if found is None:
            self.notes.add(f"The workflow rule {rule_text(rule)} did not convert.")
            return
        triggers.push = True
        triggers.push_branches.extend(found[0])
        if found[1]:
            triggers.push_tags.append("*")

    def job(
        self,
        job_id: str,
        key: str,
        body: dict[str, Any],
        stages: list[str],
        keys: dict[str, str],
    ) -> Job:
        """One job."""
        job = Job(id=job_id, name=key if key != job_id else "")
        job.stage = text(body.get("stage")) or "test"
        if job.stage not in stages:
            stages.append(job.stage)
        if "needs" in body:
            names = [
                text(mapping(need).get("job")) if isinstance(need, dict) else text(need)
                for need in as_list(body.get("needs"))
            ]
            job.needs = [keys[name] for name in names if name in keys]
        else:
            job.needs = ["*"]
        self.image(job, body.get("image"))
        job.services = [self.service(job, entry) for entry in as_list(body.get("services"))]
        job.env = self.variables(body.get("variables"))
        self.runner(job, strings(body.get("tags")))
        job.timeout_minutes = timeout_minutes(text(body.get("timeout")))
        if "timeout" in body and job.timeout_minutes is None:
            self.notes.add(f"The timeout of job '{job.title}' did not convert.")
        job.allow_failure = as_bool(body.get("allow_failure"))
        self.rules(job, body)
        job.matrix = self.matrix(job, body.get("parallel"))
        for name in SKIPPED_JOB_KEYS:
            if name in body:
                self.notes.add(f"Job '{job.title}' sets '{name}', which was left out.")
        for name in body:
            if name not in HANDLED_JOB_KEYS and name not in SKIPPED_JOB_KEYS:
                self.notes.add(f"Job '{job.title}' sets '{name}', which was left out.")
        self.steps(job, body)
        mark_matrix(job)
        return job

    def image(self, job: Job, value: Any) -> None:
        """The job image, written as a string or as `{name: ...}`."""
        name = mapping(value).get("name") if isinstance(value, dict) else value
        job.image = self.field(text(name))
        if isinstance(value, dict) and set(value) - {"name"}:
            self.notes.add(f"The image options of job '{job.title}' were left out.")

    def service(self, job: Job, value: Any) -> Service:
        """One service, written as an image or as `{name, alias, variables}`."""
        body = mapping(value)
        image = text(body.get("name")) if body else text(value)
        alias = text(body.get("alias"))
        default_name = image.rsplit("/", 1)[-1].split(":", 1)[0]
        service = Service(name=slug(alias or default_name), image=self.field(image))
        service.env = self.variables(body.get("variables"))
        if set(body) - {"name", "alias", "variables"}:
            self.notes.add(f"Service options of job '{job.title}' were left out.")
        return service

    @staticmethod
    def runner(job: Job, tags: list[str]) -> None:
        """The runner from the job tags."""
        for system, tag in GITLAB_RUNNER_TAGS.items():
            if tag in tags or any(item.startswith(tag.rsplit("-", 2)[0]) for item in tags):
                job.runner = system
                return
        job.runner_label = ",".join(tags)

    def rules(self, job: Job, body: dict[str, Any]) -> None:
        """The branch filter from `rules`, `only` and `when`."""
        when = text(body.get("when"))
        if when == "manual":
            self.notes.add(
                f"Job '{job.title}' waits for a manual start, which did not convert. "
                "It now starts on its own."
            )
        elif when == "on_failure":
            self.notes.add(
                f"Job '{job.title}' runs only when an earlier job fails (when: on_failure). "
                "The converted job runs when they succeed: add a failure condition by hand."
            )
        elif when and when != "on_success":
            self.notes.add(f"Job '{job.title}' sets when: {when}, which was left out.")
        rules = as_list(body.get("rules"))
        if rules:
            self.job_rules(job, rules)
        if "only" in body:
            self.only(job, body.get("only"))

    def job_rules(self, job: Job, rules: list[Any]) -> None:
        """The branch filter of `rules`, when every rule is a simple branch or tag test."""
        branches: list[str] = []
        tags_only = False
        for rule in rules:
            entry = mapping(rule)
            found = CONDITIONS.read(text(entry.get("if")))
            if found is None or set(entry) - {"if"} or not entry.get("if"):
                self.notes.add(dropped_condition(job, rule_text(entry)))
                return
            branches.extend(found[0])
            tags_only = tags_only or found[1]
        apply_condition(job, (branches, tags_only and not branches))

    def only(self, job: Job, value: Any) -> None:
        """The branch filter of `only`, a list of branch names or `{refs: [...]}`."""
        body = mapping(value)
        refs = strings(body.get("refs")) if body else strings(value)
        if set(body) - {"refs"} or any(
            ref.startswith("/") or ref in ("merge_requests", "branches") for ref in refs
        ):
            self.notes.add(dropped_condition(job, f"only: {value}"))
            return
        job.tags_only = "tags" in refs and len(refs) == 1
        job.branches = [ref for ref in refs if ref != "tags"]

    def matrix(self, job: Job, value: Any) -> Matrix | None:
        """The matrix of `parallel: matrix`."""
        if value is None:
            return None
        entries = as_list(mapping(value).get("matrix"))
        if not entries:
            self.notes.add(
                f"Job '{job.title}' runs in {text(value)} parallel copies, which was left out."
            )
            return None
        if len(entries) == 1:
            axes = {str(key): strings(item) for key, item in mapping(entries[0]).items()}
            return Matrix(axes=axes)
        combos: list[dict[str, str]] = []
        for entry in entries:
            axes = {str(key): strings(item) for key, item in mapping(entry).items()}
            combos.extend(cartesian(axes))
        return Matrix(combos=combos)

    def steps(self, job: Job, body: dict[str, Any]) -> None:
        """The steps: checkout, cache, scripts and artifacts."""
        if job.env.get("GIT_STRATEGY") == "none":
            del job.env["GIT_STRATEGY"]
        else:
            job.steps.append(Step(kind=CHECKOUT))
        for cache in as_list(body.get("cache")):
            job.steps.append(self.cache(job, mapping(cache)))
        for key, when in (("before_script", ""), ("script", ""), ("after_script", ALWAYS)):
            lines = self.script(job, body.get(key))
            if when:
                for line in lines:
                    failed = FAILED_ONLY.fullmatch(line.strip())
                    command = failed.group(1) if failed else line
                    job.steps.append(
                        Step(kind=RUN, command=command, when=FAILURE if failed else when)
                    )
            elif lines:
                job.steps.append(Step(kind=RUN, command="\n".join(lines)))
        artifacts = mapping(body.get("artifacts"))
        if artifacts.get("paths"):
            when = {"always": ALWAYS, "on_failure": FAILURE}.get(text(artifacts.get("when")), "")
            step = Step(kind=UPLOAD, artifact=self.field(text(artifacts.get("name"))), when=when)
            step.paths = [self.field(path) for path in strings(artifacts.get("paths"))]
            job.steps.append(step)
        for key in artifacts:
            if key not in ("paths", "name", "when"):
                self.notes.add(f"Artifact setting '{key}' of job '{job.title}' was left out.")

    def script(self, job: Job, value: Any) -> list[str]:
        """The lines of a script, nested lists flattened."""
        lines: list[str] = []
        stack = list(reversed(as_list(value)))
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(reversed(item))
            elif text(item).startswith(REFERENCE_MARKER):
                self.notes.add(
                    f"Job '{job.title}' uses '{text(item)}', which was left out. "
                    "Paste the referenced lines in."
                )
            else:
                lines.append(self.builtins.read(text(item)))
        return lines

    def cache(self, job: Job, cache: dict[str, Any]) -> Step:
        """One cache entry."""
        step = Step(kind=CACHE, paths=[self.field(path) for path in strings(cache.get("paths"))])
        key = cache.get("key")
        if isinstance(key, dict):
            step.cache_files = strings(key.get("files"))
            step.cache_prefix = self.field(text(key.get("prefix"))) or "cache"
        else:
            step.cache_prefix = self.field(text(key)) or "cache"
        for name in cache:
            if name not in ("paths", "key"):
                self.notes.add(f"Cache setting '{name}' of job '{job.title}' was left out.")
        return step


def implied_needs(pipeline: Pipeline) -> None:
    """A job without `needs` waits for every job of the stage before its own."""
    order = {stage: index for index, stage in enumerate(pipeline.stages)}
    for job in pipeline.jobs:
        if job.needs != ["*"]:
            continue
        earlier = [other for other in pipeline.jobs if order[other.stage] < order[job.stage]]
        last = max((order[other.stage] for other in earlier), default=-1)
        job.needs = [other.id for other in earlier if order[other.stage] == last]


def rule_text(rule: dict[str, Any]) -> str:
    """A rule as one line for a note."""
    return ", ".join(f"{key}: {value}" for key, value in rule.items()) or "(empty)"


def timeout_minutes(value: str) -> int | None:
    """Minutes in a GitLab duration such as '1h 30m' or '45 minutes'."""
    total = 0
    found = False
    for match in GITLAB_TIMEOUT_PART.finditer(value):
        found = True
        amount, unit = int(match.group(1)), match.group(2)
        if unit.startswith("d"):
            total += amount * 1440
        elif unit.startswith("h"):
            total += amount * 60
        elif unit.startswith("m"):
            total += amount
        else:
            total += (amount + 59) // 60
    return total if found else None
