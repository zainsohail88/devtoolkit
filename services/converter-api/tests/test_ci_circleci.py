"""CircleCI: the parser branches and the renderer branches the fixtures do not reach."""

from __future__ import annotations

import pytest
import yaml

from converters.ci.constants import CACHE, CHECKOUT, MACOS, RUN, UPLOAD, WINDOWS
from converters.ci.errors import CiError
from converters.ci.models import Job, Matrix, Pipeline, Service, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.parsers.circleci import CircleciParser
from converters.ci.renderers.circleci import CircleciRenderer
from converters.ci.tokens import token
from tests.ci_helpers import with_shell

EDGES = """\
version: 2.1
parameters:
  deploy: {type: boolean, default: false}
executors:
  win: {machine: true}
commands:
  greet:
    steps: [{run: echo hi}]
jobs:
  build:
    docker:
      - image: cimg/go:1.22
        auth: {username: u, password: p}
    resource_class: large
    parallelism: 2
    parameters:
      go: {type: string}
    steps:
      - checkout: {path: src}
      - restore_cache:
          keys:
            - go-{{ .Branch }}-{{ checksum "go.sum" }}
            - go-
      - run:
          command: make bin/<< parameters.go >> && echo << pipeline.git.branch >> << pipeline.id >>
          background: true
      - save_cache:
          key: go-{{ .Branch }}-{{ checksum "go.sum" }}
          paths: [~/go/pkg]
      - save_cache:
          key: other
          paths: [x]
      - greet
      - persist_to_workspace: {root: ., paths: [bin]}
  mac:
    macos: {xcode: 15.4.0}
    steps: [{run: xcodebuild}]
  remote:
    executor: {name: win}
    steps: [{run: echo remote}]
  unknown:
    executor: win/default
    steps: [{run: echo windows}]
  tagged:
    machine: true
    steps: [{run: echo tag}]
  odd:
    machine: true
    steps: [{run: echo odd}]
  orphan:
    machine: true
    steps: [{run: echo never}]
workflows:
  version: 2
  main:
    triggers:
      - schedule:
          cron: "0 1 * * *"
          filters: {branches: {only: [main]}}
    jobs:
      - build:
          name: build-go
          context: [secrets]
          matrix:
            alias: builds
            parameters:
              go: ["1.21", "1.22"]
      - mac
      - remote
      - unknown
      - tagged:
          filters:
            branches: {ignore: /.*/}
            tags: {only: /^v.*/}
      - odd:
          filters:
            branches: {only: /release-.*/}
  nightly:
    jobs: [build]
"""


def parse(text):
    notes = Notes()
    return CircleciParser(notes).parse(text), notes.items


def test_parser_reads_every_supported_part_and_notes_the_rest():
    pipeline, notes = parse(EDGES)
    assert pipeline.triggers.schedules == ["0 1 * * *"] and not pipeline.triggers.push
    build, mac, remote, unknown, tagged, odd = pipeline.jobs
    assert build.matrix == Matrix(axes={"go": ["1.21", "1.22"]})
    assert [step.kind for step in build.steps] == [CHECKOUT, CACHE, RUN, CACHE]
    assert build.steps[1].cache_prefix == "go" and build.steps[1].cache_files == ["go.sum"]
    assert build.steps[1].paths == ["~/go/pkg"]
    assert build.steps[2].command == (
        f"make bin/{token('matrix', 'go')} && echo {token('builtin', 'branch')} << pipeline.id >>"
    )
    assert build.steps[3].cache_prefix == "other" and build.steps[3].paths == ["x"]
    assert mac.runner == MACOS and remote.runner == "linux" and unknown.runner == "linux"
    assert tagged.tags_only and odd.branches == []
    assert notes == [
        "The pipeline parameters were left out.",
        "Only the workflow 'main' converted. 'nightly' was left out.",
        "The workflow name 'build-go' of job 'build' was left out.",
        "Job 'orphan' is in no workflow, so it never runs. It was left out.",
        "The matrix setting 'alias' was left out.",
        "The registry login of job 'build' was left out.",
        "The resource class of job 'build' was left out.",
        "The workflow setting 'context' of job 'build' was left out.",
        "Job 'build' sets 'resource_class', which was left out.",
        "Job 'build' sets 'parallelism', which was left out.",
        "Template parts of the cache key 'go-{{ .Branch }}-{{ checksum \"go.sum\" }}' were "
        "left out.",
        "The fallback cache keys of job 'build' were left out.",
        "The parameter '<< pipeline.id >>' was kept as written.",
        "A run step of job 'build' sets 'background', which was left out.",
        "Step 'greet' of job 'build' is a reusable command without an equivalent. It was left "
        "out: add the same work by hand.",
        "Step 'persist_to_workspace' of job 'build' is an orb or a CircleCI step without an "
        "equivalent. It was left out: add the same work by hand.",
        "Job 'unknown' uses the executor win/default, which did not convert. It runs on Linux "
        "in the result.",
        "The filters of job 'odd' did not convert. The job now runs every time.",
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("version: 2.1\n", "A CircleCI config needs a jobs mapping with at least one job."),
        (
            "jobs:\n  test:\n    steps: [checkout]\n",
            "A CircleCI config needs a workflow, or a job called build.",
        ),
        (
            "jobs:\n  a:\n    steps: [checkout]\nworkflows:\n  w:\n    jobs: [b]\n",
            "The workflow runs the job 'b', which is not defined.",
        ),
    ],
)
def test_parser_errors(text, message):
    with pytest.raises(CiError) as caught:
        CircleciParser(Notes()).parse(text)
    assert caught.value.message == message


def test_config_without_workflows_runs_the_build_job():
    pipeline, notes = parse(
        "version: 2\njobs:\n  build:\n    docker: [{image: alpine}]\n    steps: [checkout]\n"
    )
    assert [job.id for job in pipeline.jobs] == ["build"] and notes == []


def test_renderer_branches():
    tags = Job(id="tags", tags_only=True, runner=WINDOWS, timeout_minutes=5, allow_failure=True)
    tags.services = [Service("db", "postgres", {"PASSWORD": "x"})]
    tags.matrix = Matrix(combos=[{"a": "1", "b": "x"}, {"a": "2", "b": "y"}])
    tags.steps = [
        Step(kind=UPLOAD, paths=["a", "b"], when="always"),
        with_shell(Step(kind=RUN, command="run", env={"TOKEN": token("secret", "TOKEN")}), "pwsh"),
    ]
    mac = Job(id="mac", runner=MACOS, steps=[Step(kind=RUN, command="x")])
    pipeline = Pipeline(triggers=Triggers(push_tags=["v*"]), jobs=[tags, mac])
    notes = Notes()
    document = yaml.safe_load(CircleciRenderer(notes).render(pipeline))
    entries = document["workflows"]["ci"]["jobs"]
    assert entries[0]["tags"]["filters"] == {
        "tags": {"only": "/.*/"},
        "branches": {"ignore": "/.*/"},
    }
    assert entries[0]["tags"]["matrix"]["exclude"] == [{"a": "1", "b": "y"}, {"a": "2", "b": "x"}]
    assert entries[1]["mac"]["filters"] == {
        "tags": {"only": ["/^v.*$/"]},
        "branches": {"ignore": "/.*/"},
    }
    body = document["jobs"]["tags"]
    assert body["docker"][0] == {"image": "cimg/base:current"}
    assert body["steps"][2] == {"run": {"command": "run", "shell": "pwsh"}}
    assert document["jobs"]["mac"]["macos"] == {"xcode": "16.0.0"}
    assert notes.items == [
        "Job 'tags' ran on Windows. CircleCI needs the windows orb for that, so it runs on "
        "Linux in the result.",
        "Job 'tags' runs in cimg/base:current so it can have services.",
        "CircleCI runs the services of job 'tags' (db) on localhost, not under their service "
        "names. Update host names in the commands.",
        "CircleCI has no job timeout: the timeout of job 'tags' was left out.",
        "Job 'tags' may fail in the source. CircleCI has no such setting, so a failure now "
        "fails the workflow.",
        "CircleCI stores artifacts of job 'tags' only when the steps before succeed.",
        "Job 'tags' runs 'run' with pwsh. Check that the executor has it.",
        "Job 'mac' runs on macOS with Xcode 16.0.0. Pick the Xcode version you need.",
        "Add these environment variables to a CircleCI context or the project settings: TOKEN.",
    ]
