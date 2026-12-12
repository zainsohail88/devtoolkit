"""Matrix helpers: every combination of the axes, and axes rebuilt from a list of
combinations."""

from __future__ import annotations

from converters.ci.models import Matrix
from converters.ci.values import variable_name


def cartesian(axes: dict[str, list[str]]) -> list[dict[str, str]]:
    """Every combination of the axis values, the first axis changing slowest."""
    combos: list[dict[str, str]] = [{}]
    for name, values in axes.items():
        combos = [combo | {name: value} for combo in combos for value in values]
    return combos


def combos_of(matrix: Matrix) -> list[dict[str, str]]:
    """The combinations of a matrix, whichever way it was written."""
    return matrix.combos if matrix.combos else cartesian(matrix.axes)


def axes_of(matrix: Matrix) -> tuple[dict[str, list[str]], list[dict[str, str]]]:
    """(axes, excluded combinations) that give the same runs as the matrix.

    For a list of combinations, the axes hold every value used and the exclusions remove
    the combinations the list leaves out.
    """
    if not matrix.combos:
        return matrix.axes, []
    axes: dict[str, list[str]] = {}
    for combo in matrix.combos:
        for name, value in combo.items():
            values = axes.setdefault(name, [])
            if value not in values:
                values.append(value)
    wanted = [combo for combo in matrix.combos if len(combo) == len(axes)]
    excluded = [combo for combo in cartesian(axes) if combo not in wanted]
    return axes, excluded


def combo_name(combo: dict[str, str]) -> str:
    """A name for one combination: {'node': '20', 'os': 'linux'} -> 'node_20_os_linux'."""
    parts = [f"{name}_{value}" for name, value in combo.items()]
    return variable_name("_".join(parts)) or "default"
