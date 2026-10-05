# Secure webhook deployment for Reviewer AI

## Status

This is the recommended deployment design, **not a claim that the current
receiver is production ready**. The existing `src/reviewer_ai/webhook.py` verifies
GitHub's signature, limits events to one repository, and stores delivery IDs,
but it uses Python's `http.server`. [Python explicitly warns that `http.server`
is not recommended for production](https://docs.python.org/3.14/library/http.server.html).
The temporary tunnel in `docs/webhook.md` is for development only; [Cloudflare
says Quick Tunnels are not intended for production](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

## Recommended design

```mermaid
flowchart LR
    GH[GitHub App PR webhook] -->|HTTPS| EDGE[HTTPS proxy<br/>request and connection limits]
    EDGE --> RX[Webhook receiver<br/>verify signature and repository]
    RX --> DB[(Durable queue)]
    DB --> WORKER[Isolated review worker]
    WORKER -->|short-lived installation token| API[GitHub API / MCP]
    WORKER -->|Groq key| GROQ[Groq API]
```

Run the HTTPS proxy, receiver, queue, and worker on an always-on host that you
control. Expose only the proxy to the internet. The receiver should acknowledge
valid deliveries quickly; the worker performs the review later. GitHub asks
webhook receivers to respond within 10 seconds and recommends asynchronous
processing. [GitHub webhook best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)

| Credential | Store it | Who can read it |
| --- | --- | --- |
| Webhook signing secret | Host secret store; the matching value in GitHub App webhook settings | Receiver only |
| GitHub App private key | Host secret store | Worker only |
| Groq API key | Host secret store | Worker only |

Do not put the Groq key, GitHub App private key, or any personal access token in
the repository, webhook URL, GitHub Actions, Docker image, or logs. A dedicated
secret manager is preferable; a host-owned secret file outside the checkout is
an acceptable single-host starting point if only the service account and host
administrator can read it. The worker must receive secrets at runtime, so a
compromised host or worker can still expose them.

## Set up GitHub access

1. Register a GitHub App and install it only on the repository being reviewed.
2. Give it **Pull requests: read** and **Contents: read**. Do not grant write
   permissions unless posting comments becomes an explicit feature. GitHub
   recommends the minimum permissions needed. [GitHub App permissions](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app)
3. Subscribe the app to the **Pull request** webhook event. Set its webhook URL
   to `https://YOUR_HOST/webhook/github`, use `application/json`, and configure a
   fresh random webhook signing secret. Keep TLS verification enabled.
4. For each accepted job, use the webhook's installation ID to request an
   installation token scoped to that repository and the read permissions above.
   Installation tokens expire after one hour. [GitHub App authentication](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation)

The current reviewer reads a static `GITHUB_TOKEN`. GitHub App token creation
and refresh must be implemented before using this design; simply registering
the app will not switch the code to short-lived tokens.

## Ingress and receiver rules

1. Terminate HTTPS at a maintained reverse proxy. Allow only the webhook route
   to reach the receiver, and apply request-size, connection, and rate limits.
   Keep the receiver bound to a private interface or loopback address. Use a
   production HTTP server instead of `http.server`.
2. Read the raw request body with a strict size limit. Verify
   `X-Hub-Signature-256` using HMAC-SHA256 and a constant-time comparison
   **before** trusting or parsing the JSON. Reject missing or invalid signatures.
   [GitHub signature validation](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
3. Accept only `pull_request` actions `opened`, `reopened`, and `synchronize`.
   Confirm the repository, installation ID, and PR number against the configured
   allowlist. Never execute code from the PR branch.
4. Record `X-GitHub-Delivery` in a durable queue before responding `202`.
   Ignore duplicates, while allowing an operator to retry failed jobs. GitHub
   uses the same delivery ID on redelivery. [GitHub webhook best practices](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)

## Worker and data rules

- Run the worker as a non-root account with no Docker socket or host filesystem
  access. Give it only the database directory and secrets it needs. Restrict
  outbound connections to GitHub and Groq where the host supports it.
- Treat PR titles, descriptions, diffs, and file contents as untrusted input.
  Keep MCP tools read-only and allowlisted. Never insert a token or private key
  into a model prompt or review finding.
- Bound review time, payload size, changed files, model tokens, and concurrent
  reviews. Retry transient failures with backoff; do not retry forever.
- Log delivery ID, repository, PR number, status, and timing. Do not log raw
  webhook bodies, request headers, tokens, or private code. Restrict log access
  and retention. The current receiver logs full findings, so that logging must
  be changed before reviewing private repositories in this deployment.
- Use an encrypted backup and restricted access for the queue database. Keep
  only delivery IDs and minimal job metadata; do not store API keys in it.

The review deliberately sends PR diff and file context to Groq. Decide whether
that is acceptable for each repository before enabling the app.

## Release gate

Do not point a production webhook at the current receiver until all of these
are complete:

- Replace `http.server` with a production HTTP stack behind an HTTPS proxy with
  limits.
- Implement GitHub App installation token generation and remove the static
  personal token requirement from the worker.
- Separate receiver and worker secret access, and move secrets outside the
  repository checkout.
- Stop logging full findings for private repositories unless their log storage
  and retention are approved.
- Test valid, missing, and modified signatures; wrong repository and
  installation; duplicate and redelivered events; oversized and slow requests;
  queue restart; token expiry; and a PR containing prompt-injection text.
- Confirm `.env` and secret files were never committed. If any key was
  committed, revoke and replace it before deployment.
