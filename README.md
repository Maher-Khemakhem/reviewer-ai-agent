# Reviewer AI Agent

A precision-first, multi-agent pull request reviewer built with LangGraph and MCP. It fetches a
real GitHub pull request, routes the change to relevant specialist subgraphs, verifies their
combined output, and prints structured, line-anchored findings. It never posts comments.

## Multi-agent architecture

```text
CLI / GitHub Action
 └─ parent review graph
     ├─ fetch PR metadata + diff          [GitHub MCP: pull_request_read]
     ├─ route relevant specialists
     ├─ parallel specialist subgraphs
     │   ├─ language-aware syntax and compilation review
     │   ├─ agents/specialists/correctness.py
     │   ├─ agents/specialists/security.py
     │   ├─ agents/specialists/test_coverage.py
     │   └─ agents/specialists/performance.py when relevant
     ├─ verify, deduplicate, rank, and limit findings
     └─ generate exact replacement code for verified findings
```

The GitHub MCP connection requests read-only mode and only the `pull_requests` and `repos`
toolsets. The application then applies a second local allowlist. Each specialist receives only a
narrow `FileContextReader`; it cannot access PR comments, write tools, or the broader MCP
connection. Concurrent specialists share a file-context cache, so the same file is retrieved only
once per run.

PR titles, descriptions, diffs, and file contents are untrusted. They are placed in nonce-bearing
data boundaries, and every specialist prompt explicitly treats content inside those boundaries as
data rather than instructions. Model findings are discarded unless they point to an actual added
line in the fetched diff. A final deterministic verifier removes weak or duplicate findings,
orders them by severity and confidence, and applies the global findings limit. A dedicated code
fixer then generates a validated file, inclusive line range, and exact replacement source block
for each fixable finding. Test-coverage findings remain test instructions until cross-file/new-file
edits are supported.

## Requirements

- Python 3.14+
- [`uv`](https://docs.astral.sh/uv/)
- A free [Groq API key](https://console.groq.com/keys)
- A fine-grained GitHub token with only:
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

## Review pull requests automatically

This repository is a reusable composite GitHub Action. To review another
repository, copy the supplied target workflow into that repository and point
its `uses` value at this reviewer repository's `v1` tag. The target workflow
detects opened, reopened, updated, and ready pull requests automatically. No
webhook server or public tunnel is needed.

The workflow is read-only: its findings appear as JSON in the Actions log and
it does not post comments. See [the GitHub Actions setup and security notes](docs/github-actions.md),
including the complete two-repository setup, required target-repository secret,
and private-repository access configuration.

## Review a pull request

```bash
uv run reviewer review owner/repository 123
```

For machine-readable output:

```bash
uv run reviewer review owner/repository 123 --json
```

The command currently reads and reviews only. Human approval and GitHub comment posting arrive in
Milestone 5.

## Quality checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Tests use fake MCP readers and a fake analyzer, so they require no tokens or network access.

## Configuration

See [`.env.example`](.env.example). Important safeguards include a timeout around every MCP call,
an overall run timeout, a LangGraph recursion limit, bounded diff/context input, bounded reviewer
parallelism, a maximum findings count, and strict structured output.

## Current scope

The current version includes deterministic routing, parallel correctness/security/tests/performance
subgraphs, and a deterministic verification gate. A model-based critic, custom analysis MCP server,
persisted human approval, GitHub posting, evals, and tracing remain future milestones.
