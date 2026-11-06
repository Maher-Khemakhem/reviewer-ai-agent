# GitHub review posting

GitHub review posting is disabled in the recommended workflows. They request
read-only permissions and print findings only in the Actions log, so they do
not create comments.

The application still contains the opt-in posting implementation for controlled
experiments. Do not enable it in production workflows unless you have explicitly
reviewed the required write permission and its security implications.

To enable posting in the composite action, set:

```yaml
permissions:
  contents: read
  pull-requests: write

steps:
  - uses: YOUR_GITHUB_OWNER/reviewer-ai-agent@v4
    with:
      repository: ${{ github.repository }}
      pr-number: ${{ github.event.pull_request.number }}
      post-comments: "true"
    env:
      GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}
      GITHUB_TOKEN: ${{ secrets.REVIEWER_GITHUB_TOKEN }}
      REVIEWER_POST_TOKEN: ${{ github.token }}
```

`GITHUB_TOKEN` must be a separate fine-grained token limited to Contents: read
and Pull requests: read. It is given only to the read-only MCP connection.
`REVIEWER_POST_TOKEN` is used only by the GitHub REST posting client. If
posting is enabled without it, the command fails before running the review.

The application submits a review with event `COMMENT`; it does not approve the
pull request or request changes. Each finding becomes an inline comment. When
a retained `code_edit` replaces a contiguous range entirely on added lines,
the comment includes a GitHub `suggestion` block. Other findings receive a
normal inline comment on their anchor line.

Each summary and inline comment contains a hidden fingerprint. Re-running the
same result skips existing fingerprints, including the explicit empty-result
summary. New or changed findings can still be posted on later commits.

GitHub may reject comments when a line has been deleted, the head changed, or
the API rate limit was reached. These failures do not discard the review
result: the CLI prints a warning and keeps the complete JSON in the Actions
log.

This permission is a security tradeoff. Continue using
`pull_request_target` without checking out, importing, building, or executing
the untrusted PR head in the privileged job. Never expose either token to PR
code.
