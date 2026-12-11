"""The POST /convert/ci endpoint."""

from __future__ import annotations

import logging

import pytest
import yaml
from fastapi.testclient import TestClient

import main
from converters.ci.constants import MAX_CONFIG_CHARS
from main import app

client = TestClient(app)

WORKFLOW = """\
on: push
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: make test
"""


def test_convert_ci():
    response = client.post(
        "/convert/ci", json={"source": "github", "target": "gitlab", "config": WORKFLOW}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True and body["source"] == "github" and body["target"] == "gitlab"
    [file] = body["files"]
    assert file["path"] == ".gitlab-ci.yml"
    assert yaml.safe_load(file["content"])["test"]["script"] == ["make test"]
    assert body["notes"] == [
        "Job 'test' has no image, so GitLab CI uses the default image of the runner. Set one if "
        "the job needs tools the runner image lacks."
    ]


def test_convert_ci_errors_have_a_position():
    response = client.post(
        "/convert/ci", json={"source": "gitlab", "target": "azure", "config": "a: [1\n"}
    )
    assert response.status_code == 400
    body = response.json()
    assert body["success"] is False and body["error"].startswith("The YAML is invalid")
    assert body["line"] == 2


def test_convert_ci_rejects_the_same_system():
    response = client.post(
        "/convert/ci", json={"source": "jenkins", "target": "jenkins", "config": "pipeline {}"}
    )
    assert response.status_code == 400
    assert response.json() == {
        "success": False,
        "error": "The source and target are both Jenkins. Pick another target.",
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"source": "travis", "target": "github", "config": WORKFLOW},
        {"source": "github", "target": "gitlab"},
        {"source": "github", "target": "gitlab", "config": "x" * (MAX_CONFIG_CHARS + 1)},
    ],
)
def test_convert_ci_validation(payload):
    assert client.post("/convert/ci", json=payload).status_code == 422


def broken(config, source, target):
    """A converter that fails on a shape it does not expect."""
    raise KeyError("boom")


def test_convert_ci_unexpected_shape_is_a_400(monkeypatch, caplog):
    monkeypatch.setattr(main, "convert_pipeline", broken)
    with caplog.at_level(logging.ERROR, logger="converter-api"):
        response = client.post(
            "/convert/ci", json={"source": "github", "target": "gitlab", "config": WORKFLOW}
        )
    assert response.status_code == 400
    assert response.json()["error"].startswith("The converter failed on an unexpected structure")
    assert "unexpected config shape" in caplog.text
