"""Fixes from the code review: one Jenkins post section, unique matrix stage names and notes
for steps that move, cancelled runs, undefined variables and failure-only jobs."""

from __future__ import annotations

from converters.ci.convert import convert_pipeline

WORKFLOW = """
on: push
jobs:
  test:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        node: [20, 22]
    steps:
      - run: start-db
        if: always()
      - run: npm test
        env:
          B: '2'
      - run: echo failed
        if: failure()
"""


def convert(source: str, target: str, text: str) -> tuple[str, list[str]]:
    """The converted file and the notes."""
    result = convert_pipeline(text, source, target)
    return result["files"][0]["content"], result["notes"]


def test_jenkins_stage_has_one_post_section_with_both_blocks():
    content, _ = convert("github", "jenkins", WORKFLOW)
    assert content.count("post {") == 1
    assert content.index("always {") < content.index("failure {")


def test_jenkins_matrix_inner_stage_has_its_own_name():
    content, _ = convert("github", "jenkins", WORKFLOW)
    assert "stage('test') {" in content
    assert "stage('test cell') {" in content


def test_jenkins_round_trip_keeps_the_matrix_job():
    content, _ = convert("github", "jenkins", WORKFLOW)
    back, _ = convert("jenkins", "github", content)
    assert "matrix:" in back


def test_early_always_step_is_noted_for_targets_that_move_it():
    for target, label in (("gitlab", "GitLab CI"), ("jenkins", "Jenkins")):
        _, notes = convert("github", target, WORKFLOW)
        expected = (
            f"Job 'test' runs 'start-db' always before other steps. {label} runs it after "
            "them: check the order."
        )
        assert expected in notes


def test_trailing_steps_and_order_keeping_targets_get_no_move_note():
    for target in ("azure", "circleci", "gitlab"):
        early = "      - run: start-db\n        if: always()\n"
        text = WORKFLOW.replace(early, "") if target == "gitlab" else WORKFLOW
        _, notes = convert("github", target, text)
        assert not [note for note in notes if "before other steps" in note]


def test_succeeded_or_failed_notes_the_cancel_difference():
    text = "steps:\n  - script: echo hi\n    displayName: Say\n    condition: succeededOrFailed()\n"
    content, notes = convert("azure", "github", text)
    assert "if: always()" in content
    assert any("succeededOrFailed()" in note and "cancelled" in note for note in notes)


def test_undefined_variables_are_listed_for_github():
    _, notes = convert("azure", "github", "steps:\n  - script: echo $(myVar)\n")
    assert any("vars" in note and "myVar" in note for note in notes)


def test_step_env_counts_as_defined_for_github():
    text = (
        "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - run: echo ${{ env.B }}\n        env:\n          B: x\n"
    )
    content, notes = convert("github", "gitlab", text)
    back, notes = convert("gitlab", "github", content)
    assert "vars." not in back
    assert not [note for note in notes if "does not set" in note]


def test_gitlab_on_failure_job_is_noted_as_now_running_on_success():
    text = (
        "build:\n  script: [make]\n"
        "rollback:\n  stage: deploy\n  script: [./rollback.sh]\n  when: on_failure\n"
    )
    _, notes = convert("gitlab", "github", text)
    assert any("when: on_failure" in note and "runs when they succeed" in note for note in notes)
