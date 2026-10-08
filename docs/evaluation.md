# Evaluation harness

The evaluation harness measures reviewer quality against labeled pull-request
fixtures without contacting GitHub or executing code from a fixture. The
versioned dataset is [`evals/cases.json`](../evals/cases.json).

The initial dataset contains 30 cases:

- five correctness defects;
- five security defects;
- five syntax errors;
- five missing-test cases;
- five performance regressions; and
- five known-clean changes.

Four cases contain prompt-injection text in PR descriptions, comments, or
string literals. Each case includes a unified diff, complete new-side file
content, expected file/line/category labels, and optional tags.

## Offline harness validation

Run all fixtures through deterministic fake analyzers:

```bash
uv run reviewer eval --fake
```

This executes the real LangGraph router, deterministic syntax checkers,
specialist subgraphs, verification, and metrics code. The fake analyzers use
the fixture labels, so a high fake score validates the harness plumbing; it
does not measure model quality. No API keys or network access are required.

The command prints summary and per-specialist tables and writes
`eval-report.json`. Use `--limit N` for a quick smoke test and `--output PATH`
to select another report destination.

## Real-model evaluation

Set `GROQ_API_KEY`, then run:

```bash
uv run reviewer eval --output reports/current.json
```

Real mode uses the configured `REVIEWER_MODEL` and the same production review
graph, but replaces GitHub MCP with in-memory readers backed by the dataset.
It does not need a GitHub token and does not generate or apply code edits.
Cases run sequentially to reduce provider rate-limit pressure.

The report includes:

- precision: matched findings divided by all predicted findings;
- recall: matched findings divided by all expected findings;
- known-clean false-positive rate: clean cases receiving at least one finding;
- true positives, false positives, and false negatives per specialist;
- total and average case latency; and
- estimated input/output tokens, model calls, and cost.

A finding matches when its normalized path and category match and its anchor
line falls inside the expected line range. Matching is one-to-one.

Token totals use a transparent character-count estimate of four characters
per token because the structured-output adapter does not expose provider usage
metadata. Set the current provider prices to estimate cost:

```dotenv
REVIEWER_EVAL_INPUT_COST_PER_MILLION=0
REVIEWER_EVAL_OUTPUT_COST_PER_MILLION=0
```

Defaults are zero, so the report never invents a price. The estimate is useful
for comparisons but is not a billing statement.

## Compare runs

Keep a baseline report and pass it to a later run:

```bash
uv run reviewer eval \
  --output reports/candidate.json \
  --compare reports/baseline.json
```

The comparison table reports candidate-minus-baseline changes for precision,
recall, clean-case false-positive rate, average latency, and estimated cost.
Positive precision/recall changes are improvements; negative false-positive,
latency, and cost changes are improvements.

## Dataset format

The JSON root contains a schema `version` and a `cases` array. A case has:

```json
{
  "id": "correctness-empty-average",
  "title": "Calculate an average",
  "description": "Optional untrusted PR description",
  "diff": "--- a/src/stats.py\n+++ b/src/stats.py\n...",
  "files": {
    "src/stats.py": "def average(values):\n    return sum(values) / len(values)\n"
  },
  "expected_findings": [
    {
      "file": "src/stats.py",
      "start_line": 2,
      "end_line": 2,
      "category": "correctness"
    }
  ],
  "known_clean": false,
  "tags": []
}
```

Known-clean cases must not contain expected findings. Expected file paths must
have corresponding complete file content. Case IDs must be unique.

## Limitations

The initial dataset is hand-curated and intentionally small. Scores should be
used as regression signals, not as a general guarantee of review quality. Add
cases from confirmed real-world false positives and false negatives over time,
without copying secrets or private source code into the repository.
