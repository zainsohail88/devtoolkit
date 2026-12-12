"""Every source and target pair converts the realistic fixtures, and every output reads back."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
import yaml

from converters.ci.constants import FILE_NAMES, JENKINS, SYSTEMS
from converters.ci.convert import PARSERS, RENDERERS, convert_pipeline, normalize
from converters.ci.errors import CiError
from converters.ci.groovy import GroovyParser
from converters.ci.notes import Notes

FIXTURES = Path(__file__).parent / "fixtures" / "ci"
FILES = {
    "github": "github.yml",
    "gitlab": "gitlab.yml",
    "circleci": "circleci.yml",
    "jenkins": "Jenkinsfile",
    "azure": "azure.yml",
}
PAIRS = [(source, target) for source in SYSTEMS for target in SYSTEMS]


def fixture(system):
    return (FIXTURES / FILES[system]).read_text()


def model(system, text):
    pipeline = PARSERS[system](Notes()).parse(text)
    normalize(pipeline)
    return pipeline


@pytest.mark.parametrize(("source", "target"), PAIRS)
def test_every_pair(source, target):
    if source == target:
        with pytest.raises(CiError, match="Pick another target"):
            convert_pipeline(fixture(source), source, target)
        return
    result = convert_pipeline(fixture(source), source, target)
    assert result["source"] == source and result["target"] == target
    [file] = result["files"]
    assert file["path"] == FILE_NAMES[target]
    content = file["content"]
    if target == JENKINS:
        assert GroovyParser(content).parse()[0].name == "pipeline"
    else:
        assert isinstance(yaml.safe_load(content), dict)
    back = convert_pipeline(content, target, source)
    assert len(model(source, back["files"][0]["content"]).jobs) == len(
        model(source, fixture(source)).jobs
    )
    for note in result["notes"]:
        assert "\u2014" not in note and ", and " not in note and ", or " not in note


@pytest.mark.parametrize("system", SYSTEMS)
def test_round_trip_keeps_the_model(system):
    """Rendering a parsed pipeline in its own system and parsing it again changes nothing,
    apart from GitLab merging consecutive scripts into one step."""
    first = model(system, fixture(system))
    again = model(system, RENDERERS[system](Notes()).render(model(system, fixture(system))))
    if system == "gitlab":
        for job in (first, again):
            for item in job.jobs:
                merged = []
                for step in item.steps:
                    if merged and step.kind == merged[-1].kind == "run" and not step.when:
                        merged[-1].command += "\n" + step.command
                    else:
                        merged.append(step)
                item.steps = merged
    assert dataclasses.asdict(first) == dataclasses.asdict(again)
