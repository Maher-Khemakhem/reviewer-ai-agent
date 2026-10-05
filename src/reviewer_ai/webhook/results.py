"""Local-only view of recent review results."""

import sqlite3

from reviewer_ai.webhook.settings import QueueSettings, check_repository


def show_results() -> None:
    settings = QueueSettings()
    check_repository(settings.reviewer_repository)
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
