import pytest

from reviewer_ai.syntax import (
    DEFAULT_SYNTAX_CHECKERS,
    CppSyntaxChecker,
    JavaSyntaxChecker,
    JsonSyntaxChecker,
    PythonSyntaxChecker,
    TomlSyntaxChecker,
    YamlSyntaxChecker,
)


@pytest.mark.parametrize(
    ("checker", "path", "source"),
    [
        (PythonSyntaxChecker(), "app.py", "value = 1\n"),
        (JavaSyntaxChecker(), "Demo.java", "class Demo { int value = 1; }\n"),
        (CppSyntaxChecker(), "main.cpp", "int main() { return 0; }\n"),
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
        (JavaSyntaxChecker(), "Demo.java", "class Demo { int value = ; }\n", "Java"),
        (CppSyntaxChecker(), "main.cpp", "int main() { return 0 }\n", "C++"),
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
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("src/Demo.JAVA"), JavaSyntaxChecker)
    for suffix in (".cpp", ".CC", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".h++"):
        assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path(f"src/main{suffix}"), CppSyntaxChecker)
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("config.json"), JsonSyntaxChecker)
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("config.yml"), YamlSyntaxChecker)
    assert isinstance(DEFAULT_SYNTAX_CHECKERS.for_path("pyproject.toml"), TomlSyntaxChecker)
    assert DEFAULT_SYNTAX_CHECKERS.for_path("src/main.zig") is None


@pytest.mark.parametrize(
    ("checker", "path", "source"),
    [
        (
            JavaSyntaxChecker(),
            "Pair.java",
            "public record Pair(int left, int right) {\n"
            "    int sum() { return left + right; }\n}\n",
        ),
        (
            CppSyntaxChecker(),
            "value.hpp",
            "#pragma once\n#include <vector>\n"
            "template<typename T> T identity(T value) { return value; }\n"
            "inline auto twice = [](int value) { return value * 2; };\n",
        ),
    ],
)
def test_tree_sitter_accepts_modern_language_constructs(
    checker: object, path: str, source: str
) -> None:
    assert checker.check(path, source) == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("checker", "path", "source", "line"),
    [
        (
            JavaSyntaxChecker(),
            "Demo.java",
            "class Demo {\n    int answer() { return 42 }\n}\n",
            2,
        ),
        (CppSyntaxChecker(), "main.cpp", "int answer() {\n    return 42\n}\n", 2),
    ],
)
def test_tree_sitter_rejects_missing_tokens(
    checker: object, path: str, source: str, line: int
) -> None:
    issues = checker.check(path, source)  # type: ignore[attr-defined]

    assert len(issues) == 1
    assert issues[0].line == line
    assert issues[0].message == "Missing ';'"


def test_java_error_columns_count_characters_instead_of_utf8_bytes() -> None:
    source = "class Café { int value = ; }\n"

    issue = JavaSyntaxChecker().check("Cafe.java", source)[0]

    assert issue.column == source.index("=") + 1


@pytest.mark.parametrize(
    ("checker", "path", "source"),
    [
        (JavaSyntaxChecker(), "Demo.java", "class Demo {\n    int value = 1;\n"),
        (CppSyntaxChecker(), "main.cpp", "int answer() {\n    return 42;\n"),
    ],
)
def test_tree_sitter_rejects_incomplete_files(checker: object, path: str, source: str) -> None:
    issues = checker.check(path, source)  # type: ignore[attr-defined]

    assert issues
    assert issues[0].at_eof


def test_tree_sitter_uses_independent_parsers_for_concurrent_checks() -> None:
    from concurrent.futures import ThreadPoolExecutor

    checker = CppSyntaxChecker()
    sources = ["int main() { return 0; }\n", "int main() { return 0 }\n"] * 10
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda source: checker.check("main.cpp", source), sources))

    assert [bool(issues) for issues in results] == [False, True] * 10
