from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class SyntaxIssue:
    """One deterministic parser error in new-side source text."""

    language: str
    line: int
    column: int | None
    message: str
    at_eof: bool = False


class SyntaxChecker(Protocol):
    """Pluggable parser for one language family."""

    language: str
    suffixes: frozenset[str]

    def check(self, path: str, source: str) -> list[SyntaxIssue]: ...
