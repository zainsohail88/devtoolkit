"""A small reader for the Groovy subset that declarative Jenkinsfiles use.

It knows statements (`name args`, `name(args)`, `name { body }`, `NAME = value`), strings,
numbers, words, lists and maps. Blocks of free Groovy code such as `script { ... }` are kept
as text. Example input:

    pipeline {
        agent any
        stages {
            stage('Test') {
                steps {
                    sh 'make test'
                }
            }
        }
    }
"""

from __future__ import annotations

from typing import Any

from converters.ci.constants import GROOVY_RAW_BLOCKS, MAX_GROOVY_DEPTH
from converters.ci.errors import CiError
from converters.ci.models import GroovyAssign, GroovyCall, GroovyString, GroovyToken, GroovyWord

# Marks an escaped dollar in a double-quoted string, so it is not read as interpolation.
ESCAPED_DOLLAR = ""
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "/": "/"}
# Words may start with $, as in `[$class: 'GitSCM']`.
WORD_START = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_$"
WORD_CHARS = WORD_START + "0123456789."
DIGITS = "0123456789"


class GroovyLexer:
    """Splits a Jenkinsfile into tokens."""

    def __init__(self, source: str) -> None:
        """A lexer for `source`."""
        self.source = source
        self.position = 0
        self.line = 1
        # Index of the newline before the current line, so a column is `start - line_start`.
        self.line_start = -1
        self.result: list[GroovyToken] = []

    def tokens(self) -> list[GroovyToken]:
        """Every token, with newlines and `;` as separators. Raises CiError for a string or
        comment that does not end."""
        source = self.source
        while self.position < len(source):
            char = source[self.position]
            if char in " \t\r":
                self.position += 1
            elif char == "\n" or char == ";":
                index = self.position
                self.add("newline", char, index + 1)
                if char == "\n":
                    self.line += 1
                    self.line_start = index
            elif source.startswith("//", self.position):
                end = source.find("\n", self.position)
                self.position = len(source) if end < 0 else end
            elif source.startswith("/*", self.position):
                self.block_comment()
            elif char in "'\"":
                self.string()
            elif char in WORD_START or char in DIGITS:
                value = self.span(WORD_CHARS)
                kind = "word" if char in WORD_START else "number"
                self.add(kind, value, self.position + len(value))
            else:
                self.add("punct", char, self.position + 1)
        return self.result

    def add(self, kind: str, value: str, end: int, interpolated: bool = False) -> None:
        """Record a token that ends at `end` and move past it."""
        start = self.position
        column = start - self.line_start
        self.result.append(GroovyToken(kind, value, self.line, column, start, end, interpolated))
        self.position = end

    def span(self, allowed: str) -> str:
        """The run of `allowed` characters at the current position."""
        end = self.position
        while end < len(self.source) and self.source[end] in allowed:
            end += 1
        return self.source[self.position : end]

    def block_comment(self) -> None:
        """Skip a /* */ comment, counting its lines."""
        end = self.source.find("*/", self.position + 2)
        if end < 0:
            raise CiError("The Jenkinsfile has a comment that does not end.", self.line)
        self.count_lines(self.position, end)
        self.position = end + 2

    def count_lines(self, start: int, end: int) -> None:
        """Count the newlines between two positions."""
        newlines = self.source.count("\n", start, end)
        if newlines:
            self.line += newlines
            self.line_start = self.source.rfind("\n", start, end)

    def string(self) -> None:
        """A quoted string: '...', "...", '''...''' or \"\"\"...\"\"\"."""
        quote = self.source[self.position]
        triple = self.source.startswith(quote * 3, self.position)
        delimiter = quote * 3 if triple else quote
        interpolated = quote == '"'
        index = self.position + len(delimiter)
        chars: list[str] = []
        while True:
            if index >= len(self.source) or (not triple and self.source[index] == "\n"):
                raise CiError("The Jenkinsfile has a string that does not end.", self.line)
            if self.source.startswith(delimiter, index):
                break
            char = self.source[index]
            if char == "\\" and index + 1 < len(self.source):
                following = self.source[index + 1]
                if following == "$":
                    chars.append(ESCAPED_DOLLAR if interpolated else "$")
                else:
                    chars.append(ESCAPES.get(following, "\\" + following))
                index += 2
                continue
            chars.append(char)
            index += 1
        start = self.position
        end = index + len(delimiter)
        self.add("string", "".join(chars), end, interpolated)
        self.count_lines(start, end)


class GroovyParser:
    """Builds the statement tree of a Jenkinsfile from its tokens."""

    def __init__(self, source: str) -> None:
        """A parser for `source`."""
        self.source = source
        self.tokens = GroovyLexer(source).tokens()
        self.index = 0

    def parse(self) -> list[GroovyCall | GroovyAssign]:
        """The top-level statements. Raises CiError for anything outside the subset."""
        return self.statements(0, closed=False)

    def peek(self, offset: int = 0) -> GroovyToken | None:
        """The token `offset` places ahead, or None at the end."""
        index = self.index + offset
        return self.tokens[index] if index < len(self.tokens) else None

    def is_punct(self, value: str, offset: int = 0) -> bool:
        """Whether the token ahead is the punctuation `value`."""
        found = self.peek(offset)
        return found is not None and found.kind == "punct" and found.value == value

    def next(self) -> GroovyToken:
        """The current token, moving past it. Raises CiError at the end of the file."""
        found = self.peek()
        if found is None:
            raise CiError(
                "The Jenkinsfile ends inside a block. Check the braces.", self.tokens[-1].line
            )
        self.index += 1
        return found

    def expect(self, value: str) -> GroovyToken:
        """Move past the punctuation `value`, or raise CiError."""
        found = self.next()
        if found.kind != "punct" or found.value != value:
            raise self.unexpected(found)
        return found

    @staticmethod
    def unexpected(found: GroovyToken) -> CiError:
        """The error for a token the subset does not allow here."""
        shown = "a line break" if found.kind == "newline" else f"'{found.value}'"
        return CiError(
            f"The Jenkinsfile has {shown} where this converter does not expect it. "
            "Only declarative pipelines convert.",
            found.line,
            found.column,
        )

    def skip_newlines(self) -> None:
        """Move past statement separators."""
        while self.peek() is not None and self.peek().kind == "newline":
            self.index += 1

    def statements(self, depth: int, closed: bool = True) -> list[GroovyCall | GroovyAssign]:
        """Statements up to the closing brace of a block, or to the end of the file."""
        if depth > MAX_GROOVY_DEPTH:
            raise CiError(
                f"The Jenkinsfile nests blocks more than {MAX_GROOVY_DEPTH} levels deep.",
                self.tokens[self.index - 1].line,
            )
        result: list[GroovyCall | GroovyAssign] = []
        while True:
            self.skip_newlines()
            if self.peek() is None and not closed:
                return result
            if closed and self.is_punct("}"):
                self.index += 1
                return result
            result.append(self.statement(depth))

    def statement(self, depth: int) -> GroovyCall | GroovyAssign:
        """One statement."""
        found = self.next()
        if found.kind != "word":
            raise self.unexpected(found)
        if self.is_punct("=") and not self.is_punct("=", 1):
            self.index += 1
            return GroovyAssign(found.value, self.value(depth), found.line)
        call = GroovyCall(found.value, found.line)
        if self.is_punct("("):
            self.index += 1
            self.arguments(call, depth, ")")
        elif self.peek() is not None and not (
            self.peek().kind == "newline" or self.is_punct("{") or self.is_punct("}")
        ):
            self.arguments(call, depth, "")
        if self.is_punct("{"):
            self.index += 1
            if call.name in GROOVY_RAW_BLOCKS:
                call.raw = self.raw_block()
            else:
                call.body = self.statements(depth + 1)
        return call

    def arguments(self, call: GroovyCall, depth: int, closing: str) -> None:
        """Positional and named arguments, up to `closing` or the end of the line."""
        while True:
            if closing and self.is_punct(closing):
                self.index += 1
                return
            following = self.peek(1)
            name = self.peek()
            named = (
                name is not None
                and name.kind in ("word", "string")
                and following is not None
                and following.kind == "punct"
                and following.value == ":"
            )
            if named:
                self.index += 2
                call.named[name.value] = self.value(depth)
            else:
                call.args.append(self.value(depth))
            if self.is_punct(","):
                self.index += 1
                self.skip_newlines()
            elif closing:
                self.skip_newlines()
                self.expect(closing)
                return
            else:
                return

    def value(self, depth: int) -> Any:
        """One value: a string, a number, a word, a call, a list or a map."""
        if depth > MAX_GROOVY_DEPTH:
            raise CiError(f"The Jenkinsfile nests values more than {MAX_GROOVY_DEPTH} levels deep.")
        found = self.next()
        if found.kind == "string":
            return GroovyString(found.value, found.interpolated)
        if found.kind == "number":
            return GroovyWord(found.value)
        if found.kind == "word":
            if self.is_punct("("):
                self.index += 1
                call = GroovyCall(found.value, found.line)
                self.arguments(call, depth + 1, ")")
                return call
            return GroovyWord(found.value)
        if found.kind == "punct" and found.value == "[":
            holder = GroovyCall("[", found.line)
            self.skip_newlines()
            self.arguments(holder, depth + 1, "]")
            return holder.named if holder.named else holder.args
        raise self.unexpected(found)

    def raw_block(self) -> str:
        """The source of a block of free Groovy code, up to its closing brace."""
        opening = self.tokens[self.index - 1]
        level = 1
        while level:
            found = self.next()
            if found.kind == "punct" and found.value == "{":
                level += 1
            elif found.kind == "punct" and found.value == "}":
                level -= 1
        return self.source[opening.end : found.start].strip()


def first_word(source: str) -> str:
    """The first word of a Jenkinsfile after its comments, or nothing."""
    for found in GroovyLexer(source).tokens():
        if found.kind == "word":
            return found.value
    return ""
