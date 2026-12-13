"""Writes the shared pipeline model as an Azure Pipelines YAML file."""

from __future__ import annotations

from typing import Any

from converters.ci.adapt import first_line
from converters.ci.constants import (
    ALWAYS,
    AZURE,
    AZURE_CACHE,
    AZURE_DOWNLOAD,
    AZURE_IMAGES,
    AZURE_PUBLISH,
    BUILTINS,
    CACHE,
    CHECKOUT,
    CREDENTIAL,
    DOWNLOAD,
    FAILURE,
    LINUX,
    SETUP,
    SETUP_TOOLS,
    UPLOAD,
    WINDOWS,
)
from converters.ci.matrix import combo_name, combos_of
from converters.ci.models import Job, Pipeline, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import TokenStyle, own_secrets, references, without_own_secrets
from converters.ci.values import identifier, variable_name
from converters.ci.yaml_io import dump_yaml

STYLE = TokenStyle(
    {"var": "$({name})", "secret": "$({name})", "matrix": "$({name})"},
    {name: field for name, (field, _) in BUILTINS[AZURE].items()},
)
CONDITIONS = {ALWAYS: "always()", FAILURE: "failed()"}
SHELL_KEYS = {"bash": "bash", "sh": "bash", "pwsh": "pwsh", "powershell": "powershell"}
SET_E = "set -e\n"


class AzureRenderer:
    """Writes a pipeline as an azure-pipelines.yml."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert exactly to `notes`."""
        self.notes = notes
        self.ids: dict[str, str] = {}
        self.stages: dict[str, str] = {}

    def render(self, pipeline: Pipeline) -> str:
        """The pipeline file."""
        document: dict[str, Any] = {}
        document.update(self.triggers(pipeline.triggers))
        env = self.variables(pipeline.env)
        if env:
            document["variables"] = env
        services = {service.name: service for job in pipeline.jobs for service in job.services}
        if services:
            document["resources"] = {"containers": [self.container(s) for s in services.values()]}
        self.ids = {job.id: identifier(job.id) for job in pipeline.jobs}
        self.stages = {job.id: job.stage for job in pipeline.jobs}
        stages = list(dict.fromkeys(job.stage for job in pipeline.jobs))
        if len(stages) > 1 and all(stages) and self.stage_order_holds(pipeline, stages):
            document["stages"] = [
                self.stage(pipeline, stages, index) for index in range(len(stages))
            ]
        else:
            document["jobs"] = [self.job(job, None) for job in pipeline.jobs]
        secrets = references(pipeline, CREDENTIAL)
        if secrets:
            self.notes.add(
                f"Define these as secret variables of the pipeline: {', '.join(secrets)}."
            )
        return dump_yaml(document)

    def stage(self, pipeline: Pipeline, stages: list[str], index: int) -> dict[str, Any]:
        """One stage. It names the stages it depends on when they are not just the one
        before it, so jobs start as soon as the jobs they need are done."""
        name = stages[index]
        jobs = [job for job in pipeline.jobs if job.stage == name]
        needed = {self.stages[need] for job in jobs for need in job.needs} - {name}
        depends = [identifier(stage) for stage in stages if stage in needed]
        body: dict[str, Any] = {"stage": identifier(name)}
        if identifier(name) != name:
            body["displayName"] = name
        previous = [identifier(stages[index - 1])] if index else []
        if depends != previous:
            body["dependsOn"] = depends
        body["jobs"] = [self.job(job, name) for job in jobs]
        return body

    def variables(self, values: dict[str, str]) -> dict[str, str]:
        """Variables, without those that only pass on the secret of the same name."""
        for name in own_secrets(values):
            self.notes.add(
                f"Azure Pipelines passes the secret {name} to a script only through the env of "
                "that step. Add it there."
            )
        return {key: STYLE.format(value) for key, value in without_own_secrets(values).items()}

    @staticmethod
    def stage_order_holds(pipeline: Pipeline, stages: list[str]) -> bool:
        """Whether every job needs only jobs of its own or earlier stages, so stages that
        run one after another keep every dependency."""
        order = {stage: index for index, stage in enumerate(stages)}
        where = {job.id: order[job.stage] for job in pipeline.jobs}
        return all(where[need] <= where[job.id] for job in pipeline.jobs for need in job.needs)

    def triggers(self, triggers: Triggers) -> dict[str, Any]:
        """The trigger, pr and schedules keys."""
        result: dict[str, Any] = {}
        if not triggers.push:
            result["trigger"] = "none"
        elif triggers.push_branches or triggers.push_tags:
            trigger: dict[str, Any] = {}
            if triggers.push_branches:
                trigger["branches"] = {"include": triggers.push_branches}
            if triggers.push_tags:
                trigger["tags"] = {"include": triggers.push_tags}
            result["trigger"] = trigger
        if not triggers.pull_request:
            result["pr"] = "none"
        elif triggers.pr_branches:
            result["pr"] = {"branches": {"include": triggers.pr_branches}}
        if triggers.schedules:
            result["schedules"] = [
                {"cron": cron, "displayName": f"Schedule {index}", "always": True}
                for index, cron in enumerate(triggers.schedules, start=1)
            ]
            self.notes.add("Azure Pipelines reads schedule times as UTC. Check the cron times.")
        return result

    @staticmethod
    def container(service: Any) -> dict[str, Any]:
        """A container resource for a service."""
        body: dict[str, Any] = {"container": service.name, "image": STYLE.format(service.image)}
        if service.env:
            body["env"] = {key: STYLE.format(value) for key, value in service.env.items()}
        if service.ports:
            body["ports"] = service.ports
        return body

    def job(self, job: Job, stage: str | None) -> dict[str, Any]:
        """One job."""
        body: dict[str, Any] = {"job": self.ids[job.id]}
        if job.name or job.id != self.ids[job.id]:
            body["displayName"] = job.title
        needs = job.needs
        if stage is not None:
            needs = [need for need in job.needs if self.stages[need] == stage]
        if needs:
            body["dependsOn"] = [self.ids[need] for need in needs]
        condition = self.condition(job)
        if condition:
            body["condition"] = condition
        body["pool"] = self.pool(job)
        if job.image:
            body["container"] = STYLE.format(job.image)
        if job.services:
            body["services"] = {service.name: service.name for service in job.services}
            if not job.image:
                self.notes.add(
                    f"Azure Pipelines runs the services of job '{job.title}' next to the agent. "
                    "Check the host names and ports in the commands."
                )
        if job.matrix is not None:
            body["strategy"] = {
                "matrix": {
                    combo_name(combo): {variable_name(k): v for k, v in combo.items()}
                    for combo in combos_of(job.matrix)
                }
            }
        variables = self.variables(job.env)
        if variables:
            body["variables"] = variables
        if job.timeout_minutes is not None:
            body["timeoutInMinutes"] = job.timeout_minutes
        if job.allow_failure:
            body["continueOnError"] = True
        body["steps"] = self.steps(job)
        return body

    @staticmethod
    def condition(job: Job) -> str:
        """The condition of a job with a branch or tag filter."""
        source = "variables['Build.SourceBranch']"
        if job.tags_only:
            return f"and(succeeded(), startsWith({source}, 'refs/tags/'))"
        tests = [f"eq({source}, 'refs/heads/{branch}')" for branch in job.branches]
        if not tests:
            return ""
        joined = tests[0] if len(tests) == 1 else f"or({', '.join(tests)})"
        return f"and(succeeded(), {joined})"

    def pool(self, job: Job) -> dict[str, str]:
        """The agent pool of a job."""
        if job.runner_label:
            self.notes.add(
                f"Job '{job.title}' runs in the agent pool {job.runner_label}. Check that the "
                "pool exists."
            )
            return {"name": job.runner_label}
        return {"vmImage": AZURE_IMAGES[job.runner or LINUX]}

    def steps(self, job: Job) -> list[dict[str, Any]]:
        """The steps of a job. Azure checks out the repository first unless told not to."""
        steps = list(job.steps)
        result: list[dict[str, Any]] = []
        if steps and steps[0].kind == CHECKOUT:
            steps = steps[1:]
        elif not any(step.kind == CHECKOUT for step in steps):
            result.append({"checkout": "none"})
        for step in steps:
            result.append(self.step(job, step))
        return result or [{"script": "true"}]

    def step(self, job: Job, step: Step) -> dict[str, Any]:
        """One step."""
        if step.kind == CHECKOUT:
            body: dict[str, Any] = {"checkout": "self"}
        elif step.kind == SETUP:
            task, version_input = SETUP_TOOLS[step.tool][2], SETUP_TOOLS[step.tool][3]
            body = {"task": task, "inputs": {version_input: STYLE.format(step.version)}}
        elif step.kind == CACHE:
            body = {"task": AZURE_CACHE, "inputs": self.cache_inputs(job, step)}
        elif step.kind == UPLOAD:
            if len(step.paths) > 1:
                self.notes.add(
                    f"Job '{job.title}' uploads several paths as one artifact. Azure Pipelines "
                    "publishes one path per task, so only the first one is kept."
                )
            inputs = {"targetPath": STYLE.format(step.paths[0] if step.paths else ".")}
            inputs["artifact"] = STYLE.format(step.artifact) if step.artifact else job.id
            body = {"task": AZURE_PUBLISH, "inputs": inputs}
        elif step.kind == DOWNLOAD:
            inputs = {"artifact": STYLE.format(step.artifact)} if step.artifact else {}
            if step.paths:
                inputs["path"] = STYLE.format(step.paths[0])
            body = {"task": AZURE_DOWNLOAD, "inputs": inputs}
        else:
            body = self.script(job, step)
        if step.name:
            body["displayName"] = step.name
        if step.env:
            body["env"] = {key: STYLE.format(value) for key, value in step.env.items()}
        if step.when:
            body["condition"] = CONDITIONS[step.when]
        return body

    def script(self, job: Job, step: Step) -> dict[str, Any]:
        """A run step as script, bash, pwsh or powershell."""
        command = STYLE.format(step.command)
        key = SHELL_KEYS.get(step.shell, "script")
        if step.shell in ("cmd", "python"):
            self.notes.add(
                f"Job '{job.title}' runs '{first_line(step.command)}' with {step.shell}. Azure "
                "Pipelines runs it as a script step: check the shell."
            )
        posix = key == "bash" or (key == "script" and job.runner != WINDOWS)
        if posix and "\n" in command.strip():
            # Azure runs a multi-line script to the end even when a line fails, unlike the
            # other systems, so the converted script stops at the first failing line.
            command = SET_E + command
        body: dict[str, Any] = {key: command}
        if step.working_directory:
            body["workingDirectory"] = STYLE.format(step.working_directory)
        return body

    def cache_inputs(self, job: Job, step: Step) -> dict[str, str]:
        """The key and path of a Cache@2 task."""
        parts = [f'"{STYLE.format(step.cache_prefix)}"', '"$(Agent.OS)"'] + step.cache_files
        if len(step.paths) > 1:
            self.notes.add(
                f"Job '{job.title}' caches several paths. Cache@2 takes one, so only the first "
                "one is kept."
            )
        path = STYLE.format(step.paths[0]) if step.paths else "."
        return {"key": " | ".join(parts), "path": path}
