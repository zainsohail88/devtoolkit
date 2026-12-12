"""Azure Pipelines: the parser branches and the renderer branches the fixtures do not reach."""

from __future__ import annotations

import pytest
import yaml

from converters.ci.constants import CHECKOUT, DOWNLOAD, RUN, UPLOAD, WINDOWS
from converters.ci.errors import CiError
from converters.ci.models import Job, Matrix, Pipeline, Service, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.parsers.azure import AzureParser
from converters.ci.renderers.azure import AzureRenderer
from converters.ci.tokens import token
from tests.ci_helpers import with_shell

STEPS_ONLY = """\
name: $(Date:yyyyMMdd)
trigger: [main, "*"]
pr: [main]
resources:
  repositories:
    - repository: tools
  containers:
    - container: pg
      image: postgres:16
      env: {POSTGRES_PASSWORD: pw}
      ports: ["5432:5432"]
variables:
  - name: config
    value: Release
  - group: shared
  - template: vars.yml
pool: build-agents
container: pg
services:
  db: pg
strategy:
  matrix:
    a: {os: linux}
    b: {os: mac, extra: "1"}
steps:
  - checkout: none
  - script: echo ${{ variables.config }} $(System.AccessToken) $[ variables.x ] $(os)
    continueOnError: true
    condition: eq(variables.x, 'y')
  - pwsh: Write-Host hi
    condition: failed()
  - task: Bash@3
    inputs:
      targetType: inline
      script: echo inline
  - task: PowerShell@2
    inputs:
      targetType: filePath
      filePath: x.ps1
  - publish: out
    artifact: drop
  - download: current
    artifact: drop
  - download: other
  - template: steps.yml
"""

JOBS = """\
trigger:
  branches:
    include: [main]
    exclude: [old]
  tags:
    include: [v*]
  paths:
    include: [src]
pr: none
pool:
  name: Default
  demands: [docker]
jobs:
  - job: A
    condition: startsWith(variables['Build.SourceBranch'], 'refs/tags/')
    steps:
      - checkout: self
      - checkout: tools
  - job: B
    dependsOn: A
    container:
      image: node:20
    condition: or(eq(variables['Build.SourceBranchName'], 'main'), in(variables.x, 'y'))
    strategy:
      maxParallel: 2
      parallel: 3
    workspace: {clean: all}
    steps:
      - script: echo b
  - deployment: Prod
  - template: job.yml
"""

STAGES = """\
pr:
  branches:
    include: [main]
  drafts: false
trigger: none
stages:
  - template: stage.yml
  - stage: One
    jobs:
      - job: a
        steps: [{script: echo a}]
  - stage: Two
    dependsOn: []
    condition: always()
    variables: {LEVEL: two}
    jobs:
      - job: b
        steps: [{script: echo b}]
  - stage: Three
    dependsOn: [One, Two]
    jobs:
      - job: c
        steps: [{script: echo c}]
"""


def parse(text):
    notes = Notes()
    return AzureParser(notes).parse(text), notes.items


def test_steps_only_pipeline():
    pipeline, notes = parse(STEPS_ONLY)
    assert pipeline.triggers.push_branches == ["main"] and pipeline.triggers.pr_branches == ["main"]
    assert pipeline.env == {"config": "Release"}
    [job] = pipeline.jobs
    assert job.runner_label == "build-agents" and job.image == "postgres:16"
    assert job.env == {"POSTGRES_PASSWORD": "pw"}
    assert job.services == [
        Service("db", "postgres:16", {"POSTGRES_PASSWORD": "pw"}, ["5432:5432"])
    ]
    assert job.matrix == Matrix(combos=[{"os": "linux"}, {"os": "mac", "extra": "1"}])
    assert [step.kind for step in job.steps] == [RUN, RUN, RUN, UPLOAD, DOWNLOAD]
    assert job.steps[0].command == (
        f"echo {token('var', 'config')} $(System.AccessToken) $[ variables.x ] "
        f"{token('matrix', 'os')}"
    )
    assert job.steps[1].shell == "pwsh" and job.steps[1].when == "failure"
    assert job.steps[2].shell == "bash" and job.steps[2].command == "echo inline"
    assert notes == [
        "The pipeline setting 'name' was left out.",
        "The repositories resources were left out.",
        "The variable group 'shared' was left out. Define its variables in the target.",
        "A variables template was left out.",
        "The variable '$(System.AccessToken)' was kept as written.",
        "The expression '$[ variables.x ]' was kept as written.",
        "A step of job 'build' has the condition 'eq(variables.x, 'y')', which did not convert. "
        "The step now runs every time.",
        "A step of job 'build' sets 'continueOnError', which was left out.",
        "A step of job 'build' uses the task PowerShell@2, which has no equivalent. It was left "
        "out: add the same work by hand.",
        "Job 'build' downloads from another pipeline, which was left out.",
        "The template step of job 'build' has no equivalent and was left out.",
    ]


def test_jobs_pipeline():
    pipeline, notes = parse(JOBS)
    triggers = pipeline.triggers
    assert triggers.push_branches == ["main"] and triggers.push_tags == ["v*"]
    assert not triggers.pull_request
    a, b = pipeline.jobs
    assert a.tags_only and a.runner_label == "Default"
    assert [step.kind for step in a.steps] == [CHECKOUT]
    assert b.needs == ["a"] and b.image == "node:20" and b.steps[0].kind == CHECKOUT
    assert notes == [
        "The exclude filter of trigger was left out.",
        "The trigger setting 'paths' was left out.",
        "The deployment job 'Prod' was left out: deployment jobs have no equivalent.",
        "The job template job.yml was left out.",
        "The pool demands of job 'A' were left out.",
        "Job 'A' checks out tools, which was left out.",
        "The pool demands of job 'B' were left out.",
        "Job 'B' has the condition 'or(eq(variables['Build.SourceBranchName'], 'main'), "
        "in(variables.x, 'y'))', which did not convert. The job now runs every time: add the "
        "condition by hand.",
        "The maxParallel setting of job 'B' was left out.",
        "The parallel setting of job 'B' was left out.",
        "Job 'B' sets 'workspace', which was left out.",
    ]


def test_stages_pipeline():
    pipeline, notes = parse(STAGES)
    assert not pipeline.triggers.push and pipeline.triggers.pr_branches == ["main"]
    a, b, c = pipeline.jobs
    assert b.needs == [] and b.env == {"LEVEL": "two"} and c.needs == ["a", "b"]
    assert pipeline.stages == ["One", "Two", "Three"]
    assert notes == [
        "The pr setting 'drafts' was left out.",
        "The stage template stage.yml was left out.",
        "The condition of stage 'Two' was left out.",
    ]
    document = yaml.safe_load(AzureRenderer(Notes()).render(pipeline))
    assert [stage.get("dependsOn") for stage in document["stages"]] == [None, [], ["One", "Two"]]


def test_parser_needs_stages_jobs_or_steps():
    with pytest.raises(CiError, match="needs stages, jobs or steps"):
        AzureParser(Notes()).parse("trigger: none\n")


def test_renderer_branches():
    job = Job(id="build-it", name="", runner=WINDOWS, tags_only=True)
    job.services = [Service("db", "postgres")]
    job.steps = [
        with_shell(Step(kind=RUN, command="a\nb"), "cmd"),
        Step(kind=UPLOAD, paths=["x", "y"]),
        Step(kind=DOWNLOAD),
        Step(kind="cache", paths=["p", "q"], cache_prefix="k"),
    ]
    other = Job(id="two", needs=["build-it"], branches=["main", "dev"], runner_label="pool")
    other.steps = [Step(kind=RUN, command="echo"), Step(kind=CHECKOUT)]
    secret = token("secret", "TOKEN")
    pipeline = Pipeline(triggers=Triggers(), env={"TOKEN": secret}, jobs=[job, other])
    notes = Notes()
    document = yaml.safe_load(AzureRenderer(notes).render(pipeline))
    assert "variables" not in document and "trigger" not in document
    first, second = document["jobs"]
    assert first["job"] == "build_it" and first["displayName"] == "build-it"
    assert (
        first["condition"]
        == "and(succeeded(), startsWith(variables['Build.SourceBranch'], 'refs/tags/'))"
    )
    assert first["steps"][0] == {"checkout": "none"}
    assert first["steps"][1] == {"script": "a\nb"}
    assert first["steps"][2]["inputs"] == {"targetPath": "x", "artifact": "build-it"}
    assert first["steps"][3]["inputs"] == {}
    assert second["condition"].startswith("and(succeeded(), or(eq(")
    assert second["pool"] == {"name": "pool"}
    assert second["steps"][-1] == {"checkout": "self"}
    assert notes.items == [
        "Azure Pipelines passes the secret TOKEN to a script only through the env of that "
        "step. Add it there.",
        "Azure Pipelines runs the services of job 'build-it' next to the agent. Check the host "
        "names and ports in the commands.",
        "Job 'build-it' runs 'a' with cmd. Azure Pipelines runs it as a script step: check the "
        "shell.",
        "Job 'build-it' uploads several paths as one artifact. Azure Pipelines publishes one "
        "path per task, so only the first one is kept.",
        "Job 'build-it' caches several paths. Cache@2 takes one, so only the first one is kept.",
        "Job 'two' runs in the agent pool pool. Check that the pool exists.",
        "Define these as secret variables of the pipeline: TOKEN.",
    ]


def test_renderer_keeps_jobs_flat_when_stages_would_break_an_order():
    late = Job(id="late", stage="b")
    early = Job(id="early", stage="a", needs=["late"])
    document = yaml.safe_load(AzureRenderer(Notes()).render(Pipeline(jobs=[early, late])))
    assert "stages" not in document and document["jobs"][0]["dependsOn"] == ["late"]
    assert document["jobs"][1]["steps"] == [{"checkout": "none"}]


def test_renderer_names_stages_and_service_ports():
    first = Job(id="a", stage="first stage", services=[Service("db", "pg", {}, ["5432:5432"])])
    second = Job(id="b", stage="second", needs=["a"])
    document = yaml.safe_load(AzureRenderer(Notes()).render(Pipeline(jobs=[first, second])))
    assert document["resources"]["containers"] == [
        {"container": "db", "image": "pg", "ports": ["5432:5432"]}
    ]
    assert document["stages"][0]["displayName"] == "first stage"
    assert "dependsOn" not in document["stages"][1]
