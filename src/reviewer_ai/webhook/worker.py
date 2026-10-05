"""Background worker that reviews queued pull requests."""

import asyncio
import json
import time

from reviewer_ai.config import Settings
from reviewer_ai.domain.models import PullRequestRef
from reviewer_ai.github.app_auth import GitHubAppAuth
from reviewer_ai.service import review_pull_request
from reviewer_ai.webhook.queue import ReviewQueue
from reviewer_ai.webhook.settings import WorkerSettings, check_repository


def run_worker() -> None:
    worker_settings = WorkerSettings()
    check_repository(worker_settings.reviewer_repository)
    groq_key = worker_settings.groq_api_key_file.read_text(encoding="utf-8").strip()
    if not groq_key:
        raise SystemExit("Groq API key file is empty")
    settings = Settings(GROQ_API_KEY=groq_key)
    auth = GitHubAppAuth(
        app_id=worker_settings.github_app_id,
        private_key_path=worker_settings.github_app_private_key_file,
    )

    def review(repo: str, pr_number: int, installation_id: int) -> str:
        if repo.casefold() != worker_settings.reviewer_repository.casefold():
            raise ValueError("Queued repository is not allowed")
        token = auth.installation_token(installation_id, repo)
        findings = asyncio.run(
            review_pull_request(
                settings, PullRequestRef.parse(repo, pr_number), github_token=token
            )
        )
        result = {
            "repository": repo,
            "pr_number": pr_number,
            "findings": [finding.model_dump(mode="json") for finding in findings],
        }
        output = json.dumps(result, ensure_ascii=False)
        for value in (settings.require_groq_api_key(), token):
            output = output.replace(value, "[REDACTED]")
        return output

    queue = ReviewQueue(worker_settings.reviewer_webhook_db, review)
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        pass
    finally:
        queue.close()
