"""Shared parts of the CI converter: values, YAML reading, job order, setup steps and the
entry point."""

from __future__ import annotations

import pytest
import yaml

from converters.ci.adapt import setup_as_image
from converters.ci.constants import CHECKOUT, RUN, SETUP
from converters.ci.convert import convert_pipeline
from converters.ci.errors import CiError
from converters.ci.graph import levels
from converters.ci.models import Job, Matrix, Pipeline, Step, Triggers
from converters.ci.notes import Notes
from converters.ci.renderers.circleci import CircleciRenderer
from converters.ci.renderers.gitlab import GitlabRenderer
from converters.ci.renderers.jenkins import JenkinsRenderer
from converters.ci.tokens import token
from converters.ci.values import glob_to_regex, slug, unique
from converters.ci.yaml_io import load_config


def test_slug_and_unique():
    assert slug("Build App") == "build-app"
    assert slug("!!!") == "job"
    assert slug("1st") == "job-1st"
    taken = {"a"}
    assert unique("a", taken) == "a-2" and unique("a", taken) == "a-3"


def test_glob_to_regex_escapes_regex_characters():
    assert glob_to_regex("v1.*") == "/^v1\\..*$/"


@pytest.mark.parametrize(
    ("text", "message", "line"),
    [
        ("a: [1\n", "The YAML is invalid", 2),
        ("[" * 101 + "]" * 101, "nested more than 100 levels", None),
        ("- a\n", "A GitLab CI config must be a YAML mapping.", None),
    ],
)
def test_load_config_errors(text, message, line):
    with pytest.raises(CiError) as caught:
        load_config(text, "GitLab CI")
    assert message in caught.value.message and caught.value.line == line


def test_cycles_are_rejected():
    with pytest.raises(CiError, match="need each other in a cycle: a, b"):
        levels([Job(id="a", needs=["b"]), Job(id="b", needs=["a"])])


def test_setup_steps_with_an_image_and_matrix_versions():
    job = Job(id="j", image="custom", steps=[Step(kind=SETUP, tool="node", version="20")])
    notes = Notes()
    assert setup_as_image(job, notes) == []
    assert notes.items == [
        "Job 'j' already runs in the image custom, so the step that sets up node 20 was left "
        "out. Check that the image has it."
    ]
    combos = Job(id="c", matrix=Matrix(combos=[{"v": "18.x"}, {"o": "1"}]))
    combos.steps = [Step(kind=SETUP, tool="python", version=token("matrix", "v"))]
    setup_as_image(combos, Notes())
    assert combos.matrix.combos == [{"v": "18"}, {"o": "1"}]
    assert combos.image == token("matrix", "v").join(["python:", ""])


@pytest.mark.parametrize(
    ("source", "target", "message"),
    [
        ("github", "bamboo", "The CI system 'bamboo' is unknown"),
        ("travis", "github", "The CI system 'travis' is unknown"),
        ("gitlab", "gitlab", "The source and target are both GitLab CI. Pick another target."),
    ],
)
def test_convert_rejects_bad_systems(source, target, message):
    with pytest.raises(CiError, match=message):
        convert_pipeline("a: 1\n", source, target)


def test_convert_rejects_configs_without_convertible_jobs():
    text = "on: push\njobs:\n  call:\n    uses: org/repo/.github/workflows/x.yml@v1\n"
    with pytest.raises(CiError, match="The GitHub Actions config has no job that converts."):
        convert_pipeline(text, "github", "gitlab")


def test_renderers_for_labels_and_runs_without_pushes():
    job = Job(id="a", runner_label="gpu", steps=[Step(kind=RUN, command="x")])
    pipeline = Pipeline(triggers=Triggers(push=False), jobs=[job])
    notes = Notes()
    circle = yaml.safe_load(CircleciRenderer(notes).render(pipeline))
    assert circle["jobs"]["a"]["machine"] is True and circle["jobs"]["a"]["resource_class"] == "gpu"
    gitlab = yaml.safe_load(GitlabRenderer(notes).render(pipeline))
    assert gitlab["a"]["tags"] == ["gpu"]
    jenkins = JenkinsRenderer(notes).render(pipeline)
    assert "skipDefaultCheckout()" in jenkins
    assert notes.items == [
        "The source pipeline does not run on pushes. CircleCI builds every push unless the "
        "project settings say otherwise.",
        "Job 'a' runs on the self-hosted resource class gpu. Check that it exists.",
        "Job 'a' runs on runners with the tags gpu. Check that your runners have them.",
        "Jenkins picks the branches, tags and pull requests to build in the job configuration. "
        "Set them there.",
        "Job 'a' runs on agents with the label gpu. Check the label.",
    ]
    assert CHECKOUT not in [step.kind for step in job.steps]


def test_jenkins_stage_without_any_agent():
    text = "pipeline {\n  stages { stage('a') { steps { sh 'x' } } }\n}\n"
    result = convert_pipeline(text, "jenkins", "github")
    assert yaml.safe_load(result["files"][0]["content"])["jobs"]["a"]["runs-on"] == "ubuntu-latest"
