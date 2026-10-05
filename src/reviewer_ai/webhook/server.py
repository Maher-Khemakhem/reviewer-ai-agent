"""Small ASGI receiver for signed GitHub webhook deliveries."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any

import uvicorn

from reviewer_ai.webhook.events import process_delivery
from reviewer_ai.webhook.queue import ReviewQueue
from reviewer_ai.webhook.settings import ReceiverSettings, check_repository

MAX_BODY_BYTES = 2 * 1024 * 1024
BODY_TIMEOUT_SECONDS = 10


class WebhookASGI:
    def __init__(self, secret: str, repository: str, queue: ReviewQueue) -> None:
        self.secret = secret
        self.repository = repository
        self.queue = queue

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http":
            return
        method = scope["method"]
        path = scope["path"]
        if method == "GET" and path == "/healthz":
            await self._reply(send, HTTPStatus.OK, {"status": "ready"})
            return
        if method != "POST" or path != "/webhook/github":
            await self._reply(send, HTTPStatus.NOT_FOUND, {"status": "not found"})
            return
        headers: dict[str, str] = {}
        for name, value in scope.get("headers", []):
            key = name.decode("ascii", errors="ignore").lower()
            if key in headers and key in {
                "x-hub-signature-256",
                "x-github-delivery",
                "x-github-event",
            }:
                await self._reply(send, HTTPStatus.BAD_REQUEST, {"status": "duplicate header"})
                return
            headers[key] = value.decode("latin-1")
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            await self._reply(
                send, HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"status": "expected JSON"}
            )
            return
        body = bytearray()
        try:
            async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body.extend(message.get("body", b""))
                    if len(body) > MAX_BODY_BYTES:
                        await self._reply(
                            send, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"status": "body too large"}
                        )
                        return
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await self._reply(send, HTTPStatus.REQUEST_TIMEOUT, {"status": "body timed out"})
            return
        status, response = process_delivery(
            body=bytes(body),
            signature=headers.get("x-hub-signature-256", ""),
            event=headers.get("x-github-event", ""),
            delivery_id=headers.get("x-github-delivery", ""),
            secret=self.secret,
            repository=self.repository,
            queue=self.queue,
        )
        await self._reply(send, status, response)

    @staticmethod
    async def _reply(
        send: Callable[[dict[str, Any]], Awaitable[None]],
        status: HTTPStatus,
        payload: dict[str, str],
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": int(status),
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def serve() -> None:
    settings = ReceiverSettings()
    secret = Path(settings.github_webhook_secret_file).read_text(encoding="utf-8").strip()
    if len(secret) < 32:
        raise SystemExit("GITHUB_WEBHOOK_SECRET must contain at least 32 characters")
    check_repository(settings.reviewer_repository)
    if not 1 <= settings.reviewer_webhook_port <= 65535:
        raise SystemExit("REVIEWER_WEBHOOK_PORT must be between 1 and 65535")
    queue = ReviewQueue(settings.reviewer_webhook_db)
    try:
        uvicorn.run(
            WebhookASGI(secret, settings.reviewer_repository, queue),
            host=settings.reviewer_webhook_host,
            port=settings.reviewer_webhook_port,
            limit_concurrency=32,
            timeout_keep_alive=5,
            access_log=False,
            lifespan="off",
        )
    finally:
        queue.close()
