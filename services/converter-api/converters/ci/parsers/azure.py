"""Reads an Azure Pipelines YAML file into the shared pipeline model.

Example input:

    trigger:
      - main
    pool:
      vmImage: ubuntu-latest
    steps:
      - script: make test
        displayName: Test
"""

from __future__ import annotations

import re
from typing import Any

from converters.ci.conditions import ConditionReader, apply_condition, dropped_condition
from converters.ci.constants import (
    ALWAYS,
    AZURE,
    AZURE_CACHE,
    AZURE_DOWNLOAD,
    AZURE_MACROS,
    AZURE_PUBLISH,
    AZURE_SCRIPT_TASKS,
    BUILTIN,
    CACHE,
    CHECKOUT,
    DOWNLOAD,
    FAILURE,
    LABELS,
    RUN,
    SETUP,
    SETUP_TOOLS,
    UPLOAD,
    VAR,
    VARIABLE_NAME,
)
from converters.ci.errors import CiError
from converters.ci.models import Job, Matrix, Pipeline, Service, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.parsers.github import runner_os
from converters.ci.tokens import BuiltinReader, mark_matrix, token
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

MACRO = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_.]*)\)")
TEMPLATE_EXPRESSION = re.compile(r"\$\{\{\s*variables\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
OTHER_EXPRESSION = re.compile(r"\$\{\{.*?\}\}|\$\[.*?\]")
SOURCE_BRANCH = r"variables\[\s*'Build\.SourceBranch'\s*\]"
CONDITIONS = ConditionReader(
    branch=[
        re.compile(r"eq\(\s*" + SOURCE_BRANCH + r"\s*,\s*'refs/heads/([^']+)'\s*\)"),
        re.compile(r"eq\(\s*variables\[\s*'Build\.SourceBranchName'\s*\]\s*,\s*'([^']+)'\s*\)"),
    ],
    tag=[re.compile(r"startsWith\(\s*" + SOURCE_BRANCH + r"\s*,\s*'refs/tags/'\s*\)")],
    neutral=[re.compile(r"succeeded\(\)")],
)
STEP_CONDITIONS = {
    "always()": ALWAYS,
    "succeededOrFailed()": ALWAYS,
    "failed()": FAILURE,
    "succeeded()": "",
}
SCRIPT_KEYS = {"script": "", "bash": "bash", "pwsh": "pwsh", "powershell": "powershell"}
SET_E = "set -e\n"
HANDLED_STEP_KEYS = (
    "displayName",
    "env",
    "workingDirectory",
    "condition",
    "name",
    "inputs",
    "artifact",
    "task",
    "checkout",
    "publish",
    "download",
    "script",
    "bash",
    "pwsh",
    "powershell",
)
HANDLED_JOB_KEYS = (
    "job",
    "displayName",
    "dependsOn",
    "pool",
    "container",
    "services",
    "variables",
    "steps",
    "strategy",
    "timeoutInMinutes",
    "continueOnError",
    "condition",
)


class AzureParser:
    """Reads an Azure Pipelines file into the shared model."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert to `notes`."""
        self.notes = notes
        self.builtins = BuiltinReader(AZURE)
        self.containers: dict[str, dict[str, Any]] = {}

    def parse(self, source: str) -> Pipeline:
        """The pipeline of one azure-pipelines.yml."""
        data = load_config(source, LABELS[AZURE])
        for key in (
            "extends",
            "parameters",
            "name",
            "lockBehavior",
            "appendCommitMessageToRunName",
        ):
            if key in data:
                self.notes.add(f"The pipeline setting '{key}' was left out.")
        resources = mapping(data.get("resources"))
        for key in resources:
            if key != "containers":
                self.notes.add(f"The {key} resources were left out.")
        for container in as_list(resources.get("containers")):
            entry = mapping(container)
            self.containers[text(entry.get("container"))] = entry
        pipeline = Pipeline()
        pipeline.triggers = self.triggers(data)
        pipeline.env = self.variables(data.get("variables"))
        defaults = {key: data[key] for key in ("pool", "container") if key in data}
        if "stages" in data:
            self.stages(pipeline, as_list(data.get("stages")), defaults)
        elif "jobs" in data:
            self.jobs(pipeline, as_list(data.get("jobs")), defaults, "", [])
        elif "steps" in data:
            body = defaults | {"job": "build", "steps": data["steps"]}
            for key in ("strategy", "timeoutInMinutes", "services"):
                if key in data:
                    body[key] = data[key]
            self.jobs(pipeline, [body], {}, "", [])
        else:
            raise CiError("An Azure Pipelines file needs stages, jobs or steps.")
        return pipeline

    def triggers(self, data: dict[str, Any]) -> Triggers:
        """The trigger, pr and schedules keys."""
        triggers = Triggers()
        if "trigger" in data:
            value = data.get("trigger")
            triggers.push = text(value) != "none"
            if isinstance(value, dict):
                triggers.push_branches = self.includes(value.get("branches"), "trigger")
                triggers.push_tags = self.includes(value.get("tags"), "trigger")
                self.other_filters(value, "trigger")
            elif triggers.push:
                triggers.push_branches = [b for b in strings(value) if b != "*"]
        value = data.get("pr")
        triggers.pull_request = text(value) != "none"
        if isinstance(value, dict):
            triggers.pr_branches = self.includes(value.get("branches"), "pr")
            self.other_filters(value, "pr")
        elif "pr" in data and triggers.pull_request:
            triggers.pr_branches = [b for b in strings(value) if b != "*"]
        for schedule in as_list(data.get("schedules")):
            cron = text(mapping(schedule).get("cron"))
            if cron:
                triggers.schedules.append(cron)
        return triggers

    def includes(self, value: Any, where: str) -> list[str]:
        """The include list of a branch or tag filter."""
        body = mapping(value)
        if "exclude" in body:
            self.notes.add(f"The exclude filter of {where} was left out.")
        names = strings(body.get("include")) if body else strings(value)
        return [name for name in names if name != "*"]

    def other_filters(self, value: dict[str, Any], where: str) -> None:
        """A note for each trigger setting other than branches and tags."""
        for key in value:
            if key not in ("branches", "tags"):
                self.notes.add(f"The {where} setting '{key}' was left out.")

    def variables(self, value: Any) -> dict[str, str]:
        """Variables, written as a mapping or as a list of name and value entries."""
        if isinstance(value, dict):
            return {key: self.expressions(item) for key, item in string_map(value).items()}
        result: dict[str, str] = {}
        for entry in as_list(value):
            item = mapping(entry)
            if "name" in item:
                result[text(item["name"])] = self.expressions(text(item.get("value")))
            elif "group" in item:
                self.notes.add(
                    f"The variable group '{text(item['group'])}' was left out. Define its "
                    "variables in the target."
                )
            else:
                self.notes.add("A variables template was left out.")
        return result

    def expressions(self, value: str) -> str:
        """`value` with macros, template expressions and built-ins as neutral references."""
        value = TEMPLATE_EXPRESSION.sub(self.template_variable, value)
        value = MACRO.sub(self.macro, value)
        for found in OTHER_EXPRESSION.finditer(value):
            self.notes.add(f"The expression '{found.group(0)}' was kept as written.")
        return self.builtins.read(value)

    @staticmethod
    def template_variable(match: re.Match[str]) -> str:
        """`${{ variables.X }}` as a variable reference."""
        return token(VAR, match.group(1))

    def macro(self, match: re.Match[str]) -> str:
        """`$(X)` as a built-in or variable reference, or as written."""
        name = match.group(1)
        if name in AZURE_MACROS:
            return token(BUILTIN, AZURE_MACROS[name])
        if VARIABLE_NAME.match(name):
            return token(VAR, name)
        self.notes.add(f"The variable '{match.group(0)}' was kept as written.")
        return match.group(0)

    def stages(self, pipeline: Pipeline, stages: list[Any], defaults: dict[str, Any]) -> None:
        """Every stage. A stage waits for the one before it unless it says otherwise."""
        previous: list[str] = []
        names: dict[str, str] = {}
        stage_jobs: dict[str, list[str]] = {}
        for raw in stages:
            stage = mapping(raw)
            if "template" in stage:
                self.notes.add(f"The stage template {text(stage['template'])} was left out.")
                continue
            name = text(stage.get("stage")) or f"stage{len(names) + 1}"
            display = text(stage.get("displayName")) or name
            names[name] = display
            if "dependsOn" in stage:
                after = [
                    job
                    for need in strings(stage.get("dependsOn"))
                    for job in stage_jobs.get(need, [])
                ]
            else:
                after = previous
            if "condition" in stage:
                self.notes.add(f"The condition of stage '{display}' was left out.")
            stage_env = self.variables(stage.get("variables"))
            before = len(pipeline.jobs)
            self.jobs(pipeline, as_list(stage.get("jobs")), defaults, display, after)
            for job in pipeline.jobs[before:]:
                job.env = stage_env | job.env
            stage_jobs[name] = [job.id for job in pipeline.jobs[before:]]
            previous = stage_jobs[name] or previous
            pipeline.stages.append(display)

    def jobs(
        self,
        pipeline: Pipeline,
        jobs: list[Any],
        defaults: dict[str, Any],
        stage: str,
        after: list[str],
    ) -> None:
        """The jobs of one stage, which also wait for the jobs in `after`."""
        taken = {job.id for job in pipeline.jobs}
        ids: dict[str, str] = {}
        bodies: list[tuple[str, dict[str, Any]]] = []
        for raw in jobs:
            body = mapping(raw)
            if "deployment" in body:
                self.notes.add(
                    f"The deployment job '{text(body['deployment'])}' was left out: deployment "
                    "jobs have no equivalent."
                )
                continue
            if "template" in body:
                self.notes.add(f"The job template {text(body['template'])} was left out.")
                continue
            name = text(body.get("job")) or f"job{len(ids) + 1}"
            ids[name] = unique(slug(name), taken)
            bodies.append((name, defaults | body))
        for name, body in bodies:
            job = self.job(ids[name], name, body)
            job.stage = stage
            inside = [ids[need] for need in strings(body.get("dependsOn")) if need in ids]
            job.needs = inside if inside else list(after)
            pipeline.jobs.append(job)

    def job(self, job_id: str, key: str, body: dict[str, Any]) -> Job:
        """One job."""
        display = text(body.get("displayName"))
        job = Job(id=job_id, name=display or (key if key != job_id else ""))
        self.pool(job, body.get("pool"))
        self.container(job, body.get("container"))
        for name, reference in mapping(body.get("services")).items():
            entry = self.containers.get(text(reference), {"image": text(reference)})
            service = Service(
                name=slug(str(name)), image=self.expressions(text(entry.get("image")))
            )
            service.env = {k: self.expressions(v) for k, v in string_map(entry.get("env")).items()}
            service.ports = strings(entry.get("ports"))
            job.services.append(service)
        job.env = job.env | self.variables(body.get("variables"))
        job.timeout_minutes = as_int(body.get("timeoutInMinutes"))
        job.allow_failure = as_bool(body.get("continueOnError"))
        condition = text(body.get("condition")).strip()
        if condition and not apply_condition(job, CONDITIONS.read(condition)):
            self.notes.add(dropped_condition(job, condition))
        job.matrix = self.matrix(job, mapping(body.get("strategy")))
        for name in body:
            if name not in HANDLED_JOB_KEYS:
                self.notes.add(f"Job '{job.title}' sets '{name}', which was left out.")
        steps = as_list(body.get("steps"))
        checkouts = [mapping(step).get("checkout") for step in steps if "checkout" in mapping(step)]
        if not checkouts:
            job.steps.append(Step(kind=CHECKOUT))
        for raw in steps:
            step = self.step(job, mapping(raw))
            if step is not None:
                job.steps.append(step)
        mark_matrix(job)
        return job

    def pool(self, job: Job, value: Any) -> None:
        """The runner of a pool: a hosted image or a named agent pool."""
        body = mapping(value)
        image = text(body.get("vmImage"))
        if image:
            job.runner = runner_os(image.lower())
            return
        name = text(body.get("name")) if body else text(value)
        if name:
            job.runner_label = name
        if "demands" in body:
            self.notes.add(f"The pool demands of job '{job.title}' were left out.")

    def container(self, job: Job, value: Any) -> None:
        """The container of a job: an image, a resource alias or `{image: ...}`."""
        body = mapping(value)
        name = text(body.get("image")) if body else text(value)
        if name in self.containers:
            body = self.containers[name]
            name = text(body.get("image"))
        job.image = self.expressions(name)
        job.env = {key: self.expressions(item) for key, item in string_map(body.get("env")).items()}

    def matrix(self, job: Job, strategy: dict[str, Any]) -> Matrix | None:
        """The matrix of a job strategy: named combinations, folded back into axes when
        they are every combination of their values."""
        if "maxParallel" in strategy:
            self.notes.add(f"The maxParallel setting of job '{job.title}' was left out.")
        if "parallel" in strategy:
            self.notes.add(f"The parallel setting of job '{job.title}' was left out.")
        combos = [string_map(entry) for entry in mapping(strategy.get("matrix")).values()]
        if not combos:
            return None
        matrix = Matrix(combos=combos)
        axes: dict[str, list[str]] = {}
        for combo in combos:
            for name, value in combo.items():
                values = axes.setdefault(name, [])
                if value not in values:
                    values.append(value)
        size = 1
        for values in axes.values():
            size *= len(values)
        same_keys = all(set(combo) == set(axes) for combo in combos)
        if same_keys and size == len(combos):
            matrix = Matrix(axes=axes)
        return matrix

    def step(self, job: Job, body: dict[str, Any]) -> Step | None:
        """One step, or None with a note."""
        name = text(body.get("displayName"))
        kind = next((key for key in SCRIPT_KEYS if key in body), "")
        if kind:
            step = Step(kind=RUN, name=name, shell=SCRIPT_KEYS[kind])
            step.command = self.expressions(text(body[kind]).removeprefix(SET_E))
        elif "checkout" in body:
            if text(body["checkout"]) == "none":
                return None
            step = Step(kind=CHECKOUT, name=name)
            if text(body["checkout"]) != "self":
                self.notes.add(
                    f"Job '{job.title}' checks out {text(body['checkout'])}, which was left out."
                )
                return None
        elif "task" in body:
            step = self.task(job, text(body["task"]), name, mapping(body.get("inputs")))
        elif "publish" in body:
            step = Step(
                kind=UPLOAD, name=name, artifact=self.expressions(text(body.get("artifact")))
            )
            step.paths = [self.expressions(text(body["publish"]))]
        elif "download" in body:
            step = Step(
                kind=DOWNLOAD, name=name, artifact=self.expressions(text(body.get("artifact")))
            )
            if text(body["download"]) != "current":
                self.notes.add(
                    f"Job '{job.title}' downloads from another pipeline, which was left out."
                )
                return None
        else:
            first = next(iter(body), "step")
            self.notes.add(
                f"The {first} step of job '{job.title}' has no equivalent and was left out."
            )
            return None
        if step is None:
            return None
        step.env = {
            key: self.expressions(value) for key, value in string_map(body.get("env")).items()
        }
        step.working_directory = self.expressions(text(body.get("workingDirectory")))
        step.when = self.step_condition(job, name, text(body.get("condition")).strip())
        for key in body:
            if key not in HANDLED_STEP_KEYS:
                self.notes.add(f"A step of job '{job.title}' sets '{key}', which was left out.")
        return step

    def step_condition(self, job: Job, name: str, condition: str) -> str:
        """always, failure or nothing, from the condition of a step."""
        if not condition:
            return ""
        label = f"Step '{name}'" if name else "A step"
        if condition == "succeededOrFailed()":
            self.notes.add(
                f"{label} of job '{job.title}' has the condition succeededOrFailed(). It "
                "became always, so the step also runs after the run is cancelled."
            )
        if condition in STEP_CONDITIONS:
            return STEP_CONDITIONS[condition]
        self.notes.add(
            f"{label} of job '{job.title}' has the condition '{condition}', which did not "
            "convert. The step now runs every time."
        )
        return ""

    def task(self, job: Job, task: str, name: str, inputs: dict[str, Any]) -> Step | None:
        """The model step of a known task, or None with a note."""
        values = {key: text(value) for key, value in inputs.items()}
        tool = next((key for key, entry in SETUP_TOOLS.items() if entry[2] == task), "")
        if tool:
            step = Step(kind=SETUP, name=name, tool=tool)
            step.version = self.expressions(values.get(SETUP_TOOLS[tool][3], ""))
            return step
        if task == AZURE_CACHE:
            step = Step(kind=CACHE, name=name, paths=[self.expressions(values.get("path", ""))])
            self.cache_key(step, values.get("key", ""))
            return step
        if task == AZURE_PUBLISH:
            step = Step(kind=UPLOAD, name=name)
            step.artifact = self.expressions(values.get("artifact", values.get("artifactName", "")))
            step.paths = [self.expressions(values.get("targetPath", values.get("path", "")))]
            return step
        if task == AZURE_DOWNLOAD:
            step = Step(kind=DOWNLOAD, name=name)
            step.artifact = self.expressions(values.get("artifact", values.get("artifactName", "")))
            if values.get("path"):
                step.paths = [self.expressions(values["path"])]
            return step
        if task in AZURE_SCRIPT_TASKS and values.get("targetType", "inline") == "inline":
            step = Step(kind=RUN, name=name, shell=AZURE_SCRIPT_TASKS[task])
            step.command = self.expressions(values.get("script", values.get("inline", "")))
            return step
        label = f"Step '{name}'" if name else "A step"
        self.notes.add(
            f"{label} of job '{job.title}' uses the task {task}, which has no equivalent. "
            "It was left out: add the same work by hand."
        )
        return None

    def cache_key(self, step: Step, key: str) -> None:
        """The prefix and hashed files of a Cache@2 key such as `npm | "$(Agent.OS)" | a.json`."""
        prefix: list[str] = []
        for part in (segment.strip() for segment in key.split("|")):
            if part.startswith('"') or part.startswith("$("):
                literal = part.strip('"')
                if not literal.startswith("$("):
                    prefix.append(literal)
            elif "." in part or "/" in part or "*" in part:
                step.cache_files.append(part)
            elif part:
                prefix.append(part)
        step.cache_prefix = "-".join(prefix) or "cache"
