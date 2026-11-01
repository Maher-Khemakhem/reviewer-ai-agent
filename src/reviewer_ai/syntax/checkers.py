import ast
import json
import re
import tomllib
from pathlib import PurePosixPath

import yaml

from reviewer_ai.syntax.base import SyntaxChecker, SyntaxIssue
from reviewer_ai.syntax.tree_sitter import CppSyntaxChecker, JavaSyntaxChecker


def _line_from_position(source: str, position: int) -> int:
    bounded = min(max(position, 0), len(source))
    return source.count("\n", 0, bounded) + 1


def _at_eof(source: str, position: int | None) -> bool:
    return position is not None and position >= len(source.rstrip())


class PythonSyntaxChecker:
    language = "Python"
    suffixes = frozenset({".py", ".pyi"})

    def check(self, path: str, source: str) -> list[SyntaxIssue]:
        try:
            ast.parse(source, filename=path)
        except SyntaxError as exc:
            return [
                SyntaxIssue(
                    language=self.language,
                    line=max(exc.lineno or 1, 1),
                    column=exc.offset,
                    message=exc.msg,
                    at_eof="eof" in exc.msg.casefold(),
                )
            ]
        return []


class JsonSyntaxChecker:
    language = "JSON"
    suffixes = frozenset({".json"})

    def check(self, path: str, source: str) -> list[SyntaxIssue]:
        del path
        try:
            json.loads(source)
        except json.JSONDecodeError as exc:
            return [
                SyntaxIssue(
                    language=self.language,
                    line=exc.lineno,
                    column=exc.colno,
                    message=exc.msg,
                    at_eof=_at_eof(source, exc.pos),
                )
            ]
        return []


class TomlSyntaxChecker:
    language = "TOML"
    suffixes = frozenset({".toml"})
    _LOCATION = re.compile(r"\(at line (?P<line>\d+), column (?P<column>\d+)\)$")

    def check(self, path: str, source: str) -> list[SyntaxIssue]:
        del path
        try:
            tomllib.loads(source)
        except tomllib.TOMLDecodeError as exc:
            position = getattr(exc, "pos", None)
            line = getattr(exc, "lineno", None)
            column = getattr(exc, "colno", None)
            match = self._LOCATION.search(str(exc))
            if line is None and match is not None:
                line = int(match.group("line"))
            if column is None and match is not None:
                column = int(match.group("column"))
            if line is None:
                line = _line_from_position(source, position or 0)
            message = self._LOCATION.sub("", str(exc))
            return [
                SyntaxIssue(
                    language=self.language,
                    line=max(line, 1),
                    column=column,
                    message=message,
                    at_eof=_at_eof(source, position),
                )
            ]
        return []


class YamlSyntaxChecker:
    language = "YAML"
    suffixes = frozenset({".yaml", ".yml"})

    def check(self, path: str, source: str) -> list[SyntaxIssue]:
        del path
        try:
            list(yaml.compose_all(source, Loader=yaml.SafeLoader))
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            position = getattr(mark, "index", None)
            problem = getattr(exc, "problem", None)
            return [
                SyntaxIssue(
                    language=self.language,
                    line=(mark.line + 1) if mark is not None else 1,
                    column=(mark.column + 1) if mark is not None else None,
                    message=str(problem or exc),
                    at_eof=_at_eof(source, position),
                )
            ]
        return []


class SyntaxCheckerRegistry:
    """Select a checker by normalized file suffix."""

    def __init__(self, checkers: tuple[SyntaxChecker, ...]) -> None:
        by_suffix: dict[str, SyntaxChecker] = {}
        for checker in checkers:
            for suffix in checker.suffixes:
                normalized = suffix.casefold()
                if normalized in by_suffix:
                    raise ValueError(f"Duplicate syntax checker suffix: {normalized}")
                by_suffix[normalized] = checker
        self._by_suffix = by_suffix

    def for_path(self, path: str) -> SyntaxChecker | None:
        return self._by_suffix.get(PurePosixPath(path).suffix.casefold())


DEFAULT_SYNTAX_CHECKERS = SyntaxCheckerRegistry(
    (
        PythonSyntaxChecker(),
        JavaSyntaxChecker(),
        CppSyntaxChecker(),
        JsonSyntaxChecker(),
        YamlSyntaxChecker(),
        TomlSyntaxChecker(),
    )
)
