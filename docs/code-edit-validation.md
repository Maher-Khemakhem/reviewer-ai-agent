# Generated code-edit validation

The code fixer proposes inclusive line-range replacements. The application
never writes these edits to the checkout or pull-request branch.

Specialist model responses are not trusted to supply edits. Any `code_edit`
included in a specialist finding is cleared before verification. Only proposals
created by the dedicated code-fixer subgraph can appear in the final output.

The configured Groq model uses strict JSON Schema output when the provider and
model support it. If the first code-fixer response contains no proposals, the
subgraph retries once. A second empty response is accepted rather than creating
an unsafe edit.

When `REVIEWER_VALIDATE_CODE_EDITS=true` (the default), the code-fixer subgraph:

1. validates the finding index, file path, inclusive range, and maximum size;
2. applies the replacement to an in-memory copy of the complete new-side file;
3. selects the deterministic checker registered for that file extension; and
4. keeps the edit only when the complete edited file parses successfully.

An edit that fails parsing is removed from the finding by setting `code_edit`
to `null`. The log records why an edit was absent or rejected, including the
file, range, parser, error line, and parser message where applicable, but not
the private source content.

Retained edits include one of these statuses:

- `validation: "passed"`: the complete edited file passed its registered parser.
- `validation: "unavailable"`: no parser is registered or the file exceeds
  `REVIEWER_MAX_SYNTAX_FILE_CHARS`.
- `validation: "disabled"`: validation was explicitly disabled.

The fixer automatically selects these source-code parsers by file extension:

| Language | Tool |
| --- | --- |
| Python (`.py`, `.pyi`) | Standard-library `ast.parse` |
| Java (`.java`) | Tree-sitter with the Java grammar |
| C++ (source and header extensions) | Tree-sitter with the C++ grammar |

JSON, YAML, and TOML also retain their existing parsers. Java/C++ edits are rejected
when the complete edited file contains a Tree-sitter error node or a missing token,
including a missing semicolon or closing brace. The tools run locally in memory;
no JDK, C++ compiler, GitHub connection, or target-code execution is required for
parsing.

`passed` means syntax parsing succeeded. It does not prove the fix preserves
behavior, resolves types/dependencies, or compiles. See
[syntax-checking.md](syntax-checking.md) for grammar and preprocessing limitations.

Unsupported languages retain the existing path/range/size checks but are not
presented as parser-validated. A tool failure also produces `unavailable` rather
than `passed`.

Try the three-language sample with the normal local review command:

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.cli folder .\samples\parser-review --output .\reports\parser-review.json
```

This uses the configured Groq model to review and propose fixes, then parses the
complete edited files locally. To check only the original sample syntax without
API calls, add `--offline`; that mode does not generate fixes.
