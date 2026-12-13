"""GitHub Actions: the parser branches and the renderer branches the fixtures do not reach."""

from __future__ import annotations

import pytest
import yaml

from converters.ci.constants import ALWAYS, CACHE, DOWNLOAD, LINUX, MACOS, RUN, WINDOWS
from converters.ci.convert import convert_pipeline
from converters.ci.errors import CiError
from converters.ci.models import Job, Matrix, Pipeline, Service, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.parsers.github import GithubParser, runner_os
from converters.ci.renderers.github import GithubRenderer

EDGES = """\
on:
  push:
    branches: [main]
    paths: [src/**]
  workflow_dispatch:
    inputs:
      level: {}
  release: {}
permissions: read-all
jobs:
  Build:
    runs-on: [self-hosted, linux, gpu]
    container:
      image: node:20
      env:
        CI: "true"
      options: --cpus 2
    services:
      cache:
        image: redis:7
        ports: ["6379:6379"]
        options: --health-cmd "redis-cli ping"
    environment: production
    if: github.event_name == 'push'
    strategy:
      fail-fast: false
      matrix:
        os: [a, b]
        version: ${{ fromJSON('[1]') }}
        include:
          - os: c
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - name: Cache
        uses: actions/cache@v4
        with:
          path: |
            ~/.npm
            ~/.cache
          key: deps-${{ github.event.number }}-${{ hashFiles('a.lock', "b.lock") }}
          restore-keys: deps-
      - uses: actions/download-artifact@v4
        with:
          name: dist
      - name: Odd
        if: github.actor == 'bot'
        run: echo ${{ github.actor }}
        timeout-minutes: 5
      - if: ${{ failure() }}
        run: echo failed
  release:
    uses: ./.github/workflows/release.yml
  matrix-expression:
    runs-on: ${{ matrix.os }}
    strategy:
      matrix: ${{ fromJSON(needs.x.outputs.m) }}
    steps:
      - run: echo hi
  combos:
    runs-on: macos-14
    needs: [Build, release]
    strategy:
      matrix:
        include:
          - node: "18"
            os: linux
    steps:
      - uses: some/action@v1
"""


def parse(text):
    notes = Notes()
    return GithubParser(notes).parse(text), notes.items


def test_parser_reads_every_supported_part_and_notes_the_rest():
    pipeline, notes = parse(EDGES)
    build, matrix_job, combos = pipeline.jobs
    assert pipeline.triggers.push_branches == ["main"] and pipeline.triggers.manual
    assert build.id == "build" and build.name == "Build"
    assert build.runner == LINUX and build.runner_label == "linux,gpu"
    assert build.image == "node:20" and build.env == {"CI": "true"}
    assert build.services == [Service("cache", "redis:7", {}, ["6379:6379"])]
    assert build.matrix == Matrix(axes={"os": ["a", "b"]})
    cache = build.steps[1]
    assert cache.kind == CACHE and cache.paths == ["~/.npm", "~/.cache"]
    assert cache.cache_files == ["a.lock", "b.lock"] and cache.cache_prefix == "deps"
    assert build.steps[2].kind == DOWNLOAD and build.steps[2].artifact == "dist"
    assert build.steps[3].when == "" and build.steps[4].when == "failure"
    assert matrix_job.runner == LINUX and matrix_job.matrix is None
    assert combos.runner == MACOS and combos.needs == ["build"]
    assert combos.matrix == Matrix(combos=[{"node": "18", "os": "linux"}])
    assert combos.steps == []
    expected = [
        "The inputs of workflow_dispatch have no equivalent and were left out.",
        "The trigger 'release' has no equivalent and was left out.",
        "The push filter 'paths' did not convert.",
        "The workflow setting 'permissions' has no equivalent and was left out.",
        "Job 'Build' sets container 'options', which was left out.",
        "The options of service 'cache' were left out.",
        "Job 'Build' has the condition 'github.event_name == 'push'', which did not convert. "
        "The job now runs every time: add the condition by hand.",
        "Job 'Build' sets fail-fast, which was left out.",
        "Matrix axis 'version' of job 'Build' was left out.",
        "The include and exclude entries of the matrix of job 'Build' were left out.",
        "Job 'Build' sets 'environment', which was left out.",
        "Input 'fetch-depth' of actions/checkout@v4 in job 'Build' was left out.",
        "The cache key part '${{ github.event.number }}' was left out.",
        "Input 'restore-keys' of actions/cache@v4 in job 'Build' was left out.",
        "Step 'Odd' of job 'Build' has the condition 'github.actor == 'bot'', which did not "
        "convert. The step now runs every time.",
        "A step of job 'Build' sets 'timeout-minutes', which was left out.",
        "The expression '${{ github.actor }}' was kept as written.",
        "Job 'release' calls the reusable workflow ./.github/workflows/release.yml. It was left "
        "out: copy its jobs in by hand.",
        "Job 'matrix-expression' picks its runner from an expression. It runs on Linux in the "
        "result.",
        "The matrix of job 'matrix-expression' is an expression and was left out.",
        "A step of job 'combos' uses the action some/action@v1, which has no equivalent. It was "
        "left out: add the same work by hand.",
    ]
    assert notes == expected


def test_on_as_a_list_and_tag_conditions():
    text = """\
on: [push, pull_request]
jobs:
  publish:
    runs-on: windows-latest
    if: ${{ startsWith(github.ref, 'refs/tags/') }}
    steps:
      - run: echo ok
"""
    pipeline, notes = parse(text)
    assert pipeline.triggers.push and pipeline.triggers.pull_request
    assert pipeline.jobs[0].tags_only and pipeline.jobs[0].runner == WINDOWS
    assert notes == []
    out = convert_pipeline(text, "github", "gitlab")["files"][0]["content"]
    assert yaml.safe_load(out)["publish"]["rules"] == [{"if": "$CI_COMMIT_TAG"}]


def test_runner_os():
    assert runner_os("windows-2022") == WINDOWS
    assert runner_os("macos-latest") == MACOS
    assert runner_os("ubuntu-24.04") == LINUX
    assert runner_os("gpu") == ""


@pytest.mark.parametrize("text", ["on: push\n", "on: push\njobs: {}\n", "- a\n"])
def test_parser_rejects_files_without_jobs(text):
    with pytest.raises(CiError) as caught:
        GithubParser(Notes()).parse(text)
    assert caught.value.message in (
        "A GitHub Actions workflow needs a jobs mapping with at least one job.",
        "A GitHub Actions config must be a YAML mapping.",
    )


def test_renderer_writes_combos_empty_jobs_tags_and_ports():
    job = Job(id="build", tags_only=True, matrix=Matrix(combos=[{"os": "a"}]))
    job.services = [Service("db", "postgres", {"A": "1"}, ["5432:5432"])]
    other = Job(
        id="label", runner_label="gpu,big", steps=[Step(kind=RUN, command="x", when=ALWAYS)]
    )
    pipeline = Pipeline(triggers=Triggers(push=False), jobs=[job, other])
    notes = Notes()
    document = yaml.safe_load(GithubRenderer(notes).render(pipeline))
    assert document["on"] == {"workflow_dispatch": {}}
    body = document["jobs"]["build"]
    assert body["if"] == "startsWith(github.ref, 'refs/tags/')"
    assert body["strategy"] == {"matrix": {"include": [{"os": "a"}]}}
    assert body["services"]["db"] == {
        "image": "postgres",
        "env": {"A": "1"},
        "ports": ["5432:5432"],
    }
    assert body["steps"] == [{"run": "true"}]
    assert document["jobs"]["label"]["runs-on"] == ["self-hosted", "gpu", "big"]
    assert document["jobs"]["label"]["steps"] == [{"if": "always()", "run": "x"}]
    assert notes.items == [
        "Job 'label' runs on a self-hosted runner with the labels gpu,big. Check that a runner "
        "has them."
    ]
