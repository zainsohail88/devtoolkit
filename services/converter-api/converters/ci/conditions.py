"""Reads simple branch and tag conditions. Each system writes "only on these branches" in its
own way; anything more complex stays a note."""

from __future__ import annotations

import re

from converters.ci.models import Job

LEFTOVER = re.compile(r"\b(and|or)\b|\|\||&&|[(),\s]")


class ConditionReader:
    """Finds branch and tag tests in a condition and checks that nothing else is in it.

    `branch` patterns capture a branch name in group 1. `tag` patterns mean "only tags".
    `neutral` patterns, such as `succeeded()`, are allowed and mean nothing extra.
    """

    def __init__(
        self,
        branch: list[re.Pattern[str]],
        tag: list[re.Pattern[str]],
        neutral: list[re.Pattern[str]],
    ) -> None:
        """A reader from the patterns of one system."""
        self.branch = branch
        self.tag = tag
        self.neutral = neutral

    def read(self, condition: str) -> tuple[list[str], bool] | None:
        """(branches, tags only) when the condition holds only such tests, else None."""
        rest = condition
        branches: list[str] = []
        for pattern in self.branch:
            branches = branches + [match.group(1) for match in pattern.finditer(rest)]
            rest = pattern.sub(" ", rest)
        tags_only = False
        for pattern in self.tag:
            if pattern.search(rest):
                tags_only = True
            rest = pattern.sub(" ", rest)
        for pattern in self.neutral:
            rest = pattern.sub(" ", rest)
        if LEFTOVER.sub("", rest):
            return None
        return branches, tags_only


def apply_condition(job: Job, found: tuple[list[str], bool] | None) -> bool:
    """Set the branch filter of `job` from a read condition. False when it did not read."""
    if found is None:
        return False
    job.branches, job.tags_only = found
    return True


def dropped_condition(job: Job, condition: str) -> str:
    """The note for a job condition that did not convert."""
    return (
        f"Job '{job.title}' has the condition '{condition}', which did not convert. "
        "The job now runs every time: add the condition by hand."
    )
