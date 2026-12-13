"""Reads pipeline YAML within the shared safety limits and writes YAML that reads well."""

from __future__ import annotations

from typing import Any

import yaml

from converters.ci.errors import CiError
from converters.yaml_safety import (
    PlainScalarLoader,
    YamlLimitError,
    check_node_count,
    check_yaml_limits,
    load_single,
)


def load_config(
    source: str, label: str, loader: type[yaml.SafeLoader] = PlainScalarLoader
) -> dict[str, Any]:
    """The YAML mapping in `source`, a config of the system called `label`, read with
    `loader`, a safe loader.

    Scalars stay strings, so `on:` stays a key and `3.10` stays a version. Raises CiError
    for syntax errors, oversized input and a file that is not a mapping.
    """
    try:
        check_yaml_limits(source)
        data = load_single(source, loader)
        check_node_count(data)
    except YamlLimitError as exc:
        raise CiError(exc.message) from exc
    except yaml.YAMLError as exc:
        problem = getattr(exc, "problem", None) or "syntax error"
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else None
        column = mark.column + 1 if mark is not None else None
        raise CiError(f"The YAML is invalid: {problem}.", line, column) from exc
    if not isinstance(data, dict):
        raise CiError(f"A {label} config must be a YAML mapping.")
    return data


class BlockDumper(yaml.SafeDumper):
    """A safe dumper that indents lists under their key, as CI docs write them."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        """Never write a list flush with its parent key."""
        super().increase_indent(flow, False)

    def ignore_aliases(self, data: Any) -> bool:
        """Write repeated values out in full: CI files rarely use anchors."""
        return True


def represent_text(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    """Multi-line strings as literal blocks, so scripts stay readable."""
    if "\n" in value:
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")
    return dumper.represent_str(value)


BlockDumper.add_representer(str, represent_text)


def dump_yaml(data: dict[str, Any]) -> str:
    """`data` as YAML, keys in the order they were built."""
    return yaml.dump(
        data,
        Dumper=BlockDumper,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=4096,
    )
