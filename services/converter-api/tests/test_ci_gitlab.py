"""GitLab CI: the parser branches and the renderer branches the fixtures do not reach."""

from __future__ import annotations

import pytest
import yaml

from converters.ci.constants import ALWAYS, CACHE, CHECKOUT, FAILURE, MACOS, RUN, UPLOAD, WINDOWS
from converters.ci.errors import CiError
from converters.ci.models import Job, Matrix, Pipeline, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.parsers.gitlab import GitlabParser, timeout_minutes
from converters.ci.renderers.gitlab import GitlabRenderer, duration
from tests.ci_helpers import with_shell

EDGES = """\
include:
  - local: common.yml
spec:
  inputs: {}
workflow:
  rules:
    - if: >-
        $CI_PIPELINE_SOURCE == "merge_request_event" &&
        $CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "main"
    - if: $CI_PIPELINE_SOURCE == "web"
    - if: $CI_PIPELINE_SOURCE == "schedule"
    - if: $CI_COMMIT_BRANCH
    - if: $CI_COMMIT_BRANCH =~ /^feature/
    - if: $CI_COMMIT_TAG
      when: never
    - {}
default:
  image: alpine:3
  retry: 2
.template:
  script: [echo hidden]
child:
  trigger: other/project
unit tests:
  stage: lint
  image:
    name: node:20
    entrypoint: [""]
  services:
    - redis:7
    - name: postgres:16
      alias: db
      command: [postgres]
  tags: [saas-windows-medium-amd64]
  timeout: 2 days
  when: manual
  environment: production
  custom_key: 1
  variables:
    GIT_STRATEGY: none
  cache:
    key: static-key
    paths: [vendor/]
    policy: pull
  script:
    - [echo one, echo two]
    - !reference [.template, script]
  after_script:
    - echo always
    - |-
      if [ "$CI_JOB_STATUS" = "failed" ]; then
      echo failed
      fi
  artifacts:
    when: on_failure
    expire_in: 1 week
    paths: [logs/]
mac:
  tags: [saas-macos-medium-m1]
  rules:
    - if: $CI_COMMIT_BRANCH == "main"
      when: manual
  parallel: 3
  script: [echo mac]
only-job:
  only: [main, tags]
  when: always
  parallel:
    matrix:
      - A: [x, y]
      - A: z
        B: [1, 2]
  script: [echo only]
only-tags:
  only:
    refs: [tags]
  script: [echo tags]
only-other:
  only:
    variables: [$X]
  script: [echo other]
own-runner:
  tags: [docker, gpu]
  script: [echo gpu]
"""


def parse(text):
    notes = Notes()
    return GitlabParser(notes).parse(text), notes.items


def test_parser_reads_every_supported_part_and_notes_the_rest():
    pipeline, notes = parse(EDGES)
    triggers = pipeline.triggers
    assert triggers.pull_request and triggers.pr_branches == ["main"]
    assert triggers.manual and triggers.push and triggers.push_branches == []
    unit, mac, only, tags, other, runner = pipeline.jobs
    assert unit.id == "unit-tests" and unit.name == "unit tests" and unit.stage == "lint"
    assert pipeline.stages == ["build", "test", "deploy", "lint"]
    assert unit.image == "node:20" and unit.runner == WINDOWS
    assert [s.name for s in unit.services] == ["redis", "db"]
    assert unit.timeout_minutes == 2880
    assert [step.kind for step in unit.steps] == [CACHE, RUN, RUN, RUN, UPLOAD]
    assert unit.steps[0].cache_prefix == "static-key" and unit.steps[0].cache_files == []
    assert unit.steps[1].command == "echo one\necho two"
    assert [step.when for step in unit.steps[2:]] == [ALWAYS, FAILURE, FAILURE]
    assert unit.steps[3].command == "echo failed"
    assert CHECKOUT not in [step.kind for step in unit.steps] and unit.env == {}
    assert mac.runner == MACOS and mac.branches == [] and mac.matrix is None
    assert only.branches == ["main"] and not only.tags_only
    assert only.matrix == Matrix(
        combos=[{"A": "x"}, {"A": "y"}, {"A": "z", "B": "1"}, {"A": "z", "B": "2"}]
    )
    assert tags.tags_only and tags.branches == []
    assert other.branches == [] and runner.runner_label == "docker,gpu"
    assert notes == [
        "The include entries were left out: paste the included jobs in.",
        "The spec inputs header was left out.",
        "The pipeline runs on a schedule set in the GitLab project settings. Add the same "
        "schedule to the result by hand.",
        "The workflow rule if: $CI_COMMIT_BRANCH =~ /^feature/ did not convert.",
        "The workflow rule if: $CI_COMMIT_TAG, when: never did not convert.",
        "The workflow rule (empty) did not convert.",
        "The default setting 'retry' was left out.",
        "Job 'child' triggers another pipeline. It was left out.",
        "The image options of job 'unit tests' were left out.",
        "Service options of job 'unit tests' were left out.",
        "Job 'unit tests' waits for a manual start, which did not convert. It now starts on "
        "its own.",
        "Job 'unit tests' sets 'environment', which was left out.",
        "Job 'unit tests' sets 'custom_key', which was left out.",
        "Cache setting 'policy' of job 'unit tests' was left out.",
        "Job 'unit tests' uses '!reference .template.script', which was left out. Paste the "
        "referenced lines in.",
        "Artifact setting 'expire_in' of job 'unit tests' was left out.",
        "Job 'mac' has the condition 'if: $CI_COMMIT_BRANCH == \"main\", when: manual', which "
        "did not convert. The job now runs every time: add the condition by hand.",
        "Job 'mac' runs in 3 parallel copies, which was left out.",
        "Job 'only-job' sets when: always, which was left out.",
        "Job 'only-other' has the condition 'only: {'variables': ['$X']}', which did not "
        "convert. The job now runs every time: add the condition by hand.",
    ]


def test_timeouts_and_errors():
    assert timeout_minutes("1h 30m") == 90
    assert timeout_minutes("90 seconds") == 2
    assert timeout_minutes("soon") is None
    pipeline, notes = parse("job:\n  timeout: soon\n  script: [x]\n")
    assert pipeline.jobs[0].timeout_minutes is None
    assert notes == ["The timeout of job 'job' did not convert."]
    with pytest.raises(CiError, match="at least one job"):
        GitlabParser(Notes()).parse("stages: [a]\n.hidden:\n  script: [x]\n")


def test_renderer_branches():
    keyword = Job(id="image", name="image", steps=[Step(kind=CHECKOUT)])
    keyword.steps.append(Step(kind=RUN, command="a", env={"X": "1"}))
    keyword.steps.append(with_shell(Step(kind=RUN, command="b", env={"X": "2"}), "pwsh"))
    keyword.steps.append(Step(kind=CACHE, paths=["p"], cache_prefix="k"))
    files = Step(kind=CACHE, paths=["q"], cache_prefix="f", cache_files=["a", "b", "c"])
    keyword.steps.append(files)
    keyword.steps.append(Step(kind=UPLOAD, artifact="one", paths=["x"], when=FAILURE))
    keyword.steps.append(Step(kind=UPLOAD, artifact="two", paths=["y"], when=FAILURE))
    keyword.steps.append(Step(kind="download", artifact="one", paths=["out"]))
    triggers = Triggers(push_tags=["v*"], push_branches=["main"])
    pipeline = Pipeline(triggers=triggers, jobs=[keyword])
    notes = Notes()
    document = yaml.safe_load(GitlabRenderer(notes).render(pipeline))
    assert document["workflow"]["rules"] == [
        {"if": '$CI_COMMIT_BRANCH == "main"'},
        {"if": "$CI_COMMIT_TAG =~ /^v.*$/"},
    ]
    body = document["job-image"]
    assert body["cache"][0] == {"key": "k", "paths": ["p"]}
    assert body["cache"][1]["key"]["files"] == ["a", "b"]
    assert body["artifacts"] == {"name": "one", "paths": ["x", "y"], "when": "on_failure"}
    assert notes.items == [
        "Job 'image' has no image, so GitLab CI uses the default image of the runner. Set one "
        "if the job needs tools the runner image lacks.",
        "Job 'image' sets X to different values in different steps. GitLab CI sets it once per "
        "job: check its value.",
        "The cache key of job 'image' hashes more than two files. GitLab CI takes two: the "
        "rest were left out.",
        "Job 'image' runs 'b' with pwsh. GitLab CI uses the shell of the runner.",
        "Job 'image' uploads several artifacts. GitLab CI keeps one per job, named one.",
        "Job 'image' downloads artifacts to out. GitLab CI restores them to the paths they were "
        "saved from.",
    ]


def test_duration():
    assert duration(30) == "30m"
    assert duration(60) == "1h"
    assert duration(90) == "1h 30m"


def test_renderer_uses_hosted_runner_tags():
    pipeline = Pipeline(jobs=[Job(id="win", runner=WINDOWS, steps=[Step(kind=RUN, command="x")])])
    notes = Notes()
    document = yaml.safe_load(GitlabRenderer(notes).render(pipeline))
    assert document["win"]["tags"] == ["saas-windows-medium-amd64"]
    assert document["win"]["variables"] == {"GIT_STRATEGY": "none"}
    assert notes.items == [
        "Job 'win' uses the GitLab.com runner tag saas-windows-medium-amd64. Self-managed "
        "GitLab needs its own tag."
    ]
