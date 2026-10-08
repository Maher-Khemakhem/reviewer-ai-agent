# Review pull requests in another repository

![Reviewer AI current architecture](reviewer-ai-current-architecture.png)

Use two GitHub repositories:

1. **Reviewer repository**: this `reviewer-ai-agent` project, packaged as the
   composite action defined in `action.yml`.
2. **Target repository**: the project whose pull requests should be reviewed.
   This repository owns the PR-trigger workflow and its secrets.

The workflow in `.github/workflows/review-pull-request.yml` reviews this
repository itself. Other repositories consume the same reviewer action with a
small workflow.

## 1. Publish the reviewer action

Create the `reviewer-ai-agent` GitHub repository, push this project, and create
a version tag after committing the posting feature:

```bash
git tag -a v4 -m "Reviewer AI v4"
git push origin main --follow-tags
```

If the reviewer repository is private, open its **Settings -> Actions ->
General -> Access** and allow Actions access from the target repositories. A
public target repository cannot consume an action from a private repository.

## 2. Add the target workflow

Copy [target-repository-workflow.yml](target-repository-workflow.yml) to
`.github/workflows/review-pull-request.yml` in the target repository. Replace
`YOUR_GITHUB_OWNER` with the user or organization that owns the reviewer
repository:

```yaml
- name: Review pull request
  uses: YOUR_GITHUB_OWNER/reviewer-ai-agent@v4
```

For stronger supply-chain pinning, replace `v4` with the full commit SHA after
the first successful run.

The target workflow starts a review when a pull request is opened, reopened,
updated, or marked ready for review. Draft pull requests are skipped until
they become ready.

## 3. Configure target-repository secrets

In the **target repository**, open **Settings -> Secrets and variables ->
Actions** and create:

- `GROQ_API_KEY`: required API key used by the configured Groq model.
- `REVIEWER_GITHUB_TOKEN`: fine-grained token with **Contents: read** and
  **Pull requests: read**. It is used only by the read-only MCP connection.

No webhook endpoint, public tunnel, GitHub App, queue, or always-on machine is
required. Findings are always printed as JSON in the target repository's
**Review pull request** workflow log. The example also enables a non-blocking
GitHub review with inline comments; see [github-posting.md](github-posting.md).

For temporary diff diagnostics, add `log-diff: "true"` under the action's
`with:` block. The log identifies the source and prints either the GitHub MCP
`get_diff` response or, when MCP does not return a unified diff, both that
response and the GitHub REST fallback diff. Output is limited by
`REVIEWER_MAX_DIFF_CHARS`. Disable the option after debugging because the
workflow log will contain changed source code.

Syntax checking defaults to `REVIEWER_SYNTAX_MODE=hybrid`: Python, JSON, YAML,
and TOML use deterministic parsers, while other source languages use the model
fallback. See [syntax-checking.md](syntax-checking.md) for the modes and output
provenance.

Generated edits are validated by applying them to an in-memory copy and rerunning
the registered parser. Set `REVIEWER_VALIDATE_CODE_EDITS=false` only when the
target workflow explicitly accepts unvalidated generated edits; repository code
is still never modified or executed. See
[code-edit-validation.md](code-edit-validation.md).

## Security model

The target workflow uses `pull_request_target` so the Groq secret remains
available when reviewing a pull request from a fork. The workflow does not
check out, install, build, test, import, or execute code from the pull request
branch. The versioned reviewer action retrieves the proposed diff and selected
file contents through its read-only GitHub MCP connection and treats them as
untrusted model input.

Keep that boundary intact: do not add a checkout of the pull request's head or
merge commit, and do not add a step that executes files supplied by the pull
request.

The example grants `pull-requests: write` to GitHub's short-lived workflow
token and passes it as `REVIEWER_POST_TOKEN`. It passes the distinct,
read-only `REVIEWER_GITHUB_TOKEN` to MCP. Never replace the MCP token with the
write-capable posting token.

For a public target repository, confirm that its GitHub Actions event policy
permits `pull_request_target`. GitHub documents the current default policy and
the trusted-code requirements in
[Securely using `pull_request_target`](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target).

The older webhook implementation remains available for a future self-hosted
deployment; see [webhook.md](webhook.md).
