"""Small helpers that read loosely typed YAML values and make names safe in every system."""

from __future__ import annotations

from typing import Any

from converters.ci.constants import GLOB_TO_REGEX, JOB_ID_INVALID, VARIABLE_NAME_INVALID


def as_list(value: Any) -> list[Any]:
    """`value` as a list: None is empty and a single value is a list of one."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def text(value: Any) -> str:
    """`value` as a string; None is empty."""
    if value is None:
        return ""
    return str(value)


def as_bool(value: Any) -> bool:
    """Whether a YAML value means true. The loader keeps scalars as strings."""
    return text(value).strip().lower() in ("true", "yes", "on")


def as_int(value: Any) -> int | None:
    """`value` as a whole number, or None when it is not one."""
    try:
        return int(text(value).strip())
    except ValueError:
        return None


def mapping(value: Any) -> dict[str, Any]:
    """`value` when it is a mapping, else an empty one."""
    return value if isinstance(value, dict) else {}


def string_map(value: Any) -> dict[str, str]:
    """A mapping of names to values, every value as a string."""
    return {str(key): text(item) for key, item in mapping(value).items()}


def strings(value: Any) -> list[str]:
    """A list of strings from a string or a list of scalars."""
    return [text(item) for item in as_list(value) if not isinstance(item, dict | list)]


def slug(name: str) -> str:
    """A job id that every system accepts: 'Build App' -> 'build-app'."""
    cleaned = JOB_ID_INVALID.sub("-", name.lower()).strip("-_")
    if not cleaned:
        return "job"
    if not cleaned[0].isalpha():
        return "job-" + cleaned
    return cleaned


def unique(name: str, taken: set[str]) -> str:
    """`name`, or `name-2`, `name-3`... when it is taken. Adds the result to `taken`."""
    candidate = name
    number = 2
    while candidate in taken:
        candidate = f"{name}-{number}"
        number += 1
    taken.add(candidate)
    return candidate


def variable_name(name: str) -> str:
    """A name that works as an environment variable: 'node-version' -> 'node_version'."""
    return VARIABLE_NAME_INVALID.sub("_", name)


def identifier(name: str) -> str:
    """A name for Azure job and stage ids, which allow letters, digits and underscores."""
    cleaned = variable_name(name)
    return cleaned if cleaned[:1].isalpha() or cleaned[:1] == "_" else "job_" + cleaned


def glob_to_regex(pattern: str) -> str:
    """A branch or tag glob as a CircleCI filter regex: 'v*' -> '/^v.*$/'."""
    escaped = GLOB_TO_REGEX.sub(escape_character, pattern).replace("*", ".*")
    return f"/^{escaped}$/"


def escape_character(match: Any) -> str:
    """One regex special character, escaped."""
    return "\\" + match.group(0)
