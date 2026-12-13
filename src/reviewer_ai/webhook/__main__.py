"""Run the webhook receiver, worker, or local results viewer."""

import logging
import sys
from pathlib import Path

from reviewer_ai.webhook.registration import register_from_files
from reviewer_ai.webhook.results import show_results
from reviewer_ai.webhook.server import serve
from reviewer_ai.webhook.tunnel import watch_tunnel
from reviewer_ai.webhook.worker import run_worker


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(sys.argv) < 2 or sys.argv[1] not in {
        "serve",
        "worker",
        "results",
        "tunnel-url",
        "register-webhook",
    }:
        raise SystemExit(
            "Usage: python -m reviewer_ai.webhook "
            "{serve|worker|results|tunnel-url LOG_PATH OUTPUT_PATH|"
            "register-webhook URL_FILE SECRET_FILE}"
        )
    if sys.argv[1] == "serve":
        serve()
    elif sys.argv[1] == "worker":
        run_worker()
    elif sys.argv[1] == "results":
        show_results()
    elif sys.argv[1] == "tunnel-url":
        if len(sys.argv) != 4:
            raise SystemExit("Usage: python -m reviewer_ai.webhook tunnel-url LOG_PATH OUTPUT_PATH")
        watch_tunnel(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        if len(sys.argv) != 4:
            raise SystemExit(
                "Usage: python -m reviewer_ai.webhook register-webhook URL_FILE SECRET_FILE"
            )
        from reviewer_ai.webhook.settings import WebhookRegistrationSettings

        settings = WebhookRegistrationSettings()
        register_from_files(
            settings.reviewer_repository,
            Path(sys.argv[2]),
            Path(sys.argv[3]),
            settings.github_token,
            settings.github_api_url,
        )


if __name__ == "__main__":
    main()
