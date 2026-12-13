"""Shared ways to fit model steps into targets that lack a matching step."""

from __future__ import annotations

from converters.ci.constants import MATRIX, SETUP, SETUP_TOOLS, TOKEN
from converters.ci.models import Job, Step
from converters.ci.notes import Notes
from converters.ci.tokens import readable


def setup_image(step: Step) -> str:
    """The official image that holds the tool of a setup step: node 20.x -> node:20."""
    version = step.version.removesuffix(".x") or "latest"
    return f"{SETUP_TOOLS[step.tool][4]}:{version}"


def setup_as_image(job: Job, notes: Notes) -> list[Step]:
    """The steps of `job` without setup steps, for targets that pick tools by image.

    The first setup step sets the job image when the job has none. Every other setup step
    is left out with a note.
    """
    kept: list[Step] = []
    for step in job.steps:
        if step.kind != SETUP:
            kept.append(step)
            continue
        wanted = f"{step.tool} {readable(step.version)}".strip()
        if not job.image:
            whole_versions(job, step.version)
            job.image = setup_image(step)
            notes.add(
                f"Job '{job.title}' runs in the image {readable(job.image)} in place of the "
                f"step that sets up {wanted}."
            )
        else:
            notes.add(
                f"Job '{job.title}' already runs in the image {readable(job.image)}, so the step "
                f"that sets up {wanted} was left out. Check that the image has it."
            )
    return kept


def first_line(command: str) -> str:
    """The first line of a command, for notes, with references written as text."""
    return readable(command.strip().splitlines()[0]) if command.strip() else ""


def whole_versions(job: Job, version: str) -> None:
    """Drop the `.x` of matrix values used as an image tag: `20.x` is no tag, `20` is."""
    found = TOKEN.fullmatch(version)
    if job.matrix is None or found is None or found.group(1) != MATRIX:
        return
    name = found.group(2)
    if name in job.matrix.axes:
        job.matrix.axes[name] = [value.removesuffix(".x") for value in job.matrix.axes[name]]
    for combo in job.matrix.combos:
        if name in combo:
            combo[name] = combo[name].removesuffix(".x")
