"""Durable SQLite queue shared by the webhook receiver and review worker."""

import logging
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)


class ReviewQueue:
    def __init__(
        self,
        db_path: str | Path,
        run_review: Callable[[str, int, int], str] | None = None,
    ) -> None:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._run_review = run_review
        with self._lock, self._connection:
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS deliveries (
                    delivery_id TEXT PRIMARY KEY,
                    repository TEXT NOT NULL,
                    pr_number INTEGER NOT NULL,
                    installation_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    result_json TEXT,
                    received_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            columns = {
                row["name"] for row in self._connection.execute("PRAGMA table_info(deliveries)")
            }
            if "installation_id" not in columns:
                self._connection.execute(
                    "ALTER TABLE deliveries ADD COLUMN installation_id INTEGER"
                )
            if "result_json" not in columns:
                self._connection.execute("ALTER TABLE deliveries ADD COLUMN result_json TEXT")
            if run_review is not None:
                self._connection.execute(
                    "UPDATE deliveries SET status = 'pending' "
                    "WHERE status = 'running' AND installation_id IS NOT NULL"
                )
                self._connection.execute(
                    "UPDATE deliveries SET status = 'failed' "
                    "WHERE status IN ('pending', 'running') AND installation_id IS NULL"
                )
        self._thread: threading.Thread | None = None
        if run_review is not None:
            self._thread = threading.Thread(target=self._work, name="review-worker", daemon=True)
            self._thread.start()

    def enqueue(
        self, delivery_id: str, repository: str, pr_number: int, installation_id: int
    ) -> bool:
        """Queue a delivery once; a redelivery can retry a previously failed job."""
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """INSERT INTO deliveries
                    (delivery_id, repository, pr_number, installation_id, status)
                    VALUES (?, ?, ?, ?, 'pending')
                    ON CONFLICT(delivery_id) DO UPDATE SET
                        status = 'pending',
                        result_json = NULL,
                        installation_id = excluded.installation_id
                    WHERE status = 'failed' AND repository = excluded.repository
                        AND pr_number = excluded.pr_number""",
                (delivery_id, repository, pr_number, installation_id),
            )
            accepted = cursor.rowcount == 1
        if accepted:
            self._wake.set()
        return accepted

    def _next_job(self) -> sqlite3.Row | None:
        with self._lock, self._connection:
            row = self._connection.execute(
                """SELECT delivery_id, repository, pr_number, installation_id
                   FROM deliveries WHERE status = 'pending' AND installation_id IS NOT NULL
                   ORDER BY received_at, rowid LIMIT 1"""
            ).fetchone()
            if row is not None:
                self._connection.execute(
                    "UPDATE deliveries SET status = 'running' WHERE delivery_id = ?",
                    (row["delivery_id"],),
                )
            return row

    def _set_status(self, delivery_id: str, status: str, result_json: str | None = None) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE deliveries SET status = ?, result_json = ? WHERE delivery_id = ?",
                (status, result_json, delivery_id),
            )

    def _work(self) -> None:
        assert self._run_review is not None
        while not self._stop.is_set():
            row = self._next_job()
            if row is None:
                self._wake.wait(timeout=5)
                self._wake.clear()
                continue
            try:
                result_json = self._run_review(
                    row["repository"], row["pr_number"], row["installation_id"]
                )
            except Exception as exc:
                logger.error(
                    "Review failed for %s#%s (%s)",
                    row["repository"],
                    row["pr_number"],
                    type(exc).__name__,
                )
                self._set_status(row["delivery_id"], "failed")
            else:
                self._set_status(row["delivery_id"], "done", result_json)
                logger.info("Review completed for %s#%s", row["repository"], row["pr_number"])

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            if self._thread.is_alive():
                logger.warning("A review is still running; it will resume after restart")
                return
        with self._lock:
            self._connection.close()
