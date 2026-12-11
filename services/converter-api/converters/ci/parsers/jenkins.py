"""Reads a declarative Jenkinsfile into the shared pipeline model.

Each stage with steps becomes a job. Stages run one after another, and the stages inside a
`parallel` block run side by side. Example input:

    pipeline {
        agent { docker { image 'node:20' } }
        stages {
            stage('Test') {
                steps {
                    sh 'npm test'
                }
            }
        }
    }
"""

from __future__ import annotations

import re
import textwrap
from typing import Any

from converters.ci.constants import (
    ALWAYS,
    CHECKOUT,
    CREDENTIAL,
    FAILURE,
    JENKINS,
    JENKINS_SHELL_STEPS,
    MACOS,
    RUN,
    UPLOAD,
    VAR,
    WINDOWS,
)
from converters.ci.errors import CiError
from converters.ci.groovy import ESCAPED_DOLLAR, GroovyParser, first_word
from converters.ci.matrix import cartesian
from converters.ci.models import (
    GroovyAssign,
    GroovyCall,
    GroovyString,
    GroovyWord,
    Job,
    Matrix,
    Pipeline,
    Step,
)
from converters.ci.notes import Notes
from converters.ci.tokens import BuiltinReader, mark_matrix, token
from converters.ci.values import slug, unique

HEADER_LINE = re.compile(r"^[ \t]*(@Library\b.*|import\s+.*)$", re.MULTILINE)
ENV_REFERENCE = re.compile(r"\$\{env\.([A-Za-z_][A-Za-z0-9_]*)\}")
OTHER_INTERPOLATION = re.compile(r"\$\{(?![A-Za-z_][A-Za-z0-9_]*\})[^}]*\}")
FIELD_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
POST_CONDITIONS = {"always": ALWAYS, "cleanup": ALWAYS, "failure": FAILURE, "success": ""}
TIME_UNITS = {"SECONDS": 1 / 60, "MINUTES": 1, "HOURS": 60, "DAYS": 1440}
SKIPPED_SECTIONS = ("parameters", "tools", "libraries", "input")
FAILED_ONLY = "catchError"


class JenkinsParser:
    """Reads a declarative Jenkinsfile into the shared model."""

    def __init__(self, notes: Notes) -> None:
        """Report what does not convert to `notes`."""
        self.notes = notes
        self.builtins = BuiltinReader(JENKINS)
        self.pipeline = Pipeline()
        self.taken: set[str] = set()
        self.default_agent: GroovyCall | None = None
        self.checkout = True
        self.timeout: int | None = None
        self.posts: list[GroovyCall] = []

    def parse(self, source: str) -> Pipeline:
        """The pipeline of one Jenkinsfile."""
        if HEADER_LINE.search(source):
            self.notes.add("The @Library and import lines were left out.")
            source = HEADER_LINE.sub("", source)
        if first_word(source) != "pipeline":
            raise CiError(
                "Only declarative Jenkinsfiles convert: the file must start with pipeline { }."
            )
        statements = GroovyParser(source).parse()
        root = statements[0]
        if not isinstance(root, GroovyCall) or root.body is None or len(statements) > 1:
            raise CiError("A Jenkinsfile must hold one pipeline { } block and nothing else.")
        sections = self.sections(root.body)
        self.default_agent = sections.get("agent")
        self.options(sections.get("options"), None)
        for name in SKIPPED_SECTIONS:
            if name in sections:
                self.notes.add(f"The {name} section of the pipeline was left out.")
        if "triggers" in sections:
            self.triggers(sections["triggers"])
        self.pipeline.env = self.environment(sections.get("environment"))
        stages = sections.get("stages")
        if stages is None or not stages.body:
            raise CiError("The pipeline needs a stages block with at least one stage.")
        after: list[str] = []
        for node in stages.body:
            after = self.stage(node, after)
        if "post" in sections:
            self.pipeline_post(sections["post"])
        if self.timeout is not None:
            self.notes.add(
                f"The pipeline timeout of {self.timeout} minutes now applies to each job."
            )
            for job in self.pipeline.jobs:
                job.timeout_minutes = job.timeout_minutes or self.timeout
        return self.pipeline

    @staticmethod
    def sections(body: list[GroovyCall | GroovyAssign] | None) -> dict[str, GroovyCall]:
        """The calls of a block by name."""
        return {node.name: node for node in body or [] if isinstance(node, GroovyCall)}

    def text(self, value: Any, field: bool = False) -> str:
        """A Groovy value as model text. In a double-quoted string, `${env.X}` and, outside
        shell commands, `$X` are variable references."""
        if isinstance(value, GroovyWord):
            return value.text
        if not isinstance(value, GroovyString):
            return ""
        result = value.text
        if value.interpolated:
            for found in OTHER_INTERPOLATION.finditer(result):
                if not ENV_REFERENCE.fullmatch(found.group(0)):
                    self.notes.add(f"The Groovy expression '{found.group(0)}' was kept as written.")
            if field:
                result = ENV_REFERENCE.sub(r"$\1", result)
                result = FIELD_VARIABLE.sub(self.field_variable, self.builtins.read(result))
            else:
                result = ENV_REFERENCE.sub(r"${\1}", result)
        return self.builtins.read(result).replace(ESCAPED_DOLLAR, "$")

    @staticmethod
    def field_variable(match: re.Match[str]) -> str:
        """The variable reference of one `$X`."""
        return token(VAR, match.group(1) or match.group(2))

    def first_text(self, call: GroovyCall, name: str, field: bool = False) -> str:
        """The first argument of a call, or its named argument `name`."""
        if call.args:
            return self.text(call.args[0], field)
        return self.text(call.named.get(name), field)

    def triggers(self, call: GroovyCall) -> None:
        """Cron triggers; others become notes."""
        for node in call.body or []:
            if isinstance(node, GroovyCall) and node.name == "cron":
                cron = self.first_text(node, "spec")
                if "H" in cron.split():
                    self.notes.add(f"The cron '{cron}' uses H, which was replaced with 0.")
                    cron = " ".join("0" if part == "H" else part for part in cron.split())
                self.pipeline.triggers.schedules.append(cron)
            else:
                self.notes.add(f"The trigger '{node.name}' was left out.")

    def environment(self, call: GroovyCall | None) -> dict[str, str]:
        """An environment block. `credentials('id')` becomes a secret reference."""
        result: dict[str, str] = {}
        for node in call.body if call is not None and call.body else []:
            if not isinstance(node, GroovyAssign):
                self.notes.add(f"The environment entry '{node.name}' was left out.")
                continue
            if isinstance(node.value, GroovyCall) and node.value.name == "credentials":
                result[node.name] = token(CREDENTIAL, node.name)
            else:
                result[node.name] = self.text(node.value, field=True)
        return result

    def options(self, call: GroovyCall | None, job: Job | None) -> None:
        """timeout and skipDefaultCheckout; other options become notes."""
        for node in call.body if call is not None and call.body else []:
            if not isinstance(node, GroovyCall):
                continue
            if node.name == "timeout":
                minutes = self.minutes(node)
                if minutes is None:
                    continue
                if job is None:
                    self.timeout = minutes
                else:
                    job.timeout_minutes = minutes
            elif node.name == "skipDefaultCheckout":
                if job is None:
                    self.checkout = False
                else:
                    job.steps = [step for step in job.steps if step.kind != CHECKOUT]
            else:
                self.notes.add(f"The option '{node.name}' was left out.")

    def minutes(self, call: GroovyCall) -> int | None:
        """The minutes of `timeout(time: 30, unit: 'MINUTES')`, or None with a note."""
        amount = self.text(call.named.get("time")) or self.first_text(call, "time")
        unit = self.text(call.named.get("unit")) or "MINUTES"
        try:
            value = float(amount) * TIME_UNITS.get(unit, 1)
        except ValueError:
            self.notes.add(f"The timeout '{amount}' did not convert.")
            return None
        return max(1, round(value))

    def stage(self, node: Any, after: list[str]) -> list[str]:
        """The jobs of one stage, which wait for `after`. Returns the jobs that end it."""
        if not isinstance(node, GroovyCall) or node.name != "stage":
            raise CiError("A stages block may hold only stage blocks.", getattr(node, "line", None))
        name = self.first_text(node, "name") or "stage"
        sections = self.sections(node.body)
        if "parallel" in sections:
            ends: list[str] = []
            for child in sections["parallel"].body or []:
                ends.extend(self.stage(child, after))
            return ends
        if "stages" in sections:
            current = after
            for child in sections["stages"].body or []:
                current = self.stage(child, current)
            return current
        job = Job(id=unique(slug(name), self.taken))
        job.name = name if name != job.id else ""
        job.needs = list(after)
        if self.checkout:
            job.steps.append(Step(kind=CHECKOUT))
        self.agent(job, sections.get("agent") or self.default_agent)
        job.env = self.environment(sections.get("environment"))
        if "when" in sections:
            self.when(job, sections["when"])
        self.options(sections.get("options"), job)
        for skipped in SKIPPED_SECTIONS:
            if skipped in sections:
                self.notes.add(f"The {skipped} section of stage '{name}' was left out.")
        body = sections.get("steps")
        if "matrix" in sections:
            body = self.matrix(job, sections["matrix"])
        self.steps(job, body.body if body is not None else [], "", {})
        if "post" in sections:
            self.posts.append(sections["post"])
        for post in self.posts:
            self.post(job, post)
        self.posts = []
        mark_matrix(job)
        self.pipeline.jobs.append(job)
        return [job.id]

    def agent(self, job: Job, call: GroovyCall | None) -> None:
        """Where a job runs: any agent, a label or a docker image."""
        if call is None:
            return
        sections = self.sections(call.body)
        if "docker" in sections:
            docker = sections["docker"]
            inner = self.sections(docker.body)
            image = inner.get("image")
            job.image = self.first_text(image, "image", True) if image else ""
            if not job.image:
                job.image = self.first_text(docker, "image", True)
            if "args" in inner or "registryUrl" in inner:
                self.notes.add(f"The docker agent options of stage '{job.title}' were left out.")
        elif "label" in sections or "node" in sections:
            label = sections.get("label") or self.sections(sections["node"].body).get("label")
            job.runner_label = self.first_text(label, "label") if label else ""
        elif sections:
            self.notes.add(
                f"The agent of stage '{job.title}' did not convert. It runs on any agent."
            )
        lowered = job.runner_label.lower()
        if lowered in ("windows", "macos", "mac"):
            job.runner = WINDOWS if lowered == "windows" else MACOS
            job.runner_label = ""

    def when(self, job: Job, call: GroovyCall) -> None:
        """A when block with branch tests or buildingTag(); others become notes."""
        branches: list[str] = []
        tags_only = False
        nodes = list(call.body or [])
        if len(nodes) == 1 and isinstance(nodes[0], GroovyCall) and nodes[0].name == "anyOf":
            nodes = list(nodes[0].body or [])
        for node in nodes:
            if isinstance(node, GroovyCall) and node.name == "branch" and node.args:
                branches.append(self.text(node.args[0]))
            elif isinstance(node, GroovyCall) and node.name == "buildingTag":
                tags_only = True
            else:
                name = node.name
                self.notes.add(
                    f"Stage '{job.title}' has a when condition '{name}', which did not convert. "
                    "The job now runs every time: add the condition by hand."
                )
                return
        if len(nodes) > 1 and call.body and call.body[0].name != "anyOf":
            self.notes.add(
                f"Stage '{job.title}' needs all of its when conditions. The result runs it when "
                "any of them holds."
            )
        job.branches = branches
        job.tags_only = tags_only and not branches

    def matrix(self, job: Job, call: GroovyCall) -> GroovyCall | None:
        """The matrix of a stage. Returns the steps of its inner stages as one block."""
        sections = self.sections(call.body)
        axes: dict[str, list[str]] = {}
        for axis in (sections["axes"].body or []) if "axes" in sections else []:
            inner = self.sections(axis.body)
            name = self.first_text(inner["name"], "name") if "name" in inner else ""
            values = (
                [self.text(value) for value in inner["values"].args] if "values" in inner else []
            )
            if name:
                axes[name] = values
        excluded: list[dict[str, str]] = []
        for exclude in (sections["excludes"].body or []) if "excludes" in sections else []:
            combo: dict[str, str] = {}
            for axis in exclude.body or []:
                inner = self.sections(axis.body)
                values = (
                    [self.text(value) for value in inner["values"].args]
                    if "values" in inner
                    else []
                )
                if "name" in inner and len(values) == 1:
                    combo[self.first_text(inner["name"], "name")] = values[0]
            excluded.append(combo)
        if excluded:
            job.matrix = Matrix(combos=[c for c in cartesian(axes) if c not in excluded])
        else:
            job.matrix = Matrix(axes=axes)
        if "agent" in sections:
            self.agent(job, sections["agent"])
        merged = GroovyCall("steps", call.line, body=[])
        for inner_stage in (sections["stages"].body or []) if "stages" in sections else []:
            inner = self.sections(inner_stage.body)
            if "agent" in inner:
                self.agent(job, inner["agent"])
            job.env = job.env | self.environment(inner.get("environment"))
            if "steps" in inner:
                merged.body = merged.body + list(inner["steps"].body or [])
            if "post" in inner:
                self.posts.append(inner["post"])
        return merged

    def steps(self, job: Job, nodes: list[Any], directory: str, env: dict[str, str]) -> None:
        """The steps of a steps block, inside optional dir() and withEnv() blocks."""
        for node in nodes:
            if not isinstance(node, GroovyCall):
                self.notes.add(
                    f"The assignment to {node.name} in stage '{job.title}' was left out."
                )
                continue
            if node.name in JENKINS_SHELL_STEPS:
                step = Step(kind=RUN, shell=JENKINS_SHELL_STEPS[node.name])
                step.command = textwrap.dedent(self.first_text(node, "script")).strip()
                step.name = self.text(node.named.get("label"))
                for key in node.named:
                    if key not in ("script", "label"):
                        self.notes.add(
                            f"The {node.name} option '{key}' in stage '{job.title}' was left out."
                        )
                self.add(job, step, directory, env)
            elif node.name == "echo":
                message = self.first_text(node, "message").replace("'", "'\\''")
                self.add(job, Step(kind=RUN, command=f"echo '{message}'"), directory, env)
            elif node.name == "checkout":
                if node.args and self.text(node.args[0]) == "scm":
                    if not any(step.kind == CHECKOUT for step in job.steps):
                        job.steps.append(Step(kind=CHECKOUT))
                else:
                    self.notes.add(f"A custom checkout in stage '{job.title}' was left out.")
            elif node.name == "dir":
                self.steps(job, node.body or [], self.first_text(node, "path"), env)
            elif node.name == "withEnv":
                values = dict(env)
                for entry in node.args[0] if node.args and isinstance(node.args[0], list) else []:
                    key, _, value = self.text(entry, True).partition("=")
                    values[key] = value
                self.steps(job, node.body or [], directory, values)
            elif node.name == FAILED_ONLY:
                job.allow_failure = True
                self.steps(job, node.body or [], directory, env)
            elif node.name == "archiveArtifacts":
                paths = self.first_text(node, "artifacts")
                step = Step(kind=UPLOAD, paths=[p.strip() for p in paths.split(",") if p.strip()])
                job.steps.append(step)
            elif node.name in ("timeout", "retry"):
                self.notes.add(
                    f"The {node.name} block in stage '{job.title}' was left out; its "
                    "steps converted."
                )
                self.steps(job, node.body or [], directory, env)
            elif node.name == "script":
                self.notes.add(
                    f"A script block in stage '{job.title}' was left out: Groovy code does not "
                    "convert."
                )
            else:
                self.notes.add(
                    f"The Jenkins step '{node.name}' in stage '{job.title}' has no equivalent "
                    "and was left out."
                )

    @staticmethod
    def add(job: Job, step: Step, directory: str, env: dict[str, str]) -> None:
        """Add a step with the directory and environment of its enclosing blocks."""
        step.working_directory = directory
        step.env = dict(env)
        job.steps.append(step)

    def post(self, job: Job, call: GroovyCall) -> None:
        """A post block: its always, failure and success steps join the job."""
        for node in call.body or []:
            if not isinstance(node, GroovyCall) or node.name not in POST_CONDITIONS:
                self.notes.add(
                    f"The post condition '{node.name}' of stage '{job.title}' was left out."
                )
                continue
            before = len(job.steps)
            self.steps(job, node.body or [], "", {})
            for step in job.steps[before:]:
                step.when = POST_CONDITIONS[node.name]

    def pipeline_post(self, call: GroovyCall) -> None:
        """The post block of the pipeline joins the last job."""
        last = self.pipeline.jobs[-1]
        self.notes.add(
            f"The post block of the pipeline was added to job '{last.title}'. It runs only "
            "when that job runs."
        )
        self.post(last, call)
