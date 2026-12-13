"""The examples of the CloudFormation and CI pages convert cleanly with the real converters.

converter-api sits next to web in the repository; pyproject.toml puts it on the path."""

from __future__ import annotations

import pytest
from converters.cfn.pipeline import convert_template
from converters.ci.convert import convert_pipeline

from examples import CI_EXAMPLES, EXAMPLES
from settings import CI_DEFAULT_TARGETS


@pytest.mark.parametrize(("name", "text"), list(EXAMPLES.items()))
def test_examples_are_valid_templates(name, text):
    result = convert_template(text, stack_name="demo")
    assert result["source"] == name
    assert result["summary"]["unsupported"] == 0
    assert not [n for n in result["notes"] if "left out" in n]


@pytest.mark.parametrize(("source", "text"), list(CI_EXAMPLES.items()))
def test_ci_examples_convert_to_every_other_system(source, text):
    for target in CI_DEFAULT_TARGETS:
        if target == source:
            continue
        result = convert_pipeline(text, source, target)
        assert result["files"][0]["content"]
        assert not [note for note in result["notes"] if "has no equivalent" in note]
