"""Writes the shared pipeline model as a declarative Jenkinsfile.

Jobs become stages. Jobs that can run at the same time sit in a `parallel` block.
"""

from __future__ import annotations

from converters.ci.adapt import first_line, setup_as_image
from converters.ci.constants import (
    ALWAYS,
    BUILTINS,
    CACHE,
    CHECKOUT,
    CREDENTIAL,
    DOWNLOAD,
    FAILURE,
    JENKINS,
    MACOS,
    RUN,
    UPLOAD,
    WINDOWS,
)
from converters.ci.graph import levels
from converters.ci.matrix import axes_of
from converters.ci.models import Job, Pipeline, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.tokens import (
    TokenStyle,
    readable,
    references,
    token,
    token_kinds,
    without_own_secrets,
)
from converters.ci.values import variable_name

SHELL = TokenStyle(
    {"var": "${{name}}", "secret": "${{name}}", "matrix": "${{name}}"},
    {name: "${" + variable + "}" for name, (_, variable) in BUILTINS[JENKINS].items()},
)
FIELD = TokenStyle(
    {"var": "${env.{name}}", "secret": "${env.{name}}", "matrix": "${{name}}"},
    {name: field for name, (field, _) in BUILTINS[JENKINS].items()},
)
# cmd and PowerShell read environment variables as %NAME% and $env:NAME, never ${NAME}.
CMD = TokenStyle(
    {"var": "%{name}%", "secret": "%{name}%", "matrix": "%{name}%"},
    {name: "%" + variable + "%" for name, (_, variable) in BUILTINS[JENKINS].items()},
)
POWERSHELL = TokenStyle(
    {"var": "$env:{name}", "secret": "$env:{name}", "matrix": "$env:{name}"},
    {name: "$env:" + variable for name, (_, variable) in BUILTINS[JENKINS].items()},
)
SHELL_STYLES = {"bat": CMD, "pwsh": POWERSHELL, "powershell": POWERSHELL}
SHELL_STEPS = {
    "": "sh",
    "bash": "sh",
    "sh": "sh",
    "cmd": "bat",
    "pwsh": "pwsh",
    "powershell": "powershell",
}
INDENT = "    "


def single_quoted(value: str) -> str:
    """A Groovy string without interpolation: '...' or '''...''' for several lines."""
    escaped = value.replace("\\", "\\\\")
    if "\n" in value:
        return "'''" + escaped.replace("'", "\\'") + "'''"
    return "'" + escaped.replace("'", "\\'") + "'"


def field_string(value: str) -> str:
    """A Groovy string for a model value: double-quoted when it holds references."""
    if not token_kinds(value):
        return single_quoted(value)
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return '"' + FIELD.format(escaped) + '"'


class JenkinsRenderer:
    """Writes a pipeline as a declarative Jenkinsfile."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert exactly to `notes`."""
        self.notes = notes
        self.lines: list[str] = []
        self.depth = 0
        self.shared_agent = True

    def line(self, value: str) -> None:
        """Write one line at the current depth."""
        self.lines.append(INDENT * self.depth + value)

    def open(self, value: str) -> None:
        """Write `value {` and indent."""
        self.line(value + " {")
        self.depth += 1

    def close(self) -> None:
        """Write the closing brace of the current block."""
        self.depth -= 1
        self.line("}")

    def render(self, pipeline: Pipeline) -> str:
        """The Jenkinsfile."""
        for job in pipeline.jobs:
            job.steps = setup_as_image(job, self.notes)
        agents = {self.agent(job) for job in pipeline.jobs}
        matrices = any(job.matrix is not None for job in pipeline.jobs)
        self.shared_agent = len(agents) == 1 and not matrices
        self.open("pipeline")
        self.line("agent " + agents.pop() if self.shared_agent else "agent none")
        self.triggers(pipeline.triggers)
        secrets = references(pipeline, CREDENTIAL)
        env = dict(pipeline.env)
        for name in secrets:
            env.setdefault(name, token(CREDENTIAL, name))
        self.environment(env)
        if not any(step.kind == CHECKOUT for job in pipeline.jobs for step in job.steps):
            self.open("options")
            self.line("skipDefaultCheckout()")
            self.close()
        self.open("stages")
        for level in levels(pipeline.jobs):
            plain = [job for job in level if job.matrix is None]
            if len(level) > 1 and len(plain) == len(level):
                self.open(f"stage({single_quoted(' / '.join(job.title for job in level))})")
                self.open("parallel")
                for job in level:
                    self.stage(job)
                self.close()
                self.close()
            else:
                if len(level) > 1:
                    self.notes.add(
                        "Jenkins cannot run a matrix stage in a parallel block, so the jobs "
                        f"{', '.join(job.title for job in level)} run one after another."
                    )
                for job in level:
                    self.stage(job)
        self.close()
        self.close()
        if secrets:
            self.notes.add(f"Add these credentials to Jenkins: {', '.join(secrets)}.")
        return "\n".join(self.lines) + "\n"

    def agent(self, job: Job) -> str:
        """The agent of a job as one line of Groovy."""
        if job.image:
            return "{ docker { image " + field_string(job.image) + " } }"
        if job.runner_label:
            return "{ label " + single_quoted(job.runner_label.split(",")[0]) + " }"
        if job.runner in (WINDOWS, MACOS):
            return "{ label " + single_quoted(job.runner) + " }"
        return "any"

    def triggers(self, triggers: Triggers) -> None:
        """Cron triggers; branch and pull request filters become notes."""
        if triggers.schedules:
            self.open("triggers")
            for cron in triggers.schedules:
                self.line(f"cron({single_quoted(cron)})")
            self.close()
        filters = triggers.push_branches + triggers.push_tags + triggers.pr_branches
        if filters or triggers.pull_request or not triggers.push:
            self.notes.add(
                "Jenkins picks the branches, tags and pull requests to build in the job "
                "configuration. Set them there."
            )

    def environment(self, env: dict[str, str]) -> None:
        """An environment block. Secrets come from Jenkins credentials."""
        if not env:
            return
        self.open("environment")
        for key, value in env.items():
            if value == token(CREDENTIAL, key):
                self.line(f"{key} = credentials({single_quoted(key)})")
            else:
                self.line(f"{key} = {field_string(value)}")
        self.close()

    def stage(self, job: Job) -> None:
        """One job as a stage."""
        self.open(f"stage({single_quoted(job.title)})")
        if job.tags_only or job.branches:
            self.open("when")
            if job.tags_only:
                self.line("buildingTag()")
            elif len(job.branches) == 1:
                self.line(f"branch {single_quoted(job.branches[0])}")
            else:
                self.open("anyOf")
                for branch in job.branches:
                    self.line(f"branch {single_quoted(branch)}")
                self.close()
            self.close()
        if job.timeout_minutes is not None:
            self.open("options")
            self.line(f"timeout(time: {job.timeout_minutes}, unit: 'MINUTES')")
            self.close()
        if job.services:
            names = ", ".join(service.name for service in job.services)
            self.notes.add(
                f"Job '{job.title}' needs the services {names}. Jenkins has no services: start "
                "them in the agent or with the Docker Pipeline plugin."
            )
        if job.runner in (WINDOWS, MACOS) and not job.runner_label:
            self.notes.add(
                f"Job '{job.title}' runs on agents with the label {job.runner}. Check the label."
            )
        if job.runner_label:
            self.notes.add(
                f"Job '{job.title}' runs on agents with the label "
                f"{job.runner_label.split(',')[0]}. Check the label."
            )
        if job.matrix is not None:
            self.matrix(job)
        else:
            self.body(job)
        self.close()

    def matrix(self, job: Job) -> None:
        """A matrix stage: axes, excluded combinations and one inner stage."""
        axes, excluded = axes_of(job.matrix)
        self.open("matrix")
        self.open("axes")
        for name, values in axes.items():
            self.open("axis")
            self.line(f"name {single_quoted(variable_name(name))}")
            self.line("values " + ", ".join(single_quoted(value) for value in values))
            self.close()
        self.close()
        if excluded:
            self.open("excludes")
            for combo in excluded:
                self.open("exclude")
                for name, value in combo.items():
                    self.open("axis")
                    self.line(f"name {single_quoted(variable_name(name))}")
                    self.line(f"values {single_quoted(value)}")
                    self.close()
                self.close()
            self.close()
        self.open("stages")
        # Stage names must be unique, so the stage inside the matrix gets its own.
        self.open(f"stage({single_quoted(job.title + ' cell')})")
        self.body(job)
        self.close()
        self.close()
        self.close()

    def body(self, job: Job) -> None:
        """The agent, environment, steps and post blocks of a job."""
        if not self.shared_agent:
            self.line("agent " + self.agent(job))
        self.environment(job.env)
        main = [step for step in job.steps if not step.when]
        self.open("steps")
        if job.allow_failure:
            self.open("catchError(buildResult: 'SUCCESS', stageResult: 'FAILURE')")
        written = 0
        for step in main:
            written += self.step(job, step)
        if not written:
            self.line("echo 'Nothing to run'")
        if job.allow_failure:
            self.close()
        self.close()
        # A stage takes one post section, so always and failure share it.
        blocks = [
            (block, [step for step in job.steps if step.when == when])
            for when, block in ((ALWAYS, "always"), (FAILURE, "failure"))
        ]
        blocks = [(block, steps) for block, steps in blocks if steps]
        if not blocks:
            return
        self.open("post")
        for block, steps in blocks:
            self.open(block)
            for step in steps:
                self.step(job, step)
            self.close()
        self.close()

    def script(self, command: str) -> str:
        """A shell script as a Groovy string. A script of several lines starts on its own
        line, indented one level deeper than the step."""
        if "\n" not in command:
            return single_quoted(command)
        inner = INDENT * (self.depth + 1)
        body = "\n".join(inner + line if line else line for line in command.split("\n"))
        return single_quoted("\n" + body + "\n" + INDENT * self.depth)

    def step(self, job: Job, step: Step) -> int:
        """Write one step. Returns how many steps were written."""
        if step.kind == CHECKOUT:
            return 0
        if step.kind == CACHE:
            self.notes.add(
                f"Jenkins has no built-in cache: the cache of job '{job.title}' was left out."
            )
            return 0
        if step.kind == DOWNLOAD:
            self.notes.add(
                f"Job '{job.title}' downloads the artifact {readable(step.artifact)}. Use the "
                "Copy Artifact plugin or a shared workspace."
            )
            return 0
        if step.kind == UPLOAD:
            paths = ", ".join(step.paths)
            self.line(f"archiveArtifacts artifacts: {field_string(paths)}")
            return 1
        opened = 0
        if step.working_directory:
            self.open(f"dir({field_string(step.working_directory)})")
            opened += 1
        env = without_own_secrets(step.env)
        if env:
            pairs = ", ".join(field_string(f"{key}={value}") for key, value in env.items())
            self.open(f"withEnv([{pairs}])")
            opened += 1
        if step.shell == "python":
            self.notes.add(
                f"Job '{job.title}' runs '{first_line(step.command)}' with python. Jenkins "
                "runs it with sh: check the command."
            )
        name = SHELL_STEPS.get(step.shell, "sh")
        if not step.shell and job.runner == WINDOWS:
            # GitHub Actions runs an unnamed shell on Windows as pwsh. sh fails there.
            name = "pwsh"
            self.notes.add(
                f"Job '{job.title}' runs on Windows, so its steps without a shell became pwsh "
                "steps. Check that the agent has PowerShell 7."
            )
        script = self.script(SHELL_STYLES.get(name, SHELL).format(step.command))
        if step.name:
            self.line(f"{name} label: {single_quoted(step.name)}, script: {script}")
        else:
            self.line(f"{name} {script}")
        for _ in range(opened):
            self.close()
        return 1 if step.kind == RUN else 0
