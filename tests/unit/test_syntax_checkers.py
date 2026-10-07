import pytest

from reviewer_ai.syntax import (
    DEFAULT_SYNTAX_CHECKERS,
    JsonSyntaxChecker,
    PythonSyntaxChecker,
    TomlSyntaxChecker,
    YamlSyntaxChecker,
)


@pytest.mark.parametrize(
    ("checker", "path", "source"),
    [
        (PythonSyntaxChecker(), "app.py", "value = 1\n"),
        (JsonSyntaxChecker(), "config.json", '{"value": 1}\n'),
        (YamlSyntaxChecker(), "config.yaml", "value:\n  - 1\n"),
        (TomlSyntaxChecker(), "config.toml", "value = 1\n"),
    ],
)
def test_checkers_accept_valid_files(checker: object, path: str, source: str) -> None:
    assert checker.check(path, source) == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("checker", "path", "source", "language"),
    [
        (PythonSyntaxChecker(), "app.py", "value = (\n", "Python"),
        (JsonSyntaxChecker(), "config.json", '{"value": }\n', "JSON"),
        (YamlSyntaxChecker(), "config.yaml", "value: [1,\n", "YAML"),
        (TomlSyntaxChecker(), "config.toml", "value =\n", "TOML"),
    ],
)
def test_checkers_report_broken_files(
    checker: object,
    path: str,
    source: str,
    language: str,
) -> None:
    issues = checker.check(path, source)  # type: ignore[attr-defined]

    assert len(issues) == 1
    assert issues[0].language == language
    assert issues[0].line >= 1
    assert issues[0].message


def test_registry_selects_supported_suffixes_and_rejects_unknown_suffix() -> None:
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("src/app.PY"), PythonSyntaxChecker)
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("config.json"), JsonSyntaxChecker)
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("config.yml"), YamlSyntaxChecker)
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("pyproject.toml"), TomlSyntaxChecker)
    assert DEFAULT_SYNTAX_CHECKERS.for_path("src/main.zig") is None
