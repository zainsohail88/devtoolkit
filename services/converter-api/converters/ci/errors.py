"""The error the CI converter raises for input it cannot convert."""

from __future__ import annotations


class CiError(ValueError):
    """Raised when a pipeline config cannot be read or converted.

    `message` describes the input and is safe to show the user. `line` and `column` are
    1-based, set when the problem has a position.
    """

    def __init__(self, message: str, line: int | None = None, column: int | None = None) -> None:
        """An error about the input, at an optional position."""
        super().__init__(message)
        self.message = message
        self.line = line
        self.column = column
