# Run the optional pull request webhook receiver

GitHub Actions is now the primary automatic PR trigger; see
[github-actions.md](github-actions.md). Keep this webhook deployment for a
future self-hosted setup that needs an independently operated durable queue.

This guide is for local development and testing. For an always-on deployment,
see [the secure webhook design](secure-webhook.md) and its release gate.

The webhook receiver is an alternative to the GitHub Actions trigger. It keeps the Groq
API key and GitHub read token on the machine running the reviewer. Results are
written to that machine's logs; this version does not post PR comments.

## Local configuration

Keep `.env` out of Git. Add these values alongside the existing `GROQ_API_KEY`
and `GITHUB_TOKEN` entries:

```dotenv
REVIEWER_REPOSITORY=OWNER/REPO
REVIEWER_SECRET_DIR=./secrets
GITHUB_TOKEN=YOUR_FINE_GRAINED_READ_ONLY_TOKEN
GITHUB_WEBHOOK_SECRET=YOUR_RANDOM_SECRET
REVIEWER_WEBHOOK_PORT=8080
```

Replace `OWNER/REPO` with the exact repository. Generate a fresh random secret
with `python -c "import secrets; print(secrets.token_hex(32))"`. Use the same
secret in the GitHub webhook settings. It is separate from your Groq key. Do
not commit or share either token or the webhook secret.

The Compose deployment reads the Groq key and webhook secret from
`REVIEWER_SECRET_DIR`. Create these files before starting it:

```text
secrets/groq_api_key
secrets/webhook_secret
```

The repository value is the repository belonging to the account you want to
test, for example `other-user/test-repository`. The `GITHUB_TOKEN` must be a
fine-grained token limited to that repository with **Contents: read**,
**Pull requests: read**, and **Metadata: read**. Do not put credentials in the
repository or commit the `secrets` directory.

The GitHub token needs **Contents: read**, **Pull requests: read**, and
**Metadata: read** to review the repository. Automatic webhook registration
also requires **Administration: read and write** for repository hooks. This
permission manages the webhook only; the application does not request or use
permission to create pull-request comments.

## Run the local stack with Docker Compose

The Compose deployment starts the receiver, review worker, local dashboard, and
a Cloudflare Quick Tunnel:

```powershell
docker compose -f compose.webhook.yaml up --build
```

Open the dashboard at [http://127.0.0.1:8090](http://127.0.0.1:8090). The
`cloudflared` container prints a temporary `trycloudflare.com` URL in its logs.
The `tunnel-coordinator` service writes the complete webhook URL to
`public-webhook-url`, and `webhook-setup` automatically creates or updates the
repository webhook.

The Quick Tunnel URL changes whenever the tunnel restarts. Keep the Compose
stack running while GitHub needs to deliver events. A restart registers the new
URL automatically.

## Run only the receiver in Docker on Windows PowerShell

From the project directory:

```powershell
docker run --rm `
  --env-file .env `
  -e REVIEWER_WEBHOOK_HOST=0.0.0.0 `
  -e REVIEWER_WEBHOOK_DB=/data/deliveries.sqlite3 `
  -v "${PWD}:/workspace" `
  -v reviewer-webhook-data:/data `
  -w /workspace `
  -p 127.0.0.1:8080:8080 `
  python:3.14-slim `
  sh -lc "python -m venv /tmp/reviewer-venv &&
    /tmp/reviewer-venv/bin/pip install --quiet -e . &&
    /tmp/reviewer-venv/bin/python -m reviewer_ai.webhook"
```

The named Docker volume preserves accepted deliveries across container
restarts. The receiver listens on `/webhook/github` and has a `/healthz`
endpoint. Port 8080 is bound only to your PC's loopback interface; expose it
through an HTTPS tunnel or reverse proxy before configuring the GitHub hook.
Keep the PC and tunnel running for automatic reviews.

For a temporary local test, if `cloudflared` is installed, open another terminal
and run `cloudflared tunnel --url http://localhost:8080`. It prints a temporary
`https://...trycloudflare.com` URL to use as the webhook host. The URL changes
when the tunnel restarts, so update the GitHub webhook URL each time. A stable
deployment needs an always-on host and a stable HTTPS address.

## Webhook registration

The `webhook-setup` service registers the webhook automatically when the stack
starts. If the token does not have repository hook-management permission, add
the webhook manually in GitHub under **Settings → Webhooks → Add webhook**:

- **Payload URL:** `https://YOUR_PUBLIC_HOST/webhook/github`
- **Content type:** `application/json`
- **Secret:** the value of `GITHUB_WEBHOOK_SECRET`
- **SSL verification:** enabled
- **Events:** select individual events, then **Pull requests**
- **Active:** enabled

GitHub sends a `ping` event after the hook is created. Opening, reopening, or
updating a PR queues a review. The receiver verifies `X-Hub-Signature-256`
before parsing the payload. Duplicate deliveries are ignored. Failed jobs can
be retried by redelivering the event from GitHub's webhook delivery page.

The receiver acknowledges a valid delivery before the model runs. Check the
container logs for `Review completed` or `Review failed`, then open the local
dashboard to inspect stored findings. Review findings are not sent back to
GitHub.
