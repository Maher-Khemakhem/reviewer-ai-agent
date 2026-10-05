"""Create short-lived, repository-scoped GitHub App installation tokens."""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.request import Request, urlopen

import jwt


class GitHubAppAuth:
    def __init__(self, *, app_id: int, private_key_path: Path) -> None:
        if app_id < 1:
            raise ValueError("GitHub App ID must be positive")
        self._app_id = app_id
        self._private_key = private_key_path.read_bytes()

    def installation_token(self, installation_id: int, repository: str) -> str:
        if installation_id < 1 or repository.count("/") != 1:
            raise ValueError("Invalid GitHub installation or repository")
        owner, name = repository.split("/", 1)
        if not owner or not name:
            raise ValueError("Invalid GitHub repository")

        now = int(time.time())
        app_jwt = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": str(self._app_id)},
            self._private_key,
            algorithm="RS256",
        )
        body = json.dumps(
            {
                "repositories": [name],
                "permissions": {"contents": "read", "pull_requests": "read"},
            }
        ).encode()
        request = Request(
            f"https://api.github.com/app/installations/{installation_id}/access_tokens",
            data=body,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {app_jwt}",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            method="POST",
        )
        with urlopen(request, timeout=20) as response:
            data = json.loads(response.read(1024 * 1024))
        token = data.get("token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise RuntimeError("GitHub did not return an installation token")
        return token
