from reviewer_ai.config import Settings


def test_posting_settings_load_from_environment(monkeypatch) -> None:
    monkeypatch.setenv("REVIEWER_POST_COMMENTS", "true")
    monkeypatch.setenv("REVIEWER_POST_TOKEN", "write-token")
    monkeypatch.setenv("REVIEWER_GITHUB_API_URL", "https://github.example/api/v3")

    settings = Settings(_env_file=None)

    assert settings.post_comments
    assert settings.require_post_token() == "write-token"
    assert settings.github_api_url == "https://github.example/api/v3"
