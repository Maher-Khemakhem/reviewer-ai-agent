from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables or ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="REVIEWER_",
        extra="ignore",
    )

    model_provider: Literal["groq"] = "groq"
    model: str = "openai/gpt-oss-120b"
    groq_api_key: SecretStr | None = Field(default=None, validation_alias="GROQ_API_KEY")
    github_token: SecretStr | None = Field(default=None, validation_alias="GITHUB_TOKEN")
    post_token: SecretStr | None = Field(default=None, validation_alias="REVIEWER_POST_TOKEN")
    github_mcp_url: str = "https://api.githubcopilot.com/mcp/"
    github_api_url: str = "https://api.github.com"

    tool_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    run_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    max_changed_files: int = Field(default=6, ge=1, le=20)
    max_diff_chars: int = Field(default=14_000, ge=1_000, le=100_000)
    max_context_chars: int = Field(default=10_000, ge=1_000, le=100_000)
    max_syntax_file_chars: int = Field(default=500_000, ge=1_000, le=5_000_000)
    max_findings: int = Field(default=5, ge=1, le=20)
    max_code_edits: int = Field(default=5, ge=1, le=20)
    max_code_edit_lines: int = Field(default=40, ge=1, le=200)
    max_parallel_reviewers: int = Field(default=3, ge=1, le=4)
    recursion_limit: int = Field(default=8, ge=2, le=50)
    syntax_mode: Literal["hybrid", "parser", "model"] = "hybrid"
    validate_code_edits: bool = True
    post_comments: bool = False
    log_diff: bool = False
    eval_input_cost_per_million: float = Field(default=0, ge=0)
    eval_output_cost_per_million: float = Field(default=0, ge=0)

    def require_groq_api_key(self) -> str:
        if self.groq_api_key is None:
            raise ValueError(
                "GROQ_API_KEY is required. Create a free key at console.groq.com/keys."
            )
        return self.groq_api_key.get_secret_value()

    def require_github_token(self) -> str:
        if self.github_token is None:
            raise ValueError(
                "GITHUB_TOKEN is required. Use a fine-grained token with Contents and "
                "Pull requests read permissions."
            )
        return self.github_token.get_secret_value()

    def require_post_token(self) -> str:
        if self.post_token is None:
            raise ValueError(
                "REVIEWER_POST_TOKEN is required when REVIEWER_POST_COMMENTS=true. "
                "Use a separate token with Pull requests write permission."
            )
        return self.post_token.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
