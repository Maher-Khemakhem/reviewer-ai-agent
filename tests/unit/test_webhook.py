import hashlib
import hmac
import json
import threading
from http import HTTPStatus

from reviewer_ai.webhook import ReviewQueue, process_delivery, verify_signature
from reviewer_ai.webhook.tunnel import extract_quick_tunnel_url

SECRET = "example-webhook-secret-for-unit-tests"
DELIVERY_ID = "01234567-89ab-cdef-0123-456789abcdef"


class FakeQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int, int]] = []

    def enqueue(
        self, delivery_id: str, repository: str, pr_number: int, installation_id: int
    ) -> bool:
        call = (delivery_id, repository, pr_number, installation_id)
        if call in self.calls:
            return False
        self.calls.append(call)
        return True


def signature(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def delivery(
    *,
    body: bytes,
    queue: FakeQueue,
    event: str = "pull_request",
    signed: bool = True,
) -> tuple[HTTPStatus, dict[str, str]]:
    return process_delivery(
        body=body,
        signature=signature(body) if signed else "sha256=" + "0" * 64,
        event=event,
        delivery_id=DELIVERY_ID,
        secret=SECRET,
        repository="owner/repo",
        queue=queue,
    )


def pr_payload(*, action: str = "opened", repository: str = "owner/repo") -> bytes:
    return json.dumps(
        {
            "action": action,
            "repository": {"full_name": repository},
            "pull_request": {"number": 42},
            "installation": {"id": 123},
        }
    ).encode()


def test_signature_is_checked_before_event_processing() -> None:
    queue = FakeQueue()
    body = pr_payload()
    assert verify_signature(body, signature(body), SECRET)
    assert not verify_signature(body + b" ", signature(body), SECRET)
    assert delivery(body=body, queue=queue, signed=False)[0] == HTTPStatus.UNAUTHORIZED
    assert queue.calls == []


def test_pr_is_queued_once_and_other_actions_are_ignored() -> None:
    queue = FakeQueue()
    body = pr_payload()
    assert delivery(body=body, queue=queue)[0] == HTTPStatus.ACCEPTED
    assert delivery(body=body, queue=queue)[0] == HTTPStatus.OK
    assert delivery(body=pr_payload(action="closed"), queue=queue)[0] == HTTPStatus.OK
    assert delivery(body=b"{}", queue=queue, event="ping")[0] == HTTPStatus.OK
    assert queue.calls == [(DELIVERY_ID, "owner/repo", 42, 123)]


def test_plain_repository_webhook_without_installation_is_accepted() -> None:
    queue = FakeQueue()
    body = json.dumps(
        {
            "action": "opened",
            "repository": {"full_name": "owner/repo"},
            "pull_request": {"number": 42},
        }
    ).encode()
    assert delivery(body=body, queue=queue)[0] == HTTPStatus.ACCEPTED


def test_foreign_repository_is_rejected() -> None:
    queue = FakeQueue()
    status, _ = delivery(body=pr_payload(repository="other/repo"), queue=queue)
    assert status == HTTPStatus.FORBIDDEN
    assert queue.calls == []


def test_accepted_delivery_survives_queue_restart(tmp_path) -> None:
    database = tmp_path / "deliveries.sqlite3"
    reviewed = threading.Event()
    queue = ReviewQueue(database, lambda repository, number, installation: reviewed.set())
    try:
        assert queue.enqueue(DELIVERY_ID, "owner/repo", 42, 123)
        assert reviewed.wait(timeout=2)
    finally:
        queue.close()

    restarted = ReviewQueue(database, lambda repository, number, installation: reviewed.set())
    try:
        assert not restarted.enqueue(DELIVERY_ID, "owner/repo", 42, 123)
    finally:
        restarted.close()


def test_extract_quick_tunnel_url() -> None:
    output = "INF Your quick Tunnel has been created! https://Blue-fox.trycloudflare.com"
    assert extract_quick_tunnel_url(output) == "https://Blue-fox.trycloudflare.com"
    assert extract_quick_tunnel_url("no tunnel yet") is None


def test_tunnel_url_command_accepts_log_and_output_paths(tmp_path, monkeypatch) -> None:
    from reviewer_ai.webhook.__main__ import main

    log = tmp_path / "cloudflared.log"
    log.write_text("INF https://blue-fox.trycloudflare.com\n", encoding="utf-8")
    output = tmp_path / "public-webhook-url"
    monkeypatch.setattr("sys.argv", ["reviewer_ai.webhook", "tunnel-url", str(log), str(output)])

    main()

    assert output.read_text(encoding="utf-8") == (
        "https://blue-fox.trycloudflare.com/webhook/github\n"
    )
