"""The CI converter page, with the fake converter-api from conftest.py."""

from __future__ import annotations

import pytest

from examples import CI_EXAMPLES, EXAMPLE_GITHUB_ACTIONS
from settings import MAX_INPUT_CHARS

FRAGMENT = {"X-Requested-With": "fetch"}
WORKFLOW = "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make\n"
FILE = {"path": ".gitlab-ci.yml", "content": "test:\n  script:\n    - make\n"}


def ok_ci(fake_api, notes=()):
    fake_api.body = {
        "success": True,
        "source": "github",
        "target": "gitlab",
        "files": [FILE],
        "notes": list(notes),
    }


def test_form_renders_empty_state_selects_and_examples(client):
    html = client.get("/ci-converter").text
    assert "<h1" in html and ">CI converter</h1>" in html
    assert 'name="config"' in html and "data-empty" in html
    assert '<option value="github" selected>GitHub Actions</option>' in html
    assert '<option value="gitlab" selected>GitLab CI</option>' in html
    for key in CI_EXAMPLES:
        assert f'href="/ci-converter?example={key}"' in html
    assert 'href="/ci-converter" class="nav-link" aria-current="page"' in html


def test_nav_and_index_card(client):
    html = client.get("/").text
    assert 'href="/ci-converter" class="card' in html
    assert 'href="/ci-converter" class="nav-link">' in html


@pytest.mark.parametrize(
    ("example", "source", "target", "marker"),
    [
        ("github", "github", "gitlab", "actions/setup-node@v4"),
        ("jenkins", "jenkins", "github", "parallel {"),
        ("azure", "azure", "github", "UsePythonVersion@0"),
        ("nope", "github", "gitlab", "actions/checkout@v4"),
    ],
)
def test_examples_fill_the_form(client, example, source, target, marker):
    html = client.get(f"/ci-converter?example={example}").text
    assert marker in html
    assert f'<option value="{source}" selected>' in html
    assert f'<option value="{target}" selected>' in html


def test_convert_renders_the_file_and_notes(client, fake_api):
    ok_ci(fake_api, notes=["Add these secrets to the repository settings: TOKEN."])
    response = client.post(
        "/ci-converter", data={"config": WORKFLOW, "source": "github", "target": "gitlab"}
    )
    assert response.status_code == 200
    assert fake_api.requests == [
        ("/convert/ci", {"source": "github", "target": "gitlab", "config": WORKFLOW})
    ]
    html = response.text
    assert "<html" in html and 'data-file-panel="0"' in html
    assert ".gitlab-ci.yml" in html and "script:" in html
    assert "Review before you commit (1)" in html and "TOKEN." in html


def test_convert_fragment_without_notes(client, fake_api):
    ok_ci(fake_api)
    response = client.post(
        "/ci-converter",
        data={"config": WORKFLOW, "source": "github", "target": "jenkins"},
        headers=FRAGMENT,
    )
    assert response.status_code == 200
    assert "<html" not in response.text and "Review before" not in response.text


def test_convert_from_upload(client, fake_api):
    ok_ci(fake_api)
    response = client.post(
        "/ci-converter",
        data={"config": "", "source": "jenkins", "target": "azure"},
        files={"config_file": ("Jenkinsfile", b"pipeline {}", "text/plain")},
    )
    assert response.status_code == 200
    assert fake_api.requests[0][1]["config"] == "pipeline {}"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"config": " "}, "Paste a pipeline config"),
        ({"config": "a" * (MAX_INPUT_CHARS + 1)}, "The limit is 100,000"),
        ({"config": WORKFLOW, "source": "travis"}, "Choose a source and a target"),
        ({"config": WORKFLOW, "target": "bamboo"}, "Choose a source and a target"),
        ({"config": WORKFLOW, "source": "azure", "target": "azure"}, "differs from the source"),
    ],
)
def test_input_rejected_before_calling_api(client, fake_api, data, message):
    response = client.post("/ci-converter", data=data)
    assert response.status_code == 400
    assert message in response.text
    assert fake_api.requests == []


def test_rejected_by_api_with_position(client, fake_api):
    fake_api.status = 400
    fake_api.body = {"success": False, "error": "The YAML is invalid: bad.", "line": 3, "column": 2}
    response = client.post("/ci-converter", data={"config": WORKFLOW}, headers=FRAGMENT)
    assert response.status_code == 400
    assert 'data-error-line="3"' in response.text and "The YAML is invalid" in response.text


def test_unexpected_answer_and_outage(client, fake_api):
    fake_api.status = 422
    fake_api.body = {"detail": []}
    response = client.post("/ci-converter", data={"config": WORKFLOW})
    assert response.status_code == 400
    assert "Something went wrong while" in response.text
    fake_api.status = 503
    response = client.post("/ci-converter", data={"config": WORKFLOW})
    assert response.status_code == 502
    assert "unavailable right now" in response.text


def test_output_is_escaped(client, fake_api):
    ok_ci(fake_api, notes=["<script>alert(1)</script>"])
    html = client.post("/ci-converter", data={"config": EXAMPLE_GITHUB_ACTIONS}).text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
