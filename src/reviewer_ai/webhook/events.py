"""Validate signed GitHub events and enqueue the selected pull requests."""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from typing import Any, Protocol

from reviewer_ai.webhook.signature import verify_signature

REVIEW_ACTIONS = frozenset({"opened", "reopened", "synchronize"})
DELIVERY_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


class QueueWriter(Protocol):
    def enqueue(
        self, delivery_id: str, repository: str, pr_number: int, installation_id: int | None
    ) -> bool: ...


def process_delivery(
    *,
    body: bytes,
    signature: str | None,
    event: str | None,
    delivery_id: str | None,
    secret: str,
    repository: str,
    queue: QueueWriter,
) -> tuple[HTTPStatus, dict[str, str]]:
    if not verify_signature(body, signature, secret):
        return HTTPStatus.UNAUTHORIZED, {"status": "invalid signature"}
    if not delivery_id or not DELIVERY_RE.fullmatch(delivery_id):
        return HTTPStatus.BAD_REQUEST, {"status": "invalid delivery id"}
    if event == "ping":
        return HTTPStatus.OK, {"status": "ready"}
    if event != "pull_request":
        return HTTPStatus.OK, {"status": "ignored event"}
    try:
        payload: Any = json.loads(body)
    except ValueError, UnicodeDecodeError:
        return HTTPStatus.BAD_REQUEST, {"status": "invalid JSON"}
    if not isinstance(payload, dict):
        return HTTPStatus.BAD_REQUEST, {"status": "invalid payload"}
    action = payload.get("action")
    if not isinstance(action, str) or action not in REVIEW_ACTIONS:
        return HTTPStatus.OK, {"status": "ignored action"}
    repo_data = payload.get("repository")
    pr_data = payload.get("pull_request")
    if not all(isinstance(item, dict) for item in (repo_data, pr_data)):
        return HTTPStatus.BAD_REQUEST, {"status": "missing repository or PR"}
    full_name = repo_data.get("full_name")
    pr_number = pr_data.get("number")
    installation_data = payload.get("installation")
    installation_id = installation_data.get("id") if isinstance(installation_data, dict) else None
    if not isinstance(full_name, str) or full_name.casefold() != repository.casefold():
        return HTTPStatus.FORBIDDEN, {"status": "repository not allowed"}
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        return HTTPStatus.BAD_REQUEST, {"status": "invalid pull request number"}
    if installation_id is not None and (
        isinstance(installation_id, bool)
        or not isinstance(installation_id, int)
        or installation_id < 1
    ):
        return HTTPStatus.BAD_REQUEST, {"status": "invalid installation"}
    if not queue.enqueue(delivery_id, repository, pr_number, installation_id):
        return HTTPStatus.OK, {"status": "duplicate"}
    return HTTPStatus.ACCEPTED, {"status": "queued"}
