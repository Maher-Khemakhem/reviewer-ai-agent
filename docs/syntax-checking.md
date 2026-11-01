# Deterministic syntax checking

The syntax specialist has a pluggable checker registry. It reads the pull
request's new-side file content through the existing read-only GitHub MCP
connection and parses the text in memory. It never checks out, imports, or
executes pull-request code.

## Supported deterministic formats

| File extensions | Checker |
| --- | --- |
| `.py`, `.pyi` | Python standard-library `ast.parse` |
| `.java` | Tree-sitter Java grammar |
| `.cc`, `.cpp`, `.cxx`, `.c++`, `.h`, `.hh`, `.hpp`, `.hxx`, `.h++` | Tree-sitter C++ grammar |
| `.json` | Python standard-library `json.loads` |
| `.toml` | Python standard-library `tomllib.loads` |
| `.yaml`, `.yml` | PyYAML safe composition |

The parsers normally stop at the first syntax error. A parser error becomes a
finding only when its reported line is an added PR line. An end-of-file error
may be anchored to the last non-empty added line when that line clearly caused
the incomplete structure. Errors confined to unchanged lines are ignored.

Deterministic findings use `category: "syntax"`, `reviewer: "syntax"`,
`source: "parser"`, and `confidence: 1.0`.

## Modes

Configure `REVIEWER_SYNTAX_MODE` in the local environment or target workflow:

- `hybrid` (default): use registered parsers and send only unsupported
  extensions to the model fallback.
- `parser`: use registered parsers and skip unsupported extensions.
- `model`: preserve the previous model-only syntax review behavior.

Model fallback findings are forced to `source: "model"` even if model output
claims otherwise.

`REVIEWER_MAX_SYNTAX_FILE_CHARS` defaults to `500000`. A supported file larger
than this limit is not truncated and parsed, because truncation can manufacture
false end-of-file errors. In `hybrid` mode it uses the existing bounded model
fallback instead; in `parser` mode it is skipped.

## Adding another checker

Implement the `SyntaxChecker` protocol in `reviewer_ai.syntax.base`. A checker
declares its language name and suffixes and returns zero or more `SyntaxIssue`
values. Register it in `DEFAULT_SYNTAX_CHECKERS`.

Tree-sitter and the Java/C++ grammars are pinned in `pyproject.toml` and `uv.lock`.
The adapters reject both `ERROR` nodes and missing tokens in recovered syntax
trees. Grammars are cached; every check creates its own parser so concurrent
reviews do not share mutable parser state.

These are syntax checks, not compiler or type checks. They do not resolve Java
dependencies, run javac, preprocess C++ macros, resolve includes, or check linker
errors. C++ headers ending in `.h` are interpreted as C++; `.c` files remain
unsupported by the deterministic registry. Compiler-specific syntax, macro-heavy
code, and language features absent from a pinned grammar can produce parser errors
even when a compiler accepts the code.

The same registry validates generated code replacements after they are applied
to an in-memory copy. See [code-edit-validation.md](code-edit-validation.md).
