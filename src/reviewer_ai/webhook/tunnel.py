"""Discover and persist the public URL emitted by a Cloudflare Quick Tunnel."""

from __future__ import annotations

import re
import time
from pathlib import Path

QUICK_TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)


def extract_quick_tunnel_url(log_text: str) -> str | None:
    """Return the first valid Quick Tunnel URL from Cloudflare output."""
    match = QUICK_TUNNEL_RE.search(log_text)
    return match.group(0) if match else None


def watch_tunnel(log_path: Path, output_path: Path, interval_seconds: float = 1.0) -> None:
    """Wait for a URL and persist the webhook endpoint for other services."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            url = extract_quick_tunnel_url(log_path.read_text(encoding="utf-8", errors="replace"))
        except FileNotFoundError:
            url = None
        if url:
            output_path.write_text(f"{url}/webhook/github\n", encoding="utf-8")
            return
        time.sleep(interval_seconds)
