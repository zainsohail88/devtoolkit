"""Job order: the levels of the dependency graph, used where a target has stages."""

from __future__ import annotations

from converters.ci.errors import CiError
from converters.ci.models import Job, Pipeline


def levels(jobs: list[Job]) -> list[list[Job]]:
    """The jobs in levels: each level needs only jobs of earlier levels.

    Raises CiError when jobs need each other in a cycle.
    """
    known = {job.id for job in jobs}
    done: set[str] = set()
    remaining = list(jobs)
    result: list[list[Job]] = []
    while remaining:
        ready = [job for job in remaining if all(n in done or n not in known for n in job.needs)]
        if not ready:
            names = ", ".join(job.id for job in remaining)
            raise CiError(f"These jobs need each other in a cycle: {names}.")
        result.append(ready)
        done.update(job.id for job in ready)
        remaining = [job for job in remaining if job.id not in done]
    return result


def assign_stages(pipeline: Pipeline) -> list[str]:
    """The stages of the pipeline in order: the ones it names, or one per level of the graph,
    which then sets the stage of each job.

    A level of one job is named after the job; a level of several is `stage-N`.
    """
    if pipeline.stages and all(job.stage in pipeline.stages for job in pipeline.jobs):
        used = {job.stage for job in pipeline.jobs}
        return [stage for stage in pipeline.stages if stage in used]
    names: list[str] = []
    for number, level in enumerate(levels(pipeline.jobs), start=1):
        name = level[0].id if len(level) == 1 else f"stage-{number}"
        for job in level:
            job.stage = name
        names.append(name)
    pipeline.stages = names
    return names
