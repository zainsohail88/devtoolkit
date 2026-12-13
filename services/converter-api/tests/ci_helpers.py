"""Helpers shared by the CI converter tests."""

from __future__ import annotations

from converters.ci.models import Step


def with_shell(step: Step, shell: str) -> Step:
    """`step` set to run in `shell`."""
    step.shell = shell
    return step
