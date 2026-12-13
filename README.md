# Reviewer AI Agent

Reviewer AI Agent is a read-only, multi-agent pull-request reviewer built with LangGraph,
GitHub MCP, and Groq. It reads a real GitHub pull request (or a local folder), routes the change
to the relevant specialist reviewers, verifies their findings, and proposes exact replacement
code that has been syntax-checked in memory.

![Reviewer AI dashboard showing four verified findings with suggested code edits](docs/images/dashboard-findings.png)

**Highlights**

- **Five specialist reviewers**: correctness, syntax, security, test coverage, and performance,
  selected per change by a triage agent and run concurrently.
- **Precision first**: every finding must point to a line the PR actually added, pass a confidence
  threshold, and survive deduplication and a global limit.
- **Deterministic syntax checks**: real parsers for Python, Java, C++, JSON, YAML, and TOML, with
  a model fallback for other languages.
- **Validated code edits**: a dedicated code-fixer subgraph proposes replacements and reparses
  the complete edited file before returning them.
- **Self-hosted and read-only**: runs on your machine with your own tokens. It never checks out
  or executes PR code, never commits, and does not post to GitHub unless you explicitly enable it.
- **Local dashboard**: start reviews, watch progress, and inspect findings in the browser.

## Contents

- [The dashboard](#the-dashboard)
- [Quick start: self-hosted webhook reviews with Docker](#quick-start-self-hosted-webhook-reviews-with-docker)
- [Local development setup](#local-development-setup)
- [Other ways to run a review](#other-ways-to-run-a-review)
- [How the application works](#how-the-application-works)
- [Finding validation](#finding-validation)
- [Generated code edits](#generated-code-edits)
- [Evaluate reviewer quality](#evaluate-reviewer-quality)
- [Configuration and safeguards](#configuration-and-safeguards)
- [Quality checks](#quality-checks)
- [Current limitations](#current-limitations)
- [Further documentation](#further-documentation)

## The dashboard

The dashboard is a local control room at [http://127.0.0.1:8090](http://127.0.0.1:8090). It binds
to loopback only, never accepts API keys from the browser, and never writes reviewed files or
applies generated fixes.

### Run a review

Start an AI or parser-only review of a local folder, or a review of a GitHub pull request. The
**What is happening** panel shows active runs, the latest finding count, and every run in this
session, including reviews delivered by the webhook worker.

| Local folder | GitHub pull request |
| --- | --- |
| ![Run-a-review form with the local folder tab selected](docs/images/dashboard-run.png) | ![Run-a-review form with the GitHub PR tab selected and a review in progress](docs/images/dashboard-pr.png) |

- **Parser-only mode** runs the deterministic syntax checkers without calling the model.
- **Skip code fixes** runs the reviewers without the code-fixer subgraph.

### Inspect findings

Select a run to see its verified findings. Each one shows severity, category, file and line,
confidence, the reviewer's rationale, a suggested fix, and, when the code fixer produced one, the
validated replacement code (see the screenshot at the top of this page).

### Review history

All local runs and the 20 most recent webhook deliveries, with their status: `queued`, `pending`,
`running`, `completed`, or `failed`.

![Review history listing webhook, pull request, and local-folder runs](docs/images/dashboard-history.png)

### Evaluation

Displays `eval-report.json` from the project root when it exists: overall precision, recall,
case count, average latency, and per-specialist results. The report shown here comes from the
offline `--fake` harness, which validates the pipeline rather than model quality (see
[Evaluate reviewer quality](#evaluate-reviewer-quality)).

![Evaluation view with precision, recall, cases, latency, and a per-specialist table](docs/images/dashboard-evaluation.png)

### Starting the dashboard

The Docker stack below starts the dashboard automatically. To run it on its own:

```powershell
uv run reviewer-dashboard
# or, without uv:
.\.venv\Scripts\python.exe -m reviewer_ai.dashboard
```

`REVIEWER_DASHBOARD_HOST` and `REVIEWER_DASHBOARD_PORT` change the bind address (default
`127.0.0.1:8090`). Set `REVIEWER_WEBHOOK_DB` to a webhook SQLite database to include its
reviews.

> **Note:** inside Docker, the dashboard container holds no API keys and cannot see your source
> folders. There it is mainly a viewer for webhook reviews. To start ad-hoc folder or PR reviews
> from the form, run the dashboard locally with `GROQ_API_KEY` and `GITHUB_TOKEN` in `.env`.

## Quick start: self-hosted webhook reviews with Docker

This is the primary deployment. You run the reviewer on your own computer with Docker, your own
GitHub token, and your own Groq API key. Pull-request webhooks arrive through a temporary
Cloudflare Quick Tunnel, and results appear in the local dashboard.

```text
User's GitHub repository
        ↓ pull-request webhook
Cloudflare Quick Tunnel
        ↓
Local receiver → SQLite queue → review worker
        ↓
Local dashboard: http://127.0.0.1:8090
```

### Requirements

- Docker Desktop
- A free [Groq API key](https://console.groq.com/keys)
- A fine-grained GitHub token for the repository being reviewed, with **Contents: read**,
  **Pull requests: read**, and **Metadata: read**
- **Administration: read and write** on the same token, used only for automatic webhook
  registration. It creates or updates the repository hook. The application never requests
  permission to create pull-request comments.

### 1. Configure the local environment

```powershell
git clone https://github.com/Maher-Khemakhem/reviewer-ai-agent.git
Set-Location reviewer-ai-agent
Copy-Item .env.example .env
New-Item -ItemType Directory -Force .\secrets
```

Edit `.env`:

```dotenv
REVIEWER_REPOSITORY=OWNER/REPOSITORY
GITHUB_TOKEN=YOUR_FINE_GRAINED_READ_ONLY_TOKEN
REVIEWER_SECRET_DIR=./secrets
```

Create two secret files:

```text
secrets/groq_api_key      # your Groq API key
secrets/webhook_secret    # a random webhook secret
```

Generate the webhook secret with either command:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
openssl rand -hex 32
```

Never commit `.env`, the token, or the `secrets` directory.

### 2. Start the stack

```powershell
docker compose -f compose.webhook.yaml up --build
```

| Service | Role |
| --- | --- |
| `receiver` | Verifies signed GitHub webhooks and enqueues them (`127.0.0.1:8080`) |
| `worker` | Runs the review graph for queued pull requests and stores results in SQLite |
| `dashboard` | Local control room (`127.0.0.1:8090`) |
| `cloudflared` | Cloudflare Quick Tunnel that exposes the receiver over HTTPS |
| `tunnel-coordinator` | Reads the tunnel URL from the `cloudflared` log and saves it |
| `webhook-setup` | Creates or updates the `pull_request` webhook on `REVIEWER_REPOSITORY` |

All application containers run read-only, with all capabilities dropped and
`no-new-privileges` set.

### 3. Use the reviewer

Open or update a pull request in the configured repository, then open
[http://127.0.0.1:8090](http://127.0.0.1:8090). For each event, the application:

1. receives the signed webhook through Cloudflare;
2. adds the event to the durable SQLite queue;
3. fetches the diff and selected files from GitHub with your read-only token;
4. runs the specialist reviewers locally with your Groq key;
5. stores the result in SQLite; and
6. shows the findings and suggested fixes in the dashboard.

No review comments are posted to GitHub.

### Quick Tunnel limitation

Quick Tunnel URLs are temporary and change when the stack restarts. On each restart,
`webhook-setup` registers the new URL automatically. Keep the stack running while GitHub needs to
deliver events. For regular use, a stable Cloudflare Named Tunnel can replace it.

For configuration details and troubleshooting, see [the self-hosted webhook guide](docs/webhook.md)
and [secure webhook notes](docs/secure-webhook.md).

## Local development setup

Requirements: Python 3.14+, [`uv`](https://docs.astral.sh/uv/), a Groq API key, and, for PR
reviews, the read-only GitHub token described above.

On Windows, the bootstrap script creates the virtual environment:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap.ps1
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Or set it up manually, then install dependencies:

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
uv sync --dev
```

The execution-policy change applies only to the current PowerShell process. You can also skip
activation and call `.\.venv\Scripts\python.exe` directly.

Copy `.env.example` to `.env` and fill in `GROQ_API_KEY` and `GITHUB_TOKEN`. The default model
is `openai/gpt-oss-120b` through Groq's free plan. Provider, model, token budgets, context limits,
and timeouts are all configurable. Free-tier limits change, so check Groq's current limits before
a demo.

## Other ways to run a review

### Review a pull request from the command line

```bash
uv run reviewer review owner/repository 123
uv run reviewer review owner/repository 123 --json   # machine-readable output
```

This uses the same read-only graph as the webhook worker and the GitHub Action.

### Review a local folder without GitHub

Try the included sample offline (parsers only, no API key needed):

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.cli folder .\samples\local-review --offline --output .\reports\local-folder.json
```

For a full AI review, set only `GROQ_API_KEY` in `.env`:

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.cli folder "C:\path\to\your-project" --output .\reports\my-project.json
```

No pull request or GitHub token is needed, and source files are never modified. Use
`--agent security` to run one specialist, `--no-fixes` to skip code generation, and `--json` for a
machine-readable report. See [local folder reviews](docs/local-folders.md) for batching, limits,
and exclusions.

### Develop one agent without a pull request

```powershell
.\.venv\Scripts\python.exe -m reviewer_ai.cli agent code-fixer --fixture evals/local/code-fixer.json --response evals/local/code-fixer-response.json --json
```

This runs the real fixer subgraph offline against a fixture and a saved model response. Omit
`--response` to call Groq instead. Available agents: `code-fixer`, `correctness`, `syntax`,
`security`, `tests`, and `performance`. See [local agent development](docs/local-agents.md).

### GitHub Actions (optional)

If you prefer GitHub-hosted runners over your own machine, use this repository as a reusable
action. In the **target repository**, add two Actions secrets:

| Secret name | Value |
| --- | --- |
| `REVIEWER_GITHUB_TOKEN` | Fine-grained token with **Contents: read** and **Pull requests: read** on the target repository |
| `GROQ_API_KEY` | Your Groq API key |

Then add `.github/workflows/review-pull-request.yml` to the target repository's default branch:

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

The review is written as JSON to the workflow log. Nothing is posted, and the job's
`github.token` stays read-only.

- Use `@main` only while testing reviewer changes. Pin a release tag such as `@v4`, or a full
  commit SHA, for reproducibility.
- If this reviewer repository is private, allow access from the target repository under
  **Settings → Actions → General → Access**.
- `pull_request_target` makes secrets available without running PR code. Keep that boundary:
  never check out and execute the PR head in the same job.
- The action also accepts `post-comments` and `log-diff` inputs. Posting requires a separate
  write-scoped token; see [GitHub review posting](docs/github-posting.md).

See [the detailed GitHub Actions setup](docs/github-actions.md) and the ready-made
[target workflow](docs/target-repository-workflow.yml).

## How the application works

### System architecture

Four entry points reach the same review core: GitHub webhooks through the self-hosted Docker
stack, the browser dashboard, the `reviewer` CLI, and the GitHub Action, which runs the CLI. The
core reads pull requests through read-only GitHub MCP, falls back to the REST API for diffs, and
calls Groq for findings and fixes. Dashed lines are one-time setup or fallback paths.

![System architecture: entry points, Docker stack, review core, and external services](docs/architecture/system.svg)

### Review graph

Inside the core, one LangGraph run fetches the PR, triages it, fans out to the selected
specialists in parallel, verifies their findings, and hands them to the code fixer. Black steps
call Groq, light-green steps combine Groq with deterministic code (parsers, Ruff, or a fallback
router), and white steps run no model at all.

![LangGraph review pipeline from fetch_pull_request to verify_findings and generate_code](docs/architecture/review-graph.svg)

Both diagrams live in [docs/architecture/](docs/architecture/), with PNG copies for sharing.
`system.svg` is hand-written SVG: edit it directly. `review-graph.svg` is generated from
`review-graph.mmd`: edit the `.mmd` file and rerun the commands in its header.

For each run:

1. A pull request is opened, reopened, updated, or marked ready for review.
2. The receiver verifies the webhook signature and adds the PR to the durable queue.
3. The worker connects to GitHub MCP with the read-only token and fetches the PR metadata and
   unified diff. It unwraps GitHub MCP's structured diff response and embedded file resources.
   If MCP still does not return a unified diff, the same token retrieves it through GitHub's REST
   API.
4. The diff parser records every changed file and its new-side added lines.
5. A structured triage agent selects the specialists relevant to the changed paths and diff. If
   triage is unavailable, a deterministic path/diff router is used instead.
6. Selected specialists run concurrently. They share a cache for full file context, so each file
   is fetched once per run.
7. Python, Java, C++, JSON, YAML, and TOML files are checked with deterministic parsers. Other
   source files use the configured Groq model as a syntax fallback.
8. The remaining specialists ask the model for schema-constrained findings.
9. Local validation rejects weak findings and findings that do not point to an added line.
10. The parent graph combines, deduplicates, ranks, and limits the verified findings.
11. The code-fixer subgraph tries to attach an exact replacement edit to each fixable non-test
    finding.
12. The worker stores the final findings as JSON in SQLite.
13. The dashboard shows the review status, findings, and validated suggested edits.

One specialist can fail without stopping the others; partial failures are logged as warnings.
The run fails only when every selected specialist fails. Each specialist's architecture is
documented in [docs/specialist/](docs/specialist/README.md).

### What each specialist reviews

| Specialist | Responsibility | When it is selected |
| --- | --- | --- |
| `correctness` | Concrete runtime and logic defects, plus Ruff's bug-focused Python rules (`F821`, `F823`, `F811`) | Any PR with added lines |
| `syntax` | Deterministic parsing for Python, Java, C++, JSON, YAML, and TOML; model fallback for other languages | Source-like files, including unfamiliar source extensions |
| `security` | Concrete exploitable weaknesses with an attacker-controlled path | Code/configuration changes or security-related signals |
| `tests` | Important changed behavior without a corresponding test | Production source-code changes |
| `performance` | Concrete regressions such as repeated, blocking, or poorly scaling work | Production code containing performance-related signals |

The default `hybrid` syntax mode uses a real parser whenever one is registered for the file
extension. Parser findings have confidence `1.0` and `source: "parser"`. Other languages fall back
to the model reviewer with `source: "model"`. Set `REVIEWER_SYNTAX_MODE` to `parser`, `model`, or
`hybrid`; see [deterministic syntax checking](docs/syntax-checking.md).

## Finding validation

A model response is not accepted automatically. A finding must:

- use the structured `Finding` schema;
- have a confidence of at least `0.65` when produced by a model (parser findings use `1.0`);
- reference a file in the PR diff;
- point to a new-side line that the PR added; and
- survive duplicate removal and the global findings limit (five by default).

Accepted findings are ordered by severity, confidence, file, and line.

The verifier also corrects one narrow scope error: a test-coverage finding that names a concrete
runtime exception and recommends a production-code fix is reclassified as `correctness`. The
original `reviewer` field is kept for provenance.

An empty result (`[]`) means **no high-confidence finding survived the pipeline**. It does not
prove that the code compiles, passes tests, or is free of defects.

## Generated code edits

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

The edit is an inclusive line range plus exact replacement code. Before returning it, the
application applies the edit to an in-memory copy of the complete file and reruns the registered
syntax checker: `ast.parse` for Python, pinned Tree-sitter grammars for Java and C++. The edit is
never applied to or committed in the repository. See
[code-edit validation](docs/code-edit-validation.md).

Edits embedded in a specialist's response are discarded; only the code-fixer subgraph can attach
a `code_edit`. The Groq adapters request strict JSON Schema output on supported models. If the
first fixer response contains no proposals, the fixer retries once with an explicit instruction
to reconsider every fixable finding.

`validation` is one of:

- `passed`: the edited file passes its registered parser;
- `unavailable`: no parser is registered for the language, or the file exceeds the parser size
  limit;
- `disabled`: `REVIEWER_VALIDATE_CODE_EDITS=false`.

`code_edit` is `null` when the fixer lacks enough context for a safe edit, the proposal fails path,
line-range, or size validation, the replacement produces a syntax error, or the finding is in the
`tests` category (test findings give instructions rather than cross-file test edits). The workflow
log records which of these reasons applied.

## Evaluate reviewer quality

The repository includes 30 labeled PR fixtures covering correctness, security, syntax, tests,
performance, known-clean changes, and prompt injection.

```bash
uv run reviewer eval --fake                          # offline: validates the harness and graph plumbing
uv run reviewer eval --output reports/current.json   # real run against the configured Groq model
```

Both modes report precision, recall, clean-case false-positive rate, per-specialist results,
latency, and estimated cost, and write a JSON report. Compare against an earlier run with
`--compare reports/baseline.json`. Fake mode does not measure model quality. Save a report as
`eval-report.json` in the project root to show it in the dashboard's **Evaluation** view. See the
[evaluation harness documentation](docs/evaluation.md).

## Configuration and safeguards

All settings live in [`.env.example`](.env.example). The main ones:

| Setting | Purpose | Default |
| --- | --- | --- |
| `REVIEWER_MODEL` | Groq model used by reviewers and code fixer | `openai/gpt-oss-120b` |
| `REVIEWER_TOOL_TIMEOUT_SECONDS` | Timeout for each GitHub MCP call | `30` |
| `REVIEWER_RUN_TIMEOUT_SECONDS` | Timeout for the complete graph | `120` |
| `REVIEWER_MAX_CHANGED_FILES` | Maximum files loaded as full context per specialist | `6` |
| `REVIEWER_MAX_DIFF_CHARS` | Maximum unified-diff characters | `14000` |
| `REVIEWER_MAX_CONTEXT_CHARS` | Maximum full-file context characters | `10000` |
| `REVIEWER_MAX_SYNTAX_FILE_CHARS` | Maximum file size passed to a deterministic parser | `500000` |
| `REVIEWER_MAX_FINDINGS` | Maximum final findings | `5` |
| `REVIEWER_MAX_CODE_EDITS` | Maximum generated code edits | `5` |
| `REVIEWER_MAX_CODE_EDIT_LINES` | Maximum replaced lines per edit | `40` |
| `REVIEWER_VALIDATE_CODE_EDITS` | Parse complete files after applying generated edits in memory | `true` |
| `REVIEWER_MAX_PARALLEL_REVIEWERS` | Maximum concurrent specialist calls | `3` |
| `REVIEWER_RECURSION_LIMIT` | LangGraph recursion safeguard | `8` |
| `REVIEWER_SYNTAX_MODE` | Syntax strategy: `hybrid`, `parser`, or `model` | `hybrid` |
| `REVIEWER_POST_COMMENTS` | Post an idempotent, non-blocking GitHub PR review (CLI / Actions only) | `false` |
| `REVIEWER_POST_TOKEN` | Separate token used only for posting PR reviews | unset |
| `REVIEWER_LOG_DIFF` | Print the bounded MCP and REST fallback diff for debugging | `false` |
| `REVIEWER_GITHUB_API_URL` | GitHub REST API base URL | `https://api.github.com` |
| `REVIEWER_EVAL_INPUT_COST_PER_MILLION` | Input price for evaluation cost estimates | `0` |
| `REVIEWER_EVAL_OUTPUT_COST_PER_MILLION` | Output price for evaluation cost estimates | `0` |
| `REVIEWER_REPOSITORY` | Repository allowed for webhook reviews (`owner/repo`) | — |
| `REVIEWER_SECRET_DIR` | Directory holding `groq_api_key` and `webhook_secret` for Docker | `./secrets` |

PR titles, descriptions, diffs, and source files are treated as untrusted data and placed inside
explicit untrusted-data boundaries in every prompt. GitHub MCP runs in read-only mode and is
locally restricted to `pull_request_read` and `get_file_contents`. The webhook worker only
reviews the configured `REVIEWER_REPOSITORY` and redacts its secrets from stored results.

## Quality checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Tests use fake MCP readers and a fake analyzer, so they need no tokens or network access.

## Current limitations

- Generated edits are suggestions and are never applied to the PR branch.
- Only Python, Java, C++, JSON, YAML, and TOML have deterministic syntax checking. Other languages
  use the model fallback, so false negatives are possible, and their edits are marked
  `unavailable` for validation.
- Findings must point to added lines, so problems on unchanged lines are intentionally omitted.
- Large diffs and file contexts are truncated to the configured limits.
- Specialist scope is model-based. A narrow guard corrects a common test-agent misclassification,
  but other off-topic classifications can still occur.
- Quick Tunnel URLs change on every restart; a Named Tunnel is needed for stable use.
- When posting is enabled, GitHub can reject an inline comment on an outdated diff line. The
  reviewer logs a warning and keeps the JSON output instead of failing.
- The evaluation dataset is hand-curated and should grow with confirmed real-world false
  positives and false negatives.
- Future work: more Tree-sitter or compiler adapters, a general critic classifier, persisted
  human approval, and tracing.

## Further documentation

| Topic | Document |
| --- | --- |
| Architecture diagrams | [docs/architecture/](docs/architecture/) |
| Self-hosted webhook stack | [docs/webhook.md](docs/webhook.md) |
| Webhook security | [docs/secure-webhook.md](docs/secure-webhook.md) |
| Local folder reviews | [docs/local-folders.md](docs/local-folders.md) |
| Single-agent development | [docs/local-agents.md](docs/local-agents.md) |
| Specialist architectures | [docs/specialist/](docs/specialist/README.md) |
| Deterministic syntax checking | [docs/syntax-checking.md](docs/syntax-checking.md) |
| Code-edit validation | [docs/code-edit-validation.md](docs/code-edit-validation.md) |
| Evaluation harness | [docs/evaluation.md](docs/evaluation.md) |
| GitHub Actions setup | [docs/github-actions.md](docs/github-actions.md) |
| Optional GitHub review posting | [docs/github-posting.md](docs/github-posting.md) |
