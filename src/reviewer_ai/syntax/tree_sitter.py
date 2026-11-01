"""Java and C++ syntax checks using pinned Tree-sitter grammars."""

from functools import lru_cache
from importlib import import_module
from typing import TYPE_CHECKING

from reviewer_ai.syntax.base import SyntaxIssue

if TYPE_CHECKING:
    from tree_sitter import Language, Node


@lru_cache(maxsize=2)
def _load_language(module_name: str) -> Language:
    from tree_sitter import Language

    return Language(import_module(module_name).language())


class TreeSitterSyntaxChecker:
    language: str
    grammar_module: str
    suffixes: frozenset[str]

    def check(self, path: str, source: str) -> list[SyntaxIssue]:
        from tree_sitter import Parser

        del path
        # Share immutable grammars, but use a fresh parser for each concurrent check.
        parser = Parser(_load_language(self.grammar_module))
        encoded = source.encode("utf-8")
        root = parser.parse(encoded).root_node
        if not root.has_error:
            return []
        pending = [root]
        while pending:
            node = pending.pop()
            if node.is_missing:
                return [self._issue(node, encoded, f"Missing {node.type!r}")]
            children = [child for child in node.children if child.has_error or child.is_missing]
            if node.is_error and not children:
                return [self._issue(node, encoded, "Unexpected syntax")]
            pending.extend(reversed(children))
        # A recovered tree with errors must never be considered a successful parse.
        raise RuntimeError(f"{self.language} parser reported an unlocated syntax error")

    def _issue(self, node: Node, encoded: bytes, message: str) -> SyntaxIssue:
        row, byte_column = node.start_point
        line_start = node.start_byte - byte_column
        column = len(encoded[line_start : node.start_byte].decode("utf-8")) + 1
        return SyntaxIssue(
            language=self.language,
            line=row + 1,
            column=column,
            message=message,
            at_eof=node.end_byte >= len(encoded.rstrip()),
        )


class JavaSyntaxChecker(TreeSitterSyntaxChecker):
    language = "Java"
    grammar_module = "tree_sitter_java"
    suffixes = frozenset({".java"})


class CppSyntaxChecker(TreeSitterSyntaxChecker):
    language = "C++"
    grammar_module = "tree_sitter_cpp"
    suffixes = frozenset({".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".h++"})
