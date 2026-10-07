"""Receive signed GitHub pull request events and run reviews in the background.

Run with ``python -m reviewer_ai.webhook``. Put this server behind an HTTPS
reverse proxy or tunnel; the server itself listens on plain HTTP.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any

import uvicorn
from pydantic_settings import BaseSettings, SettingsConfigDict

from reviewer_ai.config import Settings
from reviewer_ai.domain.models import PullRequestRef
from reviewer_ai.github.app_auth import GitHubAppAuth
from reviewer_ai.service import review_pull_request

LOGGER = logging.getLogger(__name__)
MAX_BODY_BYTES = 2 * 1024 * 1024
REVIEW_ACTIONS = frozenset({"opened", "reopened", "synchronize"})
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
DELIVERY_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


class WebhookSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    github_webhook_secret_file: Path
    reviewer_repository: str
    reviewer_webhook_host: str = "127.0.0.1"
    reviewer_webhook_port: int = 8080
    reviewer_webhook_db: Path


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    github_app_id: int
    github_app_private_key_file: Path
    groq_api_key_file: Path
    reviewer_repository: str
    reviewer_webhook_db: Path


class QueueSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    reviewer_repository: str
    reviewer_webhook_db: Path


def verify_signature(body: bytes, signature: str | None, secret: str) -> bool:
    """Check GitHub's SHA-256 signature over the original request bytes."""
    if not signature or not re.fullmatch(r"sha256=[0-9a-fA-F]{64}", signature):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.lower())


def _review_command(
    repository: str,
    pr_number: int,
    installation_id: int,
    auth: GitHubAppAuth,
    settings: Settings,
) -> str:
    github_token = auth.installation_token(installation_id, repository)
    findings = asyncio.run(
        review_pull_request(
            settings, PullRequestRef.parse(repository, pr_number), github_token=github_token
        )
    )
    result = {
        "repository": repository,
        "pr_number": pr_number,
        "findings": [finding.model_dump(mode="json") for finding in findings],
    }
    output = json.dumps(result, ensure_ascii=False)
    for value in (settings.require_groq_api_key(), github_token):
        output = output.replace(value, "[REDACTED]")
    return output


class ReviewQueue:
    """A small durable queue that survives server restarts and ignores duplicates."""

    def __init__(
        self,
        database: Path,
        run_review: Callable[[str, int, int], str] | None = None,
    ) -> None:
        database.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(database, timeout=30, check_same_thread=False)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._run_review = run_review
        with self._lock:
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS deliveries (
                    delivery_id TEXT PRIMARY KEY,
                    repository TEXT NOT NULL,
                    pr_number INTEGER NOT NULL,
                    installation_id INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            columns = {row[1] for row in self._connection.execute("PRAGMA table_info(deliveries)")}
            if "installation_id" not in columns:
                self._connection.execute(
                    "ALTER TABLE deliveries ADD COLUMN installation_id INTEGER"
                )
                self._connection.execute(
                    """UPDATE deliveries SET status = 'failed'
                    WHERE installation_id IS NULL AND status IN ('pending', 'running')"""
                )
            if "result_json" not in columns:
                self._connection.execute("ALTER TABLE deliveries ADD COLUMN result_json TEXT")
            if run_review is not None:
                self._connection.execute(
                    """UPDATE deliveries SET status = 'pending'
                    WHERE status = 'running' AND installation_id IS NOT NULL"""
                )
            self._connection.commit()
        self._worker: threading.Thread | None = None
        if run_review is not None:
            self._worker = threading.Thread(target=self._work, name="review-worker", daemon=True)
            self._worker.start()

    def enqueue(
        self, delivery_id: str, repository: str, pr_number: int, installation_id: int
    ) -> bool:
        """Return false for an already accepted delivery; retry failed deliveries."""
        with self._lock:
            existing = self._connection.execute(
                "SELECT status FROM deliveries WHERE delivery_id = ?", (delivery_id,)
            ).fetchone()
            if existing:
                if existing[0] != "failed":
                    return False
                self._connection.execute(
                    """UPDATE deliveries
                    SET status = 'pending', installation_id = ?, result_json = NULL
                    WHERE delivery_id = ?""",
                    (installation_id, delivery_id),
                )
            else:
                self._connection.execute(
                    """INSERT INTO deliveries
                    (delivery_id, repository, pr_number, installation_id, status)
                    VALUES (?, ?, ?, ?, 'pending')""",
                    (delivery_id, repository, pr_number, installation_id),
                )
            self._connection.commit()
        self._wake.set()
        return True

    def _next_job(self) -> tuple[str, str, int, int] | None:
        with self._lock:
            row = self._connection.execute(
                """SELECT delivery_id, repository, pr_number, installation_id
                FROM deliveries WHERE status = 'pending' AND installation_id IS NOT NULL
                ORDER BY received_at, rowid LIMIT 1"""
            ).fetchone()
            if row is not None:
                self._connection.execute(
                    "UPDATE deliveries SET status = 'running' WHERE delivery_id = ?", (row[0],)
                )
                self._connection.commit()
            return row

    def _set_status(self, delivery_id: str, status: str, result_json: str | None = None) -> None:
        with self._lock:
            self._connection.execute(
                "UPDATE deliveries SET status = ?, result_json = ? WHERE delivery_id = ?",
                (status, result_json, delivery_id),
            )
            self._connection.commit()

    def _work(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            job = self._next_job()
            if job is None:
                self._wake.wait(timeout=5)
                continue
            delivery_id, repository, pr_number, installation_id = job
            try:
                if self._run_review is None:
                    raise RuntimeError("Review worker was not configured")
                result_json = self._run_review(repository, pr_number, installation_id)
            except Exception as exc:
                LOGGER.error(
                    "Review failed for %s#%s: %s", repository, pr_number, type(exc).__name__
                )
                self._set_status(delivery_id, "failed")
            else:
                LOGGER.info("Review completed for %s#%s", repository, pr_number)
                self._set_status(delivery_id, "done", result_json)

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._worker is not None:
            self._worker.join(timeout=2)
            if self._worker.is_alive():
                LOGGER.warning("A review is still running; it will resume after restart")
                return
        with self._lock:
            self._connection.close()


def process_delivery(
    *,
    body: bytes,
    signature: str | None,
    event: str | None,
    delivery_id: str | None,
    secret: str,
    repository: str,
    queue: ReviewQueue,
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
    installation_data = payload.get("installation")
    if not all(isinstance(item, dict) for item in (repo_data, pr_data, installation_data)):
        return HTTPStatus.BAD_REQUEST, {"status": "missing repository, PR, or installation"}
    full_name = repo_data.get("full_name")
    pr_number = pr_data.get("number")
    installation_id = installation_data.get("id")
    if not isinstance(full_name, str) or full_name.casefold() != repository.casefold():
        return HTTPStatus.FORBIDDEN, {"status": "repository not allowed"}
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number < 1:
        return HTTPStatus.BAD_REQUEST, {"status": "invalid pull request number"}
    if (
        isinstance(installation_id, bool)
        or not isinstance(installation_id, int)
        or installation_id < 1
    ):
        return HTTPStatus.BAD_REQUEST, {"status": "invalid installation"}
    if not queue.enqueue(delivery_id, repository, pr_number, installation_id):
        return HTTPStatus.OK, {"status": "duplicate"}
    return HTTPStatus.ACCEPTED, {"status": "queued"}


class WebhookASGI:
    """Minimal ASGI endpoint; Uvicorn enforces connection and concurrency limits."""

    def __init__(self, secret: str, repository: str, queue: ReviewQueue) -> None:
        self.secret = secret
        self.repository = repository
        self.queue = queue

    @staticmethod
    async def _respond(send: Any, status: HTTPStatus, message: dict[str, str]) -> None:
        body = json.dumps(message).encode()
        await send(
            {
                "type": "http.response.start",
                "status": int(status),
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        if scope["method"] == "GET" and scope["path"] == "/healthz":
            await self._respond(send, HTTPStatus.OK, {"status": "ready"})
            return
        if scope["method"] != "POST" or scope["path"] != "/webhook/github":
            await self._respond(send, HTTPStatus.NOT_FOUND, {"status": "not found"})
            return

        headers: dict[bytes, bytes] = {}
        critical = {b"x-hub-signature-256", b"x-github-event", b"x-github-delivery"}
        for name, value in scope["headers"]:
            key = name.lower()
            if key in critical and key in headers:
                await self._respond(send, HTTPStatus.BAD_REQUEST, {"status": "duplicate header"})
                return
            headers[key] = value
        content_type = headers.get(b"content-type", b"").split(b";", 1)[0].strip().lower()
        if content_type != b"application/json":
            await self._respond(
                send, HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"status": "expected JSON"}
            )
            return

        body = bytearray()
        try:
            async with asyncio.timeout(10):
                while True:
                    event = await receive()
                    if event["type"] == "http.disconnect":
                        return
                    body.extend(event.get("body", b""))
                    if len(body) > MAX_BODY_BYTES:
                        await self._respond(
                            send, HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"status": "body too large"}
                        )
                        return
                    if not event.get("more_body", False):
                        break
        except TimeoutError:
            await self._respond(send, HTTPStatus.REQUEST_TIMEOUT, {"status": "body timed out"})
            return

        status, message = process_delivery(
            body=bytes(body),
            signature=headers.get(b"x-hub-signature-256", b"").decode("ascii", "ignore"),
            event=headers.get(b"x-github-event", b"").decode("ascii", "ignore"),
            delivery_id=headers.get(b"x-github-delivery", b"").decode("ascii", "ignore"),
            secret=self.secret,
            repository=self.repository,
            queue=self.queue,
        )
        await self._respond(send, status, message)


def _check_repository(repository: str) -> None:
    if not REPOSITORY_RE.fullmatch(repository):
        raise SystemExit("REVIEWER_REPOSITORY must be owner/repo")


def _serve() -> None:
    settings = WebhookSettings()
    secret = settings.github_webhook_secret_file.read_text(encoding="utf-8").strip()
    if len(secret) < 32:
        raise SystemExit("GITHUB_WEBHOOK_SECRET must contain at least 32 characters")
    _check_repository(settings.reviewer_repository)
    if not 1 <= settings.reviewer_webhook_port <= 65535:
        raise SystemExit("REVIEWER_WEBHOOK_PORT must be between 1 and 65535")
    queue = ReviewQueue(settings.reviewer_webhook_db)
    app = WebhookASGI(secret, settings.reviewer_repository, queue)
    try:
        uvicorn.run(
            app,
            host=settings.reviewer_webhook_host,
            port=settings.reviewer_webhook_port,
            limit_concurrency=32,
            timeout_keep_alive=5,
            access_log=False,
            lifespan="off",
        )
    finally:
        queue.close()


def _run_worker() -> None:
    settings = WorkerSettings()
    _check_repository(settings.reviewer_repository)
    groq_key = settings.groq_api_key_file.read_text(encoding="utf-8").strip()
    if not groq_key:
        raise SystemExit("Groq API key file is empty")
    review_settings = Settings(GROQ_API_KEY=groq_key)
    auth = GitHubAppAuth(
        app_id=settings.github_app_id, private_key_path=settings.github_app_private_key_file
    )

    def run_review(repository: str, pr_number: int, installation_id: int) -> str:
        if repository.casefold() != settings.reviewer_repository.casefold():
            raise ValueError("Queued repository is not allowed")
        return _review_command(repository, pr_number, installation_id, auth, review_settings)

    queue = ReviewQueue(
        settings.reviewer_webhook_db,
        run_review,
    )
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        pass
    finally:
        queue.close()


def _show_results() -> None:
    settings = QueueSettings()
    _check_repository(settings.reviewer_repository)
    if not settings.reviewer_webhook_db.is_file():
        print("No webhook reviews have been received yet.")
        return
    with sqlite3.connect(settings.reviewer_webhook_db) as connection:
        rows = connection.execute(
            """SELECT delivery_id, pr_number, status, result_json FROM deliveries
            WHERE repository = ? ORDER BY received_at DESC, rowid DESC LIMIT 10""",
            (settings.reviewer_repository,),
        ).fetchall()
    if not rows:
        print("No webhook reviews have been received yet.")
        return
    for delivery_id, pr_number, status, result_json in rows:
        print(f"{status}: {settings.reviewer_repository}#{pr_number} ({delivery_id})")
        if result_json:
            print(result_json)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(sys.argv) != 2 or sys.argv[1] not in {"serve", "worker", "results"}:
        raise SystemExit("Usage: python -m reviewer_ai.webhook {serve|worker|results}")
    if sys.argv[1] == "serve":
        _serve()
    elif sys.argv[1] == "worker":
        _run_worker()
    else:
        _show_results()


if __name__ == "__main__":
    main()
