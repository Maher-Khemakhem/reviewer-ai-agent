"""Run the webhook receiver, worker, or local results viewer."""

import logging
import sys

from reviewer_ai.webhook.results import show_results
from reviewer_ai.webhook.server import serve
from reviewer_ai.webhook.worker import run_worker


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(sys.argv) != 2 or sys.argv[1] not in {"serve", "worker", "results"}:
        raise SystemExit("Usage: python -m reviewer_ai.webhook {serve|worker|results}")
    if sys.argv[1] == "serve":
        serve()
    elif sys.argv[1] == "worker":
        run_worker()
    else:
        show_results()


if __name__ == "__main__":
    main()
