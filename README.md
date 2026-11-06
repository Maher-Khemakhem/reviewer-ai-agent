# Reviewer AI Agent

Reviewer AI Agent is a code-read-only, multi-agent pull-request reviewer built with LangGraph,
GitHub MCP, and Groq. It reads a real GitHub pull request, routes the change to relevant
specialists, verifies their findings, and optionally generates exact replacement code.

The reviewer prints structured JSON in the GitHub Actions log. Automatic GitHub comments are
disabled in the recommended workflow, and the reviewer never commits generated code or modifies
the target repository.

## Quick start: GitHub Actions

The recommended way to use Reviewer AI in another repository is as a reusable GitHub
Action. The action reads the pull request diff and selected files; it does not check out
or execute code from the pull request.

### 1. Add the required repository secrets

In the repository where you want reviews, open **Settings -> Secrets and variables ->
Actions** and add:

| Secret | Purpose |
| --- | --- |
| `GROQ_API_KEY` | Sends review requests to the configured Groq model |
| `REVIEWER_GITHUB_TOKEN` | Fine-grained token with **Contents: read** and **Pull requests: read** |

The token should be limited to the target repository. Never put either secret directly
in a workflow file or commit a `.env` file.

### 2. Add the workflow

Create `.github/workflows/review-pull-request.yml` in the target repository:

```yaml
name: Review pull request

on:
  pull_request_target:
    types: [opened, reopened, synchronize, ready_for_review]

permissions:
  contents: read
  pull-requests: read

concurrency:
  group: reviewer-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  review:
    if: github.event.action == 'ready_for_review' || github.event.pull_request.draft == false
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - name: Review pull request
        uses: Maher-Khemakhem/reviewer-ai-agent@main
        with:
          repository: ${{ github.repository }}
          pr-number: ${{ github.event.pull_request.number }}
        env:
          GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}
          GITHUB_TOKEN: ${{ secrets.REVIEWER_GITHUB_TOKEN }}
```

Replace `@main` with a release tag such as `@v4`, or preferably the full release
commit SHA, after choosing a stable version. If this action repository is private,
allow the target repository to use it under the action repository's **Settings ->
Actions -> General -> Access** page.

### 3. Open a pull request

After the workflow is merged into the target repository's default branch, open or
update a pull request. The workflow prints JSON findings in the Actions log and does
not post comments to GitHub.

Keep this workflow on `pull_request_target`: it provides secrets without executing
untrusted pull-request code. Do not add a checkout or a step that runs files from
the pull-request branch.

For private repositories, token details, versioning, and the complete security model,
see [Automatic GitHub review](#automatic-github-review) and the
[detailed GitHub Actions setup](docs/github-actions.md).

## How the application works

```mermaid
flowchart TD
    PR[Pull request event] --> ACTION[Target repository GitHub workflow]
    ACTION --> CLI[Reviewer AI composite action and CLI]
    CLI --> MCP[Read metadata, diff, and files through GitHub MCP]
    MCP --> PARSE[Parse changed files and added lines]
    PARSE --> ROUTER[LangGraph reviewer router]

    ROUTER --> CORRECTNESS[Correctness specialist]
    ROUTER --> SYNTAX[Deterministic syntax checkers and model fallback]
    ROUTER --> SECURITY[Security specialist]
    ROUTER --> TESTS[Test-coverage specialist]
    ROUTER --> PERFORMANCE[Performance specialist]

    CORRECTNESS --> VERIFY[Verify, deduplicate, rank, and limit findings]
    SYNTAX --> VERIFY
    SECURITY --> VERIFY
    TESTS --> VERIFY
    PERFORMANCE --> VERIFY

    VERIFY --> FIXER[Code-fixer subgraph]
    FIXER --> JSON[Structured JSON in the Actions log]
    FIXER -->|opt-in| COMMENTS[GitHub review with inline comments]
```

For each run, the application performs these steps:

1. A pull request is opened, reopened, updated, or marked ready for review in the target
   repository.
2. The target workflow starts the configured reviewer action revision (`@main` during
   development or a version tag such as `@v4` for a stable release).
3. The CLI connects to GitHub MCP using a read-only token and fetches the PR metadata and
   unified diff. It unwraps GitHub MCP's structured diff response and embedded file resources.
   If MCP still does not return a unified diff, the same read-only token retrieves it through
   GitHub's REST API.
4. The diff parser records every changed file and its new-side added lines.
5. A structured triage agent selects specialists relevant to the changed paths and diff. If
   triage is unavailable, the deterministic path/diff router is used as a fallback.
6. Selected specialists run concurrently. They share a cache when loading full file context,
   so a file is fetched only once per run.
7. Python, Java, C++, JSON, YAML, and TOML files are checked with deterministic parsers. Other selected
   source files use the configured Groq model as a syntax fallback.
8. The remaining specialists ask the configured Groq model for schema-constrained findings.
9. Local validation rejects weak findings and findings that do not point to an actual added
   line in the PR.
10. The parent graph combines, deduplicates, ranks, and limits the verified findings.
11. The code-fixer subgraph attempts to attach an exact replacement edit to each fixable
    non-test finding.
12. The CLI prints the final findings as JSON. GitHub Actions stores that JSON in the workflow
    log.
13. When `REVIEWER_POST_COMMENTS=true`, a separate write-scoped token posts one non-blocking PR
    review. Valid contiguous edits on added lines are rendered as GitHub suggestion blocks.

## Browser dashboard

The project includes a local control room for running and inspecting both review modes:

```powershell
uv run reviewer-dashboard
```

If `uv` is not installed on Windows, run the dashboard directly from the project virtual
environment:

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.dashboard
```

Open [http://127.0.0.1:8090](http://127.0.0.1:8090). The dashboard can:

- start an AI or parser-only review of a local folder;
- start a GitHub pull-request review using the same environment configuration as the CLI;
- show queued, running, completed, and failed jobs;
- inspect verified findings, suggested fixes, and generated in-memory edits; and
- display `eval-report.json` metrics when that report exists in the project root.

The server binds to loopback only and never accepts API keys from the browser. It does not write
reviewed source files or apply generated fixes.

The exact architecture of each specialist is documented separately in
[docs/specialist/](docs/specialist/).

One specialist may fail without stopping the other specialists. The run fails when every
selected specialist fails. Partial failures are written as warnings in the workflow log.

## What each specialist reviews

| Specialist | Responsibility | When it is selected |
| --- | --- | --- |
| `correctness` | Concrete runtime and logic defects, plus Ruff's bug-focused Python rules (`F821`, `F823`, `F811`) | Any PR with added lines |
| `syntax` | Deterministic parsing for Python, Java, C++, JSON, YAML, and TOML; model fallback for other languages | Source-like files, including unfamiliar source extensions |
| `security` | Concrete exploitable weaknesses with an attacker-controlled path | Code/configuration changes or security-related signals |
| `tests` | Important changed behavior without a corresponding test | Production source-code changes |
| `performance` | Concrete regressions such as repeated, blocking, or poorly scaling work | Production code containing performance-related signals |

The default `hybrid` syntax mode uses a real parser whenever the registry supports the file
extension. Parser findings have confidence `1.0` and `source: "parser"`. Unknown languages
fall back to the language-aware model reviewer and use `source: "model"`. Set
`REVIEWER_SYNTAX_MODE` to `parser`, `model`, or `hybrid`; see
[deterministic syntax checking](docs/syntax-checking.md).

## Finding validation

A model response is not accepted automatically. A finding must:

- use the structured `Finding` schema;
- have confidence of at least `0.65` when produced by a model; deterministic parser findings
  use confidence `1.0`;
- reference a file in the PR diff;
- point to a new-side line that was added by the PR; and
- survive duplicate removal and the global findings limit.

Accepted findings are ordered by severity, confidence, file, and line. The default global limit
is five findings.

The final verifier also corrects one narrow specialist-scope error: a test-coverage finding that
names a concrete runtime exception and recommends a production-code fix is reclassified as
`correctness`. The original `reviewer` field remains unchanged to preserve provenance.

An empty result:

```json
[]
```

means **no high-confidence finding survived the pipeline**. It does not prove that the code
compiles, passes tests, or contains no defects.

## Generated code

For a verified, fixable finding, the code fixer can attach a `code_edit`:

```json
{
  "file": "src/example.py",
  "line": 12,
  "category": "correctness",
  "reviewer": "correctness",
  "source": "model",
  "severity": "high",
  "confidence": 0.95,
  "title": "Division by zero for an empty collection",
  "rationale": "The denominator is zero when the collection is empty.",
  "suggested_fix": "Handle the empty collection before dividing.",
  "code_edit": {
    "file": "src/example.py",
    "start_line": 12,
    "end_line": 12,
    "replacement": "average = sum(values) / len(values) if values else 0",
    "validation": "passed"
  }
}
```

The edit is an inclusive line range plus exact replacement source code. It is still only a
proposal in the JSON result. Before returning it, the application applies the edit to an
in-memory copy of the complete file and reruns the registered deterministic syntax checker. The
application never applies or commits the edit to the repository. Python uses `ast.parse`;
Java and C++ use pinned Tree-sitter grammars to reject malformed generated edits. See
[code-edit validation](docs/code-edit-validation.md).

Edits embedded directly in a specialist model response are discarded. Only the dedicated
code-fixer subgraph can attach a final `code_edit`. The Groq adapters request strict JSON Schema
output on supported models. When the first fixer response contains no proposals, the fixer makes
one retry with an explicit instruction to reconsider every fixable finding.

The `validation` field is:

- `passed` when the edited file passes its registered parser;
- `unavailable` when the language has no registered parser or the file exceeds the parser safety
  limit; or
- `disabled` when `REVIEWER_VALIDATE_CODE_EDITS=false`.

`code_edit` can be `null` when:

- the code fixer does not have enough context to make a safe edit;
- the proposed edit fails path, line-range, or size validation;
- applying the replacement produces a deterministic syntax error; or
- the finding is categorized as `tests`, because test-coverage findings currently produce test
  instructions rather than cross-file test edits.

The workflow log distinguishes an empty fixer response from proposals rejected for an invalid
finding index, mismatched file, invalid line range, missing context, excessive edit size, or
failed deterministic syntax validation.

## Requirements

- Python 3.14+
- [`uv`](https://docs.astral.sh/uv/)
- A free [Groq API key](https://console.groq.com/keys)
- A fine-grained GitHub token used only for reading the target repository:
  - Contents: read
  - Pull requests: read
The default model is `openai/gpt-oss-120b` through Groq's free API plan. Provider, model, token
budgets, context limits, and timeouts are configuration rather than hard-coded behavior. Free-tier
limits can change; check Groq's current limits before a demo.

## Setup

On Windows, with Python 3.14 already installed, create the virtual environment with:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

If Python 3.14 and `uv` are already installed, the equivalent manual setup is:

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

The execution-policy change applies only to the current PowerShell process. Alternatively, skip
activation and invoke the environment directly with `.\.venv\Scripts\python.exe`.

Dependency installation with `uv` is a separate step: `uv sync --dev`.

Fill in `GROQ_API_KEY` and `GITHUB_TOKEN` in `.env`. Never commit that file.

## Automatic GitHub review

There are two repositories:

1. **Reviewer repository**: this project, published as the private reusable action. Use
   `Maher-Khemakhem/reviewer-ai-agent@main` while developing, then switch to a release tag such
   as `@v4` or a full commit SHA.
2. **Target repository**: the private project whose pull requests should be reviewed.

### 1. Create the read-only reviewer token

Create this token from the GitHub account that can read the **target repository**:

1. Open your GitHub profile picture -> **Settings -> Developer settings**.
2. Select **Personal access tokens -> Fine-grained tokens -> Generate new token**.
3. Set the resource owner to the user or organization that owns the target repository.
4. Under repository access, select only the target repository.
5. Grant only these repository permissions:
   - **Contents: Read-only**
   - **Pull requests: Read-only**
6. Generate the token and copy it immediately. Do not put it in this repository or workflow
   file.

In the **target repository**, open **Settings -> Secrets and variables -> Actions -> New
repository secret**. Create this secret:

| Secret name | Value | Used for |
| --- | --- | --- |
| `REVIEWER_GITHUB_TOKEN` | The fine-grained token created above | Read-only GitHub MCP access |
| `GROQ_API_KEY` | Your Groq API key | Model requests |

The recommended setup does not create or pass a posting token. This keeps the workflow
read-only and prevents the reviewer from creating GitHub comments.

### 2. Add the target workflow

In the target repository, add this file to
`.github/workflows/review-pull-request.yml` and merge it into the target repository's default
branch, normally `main`:

```yaml
name: Review pull request

on:
  pull_request_target:
    types: [opened, reopened, synchronize, ready_for_review]

permissions:
  contents: read
  pull-requests: read

concurrency:
  group: reviewer-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  review:
    if: github.event.action == 'ready_for_review' || github.event.pull_request.draft == false
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - name: Review pull request
        uses: Maher-Khemakhem/reviewer-ai-agent@main
        with:
          repository: ${{ github.repository }}
          pr-number: ${{ github.event.pull_request.number }}
        env:
          GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}
          GITHUB_TOKEN: ${{ secrets.REVIEWER_GITHUB_TOKEN }}
```

The permissions block gives the temporary `${{ github.token }}` permission to post the review.
The read-only `REVIEWER_GITHUB_TOKEN` is passed only to MCP; do not replace it with
`${{ github.token }}` or add an `|| github.token` fallback when posting is enabled.

Use `@main` only while actively testing reviewer changes because every push changes what the
target repository runs. After creating the `v4` tag, change the action reference to `@v4`. For
the strongest reproducibility, use the full release commit SHA.

### 3. Allow access to the private action

Because the reviewer action is private, its repository must allow access from the target
repository under **Settings -> Actions -> General -> Access**.

### 4. Preserve the privileged-workflow boundary

The workflow uses `pull_request_target` so secrets are available without executing code from the
pull-request branch. Keep this security boundary intact: do not check out and execute the PR head
with the same privileged job.

See [the detailed GitHub Actions setup](docs/github-actions.md) for the two-repository and private
access configuration. See [GitHub review posting](docs/github-posting.md) for idempotency,
fallback behavior, and the security tradeoff.

## Review a local folder without GitHub

Try the included sample offline:

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.cli folder .\samples\local-review --offline --output .\reports\local-folder.json
```

For a full AI review, set only `GROQ_API_KEY` in `.env` and pass your code folder:

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.cli folder "C:\path\to\your-project" --output .\reports\my-project.json
```

This runs the existing multi-agent graph on a local source snapshot. No pull
request or GitHub token is needed. Source files remain unchanged; generated fixes
are suggestions in the report. Offline mode runs supported syntax parsers only.
Use `--agent security` to select a specialist, `--no-fixes` to skip code
generation, and `--json` for a machine-readable report. See
[local folder reviews](docs/local-folders.md) for batching, limits, and exclusions.

## Develop one agent locally without a pull request

Start with the code fixer using a local fixture and saved model response:

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.cli agent code-fixer --fixture evals/local/code-fixer.json --response evals/local/code-fixer-response.json --json
```

This runs the real fixer subgraph offline. Omit `--response` to use Groq with
`GROQ_API_KEY` from `.env`. The command runs only the selected agent, validates
edits in memory, and returns findings without contacting GitHub. Available agents:
`code-fixer`, `correctness`, `syntax`, `security`, `tests`, and `performance`.
See [local agent development](docs/local-agents.md) for fixtures, focused tests,
and IDE debugging.

## Review a pull request locally

```bash
uv run reviewer review owner/repository 123
```

For machine-readable output:

```bash
uv run reviewer review owner/repository 123 --json
```

The command uses the same read-only graph as the GitHub Action.

## Quality checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Tests use fake MCP readers and a fake analyzer, so they require no tokens or network access.

## Evaluate reviewer quality

The repository includes 30 labeled PR fixtures covering correctness, security, syntax, tests,
performance, known-clean changes, and prompt injection. Validate the evaluation pipeline offline:

```bash
uv run reviewer eval --fake
```

Run the configured Groq model against the same in-memory cases:

```bash
uv run reviewer eval --output reports/current.json
```

Both modes print precision, recall, clean-case false-positive rate, per-specialist results,
latency, and estimated cost, then write a JSON report. Compare a candidate run with an earlier
report using `--compare reports/baseline.json`. Fake mode validates the harness and production
graph plumbing; it does not measure model quality. See the
[evaluation harness documentation](docs/evaluation.md).

## Configuration and safeguards

See [`.env.example`](.env.example) for configuration. The main controls include:

| Setting | Purpose | Default |
| --- | --- | --- |
| `REVIEWER_MODEL` | Groq model used by reviewers and code fixer | `openai/gpt-oss-120b` |
| `REVIEWER_TOOL_TIMEOUT_SECONDS` | Timeout for each GitHub MCP call | `30` |
| `REVIEWER_RUN_TIMEOUT_SECONDS` | Timeout for the complete graph | `120` |
| `REVIEWER_MAX_CHANGED_FILES` | Maximum files loaded as full context per specialist | `6` |
| `REVIEWER_MAX_DIFF_CHARS` | Maximum unified-diff characters | `14000` |
| `REVIEWER_MAX_CONTEXT_CHARS` | Maximum full-file context characters | `10000` |
| `REVIEWER_MAX_SYNTAX_FILE_CHARS` | Maximum complete file size passed to a deterministic parser | `500000` |
| `REVIEWER_MAX_FINDINGS` | Maximum final findings | `5` |
| `REVIEWER_MAX_CODE_EDITS` | Maximum generated code edits | `5` |
| `REVIEWER_MAX_CODE_EDIT_LINES` | Maximum replaced lines per edit | `40` |
| `REVIEWER_VALIDATE_CODE_EDITS` | Parse complete files after applying generated edits in memory | `true` |
| `REVIEWER_POST_COMMENTS` | Post an idempotent, non-blocking GitHub PR review | `false` |
| `REVIEWER_POST_TOKEN` | Separate token used only for posting PR reviews | unset |
| `REVIEWER_LOG_DIFF` | Print the bounded MCP response and REST fallback diff for debugging | `false` |
| `REVIEWER_GITHUB_API_URL` | REST API base URL used for opt-in posting | `https://api.github.com` |
| `REVIEWER_EVAL_INPUT_COST_PER_MILLION` | Input price used for evaluation cost estimates | `0` |
| `REVIEWER_EVAL_OUTPUT_COST_PER_MILLION` | Output price used for evaluation cost estimates | `0` |
| `REVIEWER_MAX_PARALLEL_REVIEWERS` | Maximum concurrent specialist calls | `3` |
| `REVIEWER_RECURSION_LIMIT` | LangGraph recursion safeguard | `8` |
| `REVIEWER_SYNTAX_MODE` | Syntax strategy: `hybrid`, `parser`, or `model` | `hybrid` |

PR titles, descriptions, diffs, and source files are treated as untrusted data. Prompts place
them inside explicit untrusted-data boundaries. GitHub MCP is configured in read-only mode and
locally restricted to `pull_request_read` and `get_file_contents`.

## Current limitations

- PR posting is disabled by default and requires a separate write-scoped token when enabled.
- GitHub can reject an inline comment when a diff line becomes outdated or is no longer
  commentable. The reviewer logs a warning and preserves the JSON output instead of failing the
  analysis.
- Generated edits are suggestions and are never applied to the PR branch.
- Edits for languages without a registered parser remain explicitly `unavailable` for syntax
  validation.
- Python, JSON, YAML, and TOML have deterministic syntax detection. Other languages use the
  model fallback by default, so false negatives remain possible for them.
- Specialist scope remains model-based. A narrow runtime-error guard corrects common test-agent
  misclassification, but other off-topic classifications are still possible.
- Findings must point to added lines, so problems on unchanged lines are intentionally omitted.
- Large diffs and file contexts are truncated according to the configured limits.
- The initial evaluation dataset is hand-curated and should be expanded with confirmed
  real-world false positives and false negatives.
- Tree-sitter or compiler adapters for additional languages, general critic classification,
  persisted human approval, and tracing remain future work.
