"""Register the local receiver as a pull-request webhook."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HOOK_NAME = "reviewer-ai-agent"


def _request(
    url: str, token: str, *, method: str = "GET", payload: dict | None = None
) -> object:
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(
        url,
        data=body,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method=method,
    )
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read(2 * 1024 * 1024))
    except HTTPError as exc:
        raise RuntimeError(f"GitHub webhook API returned HTTP {exc.code}") from exc


def register_webhook(
    repository: str, public_url: str, secret: str, token: str, api_url: str = "https://api.github.com"
) -> None:
    """Create or update the repository webhook for the local receiver."""
    if repository.count("/") != 1:
        raise ValueError("Repository must be owner/repo")
    if not public_url.startswith("https://"):
        raise ValueError("Webhook URL must use HTTPS")
    owner, name = repository.split("/", 1)
    endpoint = f"{api_url.rstrip('/')}/repos/{owner}/{name}/hooks"
    payload = {
        "name": HOOK_NAME,
        "active": True,
        "events": ["pull_request"],
        "config": {
            "url": public_url,
            "content_type": "json",
            "insecure_ssl": "0",
            "secret": secret,
        },
    }
    hooks = _request(endpoint, token)
    if not isinstance(hooks, list):
        raise RuntimeError("GitHub returned an invalid webhook list")
    existing = next(
        (hook for hook in hooks if isinstance(hook, dict) and hook.get("name") == HOOK_NAME), None
    )
    if existing is None:
        _request(endpoint, token, method="POST", payload=payload)
        return
    hook_id = existing.get("id")
    if not isinstance(hook_id, int):
        raise RuntimeError("GitHub returned an invalid webhook ID")
    _request(f"{endpoint}/{hook_id}", token, method="PATCH", payload=payload)


def register_from_files(
    repository: str, public_url_file: Path, secret_file: Path, token: str, api_url: str
) -> None:
    public_url = public_url_file.read_text(encoding="utf-8").strip()
    secret = secret_file.read_text(encoding="utf-8").strip()
    if not secret:
        raise ValueError("Webhook secret file is empty")
    register_webhook(repository, public_url, secret, token, api_url)
