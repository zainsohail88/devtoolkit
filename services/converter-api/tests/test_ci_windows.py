"""Windows shells: references in the form each shell reads, and notes without raw tokens."""

from __future__ import annotations

import pytest

from converters.ci.convert import convert_pipeline

WINDOWS_WORKFLOW = """
on: push
env:
  FOO: bar
jobs:
  build:
    runs-on: windows-latest
    steps:
      - run: echo ${{ env.FOO }} ${{ secrets.TOKEN }} ${{ github.sha }}
      - run: echo ${{ env.FOO }}
        shell: cmd
      - run: dir
        working-directory: src
      - run: echo failed
        if: failure()
"""


def convert(target: str) -> tuple[str, list[str]]:
    """The converted file and the notes of the Windows workflow."""
    result = convert_pipeline(WINDOWS_WORKFLOW, "github", target)
    return result["files"][0]["content"], result["notes"]


def test_jenkins_windows_steps_read_references_the_powershell_and_cmd_way():
    content, notes = convert("jenkins")
    assert "pwsh 'echo $env:FOO $env:TOKEN $env:GIT_COMMIT'" in content
    assert "bat 'echo %FOO%'" in content
    assert not [line for line in content.splitlines() if line.strip().startswith("sh ")]
    assert any("became pwsh steps" in note for note in notes)


def test_gitlab_windows_runner_reads_references_the_powershell_way():
    content, _ = convert("gitlab")
    assert "echo $env:FOO $env:TOKEN $env:CI_COMMIT_SHA" in content
    assert 'cd "$env:CI_PROJECT_DIR"' in content
    assert 'if ($env:CI_JOB_STATUS -eq "failed") {' in content
    assert "$CI_JOB_STATUS" not in content.replace("$env:CI_JOB_STATUS", "")


@pytest.mark.parametrize("target", ["gitlab", "circleci", "jenkins", "azure"])
def test_notes_show_references_as_text(target):
    _, notes = convert(target)
    assert not [note for note in notes if "⟦" in note or "⟧" in note]
