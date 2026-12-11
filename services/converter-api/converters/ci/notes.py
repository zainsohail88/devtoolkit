"""The notes of one conversion: everything that did not convert exactly."""

from __future__ import annotations


class Notes:
    """An ordered list of notes without repeats."""

    def __init__(self) -> None:
        """Start with no notes."""
        self.items: list[str] = []

    def add(self, text: str) -> None:
        """Add `text` unless it is already listed."""
        if text not in self.items:
            self.items.append(text)
