"""Converts a pipeline config between two CI systems through the shared model: the parser of
the source fills a Pipeline, the renderer of the target writes it."""

from __future__ import annotations

import textwrap
from typing import Any

from converters.ci.adapt import first_line
from converters.ci.constants import (
    AZURE,
    CIRCLECI,
    FILE_NAMES,
    GITHUB,
    GITLAB,
    JENKINS,
    LABELS,
    MOVES_FINAL_STEPS,
    SYSTEMS,
    WHEN_TEXT,
)
from converters.ci.errors import CiError
from converters.ci.graph import levels
from converters.ci.models import Pipeline
from converters.ci.notes import Notes
from converters.ci.parsers.azure import AzureParser
from converters.ci.parsers.circleci import CircleciParser
from converters.ci.parsers.github import GithubParser
from converters.ci.parsers.gitlab import GitlabParser
from converters.ci.parsers.jenkins import JenkinsParser
from converters.ci.renderers.azure import AzureRenderer
from converters.ci.renderers.circleci import CircleciRenderer
from converters.ci.renderers.github import GithubRenderer
from converters.ci.renderers.gitlab import GitlabRenderer
from converters.ci.renderers.jenkins import JenkinsRenderer

PARSERS = {
    GITHUB: GithubParser,
    GITLAB: GitlabParser,
    CIRCLECI: CircleciParser,
    JENKINS: JenkinsParser,
    AZURE: AzureParser,
}
RENDERERS = {
    GITHUB: GithubRenderer,
    GITLAB: GitlabRenderer,
    CIRCLECI: CircleciRenderer,
    JENKINS: JenkinsRenderer,
    AZURE: AzureRenderer,
}


def normalize(pipeline: Pipeline) -> None:
    """Commands without the indentation and blank edges their source format added."""
    for job in pipeline.jobs:
        for step in job.steps:
            step.command = textwrap.dedent(step.command).strip()


def note_moved_steps(pipeline: Pipeline, target: str, notes: Notes) -> None:
    """Note each always or failure step that comes before other steps, for a target that runs
    those steps after the rest of the job."""
    if target not in MOVES_FINAL_STEPS:
        return
    for job in pipeline.jobs:
        for index, step in enumerate(job.steps):
            later = job.steps[index + 1 :]
            if step.when and any(not other.when for other in later):
                notes.add(
                    f"Job '{job.title}' runs '{first_line(step.command) or step.kind}' "
                    f"{WHEN_TEXT[step.when]} before other steps. {LABELS[target]} runs it after "
                    "them: check the order."
                )


def convert_pipeline(source_text: str, source: str, target: str) -> dict[str, Any]:
    """Convert `source_text`, a config of the system `source`, to the system `target`.

    Returns {"source", "target", "files": [{"path", "content"}], "notes"}. Raises CiError for
    input it cannot read and for a source that equals the target.
    """
    for system in (source, target):
        if system not in SYSTEMS:
            raise CiError(f"The CI system '{system}' is unknown. Use one of: {', '.join(SYSTEMS)}.")
    if source == target:
        raise CiError(f"The source and target are both {LABELS[source]}. Pick another target.")
    notes = Notes()
    pipeline = PARSERS[source](notes).parse(source_text)
    if not pipeline.jobs:
        raise CiError(f"The {LABELS[source]} config has no job that converts.")
    levels(pipeline.jobs)
    normalize(pipeline)
    note_moved_steps(pipeline, target, notes)
    content = RENDERERS[target](notes).render(pipeline)
    return {
        "source": source,
        "target": target,
        "files": [{"path": FILE_NAMES[target], "content": content}],
        "notes": notes.items,
    }
