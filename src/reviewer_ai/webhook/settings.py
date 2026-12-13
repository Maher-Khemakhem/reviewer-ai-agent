"""Configuration shared by the webhook receiver and review worker."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ReceiverSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    github_webhook_secret_file: Path
    reviewer_repository: str
    reviewer_webhook_host: str = "127.0.0.1"
    reviewer_webhook_port: int = 8080
    reviewer_webhook_db: Path


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    github_token: str
    groq_api_key_file: Path
    reviewer_repository: str
    reviewer_webhook_db: Path


class QueueSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    reviewer_repository: str
    reviewer_webhook_db: Path


class WebhookRegistrationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    reviewer_repository: str
    github_token: str
    github_api_url: str = "https://api.github.com"


def check_repository(repository: str) -> None:
    if not REPOSITORY_RE.fullmatch(repository):
        raise SystemExit("REVIEWER_REPOSITORY must be owner/repo")
